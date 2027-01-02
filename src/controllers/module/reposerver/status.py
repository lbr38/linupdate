# coding: utf-8

"""Host status and packages information sent to the reposerver."""

# Import libraries
import calendar
import time
from typing import Optional
from colorama import Fore, Style
from requests.exceptions import RequestException

# Import classes
from src.controllers.system import System
from src.controllers.app.app import App
from src.controllers.app.config import Config
from src.controllers.module.reposerver.config import Config as ReposerverConfig
from src.controllers.exit import Exit
from src.controllers.package.package import Package
from src.controllers.package.history import History
from src.controllers.http_request import HttpRequest, HttpRequestError, API_PATH
from src.controllers.linupdate_exception import LinupdateException, PartialSendingException

class Status:
    """Send host and packages information to the reposerver."""
    # Number of packages events sent by each request (the first sending of a host can hold years of history)
    EVENTS_BATCH = 50

    # Time given to the reposerver to process the packages of a request, in seconds
    PACKAGES_TIMEOUT = 60

    # HTTP errors that are not about the data sent: host not authenticated, too many requests, reposerver in maintenance...
    UNAVAILABLE_ERRORS = (401, 403, 429, 502, 503, 504)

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
                'uptime': self.system_controller.get_uptime()
            }

            data.update(self.get_reboot_status())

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
            raise PartialSendingException('could not build general status data: ' + str(e)) from e

        try:
            self.http_request_controller.quiet = False
            self.http_request_controller.put(url + API_PATH + '/hosts/me/status', auth_id, token, data, 5, 10)
        except Exception as e:
            exception = LinupdateException if self.is_unavailable(e) else PartialSendingException
            raise exception('error while sending general status to reposerver: ' + str(e)) from e

        del url, auth_id, token, data


    def get_reboot_status(self) -> dict:
        """Return the reboot status to send, nothing if it cannot be checked: the reposerver keeps the last known one"""
        reboot_required = self.system_controller.reboot_required()

        if reboot_required is None:
            print(Fore.YELLOW + ' Warning: could not check if a reboot is required, the needs-restarting plugin of dnf may be missing (package dnf-plugins-core, or dnf5-plugins on Fedora 41 and later)' + Style.RESET_ALL)
            return {}

        # Convert True/False to 'true'/'false'
        return {'reboot_required': str(reboot_required).lower()}


    def send_reboot_status(self) -> None:
        """Send the reboot status only"""
        data = self.get_reboot_status()

        if data:
            print('\n▪ Sending reboot status to ' + Fore.YELLOW + self.reposerver_config_controller.get_url() + Style.RESET_ALL + ':')

            self.http_request_controller.quiet = False
            self.http_request_controller.put(
                self.reposerver_config_controller.get_url() + API_PATH + '/hosts/me/status',
                self.reposerver_config_controller.get_id(),
                self.reposerver_config_controller.get_token(),
                data, 5, 10
            )


    def send_packages_info(self) -> None:
        """Send all packages status, after a refresh of the packages lists of the repositories"""
        self.send_parts({
            # First: if the reposerver is unavailable, the repositories are not requested for nothing
            'packages history': self.send_packages_history,
            'available packages': lambda: self.send_available_packages_status(refresh=True),
            'installed packages': self.send_installed_packages_status
        })


    def send_changes(self) -> None:
        """Send what may have changed after a transaction of the package manager

        The packages lists of the repositories are not refreshed: they are the ones used by the transaction
        """
        self.send_parts({
            'packages history': self.send_packages_history,
            'available packages': self.send_available_packages_status,
            'installed packages': self.send_installed_packages_status,
            'reboot status': self.send_reboot_status
        })


    def send_parts(self, parts: dict) -> None:
        """Send informations independent of each other ({name: function}): the failure of one, on the host or because the
        reposerver refuses it, does not prevent the other ones from being sent

        Raise a PartialSendingException at the end if some have failed, a LinupdateException at once if the reposerver is unavailable
        """
        errors = []

        for name, send in parts.items():
            try:
                send()
            except Exception as e:
                if self.is_unavailable(e):
                    raise LinupdateException('error while sending packages status to reposerver: ' + str(e)) from e

                print(Fore.RED + ' Error: could not send ' + name + ': ' + str(e) + Style.RESET_ALL)
                errors.append(name + ': ' + str(e))

        if errors:
            raise PartialSendingException('error while sending packages status to reposerver: ' + ', '.join(errors))


    def is_unavailable(self, error: Exception) -> bool:
        """Return True if the error of a request to the reposerver is not about the data sent, any other request would fail too"""
        if isinstance(error, HttpRequestError):
            # Success code: unexpected response, e.g. the maintenance page of a reverse proxy
            return error.status_code in self.UNAVAILABLE_ERRORS or error.status_code < 400

        # e.g. connection refused, timeout, invalid certificate
        return isinstance(error, RequestException)


    def send_available_packages_status(self, refresh: bool = False) -> None:
        """Send list of available packages

        refresh: update the packages lists of the repositories first. A repository in error does not prevent the updates of
        the other ones from being sent
        """
        if refresh:
            try:
                # Concurrency with a running linupdate process is handled by the package lock
                self.package_controller.update_cache()
            except Exception as e:
                print(Fore.YELLOW + ' Warning: the available packages may be outdated, ' + str(e) + Style.RESET_ALL)

        packages_list = []

        # Retrieve URL, ID and token
        url = self.reposerver_config_controller.get_url()
        auth_id = self.reposerver_config_controller.get_id()
        token = self.reposerver_config_controller.get_token()

        print('\n▪ Building available packages list...')

        try:
            # Retrieve available packages, from the packages lists as they are
            # Include package of dist upgrade => True
            packages = self.package_controller.get_available_packages(True, True)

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
        self.http_request_controller.put(url + API_PATH + '/hosts/me/packages/available', auth_id, token, data, 5, self.PACKAGES_TIMEOUT)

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
        self.http_request_controller.put(url + API_PATH + '/hosts/me/packages/installed', auth_id, token, data, 5, self.PACKAGES_TIMEOUT)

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

        events = self.get_events_to_send(latest_event)

        if len(events) == 0:
            print(' no new history entry to send')
            return

        print('▪ Sending packages events to ' + Fore.YELLOW + url + Style.RESET_ALL + ':')

        self.http_request_controller.quiet = False

        # The oldest first: if a request fails, the next sending starts from its first event
        for position in range(0, len(events), self.EVENTS_BATCH):
            data = {'events': events[position:position + self.EVENTS_BATCH]}
            self.http_request_controller.put(url + API_PATH + '/hosts/me/packages/events', auth_id, token, data, 5, self.PACKAGES_TIMEOUT)

        del url, auth_id, token, latest_event, events


    def get_events_to_send(self, latest_event: Optional[dict]) -> list:
        """Return the events that the reposerver has not received yet, the last one only if no other transaction can have started
        in the same second without being in the history yet: they must be sent together, the reposerver ignores an event that
        has the start date and time of an event already received"""
        begin = time.time()
        events = self.get_new_events(latest_event)

        if events and self.has_just_started(events[-1], begin):
            time.sleep(2)

            begin = time.time()
            events = self.get_new_events(latest_event)

            # One transaction after another: the last one is left for the next sending, there will be one as the package database
            # has changed since the start of this one (see Sender)
            if events and self.has_just_started(events[-1], begin):
                events = events[:-1]

        return events


    @staticmethod
    def has_just_started(event: dict, begin: float) -> bool:
        """Return True if a transaction has started since the reading of the history has begun, or in the second before (it is
        recorded a little after its start time)

        The start time is compared modulo a quarter of an hour, as time zones differ by quarters of an hour: apt records the local
        time, whose time zone may not be the one of this program
        """
        start = calendar.timegm(time.strptime(' '.join(History.get_start(event)), '%Y-%m-%d %H:%M:%S'))
        first_second = int(begin) - 1

        return (start - first_second) % 900 <= int(time.time()) - first_second


    def get_new_events(self, latest_event: Optional[dict]) -> list:
        """Return the events of the packages history more recent than the last one received by the reposerver, the oldest first:
        the order in which the reposerver must receive them"""
        try:
            # Retrieve history Ids or files, the newest first
            history_entries = self.package_controller.get_history()
        except Exception as e:
            raise LinupdateException('error while retrieving history: ' + str(e)) from e

        # If there is no item (would be strange)
        if len(history_entries) == 0:
            print(' no history found')
            return []

        try:
            return self.package_controller.parse_history(history_entries, latest_event)
        except Exception as e:
            raise LinupdateException('could not parse packages history: ' + str(e)) from e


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
