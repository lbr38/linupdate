# coding: utf-8

"""Package updates orchestration, independent of the package manager."""

# https://github.com/excid3/python-apt/blob/master/doc/examples/inst.py

# Import libraries
import fnmatch
import os
import re
from pathlib import Path
from typing import Optional
from tabulate import tabulate
from colorama import Fore, Style

# Import classes
from src.controllers.system import System
from src.controllers.app.config import Config
from src.controllers.exit import Exit
from src.controllers.app.utils import Utils
from src.controllers.status import update_status
from src.controllers.lock import Lock
from src.controllers.linupdate_exception import LinupdateException, ServiceStopException

class Package:
    """Run package updates with the system package manager (apt or dnf)."""
    def __init__(self) -> None:
        self.system_controller    = System()
        self.app_config_controller = Config()
        self.exit_controller      = Exit()

        # Set by update()
        self.summary = None
        self.packages_to_update_list = []
        self.packages_to_update_count = 0
        self.packages_ignored_count = 0

        # Import libraries depending on the OS family

        # If Debian, import apt
        if self.system_controller.get_os_family() == 'Debian':
            from src.controllers.package.apt import Apt # pylint: disable=import-outside-toplevel
            self.my_package_manager_controller = Apt()

        # If Redhat, import yum
        if self.system_controller.get_os_family() == 'Redhat':
            from src.controllers.package.dnf import Dnf # pylint: disable=import-outside-toplevel
            self.my_package_manager_controller = Dnf()

    def exclude(self, ignore_exclusions) -> None:
        """Check for package exclusions"""
        try:
            # Retrieve the list of packages to exclude from the config file
            configuration = self.app_config_controller.get_conf()
            exclude_always = configuration['update']['packages']['exclude']['always']
            exclude_on_major_update = configuration['update']['packages']['exclude']['on_major_update']

            # Packages excluded at system level (held by the administrator with apt-mark hold, or excluded in dnf.conf)
            # are never updated, even with --ignore-exclusions. Retrieved before linupdate sets its own exclusions.
            system_exclusions = self.my_package_manager_controller.get_exclusion()

            # Loop through the list of packages to update
            for package in self.packages_to_update_list:
                install = True
                install_decision_message = ''

                # Ignore package if it is already marked as not to install
                if 'install' in package and not package['install']:
                    continue

                if self.is_excluded_by_system(package['name'], system_exclusions):
                    install = False
                    install_decision_message = '✕ (excluded by system)'

                # Check for exclusions and exclude packages only if the ignore_exclusions parameter is False
                elif not ignore_exclusions:
                    # If the package is in the list of packages to exclude (on major update), check if the available version is a major update
                    if exclude_on_major_update:
                        # The pattern must match the whole package name (e.g. 'nginx' does not match 'nginx-common')
                        if re.fullmatch(self.exclusion_regex(exclude_on_major_update), package['name']):
                            # If the epoch or the first number of the version changes, it is a major update, exclude the package
                            if self.is_major_update(package['current_version'], package['target_version']):
                                self.my_package_manager_controller.exclude(package['name'])
                                install = False
                                install_decision_message = '✕ (excluded)'

                    # If the package is in the list of packages to exclude (always), exclude it
                    if exclude_always:
                        # The pattern must match the whole package name (e.g. 'nginx' does not match 'nginx-common')
                        if re.fullmatch(self.exclusion_regex(exclude_always), package['name']):
                            self.my_package_manager_controller.exclude(package['name'])
                            install = False
                            install_decision_message = '✕ (excluded)'

                # Edit self.packagesToUpdateList and add excluded key to the package
                self.packages_to_update_list[self.packages_to_update_list.index(package)]['install'] = install
                self.packages_to_update_list[self.packages_to_update_list.index(package)]['install_decision_message'] = install_decision_message

            del configuration, exclude_always, exclude_on_major_update, system_exclusions
        except Exception as e:
            raise LinupdateException('error while excluding packages: ' + str(e)) from e


    @staticmethod
    def major_version(version: str) -> tuple:
        """Return the epoch and the major version (first number of the upstream version) of a deb or rpm version

        The version is '[epoch:]upstream[-revision]' (deb) or '[epoch:]version-release.arch' (rpm): the epoch is 0 when
        omitted, the revision or the release and architecture are ignored, and the major version is None when the upstream
        version holds no number. e.g. '2:101+0~20261021.78+debian12~1' gives (2, 101), '1.24.0-9.el9.x86_64' gives (0, 1)
        """
        epoch = 0
        match = re.match(r'(\d+):(.*)', version)

        if match:
            epoch = int(match.group(1))
            version = match.group(2)

        # The revision (deb) or the release and architecture (rpm) follow the last dash, the upstream version cannot hold
        # a dash without them
        number = re.search(r'\d+', version.rsplit('-', 1)[0])

        return epoch, int(number.group()) if number else None


    def is_major_update(self, current_version: str, target_version: str) -> bool:
        """Return True if the target version changes the epoch or the major version of the current version"""
        return self.major_version(current_version) != self.major_version(target_version)


    @staticmethod
    def exclusion_regex(patterns: list) -> str:
        """Convert linupdate exclusion patterns (e.g. apache*) to a single regex pattern"""
        # The wildcard '*' matches any characters: it is converted to the regex '.*'.
        # The legacy regex syntax '.*' (still used by Repomanager) is left unchanged.
        return '(?:' + '|'.join(re.sub(r'(?<!\.)\*', '.*', pattern) for pattern in patterns) + ')'


    def is_excluded_by_system(self, name: str, system_exclusions: list) -> bool:
        """Return True if the package matches an exclusion set at system level (apt hold, dnf.conf exclude glob)"""
        for pattern in system_exclusions:
            # apt-mark showhold prints foreign architecture packages with their architecture (e.g. libc6:i386)
            if fnmatch.fnmatchcase(name, pattern.split(':')[0]):
                return True

        return False


    def remove_all_exclusions(self) -> None:
        """Remove all package exclusions"""
        try:
            # Remove all exclusions
            self.my_package_manager_controller.remove_all_exclusions()
        except Exception as e:
            raise LinupdateException('could not remove all package exclusions: ' + str(e)) from e


    def get_installed_packages(self) -> list:
        """Get installed packages"""
        try:
            update_status("Getting installed packages")

            with self.package_lock(shared=True):
                return self.my_package_manager_controller.get_installed_packages()

        except Exception as e:
            raise LinupdateException('error while getting installed packages: ' + str(e)) from e


    def get_available_packages(self, dist_upgrade: bool = False, cached: bool = False) -> list:
        """Get available packages

        cached: from the last cache update, even if a repository was unavailable (see update_cache())
        """
        try:
            update_status('Getting available packages')

            with self.package_lock(shared=True):
                return self.my_package_manager_controller.get_available_packages(dist_upgrade, cached)

        except Exception as e:
            raise LinupdateException('error while retrieving available packages: ' + str(e)) from e


    def update_cache(self) -> None:
        """Update package cache"""
        try:
            update_status('Updating cache')

            with self.package_lock():
                self.my_package_manager_controller.update_cache()

        except Exception as e:
            raise LinupdateException('error while updating package cache: ' + str(e)) from e


    def clear_cache(self) -> None:
        """Clear package cache"""
        try:
            update_status('Clearing cache')

            with self.package_lock():
                self.my_package_manager_controller.clear_cache()
        except Exception as e:
            raise LinupdateException('error while clearing package cache: ' + str(e)) from e


    def get_package_to_update(self, package: dict, security_packages_set: set):
        """Return the entry of a package of a list of specific packages to update, None if there is nothing to update

        The package gives its name (--update parameter), and optionally the version to update to (target_version, e.g. from a
        reposerver request). The current version and the source repository are always read on the system, the target version
        is the available one when none is given
        """
        name = package['name']

        # The name is passed to the package manager commands: only the characters of a deb or rpm package name are allowed (and
        # ':' for the architecture of a deb package, e.g. 'libc6:i386'), it must not start with '-' (taken as an option),
        # otherwise mark the package as not to install
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+:-]*', name):
            return {
                'name': '-',
                'current_version': '-',
                'target_version': '-',
                'repository': '-',
                'security': False,
                'install': False,
                'install_decision_message': '✕ Invalid package name'
            }

        # If package is not installed, mark it as not to install
        if not self.my_package_manager_controller.is_installed(name):
            return {
                'name': name,
                'current_version': '-',
                'target_version': '-',
                'repository': '-',
                'security': False,
                'install': False,
                'install_decision_message': '✕ Package is not installed'
            }

        current_version = self.my_package_manager_controller.get_current_version(name)
        requested_version = package.get('target_version', '')

        # The version requested is passed to the package manager commands: only the characters of a deb or rpm version are
        # allowed ([epoch:]version[-release][.arch]), otherwise mark the package as not to install
        if requested_version and (not isinstance(requested_version, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.+~^:_-]*', requested_version)):
            return {
                'name': name,
                'current_version': current_version,
                'target_version': '-',
                'repository': '-',
                'security': False,
                'install': False,
                'install_decision_message': '✕ Invalid target version'
            }

        if requested_version:
            target_version = requested_version
        else:
            target_version = self.my_package_manager_controller.get_available_version(name)

        # If current version or target version have not been found, or if they are the same, there is nothing to update
        if current_version == '' or target_version == '' or current_version == target_version:
            return None

        return {
            'name': name,
            'current_version': current_version,
            'target_version': target_version,
            'repository': self.my_package_manager_controller.get_source_repository(name, target_version),
            'security': name in security_packages_set,
            'install': True,
            'install_decision_message': ''
        }


    def update(self,
        packages_list: list = [],
        assume_yes: bool = False,
        ignore_exclusions: bool = False,
        check_updates: bool = False,
        dist_upgrade: bool = False,
        keep_oldconf: bool = True,
        clear_cache: bool = False,
        dry_run: bool = False) -> None:
        """Update packages

        This can be a list of specific packages or all packages
        """

        # Service restart request (in a root only directory, never in /tmp, writable by any user)
        restart_file = '/opt/linupdate/tmp/restart-needed'

        # Package update summary
        self.summary = {
            'update': {
                'status': 'running',
                'options': {
                    'dry_run': dry_run,
                },
                'success': {
                    'count': 0,
                    'packages': {}
                },
                'failed': {
                    'count': 0,
                    'packages': {}
                },
            }
        }

        try:
            update_status("Initialising updates...")

            # Retrieve configuration
            configuration = self.app_config_controller.get_conf()

            # Retrieve the exit_on_package_update_error option
            exit_on_package_update_error = configuration['update']['exit_on_package_update_error']

            # Remove all exclusions before starting (could be some left from a previous run that failed)
            self.remove_all_exclusions()

            # Clear cache
            if clear_cache:
                self.clear_cache()

            # Update cache
            self.update_cache()

            # If a list of packages to update has been provided, use it
            if len(packages_list) > 0:
                packages_list_temp = []

                # Retrieve the set of packages that have a security update available (single call)
                security_packages_set = self.my_package_manager_controller.get_security_packages_set()

                for package in packages_list:
                    package_to_update = self.get_package_to_update(package, security_packages_set)

                    if package_to_update is not None:
                        packages_list_temp.append(package_to_update)

                self.packages_to_update_list = packages_list_temp

                del packages_list_temp

            # Otherwise, retrieve the list of all available packages
            else:
                # Retrieve available packages passing the dist_upgrade parameter
                # (which will, with apt, update the list of available packages including packages such as the kernel)
                self.packages_to_update_list = self.get_available_packages(dist_upgrade)

            # Check for package exclusions
            self.exclude(ignore_exclusions)

            # Count packages to update and packages ignored
            self.packages_to_update_count = 0
            self.packages_ignored_count = 0

            for package in self.packages_to_update_list:
                if 'install' in package and not package['install']:
                    self.packages_ignored_count += 1
                else:
                    self.packages_to_update_count += 1

            # Print the number of packages to update
            if dry_run:
                print('\n' + Fore.YELLOW + '(dry run) ' + Fore.GREEN + str(self.packages_to_update_count) + Style.RESET_ALL + ' packages would be updated, ' + Fore.YELLOW + str(self.packages_ignored_count) + Style.RESET_ALL + ' would be ignored \n')
            else:
                print('\n' + Fore.GREEN + str(self.packages_to_update_count) + Style.RESET_ALL + ' packages will be updated, ' + Fore.YELLOW + str(self.packages_ignored_count) + Style.RESET_ALL + ' will be ignored \n')

            # Convert the list of packages to a table
            table = []
            for package in self.packages_to_update_list:
                # Build message and security indicator
                if 'install' in package and not package['install']:
                    # If there is an install_decision_message, use it
                    if 'install_decision_message' in package:
                        decision_message = package['install_decision_message']
                    else:
                        decision_message = '✕ (ignored)'
                else:
                    decision_message = '✔'

                security_text = 'yes' if package['security'] else 'no'

                # Build row
                row = ['', package['name'], package['current_version'], package['target_version'], package['repository'], security_text, decision_message]

                # If security update, color entire row in yellow
                if not package['install']:
                    row = [Fore.YELLOW + str(cell) + Style.RESET_ALL for cell in row]
                elif package['security']:
                    row = [Style.BRIGHT + str(cell) + Style.RESET_ALL for cell in row]
                else:
                    # For non-security updates, add color only to decision message
                    row[6] = Fore.GREEN + '✔' + Style.RESET_ALL if decision_message == '✔' else Fore.YELLOW + decision_message + Style.RESET_ALL

                table.append(row)

            # Print the table list of packages to update
            # Check prettytable for table with width control https://pypi.org/project/prettytable/
            # disable_numparse: print versions as they are (e.g. '1.10' must not be printed as '1.1')
            print(tabulate(table, headers=["", "Package", "Current version", "Target version", "Repository", "Security fix", "Install decision"], tablefmt="simple", disable_numparse=True), end='\n\n')

            # If there are no packages to update
            if self.packages_to_update_count == 0:
                print(Fore.GREEN + ' No package updates \n' + Style.RESET_ALL)
                self.summary['update']['status'] = 'nothing-to-do'

                # Remove all exclusions before exiting
                self.remove_all_exclusions()

            # Quit if --check-updates param has been specified
            if check_updates:
                # Remove all exclusions before exiting
                self.remove_all_exclusions()
                self.exit_controller.clean_exit()

            # Quit here if there was no packages to update
            if self.packages_to_update_count == 0:
                return

            # Print again the number of packages if total count is > 50 to avoid the user to scroll up to see it
            if self.packages_to_update_count + self.packages_ignored_count > 50:
                if dry_run:
                    print('\n ' + Fore.YELLOW + '(dry run) ' + Fore.GREEN + str(self.packages_to_update_count) + Style.RESET_ALL + ' packages would be updated, ' + Fore.YELLOW + str(self.packages_ignored_count) + Style.RESET_ALL + ' would be ignored \n')
                else:
                    print('\n ' + Fore.GREEN + str(self.packages_to_update_count) + Style.RESET_ALL + ' packages will be updated, ' + Fore.YELLOW + str(self.packages_ignored_count) + Style.RESET_ALL + ' will be ignored \n')

            # If --assume-yes param has not been specified, then ask for confirmation before installing the printed packages update list
            if not assume_yes:
                confirm_msg = 'Update now'

                if dry_run:
                    confirm_msg += ' (dry run)'

                update_status('Waiting for user confirmation...')

                # Ask for user confirmation and quit if the answer is not 'y'
                if not Utils().confirm(confirm_msg):
                    print(Fore.YELLOW + 'Cancelled' + Style.RESET_ALL)
                    # Remove all exclusions before exiting
                    self.remove_all_exclusions()
                    self.exit_controller.clean_exit()

            # If assume_yes, just print the message
            update_status(' ')

            # If 'linupdate' is in the list of packages to update, then add a temporary file in /tmp to
            # indicate that a service restart is needed. The service will be restarted by the linupdate service itself.
            # Important: this file must be created before the update process starts, so this is the right place to do it.
            for package in self.packages_to_update_list:
                if package['name'] == 'linupdate':
                    if not Path(restart_file).is_file():
                        Path(restart_file).parent.mkdir(parents=True, exist_ok=True)
                        Path(restart_file).touch()

            # Execute the packages update
            with self.package_lock():
                self.my_package_manager_controller.dist_upgrade = dist_upgrade
                self.my_package_manager_controller.keep_oldconf = keep_oldconf
                self.my_package_manager_controller.update(self.packages_to_update_list, exit_on_package_update_error, dry_run)

            # Update the summary status
            self.summary['update']['status'] = 'done'

            del restart_file, configuration, packages_list, ignore_exclusions

        # The next packages have not been updated: always reported, whatever the exit_on_package_update_error option
        except ServiceStopException as e:
            print('\n' + Fore.RED + ' Packages update interrupted: ' + str(e) + Style.RESET_ALL)
            self.summary['update']['status'] = 'failed'
            raise

        except Exception as e:
            print('\n' + Fore.RED + ' Packages update failed: ' + str(e) + Style.RESET_ALL)
            self.summary['update']['status'] = 'failed'

        finally:
            # Remove all exclusions
            self.remove_all_exclusions()

        # Update the summary with the number of packages updated and failed
        if self.my_package_manager_controller.summary is not None:
            self.summary['update']['success']['count'] = self.my_package_manager_controller.summary['update']['success']['count']
            self.summary['update']['failed']['count'] = self.my_package_manager_controller.summary['update']['failed']['count']

            # Also retrieve the list of packages updated and failed, with their version and log
            self.summary['update']['success']['packages'] = self.my_package_manager_controller.summary['update']['success']['packages']
            self.summary['update']['failed']['packages'] = self.my_package_manager_controller.summary['update']['failed']['packages']

        # Print the number of packages updated and failed (nothing is actually updated on a dry run)
        if dry_run:
            summary_prefix = Fore.YELLOW + '(dry run) ' + Style.RESET_ALL
            updated_message = ' packages would be updated, '
            failed_message = ' packages would fail'
        else:
            summary_prefix = ''
            updated_message = ' packages updated, '
            failed_message = ' packages failed'

        # If there was a failed package, print the number in red
        if self.summary['update']['failed']['count'] > 0:
            print('\n' + summary_prefix + Fore.GREEN + str(self.summary['update']['success']['count']) + Style.RESET_ALL + updated_message + Fore.RED + str(self.summary['update']['failed']['count']) + Style.RESET_ALL + failed_message + Style.RESET_ALL)
        else:
            print('\n' + summary_prefix + Fore.GREEN + str(self.summary['update']['success']['count']) + Style.RESET_ALL + updated_message + str(self.summary['update']['failed']['count']) + failed_message + Style.RESET_ALL)

        # If there was a failed package update and the package update error is critical (set to true), then raise an exception to exit
        if exit_on_package_update_error and (self.summary['update']['failed']['count'] > 0 or self.summary['update']['status'] == 'failed'):
            raise LinupdateException('Critical error: package update failed')


    def get_database_state(self) -> Optional[list]:
        """Return the state (modification time and size) of the files written when packages are installed, updated or removed,
        by linupdate or by any other tool. The queries do not change it

        None while packages are being changed: linupdate is updating them, or a transaction of the package manager is running
        """
        if Lock.is_locked('package', exclusive_only=True) or any(Lock.is_posix_locked(path) for path in self.my_package_manager_controller.database_locks):
            return None

        state = []

        for path in self.my_package_manager_controller.database_files:
            try:
                stat = os.stat(path)
            except OSError:
                continue

            # The journal of the rpm database is empty between two transactions, and can then be created by a query
            if stat.st_size > 0:
                state.append((path, stat.st_mtime_ns, stat.st_size))

        return state


    def get_history(self) -> list:
        """Return the history entries (log files or history Ids), the newest first"""
        with self.package_lock(shared=True):
            return self.my_package_manager_controller.get_history()


    def parse_history(self, entries: list, latest_event: Optional[dict] = None) -> list:
        """Parse the history entries, given the newest first, and return their events, the oldest first

        latest_event: start date and time of the last event received by the reposerver, the parsing stops at its entry

        Under the shared lock, as the other queries: with dnf, they would make the commands of an update run meanwhile wait
        """
        with self.package_lock(shared=True):
            return self.my_package_manager_controller.parse_history(entries, latest_event)


    def package_lock(self, shared: bool = False) -> Lock:
        """Return the package manager lock

        Shared: reading packages (several readers allowed)
        Exclusive: modifying cache or installing packages
        """
        return Lock('package', shared, 3600, 'Another linupdate process is using the package manager, waiting for it to finish...')
