# coding: utf-8

"""Reposerver module configuration and host registration."""

# Import libraries
import ipaddress
import shutil
from pathlib import Path
from typing import Optional
from urllib.parse import quote
import yaml
from colorama import Fore, Style

# Import classes
from src.controllers.system import System
from src.controllers.app.config import Config as appConfig
from src.controllers.package.package import Package
from src.controllers.http_request import HttpRequest, API_PATH
from src.controllers.yaml import Yaml
from src.controllers.linupdate_exception import LinupdateException

class Config:
    """Read, check and write the reposerver module configuration."""
    CONFIG_FILE = '/etc/linupdate/modules/reposerver.yml'

    def __init__(self) -> None:
        self.config_file = Config.CONFIG_FILE
        self.system_controller = System()
        self.app_config_controller = appConfig()
        self.package_controller = Package()

        # Generate config file if not exist, the HTTP client reads it
        self.generate_conf()

        self.http_request_controller = HttpRequest(self.get_verify_ssl())

    def generate_conf(self) -> None:
        """Generate reposerver config file if not exist"""
        config_file = Path(self.config_file)

        # Generate configuration file if missing or empty
        if not config_file.is_file() or config_file.stat().st_size == 0:
            # Copy default configuration file
            try:
                shutil.copy2('/opt/linupdate/templates/modules/reposerver.template.yml', self.config_file)
            except Exception as e:
                raise LinupdateException('error while generating reposerver configuration file ' + self.config_file + ': ' + str(e)) from e


    def get_url(self) -> str:
        """Return current reposerver URL"""
        # Get current configuration
        configuration = self.get_conf()

        # Check if url exists in configuration and is not empty
        if 'url' not in configuration['reposerver']:
            raise LinupdateException('reposerver URL not found in ' + self.config_file)

        if configuration['reposerver']['url'] == '':
            raise LinupdateException('no reposerver URL set. Please set a URL with --url <url> option')

        # Return URL
        return configuration['reposerver']['url']


    @staticmethod
    def check_url(url: str) -> str:
        """Return the reposerver URL to set, raise an exception if it is not valid (empty: no reposerver)"""
        # Check that url is valid (start with http(s)://)
        if url and not url.startswith('http://') and not url.startswith('https://'):
            raise LinupdateException('reposerver URL must start with http:// or https://')

        return url


    def set_url(self, url: str) -> None:
        """Set reposerver URL"""
        url = self.check_url(url)

        # Get current configuration
        configuration = self.get_conf()

        # Remove final slash if exists
        if url.endswith('/'):
            url = url[:-1]

        # Set url
        configuration['reposerver']['url'] = url

        # Write config file
        self.write_conf(configuration)


    def get_conf(self) -> dict:
        """Return reposerver configuration"""
        # Checking that a configuration file exists for reposerver module
        if not Path(self.config_file).is_file():
            raise LinupdateException('reposerver configuration file ' + self.config_file + ' does not exist')

        # Open YAML config file
        with open(self.config_file, 'r', encoding='utf-8') as stream:
            try:
                # Read YAML and return profile
                configuration = yaml.safe_load(stream)

                if configuration is None:
                    raise LinupdateException('reposerver configuration file ' + self.config_file + ' is empty')

                return configuration

            except yaml.YAMLError as e:
                raise LinupdateException('error while reading reposerver configuration file ' + self.config_file + ': ' + str(e)) from e


    @staticmethod
    def packages_conf_from_reposerver_enabled(app_configuration: dict) -> bool:
        """Return True if the packages configuration (exclusions, services) is replaced by the reposerver profile one before each update

        Only reads the configuration files: the module is not instantiated and no request is sent to the reposerver
        """
        if 'reposerver' not in app_configuration['modules']['enabled']:
            return False

        try:
            with open(Config.CONFIG_FILE, 'r', encoding='utf-8') as stream:
                configuration = yaml.safe_load(stream) or {}
        except FileNotFoundError:
            return False

        return configuration.get('client', {}).get('get_packages_conf_from_reposerver', {}).get('enabled') is True


    def write_conf(self, configuration) -> None:
        """Write reposerver configuration to config file"""
        my_yaml = Yaml()

        try:
            my_yaml.write(configuration, self.config_file)
        except Exception as e:
            raise LinupdateException('error while writing to reposerver configuration file ' + self.config_file + ': ' + str(e)) from e


    def check_conf(self) -> None:
        """Check if the config file exists and if it contains the required parameters"""
        write_config = False

        if not Path(self.config_file).is_file():
            raise LinupdateException('reposerver module configuration file not found ' + self.config_file)

        # Retrieve configuration
        configuration = self.get_conf()

        # Check if reposerver is set
        if 'reposerver' not in configuration:
            raise LinupdateException('reposerver key not found in ' + self.config_file)

        # Check if reposerver.url is set
        if 'url' not in configuration['reposerver']:
            raise LinupdateException('reposerver.url key not found in ' + self.config_file)

        # Check if client is set
        if 'client' not in configuration:
            raise LinupdateException('client key not found in ' + self.config_file)

        # Check if client.auth is set
        if 'auth' not in configuration['client']:
            raise LinupdateException('client.auth key not found in ' + self.config_file)

        # Check if client.auth.id is set
        if 'id' not in configuration['client']['auth']:
            raise LinupdateException('client.auth.id key not found in ' + self.config_file)

        # Check if client.auth.token is set
        if 'token' not in configuration['client']['auth']:
            raise LinupdateException('client.auth.token key not found in ' + self.config_file)

        # Check if client.get_packages_conf_from_reposerver is set
        if 'get_packages_conf_from_reposerver' not in configuration['client']:
            raise LinupdateException('client.get_packages_conf_from_reposerver key not found in ' + self.config_file)

        # Check if client.get_packages_conf_from_reposerver.enabled is set
        if 'enabled' not in configuration['client']['get_packages_conf_from_reposerver']:
            raise LinupdateException('client.get_packages_conf_from_reposerver.enabled key not found in ' + self.config_file)

        # Check if client.get_packages_conf_from_reposerver.enabled is set (True or False)
        if configuration['client']['get_packages_conf_from_reposerver']['enabled'] not in [True, False]:
            raise LinupdateException('client.get_packages_conf_from_reposerver.enabled key must be set to true or false')

        # Check if client.get_repos_from_reposerver is set
        if 'get_repos_from_reposerver' not in configuration['client']:
            raise LinupdateException('client.get_repos_from_reposerver key not found in ' + self.config_file)

        # Check if client.get_repos_from_reposerver.enabled is set
        if 'enabled' not in configuration['client']['get_repos_from_reposerver']:
            raise LinupdateException('client.get_repos_from_reposerver.enabled key not found in ' + self.config_file)

        # Check if client.get_repos_from_reposerver.enabled is set (True or False)
        if configuration['client']['get_repos_from_reposerver']['enabled'] not in [True, False]:
            raise LinupdateException('client.get_repos_from_reposerver.enabled key must be set to true or false')

        # Check if client.get_repos_from_reposerver.remove_existing_repos is set
        if 'remove_existing_repos' not in configuration['client']['get_repos_from_reposerver']:
            raise LinupdateException('client.get_repos_from_reposerver.remove_existing_repos key not found in ' + self.config_file)

        # Check if client.get_repos_from_reposerver.remove_existing_repos is set (True or False)
        if configuration['client']['get_repos_from_reposerver']['remove_existing_repos'] not in [True, False]:
            raise LinupdateException('client.get_repos_from_reposerver.remove_existing_repos key must be set to true or false')

        # If client.verify_ssl is not set, default to True
        if 'verify_ssl' not in configuration['client']:
            configuration['client']['verify_ssl'] = True
            write_config = True

        # If client.nat is not set, default to a host not behind a NAT
        if not isinstance(configuration['client'].get('nat'), dict):
            configuration['client']['nat'] = {'enabled': False, 'public_ip': ''}
            write_config = True

        # If client.get_repos_from_reposerver.format is not set, then set it to legacy
        if 'format' not in configuration['client']['get_repos_from_reposerver']:
            configuration['client']['get_repos_from_reposerver']['format'] = 'legacy'
            write_config = True

        # Check if client.get_repos_from_reposerver.format is set to legacy or deb822
        if configuration['client']['get_repos_from_reposerver']['format'] not in ['standard', 'legacy', 'deb822']:
            raise LinupdateException('client.get_repos_from_reposerver.format key must be set to legacy or deb822')

        # If format is set to standard, overwrite it to legacy and write the config file
        if configuration['client']['get_repos_from_reposerver']['format'] == 'standard':
            configuration['client']['get_repos_from_reposerver']['format'] = 'legacy'
            write_config = True

        # Check if agent is set
        if 'agent' not in configuration:
            raise LinupdateException('agent key not found in ' + self.config_file)

        # Check if agent.enabled is set and is set (True or False)
        if 'enabled' not in configuration['agent']:
            raise LinupdateException('agent.enabled key not found in ' + self.config_file)

        # Check if agent.enabled is set and is set (True or False)
        if configuration['agent']['enabled'] not in [True, False]:
            raise LinupdateException('agent.enabled key must be set to true or false')

        # Check if agent.listen is set
        if 'listen' not in configuration['agent']:
            raise LinupdateException('agent.listen key not found in ' + self.config_file)

        # Check if agent.listen.enabled is set
        if 'enabled' not in configuration['agent']['listen']:
            raise LinupdateException('agent.listen.enabled key not found in ' + self.config_file)

        # Check if agent.listen.enabled is set (True or False)
        if configuration['agent']['listen']['enabled'] not in [True, False]:
            raise LinupdateException('agent.listen.enabled key must be set to true or false')

        # Write configuration file only when defaults were inserted
        if write_config:
            self.write_conf(configuration)


    @staticmethod
    def check_registration(api_key: Optional[str], ip: Optional[str]) -> None:
        """Raise an exception if the host cannot be registered with this API key and this IP (None if not specified)"""
        # Check that an API key has been specified
        if not api_key:
            raise LinupdateException('you must specify an API key from a Repomanager user account [--register --api-key <api-key>, or LINUPDATE_API_KEY environment variable]')

        # Check that the IP is valid
        if ip:
            try:
                ipaddress.ip_address(ip)
            except ValueError as e:
                raise LinupdateException('invalid IP address ' + ip) from e


    def register(self, api_key: Optional[str], ip: Optional[str]) -> None:
        """Register to reposerver"""
        # Get Reposerver URL
        url = self.get_url()

        # Check if URL is not null
        if url == '':
            raise LinupdateException('you must configure the target reposerver URL [--url <url>]')

        print(' Registering to ' + url + ':')

        # Check the API key and the IP
        self.check_registration(api_key, ip)

        # If no IP has been specified, then retrieve the public IP of the host
        if not ip:
            ip = self.retrieve_public_ip()

        # Register to server using API key and IP (POST)
        data = {
            'ip': ip,
            'hostname': self.app_config_controller.get_hostname()
        }

        try:
            results = self.http_request_controller.post_token(url + API_PATH + '/hosts', api_key, data)
        except Exception as e:
            if e is not None and str(e) != '':
                raise LinupdateException('Registering failed: ' + str(e)) from e

            raise LinupdateException('Registering failed') from e

        # If registration is successful, the server will return an Id and a token, set Id and token in configuration
        self.set_id(results['id'])
        self.set_token(results['token'])


    def unregister(self) -> None:
        """Unregister from reposerver"""
        # Get Reposerver URL
        url = self.get_url()

        # Check if URL is not null
        if url == '':
            raise LinupdateException('you must configure the target Reposerver URL [--url <url>]')

        print(' Unregistering from ' + Fore.GREEN + url + Style.RESET_ALL + ':')

        # Get Id and token from configuration
        auth_id = self.get_id()
        token = self.get_token()

        # Check if Id and token are not null
        if auth_id == '':
            raise LinupdateException('no auth Id found in configuration')

        if token == '':
            raise LinupdateException('no auth token found in configuration')

        try:
            # Unregister from server using Id and token (DELETE)
            self.http_request_controller.delete(url + API_PATH + '/hosts/me', auth_id, token)
        except Exception as e:
            if str(e) != '':
                raise LinupdateException('Unregistering failed: ' + str(e)) from e

            raise LinupdateException('Unregistering failed') from e

        # Forget the credentials, they are not valid anymore
        self.set_id('')
        self.set_token('')


    def set_get_packages_conf_from_reposerver(self, value: bool) -> None:
        """Enable or disable configuration update from reposerver"""
        # Get current configuration
        configuration = self.get_conf()

        # Set get_packages_conf_from_reposerver
        configuration['client']['get_packages_conf_from_reposerver']['enabled'] = value

        # Write config file
        self.write_conf(configuration)


    def get_get_packages_conf_from_reposerver(self) -> bool:
        """Return True if the configuration update from reposerver is enabled"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['client']['get_packages_conf_from_reposerver']['enabled']


    def set_get_repos_from_reposerver(self, value: bool) -> None:
        """Enable or disable repositories configuration update from reposerver"""
        # Get current configuration
        configuration = self.get_conf()

        # Set get_repos_from_reposerver
        configuration['client']['get_repos_from_reposerver']['enabled'] = value

        # Write config file
        self.write_conf(configuration)


    def get_get_repos_from_reposerver(self) -> bool:
        """Return True if the repositories configuration update from reposerver is enabled"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['client']['get_repos_from_reposerver']['enabled']


    def set_remove_existing_repos(self, value: bool) -> None:
        """Set remove existing repositories"""
        # Get current configuration
        configuration = self.get_conf()

        # Set remove_existing_repos
        configuration['client']['get_repos_from_reposerver']['remove_existing_repos'] = value

        # Write config file
        self.write_conf(configuration)


    def get_remove_existing_repos(self) -> bool:
        """Return True if the existing repositories are removed"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['client']['get_repos_from_reposerver']['remove_existing_repos']


    def get_source_repo_format(self) -> str:
        """Get current source repo format"""
        # Get current configuration
        configuration = self.get_conf()

        # Return format
        return configuration['client']['get_repos_from_reposerver']['format']


    @staticmethod
    def check_source_repo_format(repo_format: str) -> str:
        """Return the source repo format to set, raise an exception if it is not valid"""
        if repo_format not in ['legacy', 'deb822']:
            raise LinupdateException('source repo format must be set to "legacy" or "deb822"')

        return repo_format


    def set_source_repo_format(self, repo_format: str) -> None:
        """Set source repo format"""
        repo_format = self.check_source_repo_format(repo_format)

        # Get current configuration
        configuration = self.get_conf()

        # Set format
        configuration['client']['get_repos_from_reposerver']['format'] = repo_format

        # Write config file
        self.write_conf(configuration)


    def get_id(self) -> str:
        """Get authentication id"""
        # Get current configuration
        configuration = self.get_conf()

        # Return Id
        return configuration['client']['auth']['id']


    def set_id(self, auth_id: str) -> None:
        """Set authentication id"""
        # Get current configuration
        configuration = self.get_conf()

        # Set Id
        configuration['client']['auth']['id'] = auth_id

        # Write config file
        self.write_conf(configuration)


    def get_token(self) -> str:
        """Get authentication token"""
        # Get current configuration
        configuration = self.get_conf()

        # Return Token
        return configuration['client']['auth']['token']


    def set_token(self, token: str) -> None:
        """Set authentication token"""
        # Get current configuration
        configuration = self.get_conf()

        # Set Token
        configuration['client']['auth']['token'] = token

        # Write config file
        self.write_conf(configuration)


    def get_profile_packages_conf(self) -> None:
        """Get profile packages configuration (exclusions) from reposerver"""
        # Get current configuration
        configuration = self.get_conf()

        # Get reposerver URL
        url = self.get_url()

        # Get current profile, auth Id and token
        profile = self.app_config_controller.get_profile()
        auth_id = self.get_id()
        token = self.get_token()

        print(' ▪ Getting ' + Fore.YELLOW + profile + Style.RESET_ALL + ' profile packages configuration:', end=' ')

        # Check if getting profile packages configuration from reposerver is enabled
        if not configuration['client']['get_packages_conf_from_reposerver']['enabled']:
            print(Fore.YELLOW + 'Disabled' + Style.RESET_ALL)
            return

        # Check if profile is not empty
        if not profile:
            raise LinupdateException('no profile set. Please set a profile with --profile <profile> option')

        # Check if Id and token are not empty
        if not auth_id or not token:
            raise LinupdateException('no auth Id or token found in configuration')

        # Retrieve configuration from reposerver
        results = self.http_request_controller.get(url + API_PATH + '/profiles/' + quote(profile, safe=''), auth_id, token, 2)

        if not isinstance(results, dict):
            raise LinupdateException('unexpected profile configuration received from ' + url)

        # Packages to exclude (no matter the version, on major version) and services to reload or restart after an update:
        # each value set on the reposerver replaces the current one (empty value = none)
        setters = {
            'package_exclude': self.app_config_controller.set_exclusion,
            'package_exclude_major': self.app_config_controller.set_major_exclusion,
            'service_reload': self.app_config_controller.set_service_to_reload,
            'service_restart': self.app_config_controller.set_service_to_restart
        }

        for key, setter in setters.items():
            if results.get(key) is None:
                continue

            setter(results[key], replace=True)

        print('[' + Fore.GREEN + ' OK ' + Style.RESET_ALL + ']')


    def get_profile_repos(self) -> None:
        """Get profile repositories configuration from reposerver"""
        # Get current configuration
        configuration = self.get_conf()

        # Get reposerver URL
        url = self.get_url()

        # Get current profile, auth Id and token
        profile = self.app_config_controller.get_profile()
        env = self.app_config_controller.get_environment()
        auth_id = self.get_id()
        token = self.get_token()

        print(' ▪ Getting ' + Fore.YELLOW + profile + Style.RESET_ALL + ' profile repositories:', end=' ')

        # Check if getting profile packages configuration from reposerver is enabled
        if not configuration['client']['get_repos_from_reposerver']['enabled']:
            print(Fore.YELLOW + 'Disabled' + Style.RESET_ALL)
            return

        # Check if profile is not empty
        if not profile:
            raise LinupdateException('no profile set. Please set a profile with --profile <profile> option')

        # Check if environment is not empty
        if not env:
            raise LinupdateException('no environment set. Please set an environment with --env <environment> option')

        # Check if Id and token are not empty
        if not auth_id or not token:
            raise LinupdateException('no auth Id or token found in configuration')

        # Retrieve configuration from reposerver
        repos_url = url + API_PATH + '/profiles/' + quote(profile, safe='') + '/repositories'
        results = self.http_request_controller.get(repos_url, auth_id, token, 2)

        # Check if 'repos' key is present in results
        if not isinstance(results, dict) or 'repos' not in results:
            raise LinupdateException('repos key not found in results from ' + repos_url)

        # Remove current repositories files if enabled
        if configuration['client']['get_repos_from_reposerver']['remove_existing_repos']:
            try:
                # Debian
                if self.system_controller.get_os_family() == 'Debian':
                    # Clear /etc/apt/sources.list
                    with open('/etc/apt/sources.list', 'w', encoding='utf-8') as file:
                        file.write('')

                    # Delete all .list files in /etc/apt/sources.list.d/
                    for file in Path('/etc/apt/sources.list.d/').glob('*.list'):
                        file.unlink()

                    # Delete all .sources files in /etc/apt/sources.list.d/
                    for file in Path('/etc/apt/sources.list.d/').glob('*.sources'):
                        file.unlink()

                # Redhat
                if self.system_controller.get_os_family() == 'Redhat':
                    # Delete all files in /etc/yum.repos.d
                    for file in Path('/etc/yum.repos.d/').glob('*.repo'):
                        file.unlink()
            except Exception as e:
                raise LinupdateException('failed to remove existing repositories: ' + str(e)) from e

        # Quit if no results
        if not results['repos']:
            print(Fore.YELLOW + 'No repositories configured ' + Style.RESET_ALL)
            return

        # Download GPG key if the OS is Debian
        if self.system_controller.get_os_family() == 'Debian':
            # Check if 'reposerver' key is present in results
            if 'reposerver' not in results:
                raise LinupdateException('reposerver key not found in results from ' + repos_url)

            # Get GPG key URL from results
            gpgkey_url = results['reposerver']['gpgkey_url']

            # Check if /etc/apt/keyrings/ or /etc/apt/trusted.gpg.d/ exist, otherwise raise an exception
            if Path('/etc/apt/keyrings').is_dir():
                gpgkey_output_file = '/etc/apt/keyrings/' + results['reposerver']['hostname'] + '.asc'
            elif Path('/etc/apt/trusted.gpg.d').is_dir():
                gpgkey_output_file = '/etc/apt/trusted.gpg.d/' + results['reposerver']['hostname'] + '.asc'
            else:
                raise LinupdateException('neither /etc/apt/keyrings/ nor /etc/apt/trusted.gpg.d/ directories exist, cannot download GPG signing key from ' + gpgkey_url)

            # Try to download the GPG key
            try:
                self.http_request_controller.download(gpgkey_url, gpgkey_output_file, 5, 3)
            except Exception as e:
                raise LinupdateException('failed to download GPG key from ' + gpgkey_url) from e

            # Set file permissions to 644
            try:
                Path(gpgkey_output_file).chmod(0o644)
            except Exception as e:
                raise LinupdateException('failed to set permissions to 644 for GPG key file ' + gpgkey_output_file) from e

        # Otherwise, loop through the results and create the repo files
        for repo in results['repos']:
            # Depending on the OS family, the repo files are stored in different directories

            # Debian
            if self.system_controller.get_os_family() == 'Debian':
                # Build source repo file depending on the format

                # Legacy format
                if configuration['client']['get_repos_from_reposerver']['format'] == 'legacy':
                    repo_file = '/etc/apt/sources.list.d/' + repo['filename_prefix'] + repo['name'] + '.list'
                    content = 'deb [signed-by=' + gpgkey_output_file + '] ' + repo['url'] + ' ' + repo['distribution'] + ' ' + repo['component']

                # Deb822 format
                if configuration['client']['get_repos_from_reposerver']['format'] == 'deb822':
                    repo_file = '/etc/apt/sources.list.d/' + repo['filename_prefix'] + repo['name'] + '.sources'
                    content = 'Types: deb\n'
                    content += 'URIs: ' + repo['url'] + '\n'
                    content += 'Suites: ' + repo['distribution'] + '\n'
                    content += 'Components: ' + repo['component'] + '\n'
                    content += 'Description: ' + repo['description'] + '\n'
                    content += 'Enabled: yes\n'
                    content += 'Signed-By: ' + gpgkey_output_file + '\n'

            # Redhat
            if self.system_controller.get_os_family() == 'Redhat':
                repo_file = '/etc/yum.repos.d/' + repo['filename_prefix'] + repo['name'] + '.repo'
                content =  '[' + repo['filename_prefix'] + repo['name'] + '_' + env + ']\n'
                content += 'name=' + repo['name'] + ' repo on ' + results['reposerver']['hostname'] + '\n'
                content += 'baseurl=' + repo['url'] + '\n'
                content += 'enabled=1\n'
                content += 'gpgkey=' + results['reposerver']['gpgkey_url'] + '\n'
                content += 'gpgcheck=1'

            # Replace __ENV__ in URL with current environment on the fly
            content = content.replace('__ENV__', env)

            # Add content to the file

            # Debian
            # Allow to append content if the file already exists
            # Useful when a repository has multiple distributions or components
            if self.system_controller.get_os_family() == 'Debian':
                # If the file does not exist, create it with the content
                if not Path(repo_file).is_file():
                    with open(repo_file, 'w', encoding='utf-8') as file:
                        file.write(content + '\n')
                # If the file exists, check if the content is already in the file
                else:
                    with open(repo_file, 'r', encoding='utf-8') as file:
                        # If the content is not in the file, append it
                        if not content in file.read():
                            with open(repo_file, 'a', encoding='utf-8') as file:
                                file.write(content + '\n')

            # Redhat
            # Overwrite the file with the new content
            if self.system_controller.get_os_family() == 'Redhat':
                with open(repo_file, 'w', encoding='utf-8') as file:
                    file.write(content + '\n')

            # Set file permissions
            Path(repo_file).chmod(0o660)

        # Update package cache
        self.package_controller.update_cache()

        print('[' + Fore.GREEN + ' OK ' + Style.RESET_ALL + ']')


    def set_agent_enable(self, value: bool) -> None:
        """Enable or disable agent"""
        try:
            # Get current configuration
            configuration = self.get_conf()

            # Set agent enable
            configuration['agent']['enabled'] = value

            # Write config file
            self.write_conf(configuration)
        except Exception as e:
            raise LinupdateException('could not set agent enable to ' + str(value) + ': ' + str(e)) from e


    def get_agent_enable(self) -> bool:
        """Return True if the agent is enabled"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['agent']['enabled']


    def set_agent_listen(self, value: bool) -> None:
        """Enable or disable agent listening"""
        try:
            # Get current configuration
            configuration = self.get_conf()

            # Set agent listening enable
            configuration['agent']['listen']['enabled'] = value

            # Write config file
            self.write_conf(configuration)
        except Exception as e:
            raise LinupdateException('could not set agent listening enable to ' + str(value) + ': ' + str(e)) from e


    def get_agent_listen(self) -> bool:
        """Return True if the agent listening is enabled"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['agent']['listen']['enabled']


    def get_verify_ssl(self) -> bool:
        """Get verify_ssl for reposerver client"""
        configuration = self.get_conf()

        # Default to True if not present
        if 'verify_ssl' not in configuration['client']:
            return True

        return configuration['client']['verify_ssl']


    def set_verify_ssl(self, verify_ssl: bool) -> None:
        """Set verify_ssl for reposerver client"""
        configuration = self.get_conf()

        # Write in client section
        configuration['client']['verify_ssl'] = verify_ssl
        self.write_conf(configuration)

        # The next requests follow the new setting
        self.http_request_controller = HttpRequest(verify_ssl)


    def get_behind_nat(self) -> bool:
        """Return True if the host is declared as behind a NAT"""
        configuration = self.get_conf()

        # Default to False if not present
        if not isinstance(configuration['client'].get('nat'), dict) or 'enabled' not in configuration['client']['nat']:
            return False

        return configuration['client']['nat']['enabled']


    def set_behind_nat(self, value: bool) -> None:
        """Declare the host as behind a NAT or not"""
        configuration = self.get_conf()

        if 'nat' not in configuration['client'] or not isinstance(configuration['client']['nat'], dict):
            configuration['client']['nat'] = {'enabled': False, 'public_ip': ''}

        configuration['client']['nat']['enabled'] = value
        self.write_conf(configuration)


    def get_public_ip(self) -> str:
        """Return the public IP set for a host behind a NAT (empty: retrieved automatically)"""
        configuration = self.get_conf()

        if not isinstance(configuration['client'].get('nat'), dict) or not configuration['client']['nat'].get('public_ip'):
            return ''

        return configuration['client']['nat']['public_ip']


    @staticmethod
    def check_public_ip(ip: str) -> str:
        """Return the public IP to set, raise an exception if it is not valid. Empty or 'auto' to retrieve it automatically"""
        if ip in ('', 'auto'):
            return ''

        try:
            ipaddress.ip_address(ip)
        except ValueError as e:
            raise LinupdateException('invalid IP address ' + ip) from e

        return ip


    def set_public_ip(self, ip: str) -> None:
        """Set the public IP of a host behind a NAT, an empty value means it is retrieved automatically"""
        ip = self.check_public_ip(ip)

        configuration = self.get_conf()

        if 'nat' not in configuration['client'] or not isinstance(configuration['client']['nat'], dict):
            configuration['client']['nat'] = {'enabled': False, 'public_ip': ''}

        configuration['client']['nat']['public_ip'] = ip
        self.write_conf(configuration)


    def retrieve_public_ip(self) -> str:
        """Return the public IP of the host as seen from the Internet"""
        try:
            # Use another HttpRequest instance with SSL verification enabled to retrieve the public IP, even if the user has disabled SSL verification for the reposerver client
            http_request_controller = HttpRequest(True)
            ip = http_request_controller.get_text('https://api.ipify.org', 2).strip()
            del http_request_controller
        except Exception as e:
            raise LinupdateException('failed to retrieve public IP from https://api.ipify.org (resource might be temporarily unavailable): ' + str(e)) from e

        try:
            ipaddress.ip_address(ip)
        except ValueError as e:
            raise LinupdateException('invalid public IP address retrieved from https://api.ipify.org: ' + ip) from e

        return ip
