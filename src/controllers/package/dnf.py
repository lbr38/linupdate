# coding: utf-8

"""DNF package manager backend (Red Hat based systems)."""

# Import libraries
import calendar
import contextlib
import os
import platform
import shutil
import subprocess
import tempfile
import time
import re
import shlex
import configparser
from pathlib import Path
from typing import Optional
from dateutil import parser as dateutil_parser
from colorama import Fore, Style

# Import classes
from src.controllers.log_to_file import LogToFile
from src.controllers.app.service_stop import ServiceStop
from src.controllers.app.utils import Utils
from src.controllers.lock import Lock
from src.controllers.status import update_status, save_status, restore_status
from src.controllers.package.history import History
from src.controllers.linupdate_exception import LinupdateException

# How long to wait for the end of a command interrupted with linupdate (seconds): less than the 5 seconds given by the service to its
# agents to stop
INTERRUPTED_COMMAND_TIMEOUT = 3

def run_command(command, **options) -> subprocess.CompletedProcess:
    """Run a rpm or dnf command that does not change packages and return its result, with its output as text

    When linupdate is interrupted (stop of the service, Ctrl+C), the command is asked to terminate. subprocess.run() kills it at
    once: on Red Hat 8 based systems, a command killed while it reads the rpm database (Berkeley DB) leaves it locked, all the
    next rpm and dnf commands of the host then fail or wait forever
    """
    process = subprocess.Popen( # pylint: disable=consider-using-with
        command,
        stdout = subprocess.PIPE,
        stderr = subprocess.PIPE,
        # Whatever the locale (e.g. the vendor of a package can contain non-ASCII characters)
        encoding = 'utf-8',
        errors = 'replace',
        **options
    )

    try:
        stdout, stderr = process.communicate()
    except BaseException:
        process.terminate()

        with contextlib.suppress(Exception):
            process.communicate(timeout=INTERRUPTED_COMMAND_TIMEOUT)

        raise

    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


