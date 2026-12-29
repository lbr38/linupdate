# coding: utf-8

"""Main linupdate configuration (linupdate.yml and update.yml) management."""

# Import libraries
from pathlib import Path
import re
import shutil
from typing import Any
import yaml
from colorama import Style

# Import classes
from src.controllers.yaml import Yaml
from src.controllers.system import System
from src.controllers.linupdate_exception import LinupdateException

# Hostname: dot separated labels of letters, digits, '-' and '_' ('-' neither first nor last), 253 characters max
HOSTNAME_LABEL = r'[A-Za-z0-9_]([A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?'
HOSTNAME_REGEX = re.compile(r'^' + HOSTNAME_LABEL + r'(\.' + HOSTNAME_LABEL + r')*$')

# Settings of the modules that must not be printed
SECRETS = ['token']

class Config:
    """Read, check and write the main linupdate configuration."""
    def __init__(self) -> None:
        self.config_file = '/etc/linupdate/linupdate.yml'
        self.update_file = '/etc/linupdate/update.yml'

        # Generate config files if not exist
        self.generate_conf()

        # Check if config files are valid and contain the required parameters
        self.check_conf()

    def get_conf(self) -> dict:
        """Return linupdate configuration from config file"""
        configurations = {}

        # Open YAML config files and read their content
        for section, file_path in [('main', self.config_file), ('update', self.update_file)]:
            with open(file_path, encoding='utf-8') as stream:
                try:
                    # Read YAML and store configuration
                    configurations[section] = yaml.safe_load(stream)

                    # Check if the configuration is empty, if so, raise an exception
                    if configurations[section] is None:
                        raise LinupdateException('configuration file ' + file_path + ' is empty')

                except yaml.YAMLError as e:
                    raise LinupdateException(str(e)) from e

        # Merge and return both configurations
        configuration = {**configurations['main'], **configurations['update']}

        return configuration


    def check_conf(self) -> None:
        """Check if the config file exists and if it contains the required parameters"""
        try:
            write_config = False

            # Check if main config file exists
            if not Path(self.config_file).is_file():
                raise LinupdateException('configuration file ' + self.config_file + ' is missing')

            # Check if update config file exists
            if not Path(self.update_file).is_file():
                raise LinupdateException('configuration file ' + self.update_file + ' is missing')

            # Retrieve configuration
            configuration = self.get_conf()

            # Check if main is set
            if 'main' not in configuration:
                raise LinupdateException('main key is missing in ' + self.config_file)

            # Check if main.profile is set
            if 'profile' not in configuration['main']:
                raise LinupdateException('main.profile key is missing in ' + self.config_file)

            # Check if main.profile is not empty (no value or empty string)
            if not configuration['main']['profile']:
                raise LinupdateException('main.profile key is empty in ' + self.config_file)

            # Check if main.environment is set
            if 'environment' not in configuration['main']:
                raise LinupdateException('main.environment key is missing in ' + self.config_file)

            # Check if main.environment is not empty (no value or empty string)
            if not configuration['main']['environment']:
                raise LinupdateException('main.environment key is empty in ' + self.config_file)

            # Check if main.mail is set
            if 'mail' not in configuration['main']:
                raise LinupdateException('main.mail key is missing in ' + self.config_file)

            # Check if main.mail.enabled is set
            if 'enabled' not in configuration['main']['mail']:
                raise LinupdateException('main.mail.enabled key is missing in ' + self.config_file)

            # Check if main.mail.enabled is set to True or False
            if configuration['main']['mail']['enabled'] not in [True, False]:
                raise LinupdateException('main.mail.enabled key must be set to true or false in ' + self.config_file)

            # Check if main.mail.recipient is set
            if 'recipient' not in configuration['main']['mail']:
                raise LinupdateException('main.mail.recipient key is missing in ' + self.config_file)

            # If main.mail.smtp_host is not set, default to 'localhost'
            if 'smtp_host' not in configuration['main']['mail']:
                configuration['main']['mail']['smtp_host'] = 'localhost'
                write_config = True

            # If main.mail.smtp_port is not set, default to 25
            if 'smtp_port' not in configuration['main']['mail']:
                configuration['main']['mail']['smtp_port'] = 25
                write_config = True

            # If main.log_retention_days is not set, default to 180 days (~6 months)
            if 'log_retention_days' not in configuration['main']:
                configuration['main']['log_retention_days'] = 180
                write_config = True

            # If main.hostname is not set, default to '' (auto-detected)
            if 'hostname' not in configuration['main']:
                configuration['main']['hostname'] = ''
                write_config = True

            # Check if main.hostname is valid
            if configuration['main']['hostname'] and not self.is_valid_hostname(configuration['main']['hostname']):
                raise LinupdateException('main.hostname key is not a valid hostname in ' + self.config_file)

            # Check if modules is set
            if 'modules' not in configuration:
                raise LinupdateException('modules key is missing in ' + self.config_file)

            # Check if modules.enabled is set
            if 'enabled' not in configuration['modules']:
                raise LinupdateException('modules.enabled key is missing in ' + self.config_file)

            # Check if update is set
            if 'update' not in configuration:
                raise LinupdateException('update key is missing in ' + self.config_file)

            # Check if update.exit_on_package_update_error is set
            if 'exit_on_package_update_error' not in configuration['update']:
                raise LinupdateException('update.exit_on_package_update_error key is missing in ' + self.config_file)

            # Check if update.exit_on_package_update_error is set to True or False
            if configuration['update']['exit_on_package_update_error'] not in [True, False]:
                raise LinupdateException('update.exit_on_package_update_error key must be set to true or false in ' + self.config_file)

            # Check if update.packages is set
            if 'packages' not in configuration['update']:
                raise LinupdateException('update.packages key is missing in ' + self.config_file)

            # Check if update.packages.exclude section is set
            if 'exclude' not in configuration['update']['packages']:
                raise LinupdateException('update.packages.exclude key is missing in ' + self.config_file)

            # Check if update.packages.exclude.always is set
            if 'always' not in configuration['update']['packages']['exclude']:
                raise LinupdateException('update.packages.exclude.always key is missing in ' + self.config_file)

            # Check if update.packages.exclude.on_major_update is set
            if 'on_major_update' not in configuration['update']['packages']['exclude']:
                raise LinupdateException('update.packages.exclude.on_major_update key is missing in ' + self.config_file)

            # Check if post_update is set
            if 'post_update' not in configuration:
                raise LinupdateException('post_update key is missing in ' + self.update_file)

            # Check if post_update.services section is set
            if 'services' not in configuration['post_update']:
                raise LinupdateException('post_update.services key is missing in ' + self.update_file)

            # If post_update.services.reload is not set, set it to empty list
            if 'reload' not in configuration['post_update']['services']:
                configuration['post_update']['services']['reload'] = []
                write_config = True

            # If post_update.services.restart is not set, set it to empty list
            if 'restart' not in configuration['post_update']['services']:
                configuration['post_update']['services']['restart'] = []
                write_config = True

        except Exception as e:
            raise LinupdateException('Fatal configuration file error: ' + str(e)) from e

        # Re-write configuration only when defaults were inserted
        if write_config:
            self.write_conf(configuration)


    def generate_conf(self) -> None:
        """Generate config files if not exist"""
        config_files = [
            (self.config_file, '/opt/linupdate/templates/linupdate.template.yml'),
            (self.update_file, '/opt/linupdate/templates/update.template.yml')
        ]

        for file_path, template_path in config_files:
            file = Path(file_path)

            # Generate configuration if missing or empty
            if not file.is_file() or file.stat().st_size == 0:
                try:
                    shutil.copy2(template_path, file_path)
                except Exception as e:
                    raise LinupdateException('Could not generate configuration file ' + file_path + ': ' + str(e)) from e


    def write_conf(self, configuration) -> None:
        """Write linupdate configuration to config file"""
        # Use custom Yaml class to keep the order of the keys
        my_yaml = Yaml()

        main_config = {
            'main': {
                **configuration['main']
            },
            'modules': {
                **configuration['modules']
            }
        }

        update_config = {
            'update': {
                **configuration['update']
            },
            'post_update': {
                **configuration['post_update']
            }
        }

        # Write to main config file
        try:
            # TODO: When OS based on RHEL8 will not be used anymore, use 'sort_keys=False' to keep the order of the keys when writing the file
            # e.g. yaml.dump(main_config, file, default_flow_style=False, sort_keys=False)
            # But for now use the custom Yaml class to keep the order of the keys, and dict(main_config) to convert it back to a dict, because python3-yaml on RHEL8 does not support sort_keys=False
            my_yaml.write(main_config, self.config_file)
        except Exception as e:
            raise LinupdateException('Could not write configuration file ' + self.config_file + ': ' + str(e)) from e

        # Write to update config file
        try:
            my_yaml.write(update_config, self.update_file)
        except Exception as e:
            raise LinupdateException('Could not write configuration file ' + self.update_file + ': ' + str(e)) from e


    def mask_secrets(self, configuration: Any) -> Any:
        """Return the configuration with its secrets masked (an empty one is left as it is, to show that it is not set)"""
        if not isinstance(configuration, dict):
            return configuration

        return {
            key: '********' if key in SECRETS and value else self.mask_secrets(value)
            for key, value in configuration.items()
        }


    def show_config(self) -> None:
        """Print linupdate configuration to console (yaml format), without the secrets as the output is also saved in the logs"""
        try:
            # Open main YAML config file:
            with open(self.config_file, encoding='utf-8') as stream:
                try:
                    # Read YAML and return configuration
                    main = yaml.safe_load(stream)

                except yaml.YAMLError as e:
                    raise LinupdateException(str(e)) from e

            # Open update YAML config file:
            with open(self.update_file, encoding='utf-8') as stream:
                try:
                    # Read YAML and return configuration
                    update = yaml.safe_load(stream)

                except yaml.YAMLError as e:
                    raise LinupdateException(str(e)) from e

            print(Style.BRIGHT + 'Global configuration: ' + Style.RESET_ALL, end='\n\n')

            try:
                print(yaml.dump(main, default_flow_style=False, sort_keys=False))
            except TypeError:
                print(yaml.dump(main, default_flow_style=False))

            print(Style.BRIGHT + 'Update configuration: ' + Style.RESET_ALL, end='\n\n')

            try:
                print(yaml.dump(update, default_flow_style=False, sort_keys=False))
            except TypeError:
                print(yaml.dump(update, default_flow_style=False))

            # If there are modules config files, print them
            if 'modules' in main:
                if 'enabled' in main['modules']:
                    for module in main['modules']['enabled']:
                        try:
                            print(Style.BRIGHT + 'Module ' + module + ' configuration: ' + Style.RESET_ALL, end='\n\n')

                            with open('/etc/linupdate/modules/' + module + '.yml', encoding='utf-8') as stream:
                                try:
                                    module_conf = self.mask_secrets(yaml.safe_load(stream))

                                except yaml.YAMLError as e:
                                    raise LinupdateException(str(e)) from e

                            try:
                                print(yaml.dump(module_conf, default_flow_style=False, sort_keys=False))
                            except TypeError:
                                print(yaml.dump(module_conf, default_flow_style=False))

                        except FileNotFoundError:
                            print('No configuration file found for module ' + module)

        except Exception as e:
            raise LinupdateException('Could not show configuration: ' + str(e)) from e


    def get_profile(self) -> str:
        """Return linupdate profile from config file"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['main']['profile']


    def set_profile(self, profile) -> None:
        """Set linupdate profile in config file"""
        # Get current configuration
        configuration = self.get_conf()

        # Set profile
        configuration['main']['profile'] = profile

        # Write config file
        self.write_conf(configuration)


    def get_environment(self) -> str:
        """Return linupdate environment from config file"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['main']['environment']


    def set_environment(self, environment) -> None:
        """Set linupdate environment in config file"""
        # Get current configuration
        configuration = self.get_conf()

        # Set environment
        configuration['main']['environment'] = environment

        # Write config file
        self.write_conf(configuration)


    def set_mail_enable(self, enabled: bool) -> None:
        """Enable or disable mail alert"""
        # Get current configuration
        configuration = self.get_conf()

        # Set environment
        configuration['main']['mail']['enabled'] = enabled

        # Write config file
        self.write_conf(configuration)


    def get_mail_enabled(self) -> bool:
        """Get mail alert status"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['main']['mail']['enabled']


    @staticmethod
    def update_list(current: list, items: str, replace: bool) -> list:
        """Return a list with the comma separated items added to it, or only these items if replace is True

        The spaces around the items, the empty items and the duplicates are ignored. 'None' clears the list (former syntax of --reset),
        the items following it are then added
        """
        updated = [] if replace else list(current or [])

        for item in items.split(','):
            item = item.strip()

            if item == 'None':
                updated = []
            elif item and item not in updated:
                updated.append(item)

        return updated


    def set_mail_recipient(self, recipient: str = 'None', replace: bool = False) -> None:
        """Add mail recipient(s) to the current ones, or replace them"""
        # Get current configuration
        configuration = self.get_conf()

        # Set recipients
        configuration['main']['mail']['recipient'] = self.update_list(configuration['main']['mail']['recipient'], recipient, replace)

        # Write config file
        self.write_conf(configuration)


    def get_mail_recipient(self) -> list:
        """Get mail recipient(s)"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['main']['mail']['recipient']


    def set_mail_smtp_host(self, smtp_host: str) -> None:
        """Set mail smtp host"""
        # Get current configuration
        configuration = self.get_conf()

        # Set smtp host
        configuration['main']['mail']['smtp_host'] = smtp_host

        # Write config file
        self.write_conf(configuration)


    def get_mail_smtp_host(self) -> str:
        """Get mail smtp host"""
        smtp_host = 'localhost'

        # Get current configuration
        configuration = self.get_conf()

        # Get smtp host, if any, otherwise use localhost
        if 'smtp_host' in configuration['main']['mail']:
            smtp_host = configuration['main']['mail']['smtp_host']

        return smtp_host


    @staticmethod
    def check_mail_smtp_port(smtp_port) -> int:
        """Return the mail smtp port to set, raise an exception if it is not valid"""
        try:
            port = int(smtp_port)
        except (TypeError, ValueError) as e:
            raise LinupdateException('port must be an integer') from e

        if not 1 <= port <= 65535:
            raise LinupdateException('port must be between 1 and 65535')

        return port


    def set_mail_smtp_port(self, smtp_port: int) -> None:
        """Set mail smtp host port"""
        smtp_port = self.check_mail_smtp_port(smtp_port)

        # Get current configuration
        configuration = self.get_conf()

        # Set smtp port
        configuration['main']['mail']['smtp_port'] = smtp_port

        # Write config file
        self.write_conf(configuration)


    def get_mail_smtp_port(self) -> int:
        """Get mail smtp host port"""
        smtp_port = 25

        # Get current configuration
        configuration = self.get_conf()

        # Get smtp port, if any, otherwise use 25
        if 'smtp_port' in configuration['main']['mail']:
            smtp_port = configuration['main']['mail']['smtp_port']

        return smtp_port


    def set_exit_on_package_update_error(self, exit_on_package_update_error: bool) -> None:
        """Set exit on package update error"""
        # Get current configuration
        configuration = self.get_conf()

        # Set exit on package update error
        configuration['update']['exit_on_package_update_error'] = exit_on_package_update_error

        # Write config file
        self.write_conf(configuration)


    def get_exit_on_package_update_error(self) -> bool:
        """Get exit on package update error"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['update']['exit_on_package_update_error']


    def get_exclusion(self) -> list:
        """Return linupdate packages exclude list from config file"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['update']['packages']['exclude']['always']


    def set_exclusion(self, exclude: str = 'None', replace: bool = False) -> None:
        """Add packages to the linupdate exclude list in config file, or replace the list"""
        # Get current configuration
        configuration = self.get_conf()

        # Set exclusions
        exclusions = configuration['update']['packages']['exclude']
        exclusions['always'] = self.update_list(exclusions['always'], exclude, replace)

        # Write config file
        self.write_conf(configuration)


    def get_major_exclusion(self) -> list:
        """Return linupdate packages exclude list on major update from config file"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['update']['packages']['exclude']['on_major_update']


    def set_major_exclusion(self, exclude: str = 'None', replace: bool = False) -> None:
        """Add packages to the linupdate exclude list on major update in config file, or replace the list"""
        # Get current configuration
        configuration = self.get_conf()

        # Set exclusions
        exclusions = configuration['update']['packages']['exclude']
        exclusions['on_major_update'] = self.update_list(exclusions['on_major_update'], exclude, replace)

        # Write config file
        self.write_conf(configuration)


    def get_service_to_reload(self) -> list:
        """Get services to reload"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['post_update']['services']['reload']


    def set_service_to_reload(self, services: str = 'None', replace: bool = False) -> None:
        """Add services to reload to the current ones, or replace them"""
        # Get current configuration
        configuration = self.get_conf()

        # Set services
        current = configuration['post_update']['services']
        current['reload'] = self.update_list(current['reload'], services, replace)

        # Write config file
        self.write_conf(configuration)


    def get_service_to_restart(self) -> list:
        """Get services to restart"""
        # Get current configuration
        configuration = self.get_conf()

        return configuration['post_update']['services']['restart']


    def set_service_to_restart(self, services: str = 'None', replace: bool = False) -> None:
        """Add services to restart to the current ones, or replace them"""
        # Get current configuration
        configuration = self.get_conf()

        # Set services
        current = configuration['post_update']['services']
        current['restart'] = self.update_list(current['restart'], services, replace)

        # Write config file
        self.write_conf(configuration)


    def append_module(self, module) -> None:
        """Append a module to the enabled list"""
        # Get current configuration
        configuration = self.get_conf()

        # Add module to enabled list
        configuration['modules']['enabled'].append(module)

        # Write config file
        self.write_conf(configuration)


    def remove_module(self, module) -> None:
        """Remove a module from the enabled list"""
        # Get current configuration
        configuration = self.get_conf()

        # Remove module from enabled list
        configuration['modules']['enabled'].remove(module)

        # Write config file
        self.write_conf(configuration)


    def get_log_retention_days(self) -> int:
        """Get log retention days from config file"""
        # Get current configuration
        configuration = self.get_conf()

        return int(configuration['main']['log_retention_days'])


    @staticmethod
    def check_log_retention_days(days) -> int:
        """Return the log retention days to set, raise an exception if they are not valid"""
        try:
            days_int = int(days)
        except Exception as e:
            raise LinupdateException('log_retention_days must be an integer') from e

        if days_int < 0:
            raise LinupdateException('log_retention_days must be >= 0')

        return days_int


    def set_log_retention_days(self, days: int) -> None:
        """Set log retention days in config file"""
        days = self.check_log_retention_days(days)

        configuration = self.get_conf()

        configuration['main']['log_retention_days'] = days

        # Write config file
        self.write_conf(configuration)


    def is_valid_hostname(self, hostname) -> bool:
        """Return true if hostname is a valid hostname or FQDN"""
        return isinstance(hostname, str) and len(hostname) <= 253 and HOSTNAME_REGEX.match(hostname) is not None


    def get_hostname(self) -> str:
        """Return the hostname identifying this host (reposerver, mail, logs): main.hostname if set, else the detected FQDN"""
        # Get current configuration
        configuration = self.get_conf()

        hostname = configuration['main'].get('hostname')

        if hostname:
            return str(hostname)

        return System().get_fqdn()


    def check_hostname(self, hostname: str) -> str:
        """Return the hostname to set, raise an exception if it is not valid. Empty or 'None' (former syntax of --reset) to auto-detect it"""
        if hostname == 'None':
            return ''

        if hostname and not self.is_valid_hostname(hostname):
            raise LinupdateException('invalid hostname ' + str(hostname))

        return hostname


    def set_hostname(self, hostname: str) -> None:
        """Set hostname in config file, empty to auto-detect it"""
        hostname = self.check_hostname(hostname)

        configuration = self.get_conf()

        configuration['main']['hostname'] = hostname

        # Write config file
        self.write_conf(configuration)
