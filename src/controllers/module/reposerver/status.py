# coding: utf-8

"""Host status and packages information sent to the reposerver."""

# Import libraries
from typing import Optional
from colorama import Fore, Style

# Import classes
from src.controllers.system import System
from src.controllers.app.app import App
from src.controllers.app.config import Config
from src.controllers.module.reposerver.config import Config as ReposerverConfig
from src.controllers.exit import Exit
from src.controllers.package.package import Package
from src.controllers.http_request import HttpRequest, HttpRequestError, API_PATH
from src.controllers.linupdate_exception import LinupdateException

class Status:
    """Send host and packages information to the reposerver."""
    # Details of the installed packages sent besides their name and version, when the package manager gives them
    PACKAGE_DETAILS = ('arch', 'source_name', 'source_version', 'maintainer', 'vendor', 'modularity_label')

    def __init__(self) -> None:
        self.system_controller           = System()
        self.app_controller              = App()
        self.config_controller           = Config()
        self.reposerver_config_controller = ReposerverConfig()
        self.http_request_controller      = HttpRequest(self.reposerver_config_controller.get_verify_ssl())
        self.package_controller          = Package()
        self.exit_controller             = Exit()


    def send_general_info(self) -> None:
        """Send general status"""
        try:
            # Retrieve URL, ID and token
            url = self.reposerver_config_controller.get_url()
            auth_id = self.reposerver_config_controller.get_id()
            token = self.reposerver_config_controller.get_token()

            data = {
                'hostname': self.config_controller.get_hostname(),
                'os_family': self.system_controller.get_os_family(),
                'os': self.system_controller.get_os_name(),
                'os_version': self.system_controller.get_os_version(),
                'os_release': self.system_controller.get_os_release(),
                'type': self.system_controller.get_virtualization(),
                'kernel': self.system_controller.get_kernel(),
                'arch': self.system_controller.get_arch(),
                'cpu': self.system_controller.get_cpu_info(),
                'ram': self.system_controller.get_memory_info(),
                'network': self.system_controller.get_network_info(),
                'profile': self.config_controller.get_profile(),
                'env': self.config_controller.get_environment(),
                'agent_status': self.app_controller.get_agent_status(),
                'agent_version': self.app_controller.get_version(),
                'reboot_required': str(self.system_controller.reboot_required()).lower(), # Convert True/False to 'true'/'false'
                'uptime': self.system_controller.get_uptime()
            }

            # Host behind a NAT: also send its public IP, either the one set in configuration or the one seen from the Internet
            if self.reposerver_config_controller.get_behind_nat():
                data['behind_nat'] = 'true'
                public_ip = self.reposerver_config_controller.get_public_ip()

                if public_ip == '':
                    try:
                        public_ip = self.reposerver_config_controller.retrieve_public_ip()
                    except Exception as e:
                        # Not blocking, the reposerver keeps the last known public IP
                        print(Fore.YELLOW + ' Warning: ' + str(e) + Style.RESET_ALL)

                if public_ip != '':
                    data['public_ip'] = public_ip

            print('\n▪ Sending general informations to ' + Fore.YELLOW + url + Style.RESET_ALL + ':')

        except Exception as e:
            raise LinupdateException('could not build general status data: ' + str(e)) from e

        try:
            self.http_request_controller.quiet = False
            self.http_request_controller.put(url + API_PATH + '/hosts/me/status', auth_id, token, data, 5, 10)
        except Exception as e:
            raise LinupdateException('error while sending general status to reposerver: ' + str(e)) from e

        del url, auth_id, token, data


    def send_packages_info(self) -> None:
        """Send all packages status"""
        try:
            # Concurrency with a running linupdate process is handled by the package lock
            self.package_controller.update_cache()

            # Send all status
            self.send_packages_history()
            self.send_available_packages_status()
            self.send_installed_packages_status()
        except Exception as e:
            raise LinupdateException('error while sending packages status to reposerver: ' + str(e)) from e


    def send_available_packages_status(self) -> None:
        """Send list of available packages"""
        packages_list = []

        # Retrieve URL, ID and token
        url = self.reposerver_config_controller.get_url()
        auth_id = self.reposerver_config_controller.get_id()
        token = self.reposerver_config_controller.get_token()

        print('\n▪ Building available packages list...')

        try:
            # Retrieve available packages
            # Include package of dist upgrade => True
            packages = self.package_controller.get_available_packages(True)

            if len(packages) > 0:
                for package in packages:
                    name = package['name']
                    version = package['target_version']
                    repository = package['repository']
                    security = str(package.get('security', False)).lower()

                    # Ignore package if name is empty
                    if name == '':
                        continue

                    # Redhat only
                    if self.system_controller.get_os_family() == 'Redhat':
                        # Remove epoch if it is equal to 0
                        if version.startswith('0:'):
                            version = version[2:]

                    # Add package name, version and repository to the available_packages list
                    packages_list.append({
                        'name': name,
                        'version': version,
                        'repository': repository,
                        'security': security
                    })

                    del name, version, repository, security

            # Convert to JSON
            data = {
                'available_packages': packages_list
            }

        except Exception as e:
            # Raise an exception to be caught in the main function
            raise LinupdateException('error while retrieving available packages: ' + str(e)) from e

        # Send available packages to Reposerver
        print('▪ Sending available packages to ' + Fore.YELLOW + url + Style.RESET_ALL + ':')

        self.http_request_controller.quiet = False
        self.http_request_controller.put(url + API_PATH + '/hosts/me/packages/available', auth_id, token, data, 5, 10)

        del url, auth_id, token, packages, data, packages_list


    def send_installed_packages_status(self) -> None:
        """Send list of installed packages"""
        packages_list = []

        # Retrieve URL, ID and token
        url = self.reposerver_config_controller.get_url()
        auth_id = self.reposerver_config_controller.get_id()
        token = self.reposerver_config_controller.get_token()

        print('\n▪ Building installed packages list...')

        try:
            # Retrieve installed packages
            packages = self.package_controller.get_installed_packages()

            if len(packages) > 0:
                for package in packages:
                    # Ignore package if name or version is empty
                    if package['name'] == '' or package['version'] == '':
                        continue

                    # Name and version, then the details given by the package manager (since linupdate 3.18.0, ignored by older
                    # reposervers): architecture, source package, maintainer (apt) or vendor and modularity label (dnf)
                    item = {'name': package['name'], 'version': package['version']}
                    item.update({key: package[key] for key in self.PACKAGE_DETAILS if key in package})
                    packages_list.append(item)

            # Convert to JSON
            data = {
                'installed_packages': packages_list
            }

        except Exception as e:
            # Raise an exception to set status to 'error'
            raise LinupdateException('error while retrieving installed packages: ' + str(e)) from e

        # Send installed packages to Reposerver
        print('▪ Sending installed packages to ' + Fore.YELLOW + url + Style.RESET_ALL + ':')

        self.http_request_controller.quiet = False
        self.http_request_controller.put(url + API_PATH + '/hosts/me/packages/installed', auth_id, token, data, 5, 10)

        del url, auth_id, token, packages, data


    def send_packages_history(self) -> None:
        """Send the packages history entries (installed, removed, upgraded, downgraded, etc.) that the reposerver has not
        received yet"""
        # Retrieve URL, ID and token
        url = self.reposerver_config_controller.get_url()
        auth_id = self.reposerver_config_controller.get_id()
        token = self.reposerver_config_controller.get_token()

        print('\n▪ Building packages history...')

        # The history is parsed from the newest entry to the one of the last event received by the reposerver, the
        # whole history if there is no such event
        latest_event = self.get_latest_packages_event(url, auth_id, token)

        try:
            # Retrieve history Ids or files, the newest first
            history_entries = self.package_controller.get_history()
        except Exception as e:
            raise LinupdateException('error while retrieving history: ' + str(e)) from e

        # If there is no item (would be strange), exit
        if len(history_entries) == 0:
            print(' no history found')
            return

        # Parse history files / Ids, the events are returned the oldest first, the order in which the reposerver must
        # receive them
        try:
            events = self.package_controller.parse_history(history_entries, latest_event)
        except Exception as e:
            raise LinupdateException('could not parse packages history: ' + str(e)) from e

        if len(events) == 0:
            print(' no new history entry to send')
            return

        print('▪ Sending packages events to ' + Fore.YELLOW + url + Style.RESET_ALL + ':')

        self.http_request_controller.quiet = False
        self.http_request_controller.put(url + API_PATH + '/hosts/me/packages/events', auth_id, token, {'events': events}, 5, 10)

        del url, auth_id, token, latest_event, history_entries, events


    def get_latest_packages_event(self, url: str, auth_id: str, token: str) -> Optional[dict]:
        """Return the start date and time of the last packages event received by the reposerver from this host
        ({'date': 'YYYY-MM-DD', 'time': 'HH:MM:SS'}), None if it has none (e.g. new or reset host) or does not tell it

        Without this event, the whole history is sent: the reposerver ignores the events it already has
        """
        try:
            latest_event = self.http_request_controller.get(url + API_PATH + '/hosts/me/packages/events/latest', auth_id, token, 5, 10)
        except HttpRequestError as e:
            # Route unknown by a reposerver older than Repomanager 6.5.0
            if e.status_code in (404, 405):
                return None
            raise

        if not isinstance(latest_event, dict) or not isinstance(latest_event.get('date'), str) or not isinstance(latest_event.get('time'), str):
            return None

        return {'date': latest_event['date'], 'time': latest_event['time']}
