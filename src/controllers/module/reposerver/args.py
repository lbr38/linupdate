# coding: utf-8

"""Reposerver module arguments parsing and help."""

# Import libraries
import argparse
import os
from typing import List
from colorama import Fore, Style
from tabulate import tabulate

# Import classes
from src.controllers.exit import Exit
from src.controllers.module.reposerver.config import Config
from src.controllers.module.reposerver.status import Status
from src.controllers.args_exception import ArgsException
from src.controllers.setting import NOT_SET, BooleanSetting, JoinAction, Setting, Settings

class Args:
    """Parse reposerver module arguments."""
    def __init__(self) -> None:
        self.exit_controller   = Exit()
        self.config_controller = Config()

    def parse(self, module_args) -> None:
        """Parse arguments"""
        try:
            # Parse arguments
            parser = argparse.ArgumentParser(add_help=False)

            # Define valid arguments
            # Help
            parser.add_argument("--help", "-h", action="store_true", default=NOT_SET)
            # Reset configuration options
            parser.add_argument("--reset", action=JoinAction, nargs='?', default=NOT_SET)
            # URL
            parser.add_argument("--url", action="store", nargs='?', default=NOT_SET)
            # API key
            parser.add_argument("--api-key", action="store", nargs='?', default=None)
            # IP
            parser.add_argument("--ip", action="store", nargs='?', default=None)

            # Verify SSL certificates for HTTP requests
            parser.add_argument("--verify-ssl", action="store", nargs='?', default=NOT_SET)

            # Host behind a NAT and its public IP
            parser.add_argument("--behind-nat", action="store", nargs='?', default=NOT_SET)
            parser.add_argument("--public-ip", action="store", nargs='?', default=NOT_SET)

            # Enable or disable packages configuration update
            parser.add_argument("--get-packages-conf-from-reposerver", action="store", nargs='?', default=NOT_SET)
            # Enable or disable repos update
            parser.add_argument("--get-repos-from-reposerver", action="store", nargs='?', default=NOT_SET)
            # Enable or disable the removing of existing repos
            parser.add_argument("--remove-existing-repos", action="store", nargs='?', default=NOT_SET)
            # Source repo format
            parser.add_argument("--source-repo-format", action="store", nargs='?', default=NOT_SET)

            # Agent enable
            parser.add_argument("--agent-enable", action="store", nargs='?', default=NOT_SET)
            # Agent listen enable
            parser.add_argument("--agent-listen-enable", action="store", nargs='?', default=NOT_SET)

            # Register to reposerver
            parser.add_argument("--register", action="store_true", default=NOT_SET)
            # Unregister from server
            parser.add_argument("--unregister", action="store_true", default=NOT_SET)

            # Retrieve profile packages configuration from reposerver
            parser.add_argument("--get-profile-packages-conf", action="store_true", default=NOT_SET)
            # Retrieve profile repositories from reposerver
            parser.add_argument("--get-profile-repos", action="store_true", default=NOT_SET)

            # Send general info
            parser.add_argument("--send-general-info", action="store_true", default=NOT_SET)
            # Send packages status
            parser.add_argument("--send-packages-info", action="store_true", default=NOT_SET)
            # Send all info
            parser.add_argument("--send-all-info", action="store_true", default=NOT_SET)

            # If no arguments are passed, print help
            if not module_args:
                self.help()
                self.exit_controller.clean_exit()

            # Else, parse arguments
            args, remaining_args = parser.parse_known_args(module_args)

            # If there are remaining arguments, print help and raise an exception
            if remaining_args:
                self.help()
                raise ArgsException('Unknown argument(s): ' + str(remaining_args))

        # Catch exceptions
        # Either ArgsException or Exception, it will always raise an ArgsException to the main script, this to avoid sending an email when an argument error occurs
        except ArgsException as e:
            raise ArgsException(str(e)) from e
        except Exception as e:
            raise ArgsException(str(e)) from e

        try:
            #
            # If --help param has been set
            #
            if args.help is not NOT_SET:
                self.help()
                self.exit_controller.clean_exit()

            #
            # Check the values of all the options before changing anything
            #
            settings = Settings(self.get_settings(), args)

            # The API key can be passed in the environment: it is then not visible in the list of processes
            api_key = args.api_key or os.environ.get('LINUPDATE_API_KEY')

            if args.register is not NOT_SET:
                self.config_controller.check_registration(api_key, args.ip)

            #
            # Print, change or reset the configuration options, in the order needed by the requests sent to the reposerver
            #
            settings.apply('verify-ssl')

            #
            # If --unregister param has been set
            #
            if args.unregister is not NOT_SET:
                # Unregister from the reposerver, before changing its URL
                self.config_controller.unregister()

            settings.apply('url', 'behind-nat', 'public-ip', 'get-packages-conf-from-reposerver', 'get-repos-from-reposerver',
                           'remove-existing-repos', 'source-repo-format')

            #
            # If --register param has been set
            #
            if args.register is not NOT_SET:
                # Register to the URL with the API key and IP (None if not set)
                self.config_controller.register(api_key, args.ip)

            # Last ones: the agent stops with an error if the host is not registered
            settings.apply('agent-enable', 'agent-listen-enable')

            #
            # If --get-profile-packages-conf param has been set
            #
            if args.get_profile_packages_conf is not NOT_SET:
                # Get profile packages configuration
                self.config_controller.get_profile_packages_conf()

            #
            # If --get-profile-repos param has been set
            #
            if args.get_profile_repos is not NOT_SET:
                # Get profile repositories
                self.config_controller.get_profile_repos()

            #
            # If --send-general-info, --send-packages-info or --send-all-info param has been set
            #
            send_general_info  = args.send_general_info is not NOT_SET or args.send_all_info is not NOT_SET
            send_packages_info = args.send_packages_info is not NOT_SET or args.send_all_info is not NOT_SET

            if send_general_info or send_packages_info:
                status = Status()

                # Send general info
                if send_general_info:
                    status.send_general_info()

                # Send available packages status, installed packages status and full history
                if send_packages_info:
                    status.send_packages_info()

            self.exit_controller.clean_exit()

        # Catch exceptions
        # Either ArgsException or Exception, it will always raise an ArgsException to the main script, this to avoid sending an email when an argument error occurs
        except ArgsException as e:
            raise ArgsException(str(e)) from e
        except Exception as e:
            raise ArgsException(str(e)) from e

    def get_settings(self) -> List[Setting]:
        """Return the options changing the configuration. To add one, also declare and apply it in parse(), and add it in help() and in the bash completion"""
        config = self.config_controller

        return [
            BooleanSetting('verify-ssl', True, config.get_verify_ssl, config.set_verify_ssl,
                           'SSL certificate verification is currently {}', 'SSL certificate verification is now {}'),
            Setting('url', '', config.get_url, config.set_url,
                    ' Current reposerver URL: {}', ' Reposerver URL set to {}',
                    check=config.check_url, text=lambda url: url or 'none'),
            BooleanSetting('behind-nat', False, config.get_behind_nat, config.set_behind_nat,
                           ' Host is currently declared as {}', ' Host is now declared as {}',
                           states=(Fore.YELLOW + 'behind a NAT', Fore.GREEN + 'not behind a NAT')),
            Setting('public-ip', '', config.get_public_ip, config.set_public_ip,
                    ' Current public IP: {}', ' Public IP set to {}',
                    check=config.check_public_ip, text=lambda ip: ip or 'auto'),
            BooleanSetting('get-packages-conf-from-reposerver', True,
                           config.get_get_packages_conf_from_reposerver, config.set_get_packages_conf_from_reposerver,
                           ' Retrieving packages configuration from reposerver is currently {}', ' Retrieving packages configuration from reposerver is {}'),
            BooleanSetting('get-repos-from-reposerver', True,
                           config.get_get_repos_from_reposerver, config.set_get_repos_from_reposerver,
                           ' Retrieving repositories configuration from reposerver is currently {}', ' Retrieving repositories configuration from reposerver is {}'),
            BooleanSetting('remove-existing-repos', False, config.get_remove_existing_repos, config.set_remove_existing_repos,
                           ' Removing existing repositories is currently {}', ' Removing existing repositories is {}'),
            Setting('source-repo-format', 'legacy', config.get_source_repo_format, config.set_source_repo_format,
                    ' Current source repository format: {}', ' Source repository format set to {}',
                    check=config.check_source_repo_format),
            BooleanSetting('agent-enable', False, config.get_agent_enable, config.set_agent_enable,
                           ' Reposerver agent is currently {}', ' Reposerver agent {}'),
            BooleanSetting('agent-listen-enable', True, config.get_agent_listen, config.set_agent_listen,
                           ' Agent listening is currently {}', ' Agent listening {}'),
        ]


    def help(self) -> None:
        """Print help"""
        try:
            table = []
            options = [
                {
                    'args': [
                        '--help',
                        '-h'
                    ],
                    'description': 'Show reposerver module help',
                },
                {
                    'args': [
                        '--reset',
                    ],
                    'option': 'OPTION',
                    'description': 'Reset configuration options to their default value (names without dashes, separated by commas). Example: --reset public-ip,verify-ssl',
                },
                {
                    'title': 'Configuring reposerver'
                },
                {
                    'args': [
                        '--url',
                    ],
                    'option': 'URL',
                    'description': 'Specify target reposerver URL',
                },
                {
                    'args': [
                        '--api-key',
                    ],
                    'option': 'APIKEY',
                    'description': 'Specify API key to authenticate to the reposerver\nIt can also be set in the LINUPDATE_API_KEY environment variable, to keep it out of the list of processes',
                },
                {
                    'args': [
                        '--ip',
                    ],
                    'option': 'IP',
                    'description': 'Specify an alternative local IP address to use to authenticate to the reposerver (default: will use the public IP address)',
                },
                {
                    'args': [
                        '--register',
                    ],
                    'description': 'Register this host to the reposerver (API key required)'
                },
                {
                    'args': [
                        '--unregister',
                    ],
                    'description': 'Unregister this host from the reposerver'
                },
                {
                    'args': [
                        '--verify-ssl'
                    ],
                    'option': 'true|false',
                    'description': 'Enable or disable SSL certificate verification for requests to the reposerver (default: true)',
                },
                {
                    'args': [
                        '--behind-nat'
                    ],
                    'option': 'true|false',
                    'description': 'Declare this host as behind a NAT: its public IP is sent to the reposerver in addition to its local IP (default: false)',
                },
                {
                    'args': [
                        '--public-ip'
                    ],
                    'option': 'IP|auto',
                    'description': 'Public IP to send when the host is behind a NAT (default: auto, retrieved from https://api.ipify.org)',
                },
                {
                    'title': 'Configuring retrieval from reposerver (using configured profile)'
                },
                {
                    'args': [
                        '--get-packages-conf-from-reposerver',
                    ],
                    'option': 'true|false',
                    'description': 'If enabled, packages exclusions will be retrieved from the reposerver',
                },
                {
                    'args': [
                        '--get-repos-from-reposerver',
                    ],
                    'option': 'true|false',
                    'description': 'If enabled, repositories configuration will be retrieved from the reposerver',
                },
                {
                    'args': [
                        '--remove-existing-repos',
                    ],
                    'option': 'true|false',
                    'description': 'If enabled, existing repositories will be removed before adding the new ones',
                },
                {
                    'args': [
                        '--source-repo-format'
                    ],
                    'option': 'legacy, deb822',
                    'description': 'Specify the source repository format to use under /etc/apt/sources.list.d/ (for Debian based OS only) (default: legacy)',
                },
                {
                    'title': 'Retrieving data from reposerver'
                },
                {
                    'args': [
                        '--get-profile-packages-conf',
                    ],
                    'description': 'Get profile packages configuration from reposerver'
                },
                {
                    'args': [
                        '--get-profile-repos',
                    ],
                    'description': 'Get profile repositories from reposerver'
                },
                {
                    'title': 'Sending data to reposerver'
                },
                {
                    'args': [
                        '--send-general-info',
                    ],
                    'description': 'Send host\'s general informations (OS, version, kernel..) to the reposerver'
                },
                {
                    'args': [
                        '--send-packages-info',
                    ],
                    'description': 'Send this host\'s packages informations to the reposerver (available package updates, installed packages)'
                },
                {
                    'args': [
                        '--send-all-info',
                    ],
                    'description': 'Send all of the previous informations to the reposerver'
                },
                {
                    'args': [
                        '--agent-enable',
                    ],
                    'option': 'true|false',
                    'description': 'Enable reposerver module agent. This agent will regularly send informations about this host to reposerver (global informations, packages informations...)',
                },
                {
                    'args': [
                        '--agent-listen-enable',
                    ],
                    'option': 'true|false',
                    'description': 'Enable or disable agent listening for requests coming from the reposerver',
                }
            ]

            # Add options to table
            for option in options:
                # If option is a title, just print it
                if 'title' in option:
                    table.append(['', Style.BRIGHT + '\n' + option['title'] + '\n' + Style.RESET_ALL, ''])
                    continue

                # If option has multiple arguments, join them
                if len(option['args']) > 1:
                    args_str = ', '.join(option['args'])
                else:
                    args_str = option['args'][0]

                if 'option' in option:
                    args_str += Style.DIM + ' [' + option['option'] + ']' + Style.RESET_ALL

                table.append(['', args_str, option['description']])


            print(' Available options:', end='\n\n')

            # Print table
            print(tabulate(table, headers=["", "Name", "Description"], tablefmt="simple"), end='\n\n')

            print(' Usage: linupdate --mod-configure reposerver [OPTIONS]', end='\n\n')
            print(' Several options can be passed in the same command. Example: --url https://reposerver.example.com --api-key APIKEY --register', end='\n\n')
        # Catch exceptions
        # Either ArgsException or Exception, it will always raise an ArgsException to the main script, this to avoid sending an email when an argument error occurs
        except ArgsException as e:
            raise ArgsException('Printing help error: ' + str(e)) from e
        except Exception as e:
            raise ArgsException('Printing help error: ' + str(e)) from e
