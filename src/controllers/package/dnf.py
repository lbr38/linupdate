# coding: utf-8

"""DNF package manager backend (Red Hat based systems)."""

# Import libraries
import os
import subprocess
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
from src.controllers.app.utils import Utils
from src.controllers.status import update_status, save_status, restore_status
from src.controllers.linupdate_exception import LinupdateException

class Dnf:
    """DNF package manager backend."""
    def __init__(self) -> None:
        self.dnf_command = '/usr/bin/dnf --disableplugin subscription-manager'
        self.dnf_conf_file = '/etc/dnf/dnf.conf'

        # Packages excluded by linupdate, passed to dnf with --exclude (dnf.conf, owned by the administrator, is never modified)
        self.excluded_packages = []

        # Tags of the rpm database read for each installed package (see 'rpm --querytags')
        self.rpm_inventory_tags = ['NAME', 'EPOCH', 'VERSION', 'RELEASE', 'ARCH', 'SOURCERPM', 'VENDOR', 'MODULARITYLABEL']

        # Set by update()
        self.summary = None


    def get_security_packages_set(self) -> set:
        """Return a set of package names that have a security update available

        Alias used by package.py for a unified interface with Apt
        """
        return self.get_security_update_package_names()


    def get_security_update_package_names(self) -> set:
        """Return package names that currently have a security update available"""
        names = set()

        try:
            result = subprocess.run(
                [self.dnf_command + ' repoquery --upgrades --latest-limit 1 --security -q --qf="%{name}"'],
                stdout = subprocess.PIPE,
                stderr = subprocess.PIPE,
                universal_newlines = True,
                shell = True,
                check = False
            )

            # If advisory metadata is unavailable, keep compatibility and return an empty set
            if result.returncode != 0:
                return names

            for line in result.stdout.split('\n'):
                line = line.strip()
                if line != '':
                    names.add(line)

            del result
            return names
        except Exception:
            return names

    def get_current_version(self, package) -> str:
        """Return the current version of a package"""
        # Get the current version of the package
        # Use rpm instead of dnf because dnf returns exit code 0 even when the package is not installed
        # e.g. rpm -q --qf="%{epoch}:%{version}-%{release}.%{arch}" wget
        result = subprocess.run(
            ['/usr/bin/rpm -q --qf="%{epoch}:%{version}-%{release}.%{arch}" ' + shlex.quote(package)],
            stdout = subprocess.PIPE, # subprocess.PIPE & subprocess.PIPE are alias of 'capture_output = True'
            stderr = subprocess.PIPE,
            universal_newlines = True, # Alias of 'text = True'
            shell = True,
            check = False
        )

        # Quit if an error occurred
        if result.returncode != 0:
            raise LinupdateException('could not retrieve current version of package ' + package + ': ' + result.stderr)

        return self.strip_empty_epoch(result.stdout.strip())


    def get_source_repository(self, package, version) -> str:
        """Return the source repository of a package and its version"""
        repository = 'Unknown'

        try:
            result = subprocess.run(
                [self.dnf_command + ' repoquery --upgrades --latest-limit 1 -q --qf="%{repoid}" ' + shlex.quote(package + '-' + version)],
                stdout = subprocess.PIPE, # subprocess.PIPE & subprocess.PIPE are alias of 'capture_output = True'
                stderr = subprocess.PIPE,
                universal_newlines = True, # Alias of 'text = True'
                shell = True,
                check = False
            )

            # Quit if an error occurred
            if result.returncode != 0:
                raise LinupdateException('error while parsing dnf repoquery output: ' + result.stderr)

            # If the package is not found, return 'Unknown'
            if result.stdout:
                repository = result.stdout.strip()
        except Exception as e:
            raise LinupdateException('could not get source repository for package ' + package + ' version ' + version + ': ' + str(e)) from e

        return repository


    def get_available_version(self, package) -> str:
        """Return the available version of a package"""
        # Get the available version of the package
        # e.g. dnf repoquery --upgrades --latest-limit 1 --qf="%{epoch}:%{version}-%{release}.%{arch}" wget
        result = subprocess.run(
            [self.dnf_command + ' repoquery --upgrades --latest-limit 1 --qf="%{epoch}:%{version}-%{release}.%{arch}" ' + shlex.quote(package)],
            stdout = subprocess.PIPE, # subprocess.PIPE & subprocess.PIPE are alias of 'capture_output = True'
            stderr = subprocess.PIPE,
            universal_newlines = True, # Alias of 'text = True'
            shell = True,
            check = False
        )

        # Quit if an error occurred
        if result.returncode != 0:
            raise LinupdateException('could not retrieve available version of package ' + package + ': ' + result.stderr)

        return self.strip_empty_epoch(result.stdout.strip())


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
        # Output decoded as UTF-8 whatever the locale (a vendor name can contain non-ASCII characters)
        result = subprocess.run(
            ['/usr/bin/rpm', '-qa', '--queryformat', '\t'.join('%{' + tag + '}' for tag in tags) + '\n'],
            stdout = subprocess.PIPE,
            stderr = subprocess.PIPE,
            encoding = 'utf-8',
            errors = 'replace',
            check = False
        )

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


    def get_available_packages(self, _dist_upgrade: bool = False) -> list:
        """Return list of available dnf packages, sorted by name"""
        packages_list = []
        security_package_names = self.get_security_update_package_names()

        # Get list of packages to update sorted by name
        # e.g. dnf repoquery --upgrades --latest-limit 1 -q -a --qf="%{name} %{epoch}:%{version}-%{release}.%{arch} %{repoid}"
        result = subprocess.run(
            [self.dnf_command + ' repoquery --upgrades --latest-limit 1 -q --qf="%{name} %{epoch}:%{version}-%{release}.%{arch} %{repoid}"'],
            stdout = subprocess.PIPE, # subprocess.PIPE & subprocess.PIPE are alias of 'capture_output = True'
            stderr = subprocess.PIPE,
            universal_newlines = True, # Alias of 'text = True'
            shell = True,
            check = False
        )

        # Quit if an error occurred
        if result.returncode != 0:
            raise LinupdateException('could not retrieve available packages list: ' + result.stderr)

        # Split all lines and parse them
        for line in result.stdout.split('\n'):
            if line == '':
                continue

            package = line.split(' ')

            # Retrieve current version
            current_version = self.get_current_version(package[0])

            packages_list.append({
                'name': package[0],
                'current_version': current_version,
                'target_version': self.strip_empty_epoch(package[1]),
                'repository': package[2],
                'security': package[0] in security_package_names
            })

            del package, current_version

        del result

        return packages_list


    def is_installed(self, package) -> bool:
        """Return True if a package is installed"""
        # Check if the package is installed
        # e.g. dnf list installed wget
        result = subprocess.run(
            ['/usr/bin/rpm -q ' + shlex.quote(package)],
            stdout = subprocess.PIPE, # subprocess.PIPE & subprocess.PIPE are alias of 'capture_output = True'
            stderr = subprocess.PIPE,
            universal_newlines = True, # Alias of 'text = True'
            shell = True,
            check = False
        )

        # If return code is not 0, package is not installed
        if result.returncode != 0:
            return False

        return True


    def clear_cache(self) -> None:
        """Clear dnf cache"""
        # Check if dnf lock is present
        self.check_lock()

        result = subprocess.run(
            [self.dnf_command + ' clean all'],
            stdout = subprocess.PIPE, # subprocess.PIPE & subprocess.PIPE are alias of 'capture_output = True'
            stderr = subprocess.PIPE,
            universal_newlines = True, # Alias of 'text = True'
            shell = True,
            check = False
        )

        # Quit if an error occurred
        if result.returncode != 0:
            raise LinupdateException('Error while clearing dnf cache: ' + result.stderr)

        del result


    def update_cache(self) -> None:
        """Update dnf cache"""
        # Useless because dnf update command already updates the cache
        return


    def get_exclusion(self) -> list:
        """Get list of packages (or glob patterns) excluded by the administrator in dnf.conf"""
        # Get dnf.conf file content
        try:
            # Parse the content of dnf.conf, it's like a ini file
            dnf_config = configparser.ConfigParser(interpolation=None)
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

        # Log file to store each package update output (in a root only directory, never in /tmp, writable by any user)
        log = '/opt/linupdate/tmp/update-package.log'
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
                # Retrieve current version
                current_version = self.get_current_version(pkg['name'])

                # If current version is the same the target version, skip the update
                if current_version == pkg['target_version']:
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

                # Define the command to update the package
                cmd = self.get_update_command(pkg, dry_run)

                popen = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    bufsize=1,
                    universal_newlines=True,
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
                with open(log, 'r', encoding='utf-8') as file:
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

            del current_version, cmd, popen, log_content

        del log

    def check_lock(self) -> None:
        """Wait for DNF lock to be released"""
        # Save status message
        save_status()

        # If dnf lock is present, wait until it is released
        if os.path.isfile('/var/run/dnf.pid'):
            update_status("Waiting for dnf lock to be released")

            while os.path.isfile('/var/run/dnf.pid'):
                time.sleep(2)

        # Restore status message
        restore_status()


    def get_history(self) -> list:
        """Return the dnf history Ids, the newest first"""
        # Get history IDs
        result = subprocess.run(
            [self.dnf_command + " history list | tail -n +3 | awk '{print $1}'"],
            stdout = subprocess.PIPE, # subprocess.PIPE & subprocess.PIPE are alias of 'capture_output = True'
            stderr = subprocess.PIPE,
            universal_newlines = True, # Alias of 'text = True'
            shell = True,
            check = False
        )

        # Quit if an error occurred
        if result.returncode != 0:
            raise LinupdateException('could not retrieve dnf history: ' + result.stderr)

        # Retrieve history IDs (the other lines are not history entries), the newest first: dnf numbers the transactions
        # in the order they are made. Sorted here rather than relying on the order of 'dnf history list'
        ids = sorted([history_id for history_id in result.stdout.split() if re.fullmatch(r'[0-9]+', history_id)], key=int, reverse=True)

        del result

        return ids


    def parse_history(self, ids: list, latest_event: Optional[dict] = None) -> list:
        """Parse the dnf history IDs, given the newest first, and return their events (JSON), the oldest first

        latest_event: start date and time ({'date': ..., 'time': ...}) of the last event received by the reposerver, the
        parsing stops at its history entry: the reposerver has received it and the older ones
        """
        # Initialize a list of events
        events = []

        # Parse each ids
        for history_id in ids:
            # If id is not a number, skip it, might be a parsing error
            if not history_id.isnumeric():
                continue

            installed_packages_json = []
            installed_dependencies_json = []
            upgraded_packages_json = []
            removed_packages_json = []
            downgraded_packages_json = []
            reinstalled_packages_json = []

            # Retrieve informations from dnf history
            # Force the locale to en_US.UTF-8 to avoid parsing issues
            result = subprocess.run(
                [self.dnf_command + ' history info ' + history_id],
                stdout = subprocess.PIPE, # subprocess.PIPE & subprocess.PIPE are alias of 'capture_output = True'
                stderr = subprocess.PIPE,
                universal_newlines = True,  # Alias of 'text = True'
                shell = True,
                env = {'LC_ALL': 'en_US.UTF-8'},
                check = False
            )

            # Quit if an error occurred
            if result.returncode != 0:
                raise LinupdateException('could not retrieve dnf history for id ' + history_id + ': ' + result.stderr)

            # Retrieve event
            event = result.stdout

            # Remove '**' is present in the event string
            # ** means that the transaction did not complete successfully
            event = event.replace('**', '')

            # Raise error if cannot retrieve event date and time
            if not re.search(r'^Begin time(.+)', event, re.MULTILINE):
                raise LinupdateException('error parsing dnf event id #' + history_id + ': could not retrieve event date and time')

            # Raise error if cannot retrieve packages altered
            # Note: dnf5 (Fedora 41+) writes 'Packages altered' instead of dnf4's 'Packages Altered'
            if not re.search(r'Packages Altered.*', event, re.DOTALL | re.IGNORECASE):
                raise LinupdateException('error parsing dnf event id #' + history_id + ': could not find any packages altered in the event')

            # Retrieve event date and time
            date_time = re.search(r'^Begin time(.+)', event, re.MULTILINE).group(0).strip()
            # Remove extra spaces and 'Begin time : ' string
            date_time = str(date_time.replace('  ', '').replace('Begin time : ', ''))

            # Retrieve packages altered
            packages_altered = re.search(r'Packages Altered.*', event, re.DOTALL | re.IGNORECASE).group(0).strip()
            packages_altered = re.sub(r' +', ' ', packages_altered)

            # Retrieve command line, leave empty if not found (not always present, e.g. history triggered outside a command)
            # Note: dnf5 (Fedora 41+) has no 'Command Line' field, it is replaced by 'Description'
            command_match = re.search(r'^Command Line(.+)', event, re.MULTILINE) or re.search(r'^Description(.+)', event, re.MULTILINE)
            command = command_match.group(0).strip().replace('  ', '').replace('Command Line :', '').replace('Description:', '').strip() if command_match else ''

            # Parsing and formatting

            # Convert date to %Y-%m-%d format
            date_time_parsed = dateutil_parser.parse(date_time)
            date = date_time_parsed.strftime('%Y-%m-%d')
            time_str = date_time_parsed.strftime('%H:%M:%S')

            # History entry of the last event received by the reposerver: it has received the older ones too
            if latest_event is not None and date == latest_event['date'] and time_str == latest_event['time']:
                break

            # Skip if there is no lines containing 'Install', 'Dep-Install', 'Upgraded', 'Upgrade', 'Obsoleting', 'Erase', 'Removed', 'Downgrade', 'Reinstall'
            # Note: on CentOS7, it was 'Update' and 'Updated' instead of 'Upgrade' and 'Upgraded'
            # Note: dnf5 (Fedora 41+) uses present tense action words, e.g. 'Remove' instead of dnf4's 'Removed'
            if not re.search(r'^ +(Install|Dep-Install|Upgraded|Upgrade|Obsoleting|Erase|Removed?|Downgraded?|Reinstalled?) .*', packages_altered, re.MULTILINE):
                raise LinupdateException('error parsing dnf event id #' + history_id + ': could not find any operation lines in the event')

            # For each lines of packages_altered
            for line in packages_altered.split('\n'):
                package_and_version = ''
                package_name = ''
                package_version = ''
                repository = ''
                operation= ''

                # If line starts with Install
                if re.search(r'^ +Install .*', line):
                    package_and_version = re.search(r'^ +Install (.+)', line).group(0).strip().replace('Install ', '')
                    operation = 'install'

                # If line starts with Dep-Install
                elif re.search(r'^ +Dep-Install .*', line):
                    package_and_version = re.search(r'^ +Dep-Install (.+)', line).group(0).strip().replace('Dep-Install ', '')
                    operation = 'dep-install'

                # If line starts with Upgrade
                elif re.search(r'^ +Upgrade .*', line):
                    package_and_version = re.search(r'^ +Upgrade (.+)', line).group(0).strip().replace('Upgrade ', '')
                    operation = 'upgrade'

                # If line starts with Obsoleting
                elif re.search(r'^ +Obsoleting .*', line):
                    package_and_version = re.search(r'^ +Obsoleting (.+)', line).group(0).strip().replace('Obsoleting ', '')
                    operation = 'obsoleting'

                # If line starts with Removed (dnf4) or Remove (dnf5)
                elif re.search(r'^ +Removed? .*', line):
                    package_and_version = re.sub(r'^ +Removed? ', '', line).strip()
                    operation = 'remove'

                # If line starts with Downgrade or Downgraded
                elif re.search(r'^ +Downgraded? .*', line):
                    package_and_version = re.sub(r'^ +Downgraded? ', '', line).strip()
                    operation = 'downgrade'

                # If line starts with Reinstall or Reinstalled
                elif re.search(r'^ +Reinstalled? .*', line):
                    package_and_version = re.sub(r'^ +Reinstalled? ', '', line).strip()
                    operation = 'reinstall'

                else:
                    continue

                # Remove extra spaces
                package_and_version = package_and_version.strip()

                # Skip if package_and_version is empty
                if package_and_version == '':
                    raise LinupdateException('error parsing dnf event id #' + history_id + ': cannot retrieve package and version for line:\n' + line)

                # Skip if string starts with '@'
                if package_and_version.startswith('@'):
                    continue

                # Retrieve package name, version and repository from package_and_version
                # e.g. 'java-17-openjdk-headless-1:17.0.9.0.9-2.el9.x86_64 @appstream'
                # Note: dnf5 (Fedora 41+) adds a 'Reason' column (User/Dependency) between version and repository, so
                # repository is taken as the last field instead of the second one to stay compatible with dnf4's 2-field format
                fields = package_and_version.split()
                package_name, package_version = self.split_package_string(fields[0])
                repository = fields[-1] if len(fields) > 1 else ''

                # Raise exception if package_name or package_version is empty
                if package_name == '':
                    raise LinupdateException('error parsing dnf event id #' + history_id + ': cannot retrieve package name for line:\n' + line)

                if package_version == '':
                    raise LinupdateException('error parsing dnf event id #' + history_id + ': cannot retrieve package version for line:\n' + line)

                # Add package to the corresponding list
                if operation == 'install':
                    installed_packages_json.append({
                        'name': package_name,
                        'version': package_version,
                        'repo': repository
                    })

                if operation == 'dep-install':
                    installed_dependencies_json.append({
                        'name': package_name,
                        'version': package_version,
                        'repo': repository
                    })

                if operation == 'upgrade':
                    upgraded_packages_json.append({
                        'name': package_name,
                        'version': package_version,
                        'repo': repository
                    })

                if operation == 'remove':
                    removed_packages_json.append({
                        'name': package_name,
                        'version': package_version,
                    })

                if operation == 'downgrade':
                    downgraded_packages_json.append({
                        'name': package_name,
                        'version': package_version,
                    })

                if operation == 'reinstall':
                    reinstalled_packages_json.append({
                        'name': package_name,
                        'version': package_version,
                        'repo': repository
                    })

                # TODO
                # if operation == 'obsoleting':

                del package_and_version, package_name, package_version, repository, operation, fields

            # Create the event JSON object
            event = {
                'date_start': date,
                'time_start': time_str,
                'date_end': '',
                'time_end': '',
                'command': command,
            }

            if installed_packages_json != '':
                event['installed'] = installed_packages_json

            if installed_dependencies_json != '':
                event['dep_installed'] = installed_dependencies_json

            if upgraded_packages_json != '':
                event['upgraded'] = upgraded_packages_json

            if removed_packages_json != '':
                event['removed'] = removed_packages_json

            if downgraded_packages_json != '':
                event['downgraded'] = downgraded_packages_json

            if reinstalled_packages_json != '':
                event['reinstalled'] = reinstalled_packages_json

            # Add the event to the list of events
            events.append(event)

            del event, date_time, command, packages_altered, date_time_parsed, date, time_str
            del installed_packages_json, installed_dependencies_json
            del upgraded_packages_json, removed_packages_json
            del downgraded_packages_json, reinstalled_packages_json

        del ids

        # Oldest first: the reposerver stores the events in the order received, its last received event then tells
        # from which history entry the next sending starts
        events.reverse()

        return events