class Dnf:
    """DNF package manager backend."""
    # Options reading the metadata in cache only, whatever their age: a repository unavailable or never downloaded is ignored
    CACHE_ONLY = "-C '--setopt=*.skip_if_unavailable=1' "

    # Number of transactions read by a single 'dnf history info' command
    HISTORY_BATCH = 50

    # Packages changed by a transaction, by action of the dnf history: state sent to the reposerver
    # The names differ between dnf4 and dnf5 (Fedora 41+). The other actions do not change a package (e.g. 'Reason Change')
    HISTORY_ACTIONS = {
        'Install': 'installed',
        'Dep-Install': 'dep_installed',
        'Upgrade': 'upgraded',
        'Downgrade': 'downgraded',
        'Reinstall': 'reinstalled',
        'Remove': 'removed',
        'Removed': 'removed',
        'Erase': 'removed'
    }

    # Messages of dnf on its error output that are not errors: '--disableplugin' of a plugin not installed, progress (dnf5)
    HARMLESS_MESSAGES = r'^No matches (were )?found for the following .*plugin|^(Updating and loading repositories:|Repositories loaded\.) *$| 100% \|'

    # Files of the dnf5 state read by the queries (see isolate_from_transactions()). Not the ones of the groups, they are not used
    STATE_FILES = ('packages.toml', 'nevras.toml', 'modules.toml', 'system.toml')

    # Exit code of dnf4 when another dnf command has locked the metadata (see run_dnf())
    LOCKED_EXIT_CODE = 200

    # Status displayed while waiting for another command
    LOCKED_STATUS = 'Waiting for rpm or dnf lock to be released'

    # Packages replaced by another version, or by another package (they are then removed)
    HISTORY_REPLACED = ('Obsoleted', 'Replaced', 'Upgraded', 'Downgraded')

    def __init__(self) -> None:
        self.dnf_command = '/usr/bin/dnf --disableplugin subscription-manager'

        # Without the verification of the packages signatures: with rpm 6 (Fedora 43+) it takes the transaction lock, which
        # would make a transaction started at the same time fail
        self.rpm_command = '/usr/bin/rpm --nodigest --nosignature'
        self.dnf_conf_file = '/etc/dnf/dnf.conf'

        # Packages excluded by linupdate, passed to dnf with --exclude (dnf.conf, owned by the administrator, is never modified)
        self.excluded_packages = []

        # Files written when packages change, whatever the tool (dnf, rpm, PackageKit...), and not by the queries, unlike the
        # log and the history database of dnf. The rpm database is rpmdb.sqlite and its journal, or Packages (EL8)
        self.database_files = ['/var/lib/rpm/rpmdb.sqlite', '/var/lib/rpm/rpmdb.sqlite-wal', '/var/lib/rpm/Packages']

        # Files locked during a transaction
        self.database_locks = ['/var/lib/rpm/.rpm.lock']

        # Files locked by the commands of dnf5 5.4+ (Fedora 44+) from their start to their end, exclusively by the ones changing
        # packages (moved by dnf5 5.4.3)
        self.command_locks = ['/var/lib/dnf/system-repo.lock', '/usr/lib/sysimage/libdnf5/system-repo.lock']

        # Tags of the rpm database read for each installed package (see 'rpm --querytags')
        self.rpm_inventory_tags = ['NAME', 'EPOCH', 'VERSION', 'RELEASE', 'ARCH', 'SOURCERPM', 'VENDOR', 'MODULARITYLABEL']

        # Log file to store each package update output (in a root only directory, never in /tmp, writable by any user)
        self.update_log = '/opt/linupdate/tmp/update-package.log'

        # Set by update()
        self.summary = None


    @staticmethod
    def is_dnf5() -> bool:
        """Return True if dnf is dnf5 (Fedora 41+)"""
        return os.path.basename(os.path.realpath('/usr/bin/dnf')) == 'dnf5'


    def run_dnf(self, arguments: str, timeout: int = 60) -> subprocess.CompletedProcess:
        """Run a dnf command whose output is parsed: in English, without color (whatever dnf.conf), with the dates in UTC

        Such a command is not blocked by the other dnf commands: one of them may be waiting for an answer, the agent would be
        blocked as long. And it does not disturb them

        timeout: how long to wait, in seconds, if another dnf command has locked the metadata (dnf4). The command then fails
        """
        env = {key: value for key, value in os.environ.items() if key != 'LANGUAGE'}
        env.update({'LC_ALL': 'C.UTF-8', 'TZ': 'UTC'})
        command = self.dnf_command + ' --setopt=color=never '

        if not self.is_dnf5():
            # Give up if the metadata are locked: run_query() tries again for a while
            return self.run_query(command + '--setopt=exit_on_lock=1 ' + arguments, env, timeout)

        # Files used by the command instead of those of the system
        with tempfile.TemporaryDirectory(prefix='linupdate-') as directory:
            return self.run_query(command + self.isolate_from_transactions(arguments, env, directory) + arguments, env, timeout)


    def isolate_from_transactions(self, arguments: str, env: dict, directory: str) -> str:
        """Prevent a dnf5 command (Fedora 41+) that does not change packages from being blocked by the transactions, or from making
        them fail. Complete its environment variables and return its options

        directory: temporary directory where the files of the command are written
        """
        # rpm 6 (Fedora 43+): each dnf command briefly takes the transaction lock, to read the version of the distribution. A
        # transaction started by a script at this moment fails instead of waiting: use another lock file. It is a macro of rpm,
        # read in the configuration directory of the user
        Path(directory, 'rpm').mkdir()
        Path(directory, 'rpm', 'macros').write_text('%_rpmlock_path ' + directory + '/.rpm.lock\n', encoding='utf-8')
        env['XDG_CONFIG_HOME'] = directory

        result = run_command(['/usr/bin/dnf', '--dump-main-config'], stdin=subprocess.DEVNULL, env=env)

        # An unknown option is an error for dnf5
        config = dict(re.findall(r'^(\w+) = (.*)$', result.stdout, re.MULTILINE))
        options = ''

        # dnf5 5.4+ (Fedora 44+): ignore the lock of the installed packages, held by a 'dnf install' from its start to its end
        if 'skip_system_repo_lock' in config:
            options += '--setopt=skip_system_repo_lock=1 '

        # Fedora 41 and 42: a command that reads the state files of dnf while a transaction is writing them deletes the new ones, the
        # transaction fails: use a copy. 'dnf history' does not read them, and its database is in the same directory
        if 'system_state_dir' in config and not arguments.startswith('history '):
            for name in self.STATE_FILES:
                if os.path.isfile(os.path.join(config['system_state_dir'], name)):
                    shutil.copy(os.path.join(config['system_state_dir'], name), directory)

            options += '--setopt=system_state_dir=' + shlex.quote(directory) + ' '

        return options


    def run_query(self, command: str, env: dict, timeout: int) -> subprocess.CompletedProcess:
        """Run a dnf command for run_dnf()"""
        start_time = time.monotonic()
        waiting = False

        while True:
            # No input: nobody would see the questions of dnf (e.g. to accept the key of a repository), it would wait forever
            result = run_command([command], stdin=subprocess.DEVNULL, shell=True, env=env)

            if result.returncode != self.LOCKED_EXIT_CODE or time.monotonic() - start_time >= timeout:
                break

            if not waiting:
                waiting = True
                save_status()
                update_status(self.LOCKED_STATUS)

            time.sleep(1)

        if waiting:
            restore_status()

        result.stderr = '\n'.join(line.rstrip() for line in result.stderr.splitlines() if not re.search(self.HARMLESS_MESSAGES, line)).strip()

        return result


    def get_security_packages_set(self) -> set:
        """Return a set of package names that have a security update available

        Alias used by package.py for a unified interface with Apt
        """
        return self.get_security_update_package_names()


    def get_security_update_package_names(self, options: str = '') -> set:
        """Return package names that currently have a security update available: a security advisory applies to the installed
        version. Not 'repoquery --security', which also returns the packages whose security update is already installed when a
        newer version (e.g. a bug fix) is available"""
        # e.g. (dnf4) RHSA-2026:1234 Important/Sec. openssl-libs-1:3.5.1-7.el9_7.x86_64
        #      (dnf5) FEDORA-2026-1234 security Important openssl-libs-1:3.5.1-7.fc44.x86_64 2026-12-01 00:00:00
        result = self.run_dnf(options + 'updateinfo list --updates --security -q')

        if result.returncode != 0:
            # Not blocking, packages are just not flagged as security updates
            print(Fore.YELLOW + 'Could not determine security updates: ' + result.stderr + Style.RESET_ALL)
            return set()

        names = set()

        for line in result.stdout.splitlines():
            for word in line.split()[1:]:
                name, version = self.split_package_string(word)

                # Ends with the architecture, unlike the issue date (dnf5)
                if '.' in version:
                    names.add(name)

        return names


    def get_installed_versions(self, package) -> list:
        """Return the installed versions of a package, the most recent installation first: several versions can be installed
        (e.g. kernel), or several architectures"""
        # Use rpm instead of dnf because dnf returns exit code 0 even when the package is not installed
        # e.g. rpm -q --qf="%{installtime} %{epoch}:%{version}-%{release}.%{arch}\n" wget
        result = run_command([self.rpm_command + ' -q --qf="%{installtime} %{epoch}:%{version}-%{release}.%{arch}\\n" ' + shlex.quote(package)], shell=True)

        versions = re.findall(r'^([0-9]+) (.+)$', result.stdout, re.MULTILINE)

        # Quit if an error occurred
        if result.returncode != 0 or not versions:
            raise LinupdateException('could not retrieve current version of package ' + package + ': ' + (result.stderr.strip() or result.stdout.strip()))

        versions.sort(key=lambda x: int(x[0]), reverse=True)

        return [self.strip_empty_epoch(version) for _, version in versions]


    def get_current_version(self, package) -> str:
        """Return the current version of a package, the last installed one if there are several"""
        return self.get_installed_versions(package)[0]


    def get_source_repository(self, package, version) -> str:
        """Return the source repository of a package and its version"""
        # A package can be in several repositories
        # e.g. dnf repoquery --upgrades --latest-limit 1 -q --qf="%{repoid}\n" wget-1.21.1-8.el9_4.x86_64
        result = self.run_dnf('repoquery --upgrades --latest-limit 1 -q --qf="%{repoid}\\n" ' + shlex.quote(package + '-' + version))

        # Quit if an error occurred
        if result.returncode != 0:
            raise LinupdateException('could not get source repository for package ' + package + ' version ' + version + ': ' + result.stderr)

        # If the package is not found, return 'Unknown'
        return min(result.stdout.split(), default='Unknown')


    def get_available_version(self, package) -> str:
        """Return the available version of an installed package, empty string if it has no update"""
        for update in self.get_updates():
            if package in (update['name'], update['name'] + '.' + update['arch']):
                return update['version']

        return ''


    def get_installed_packages(self) -> list:
        """Return list of installed rpm packages, sorted by name

        Each package gives its name and version ('[epoch:]version-release.arch', epoch omitted when 0, unchanged since
        linupdate 3.17), then its architecture, its source package name and version ('[epoch:]version-release', the epoch
        being the binary package's one), its vendor and its modularity label: a vulnerability scanner identifies Red Hat
        packages by their name, architecture and module, and the vendor tells official packages from third-party ones
        """
        packages_list = []

        try:
            for package in self.query_rpm_database(self.rpm_inventory_tags):
                # Skip the GPG keys imported in the rpm database, they are not packages (dnf does not list them)
                if package['NAME'] == 'gpg-pubkey':
                    continue

                epoch = package['EPOCH'] + ':' if package['EPOCH'] not in ('', '0') else ''
                source_name, source_version = self.split_package_string(re.sub(r'\.(no)?src\.rpm$', '', package['SOURCERPM']))

                packages_list.append({
                    'name': package['NAME'],
                    'version': epoch + package['VERSION'] + '-' + package['RELEASE'] + '.' + package['ARCH'],
                    'arch': package['ARCH'],
                    'source_name': source_name,
                    'source_version': epoch + source_version if source_version != '' else '',
                    'vendor': package['VENDOR'],
                    'modularity_label': package['MODULARITYLABEL']
                })

            # Sort the list by package name
            packages_list.sort(key=lambda x: x['name'])

        except Exception as e:
            raise LinupdateException('could not get installed packages: ' + str(e)) from e

        return packages_list


    def query_rpm_database(self, tags: list) -> list:
        """Return the given tags of all packages of the rpm database, as one dict (tag => value) per package

        The rpm database is read directly: faster than dnf (no repository loaded), it gives tags that dnf does not
        and it also lists the packages excluded in dnf.conf (hidden by dnf). A tag not set is returned empty instead of rpm's '(none)'
        """
        # One line per package, values separated by tabs, e.g. rpm -qa --queryformat '%{NAME}\t%{VERSION}\n'
        result = run_command(self.rpm_command.split() + ['-qa', '--queryformat', '\t'.join('%{' + tag + '}' for tag in tags) + '\n'])

        packages = []

        for line in result.stdout.splitlines():
            values = line.split('\t')

            # Skip a malformed line (a value containing a tab or a line break)
            if len(values) != len(tags):
                continue

            packages.append({tag: '' if value == '(none)' else value for tag, value in zip(tags, values)})

        # Quit if an error occurred or if no package was read: rpm exits with 0 on a query format error (e.g. an unknown tag),
        # and an empty inventory must never be sent
        if result.returncode != 0 or not packages:
            raise LinupdateException('could not query the rpm database: ' + (result.stderr.strip() or 'no package found'))

        return packages


    @staticmethod
    def strip_empty_epoch(version: str) -> str:
        """Remove the epoch of a '[epoch:]version-release.arch' version when it is not set ('0', or '(none)' printed by rpm)

        The versions are thus given as in the inventory ('[epoch:]version-release.arch', epoch omitted when 0) and as apt
        gives them, e.g. '(none):2.0-1.x86_64' gives '2.0-1.x86_64', '1:3.5.9-1.el9_9.x86_64' is unchanged
        """
        return re.sub(r'^(0|\(none\)):', '', version)


    @staticmethod
    def split_package_string(package_string: str) -> tuple:
        """Split a 'name-[epoch:]version-release[.arch]' string into its name and its version ('[epoch:]version-release[.arch]')

        e.g. 'java-17-openjdk-headless-1:17.0.9.0.9-2.el9.x86_64' gives ('java-17-openjdk-headless', '1:17.0.9.0.9-2.el9.x86_64')
        The string is split from the right, because a name can contain a dash followed by a digit.
        Return empty values if the string is not in this format
        """
        parts = package_string.rsplit('-', 2)

        if len(parts) != 3 or '' in parts:
            return '', ''

        return parts[0], parts[1] + '-' + parts[2]


    def get_updates(self, options: str = '') -> list:
        """Return the updates available, sorted by name: name, architecture, version and repository of each package

        'dnf check-update' lists what an update would install: 'repoquery --upgrades' ignores the priority of the repositories
        and the versions locked with the versionlock plugin (dnf4)
        """
        # Exit code: 100 if there are updates, 0 if there is none
        result = self.run_dnf(options + '-q check-update')

        if result.returncode not in (0, 100):
            raise LinupdateException('could not retrieve available packages list: ' + result.stderr)

        updates = {}

        # dnf4 cuts a line when its columns are just too wide for 80 characters (nothing is cut beyond): the end of the line comes
        # next, indented
        for line in re.sub(r'\n +', ' ', result.stdout).splitlines():
            # The packages replacing other ones come next, they are not updates of installed packages
            if line.startswith('Obsolet'):
                break

            # e.g. openssl-libs.x86_64                  1:3.5.1-7.el9_7                  baseos
            # The other lines are not packages (e.g. 'Security: kernel-core-... is an installed security update')
            match = re.fullmatch(r'(\S+)\.([^\s.]+) +(\S+-\S+) +(\S+) *', line)

            if match is None:
                continue

            name, arch, version, repository = match.groups()

            # A package available in several repositories of the same priority is listed once per repository
            if (name, arch) not in updates or repository < updates[(name, arch)]['repository']:
                updates[(name, arch)] = {
                    'name': name,
                    'arch': arch,
                    'version': self.strip_empty_epoch(version) + '.' + arch,
                    'repository': repository
                }

        # The main architecture of the host first: the reposerver keeps the first version received for each package name
        return [updates[key] for key in sorted(updates, key=lambda key: (key[0], key[1] != platform.machine(), key[1]))]


    def get_available_packages(self, _dist_upgrade: bool = False, cached: bool = False) -> list:
        """Return list of available dnf packages, sorted by name

        cached: read the metadata in cache only, as they are, instead of downloading the expired ones: a repository unavailable
        does not prevent the updates of the other ones from being listed
        """
        options = self.CACHE_ONLY if cached else ''
        updates = self.get_updates(options)

        if not updates:
            # Without metadata, dnf reports no update rather than an error
            if cached:
                self.check_metadata()

            return []

        security_package_names = self.get_security_update_package_names(options)

        # Installed versions of each package, the most recent installation first
        installed = {}

        for package in sorted(self.query_rpm_database(['INSTALLTIME', 'NAME', 'EPOCH', 'VERSION', 'RELEASE', 'ARCH']), key=lambda x: int(x['INSTALLTIME']), reverse=True):
            version = (package['EPOCH'] or '0') + ':' + package['VERSION'] + '-' + package['RELEASE'] + '.' + package['ARCH']
            installed.setdefault(package['NAME'], []).append(self.strip_empty_epoch(version))

        packages_list = []

        for update in updates:
            versions = installed.get(update['name'])

            # Should not happen, only the updates of installed packages are listed
            if not versions:
                continue

            packages_list.append({
                'name': update['name'],
                # Version of the same architecture (unless it changes, e.g. from noarch to x86_64)
                'current_version': next((version for version in versions if version.endswith('.' + update['arch'])), versions[0]),
                'target_version': update['version'],
                'repository': update['repository'],
                'security': update['name'] in security_package_names
            })

        return packages_list


    def check_metadata(self) -> None:
        """Raise an exception if the cache holds no package of the repositories (metadata never downloaded, or no repository)"""
        result = self.run_dnf(self.CACHE_ONLY + 'repoquery -q --qf="%{repoid}\\n"')

        if result.returncode != 0 or result.stdout.strip() == '':
            raise LinupdateException('no package found in the repositories, their metadata could not be downloaded or no repository is enabled\n' + result.stderr)


    def is_installed(self, package) -> bool:
        """Return True if a package is installed"""
        # Check if the package is installed
        # e.g. rpm -q wget
        result = run_command([self.rpm_command + ' -q ' + shlex.quote(package)], shell=True)

        # If return code is not 0, package is not installed
        if result.returncode != 0:
            return False

        return True


    def clear_cache(self) -> None:
        """Clear dnf cache"""
        result = self.run_dnf('clean all')

        # Quit if an error occurred
        if result.returncode != 0:
            raise LinupdateException('Error while clearing dnf cache: ' + result.stderr)

        del result


    def update_cache(self) -> None:
        """Update dnf cache (metadata of all repositories, even if not expired yet)

        A repository unavailable is not an error, as with apt: its previous metadata are kept
        """
        # Not '--refresh': with dnf5 (Fedora 41+), the next commands would ignore the metadata in cache of a repository unavailable
        result = self.run_dnf("makecache '--setopt=*.metadata_expire=1' '--setopt=*.skip_if_unavailable=1'")

        # The exit code is 0 even if a repository is unavailable: print the warnings instead of hiding them, the available
        # packages may be outdated. dnf5 repeats the error of each attempt
        if result.stderr:
            print(Fore.YELLOW + '\n'.join(dict.fromkeys(result.stderr.splitlines())) + Style.RESET_ALL)


    def get_exclusion(self) -> list:
        """Get list of packages (or glob patterns) excluded by the administrator in dnf.conf"""
        # Get dnf.conf file content
        try:
            # Parse the content of dnf.conf, it's like a ini file. An option set twice is not an error for dnf, the last value is used
            dnf_config = configparser.ConfigParser(interpolation=None, strict=False)
            dnf_config.read(self.dnf_conf_file)
        except Exception as e:
            raise LinupdateException('could not retrieve ' + self.dnf_conf_file + ' content: ' + str(e)) from e

        exclude = []

        # 'excludepkgs' is the dnf option name, 'exclude' its alias. Values are separated by commas or spaces
        for option in ['exclude', 'excludepkgs']:
            if dnf_config.has_option('main', option):
                exclude += [item for item in re.split(r'[\s,]+', dnf_config.get('main', option)) if item]

        del dnf_config

        return exclude


    def exclude(self, package) -> None:
        """Exclude specified package from the next updates (passed to dnf with --exclude)"""
        if package not in self.excluded_packages:
            self.excluded_packages.append(package)


    def remove_all_exclusions(self) -> None:
        """Remove the package exclusions set by linupdate (dnf.conf exclusions are kept)"""
        self.excluded_packages = []


    def get_update_command(self, pkg, dry_run: bool = False) -> str:
        """Return the dnf command to update a package"""
        cmd = self.dnf_command + ' update ' + shlex.quote(pkg['name'] + '-' + pkg['target_version']) + ' -y'

        # Packages excluded by linupdate must not be updated, even as a dependency of the package to update
        for excluded_package in self.excluded_packages:
            cmd += ' --exclude=' + shlex.quote(excluded_package)

        # If dry_run is True, add the --setopt tsflags=test option to simulate the update
        if dry_run:
            cmd += ' --setopt tsflags=test'

        return cmd


    def update(self, packages_list, exit_on_package_update_error: bool = True, dry_run: bool = False) -> None:
        """Update packages"""
        counter = 0
        update_status_msg = 'Updating packages'

        # If dry-run, add it to the status message
        if dry_run:
            update_status_msg += ' (dry run)'

        # Log file to store each package update output
        log = self.update_log
        Path(log).parent.mkdir(parents=True, exist_ok=True)

        # Package update summary
        self.summary = {
            'update': {
                'success': {
                    'count': 0,
                    'packages': {}
                },
                'failed': {
                    'count': 0,
                    'packages': {}
                }
            }
        }

        # Count the number of packages to update
        packages_to_update_count = 0
        for pkg in packages_list:
            if pkg['install']:
                packages_to_update_count += 1

        # Loop through the list of packages to update
        for pkg in packages_list:
            # If the package is marked as not to install, skip it
            if not pkg['install']:
                continue

            counter += 1
            update_status(update_status_msg + ' (' + str(counter) + '/' + str(packages_to_update_count ) + ')')

            # If log file exists, remove it
            if Path(log).is_file():
                Path(log).unlink()

            with LogToFile(log):
                print('\n▪ Updating ' + Fore.GREEN + pkg['name'] + Style.RESET_ALL + ' (' + pkg['current_version'] + ' → ' + pkg['target_version'] + '):')

                # Before updating, check if package is already in the latest version, if so, skip it
                # It means that it has been updated previously by another package, probably because it was a dependency
                if pkg['target_version'] in self.get_installed_versions(pkg['name']):
                    print(Fore.GREEN + '✔ ' + Style.RESET_ALL + pkg['name'] + ' is already up to date (updated with another package).')

                    # Mark the package as already updated
                    self.summary['update']['success']['count'] += 1

                    # Also add the package to the list of successful packages
                    self.summary['update']['success']['packages'][pkg['name']] = {
                        'version': pkg['target_version'],
                        'log': 'Already up to date (updated with another package).'
                    }

                    # Continue to the next package
                    continue

                self.wait_for_lock()

                # Define the command to update the package
                cmd = self.get_update_command(pkg, dry_run)

                # The stop of the service waits for the command only if it is already running
                ServiceStop.check()

                popen = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    bufsize=1,
                    universal_newlines=True,
                    # The scripts of the packages may print anything
                    errors='replace',
                    shell = True
                )

                # Print lines as they are read
                for line in popen.stdout:
                    line = line.replace('\r', '')
                    print('| ' + line, end='')
                    del line

                # Wait for the command to finish
                popen.wait()

                # Get log content
                with open(log, 'r', encoding='utf-8', errors='replace') as file:
                    log_content = Utils().clean_log(file.read())

                # If command failed, either raise an exception or print a warning
                if popen.returncode != 0:
                    # Add the package to the list of failed packages
                    self.summary['update']['failed']['count'] += 1

                    # Add the package to the list of failed packages
                    self.summary['update']['failed']['packages'][pkg['name']] = {
                        'version': pkg['target_version'],
                        'log': log_content
                    }

                    # If error is critical, raise an exception to quit
                    if exit_on_package_update_error:
                        raise LinupdateException('Error while updating ' + pkg['name'] + '.')

                    # Else continue to the next package
                    print(Fore.RED + '✕ ' + Style.RESET_ALL + 'Error while updating ' + pkg['name'] + '.')
                    continue

                # Close the pipe
                popen.stdout.close()

                # If command succeeded, increment the success counter
                self.summary['update']['success']['count'] += 1

                # Add the package to the list of successful packages
                self.summary['update']['success']['packages'][pkg['name']] = {
                    'version': pkg['target_version'],
                    'log': log_content
                }

                # Print a success message
                if dry_run:
                    print(Fore.GREEN + '✔ ' + Style.RESET_ALL + pkg['name'] + ' would be updated (dry run).')
                else:
                    print(Fore.GREEN + '✔ ' + Style.RESET_ALL + pkg['name'] + ' updated successfully.')

            del cmd, popen, log_content

        del log


    def wait_for_lock(self, timeout: int = 600) -> None:
        """Wait for the other commands to end, before changing packages

        During a transaction of rpm, dnf fails (as during a transaction of dnf itself on Fedora 41 to 43). dnf5 5.4+ (Fedora 44+)
        waits for the other dnf commands, but without limit, even for one waiting for an answer or for a query whose output is not
        read (e.g. 'dnf list | less'). Default timeout is 10 minutes: the other command may be a long update
        """
        # Save status message
        save_status()

        start_time = time.monotonic()

        while (any(Lock.is_posix_locked(lock_file) for lock_file in self.database_locks)
               or any(Lock.is_posix_locked(lock_file, exclusive_only=False) for lock_file in self.command_locks)):
            if time.monotonic() - start_time >= timeout:
                raise LinupdateException(f'another rpm or dnf command has been running, or waiting for an answer, for more than {timeout // 60} minutes')

            update_status(self.LOCKED_STATUS)
            time.sleep(2)

        # Restore status message
        restore_status()


    def get_history(self) -> list:
        """Return the dnf history Ids, the newest first"""
        result = self.run_dnf('history list')

        # Quit if an error occurred
        if result.returncode != 0:
            raise LinupdateException('could not retrieve dnf history: ' + result.stderr)

        # Retrieve history IDs (the other lines are not history entries: 2 header lines with dnf4, 1 with dnf5), the newest
        # first: dnf numbers the transactions in the order they are made. Sorted here rather than relying on the order of
        # 'dnf history list'
        return sorted(re.findall(r'^ *([0-9]+) ', result.stdout, re.MULTILINE), key=int, reverse=True)


    def parse_history(self, ids: list, latest_event: Optional[dict] = None) -> list:
        """Parse the dnf history IDs, given the newest first, and return their events (JSON), the oldest first

        latest_event: start date and time ({'date': ..., 'time': ...}) of the last event received by the reposerver, the
        parsing stops at its history entry: the reposerver has received it and the older ones
        """
        entries = []

        for position in range(0, len(ids), self.HISTORY_BATCH):
            for entry in self.read_history(ids[position:position + self.HISTORY_BATCH]):
                event = entry['event']

                # History entry of the last event received by the reposerver: it has received the older ones too
                if latest_event is not None and (event['date_start'], event['time_start']) == (latest_event['date'], latest_event['time']):
                    return History.get_events(entries, self.get_installed_packages)

                entries.append(entry)

        if ids and not entries:
            raise LinupdateException('no transaction found in the dnf history')

        if latest_event is not None:
            entries = entries[:self.find_event_of_another_timezone(entries, latest_event)]

        return History.get_events(entries, self.get_installed_packages)


    @staticmethod
    def find_event_of_another_timezone(entries: list, latest_event: dict) -> Optional[int]:
        """Return the position of the entry of an event sent under another time zone, None if there is none

        dnf records the time of the transactions, not their local time: the start date and time of an event already received by
        the reposerver change with the time zone of the host. With dnf5 (Fedora 41+), linupdate < 3.19.0 sent them in UTC
        """
        try:
            latest = calendar.timegm(time.strptime(latest_event['date'] + ' ' + latest_event['time'], '%Y-%m-%d %H:%M:%S'))
        except ValueError:
            return None

        # UTC offset of the time zone, if the entry is the one of the event
        offsets = [latest - entry['start'] for entry in entries]

        if 0 in offsets:
            return offsets.index(0)

        # From UTC-12:00 to UTC+14:00, by quarters of an hour
        return next((position for position, offset in enumerate(offsets) if offset % 900 == 0 and -12 * 3600 <= offset <= 14 * 3600), None)


    def read_history(self, ids: list) -> list:
        """Return the entries of dnf transactions (see History), given and returned the newest first, with their start time ('start')"""
        # dnf prints each transaction separately, in the order of the Ids with dnf4, the newest first with dnf5. The first versions
        # of dnf5 only accept one argument, but it can be a range (e.g. '1..5'), which dnf4 would print as a single transaction
        result = self.run_dnf('history info ' + (ids[-1] + '..' + ids[0] if self.is_dnf5() else ' '.join(ids)))

        # Quit if an error occurred
        if result.returncode != 0:
            raise LinupdateException('could not retrieve dnf history for id ' + ', '.join(ids) + ': ' + result.stderr)

        entries = []

        # The local time depends on the current time zone of the host, it may have changed since the start of the agent
        time.tzset()

        for transaction in re.findall(r'^Transaction ID *:.*(?:\n(?!Transaction ID *:).*)*', result.stdout, re.MULTILINE):
            try:
                entries.append(self.parse_transaction(transaction))
            except Exception as e:
                # The other transactions must be sent
                print(Fore.YELLOW + ' Warning: ignoring a dnf transaction that could not be parsed: ' + str(e) + '\n' + transaction.strip() + Style.RESET_ALL)

        return entries


    def parse_transaction(self, transaction: str) -> dict:
        """Return the history entry of a transaction printed by 'dnf history info'

        e.g. with dnf4:                                         with dnf5 (Fedora 41+):
        Transaction ID : 21                                     Transaction ID : 17
        Begin time     : Tue Dec 29 20:13:37 2026               Begin time     : 2026-12-29 20:13:35
        End time       : Tue Dec 29 20:13:37 2026 (0 seconds)   End time       : 2026-12-29 20:13:35
        User           : System <unset>                         User           : 0 Super User <root>
        Return-Code    : Failure: 1                             Status         : Error
        Command Line   : install -y foo bar                     Description    : dnf install -y foo bar
        Packages Altered:                                       Packages altered:
            Install foo-1.0-1.noarch   @baseos                    Action  Package              Reason Repository
         ** Install bar-1:2.0-1.x86_64 @baseos                    Install foo-0:1.0-1.noarch   User   baseos
        """
        fields = {}

        for field, value in re.findall(r'^([A-Z][A-Za-z -]*?) *:(.*)$', transaction, re.MULTILINE):
            fields.setdefault(field, value.strip())

        # Without the duration that follows the end time with dnf4
        start, end = [
            calendar.timegm(dateutil_parser.parse(fields[field].split('(')[0]).timetuple()) if field in fields else 0
            for field in ('Begin time', 'End time')
        ]

        if start <= 0:
            raise LinupdateException('no start time')

        # A transaction running or interrupted ends on 1970-01-01
        ended = end > 0

        event = {
            'date_start': time.strftime('%Y-%m-%d', time.localtime(start)),
            'time_start': time.strftime('%H:%M:%S', time.localtime(start)),
            'date_end': time.strftime('%Y-%m-%d', time.localtime(end)) if ended else '',
            'time_end': time.strftime('%H:%M:%S', time.localtime(end)) if ended else '',
            # Not always present, e.g. history triggered outside a command
            'command': fields.get('Command Line', fields.get('Description', ''))
        }

        replaced = []

        # The lines of a section are indented
        packages_altered = re.search(r'^Packages altered.*((?:\n +.*)*)', transaction, re.MULTILINE | re.IGNORECASE)

        for line in packages_altered.group(1).splitlines() if packages_altered else []:
            # The groups start with '@' (dnf4), or have their own section (dnf5)
            match = re.match(r' +(\*\* +)?(' + '|'.join([*self.HISTORY_ACTIONS, *self.HISTORY_REPLACED]) + r') +([^@\s]\S*)(.*)', line)

            if match is None:
                continue

            not_done, action, package, details = match.groups()

            # dnf4 marks the packages not changed by a transaction in error, and all of them if it was interrupted
            if not_done and ended:
                continue

            name, version = self.split_package_string(package)

            if name == '':
                raise LinupdateException('could not get package name and version: ' + line.strip())

            # dnf5 always prints the epoch, dnf4 only when it is set
            package = {'name': name, 'version': self.strip_empty_epoch(version)}

            if action in self.HISTORY_REPLACED:
                replaced.append(package)
                continue

            state = self.HISTORY_ACTIONS[action]

            # The repository is the last column, after the reason with dnf5
            if state != 'removed' and details.strip():
                package['repo'] = details.split()[-1]

            event.setdefault(state, []).append(package)

        # Packages replaced by another one, and not by another version of the same one
        changed = {package['name'] for state in History.INSTALLED for package in event.get(state, [])}
        removed = [package for package in replaced if package['name'] not in changed]

        if removed:
            event.setdefault('removed', []).extend(removed)

        return {
            'event': event,
            'replaced': replaced,
            'start': start,
            # dnf5 does not tell which packages were changed by a transaction in error
            'failed': not ended or fields.get('Status', 'Ok') != 'Ok'
        }
