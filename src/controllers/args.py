# coding: utf-8

"""linupdate command line arguments parsing and help."""

# Import libraries
import argparse
import re
import sys
from typing import List, Optional, Tuple
from tabulate import tabulate
from colorama import Fore, Style

# Import classes
from src.controllers.app.app import App
from src.controllers.app.config import Config
from src.controllers.module.module import Module
from src.controllers.exit import Exit
from src.controllers.args_exception import ArgsException
from src.controllers.app.service import Service as AppService
from src.controllers.setting import NOT_SET, BooleanSetting, JoinAction, ListSetting, Setting, Settings, boolean

# Options followed by the name of a module and its arguments
MODULE_OPTIONS = ('--mod-configure', '-mc', '--mod-exec', '-me')

# Options accepted in any command, even after the arguments of a module
COMMON_OPTIONS = ('--debug', '--assume-yes', '-y')

# Options of an update: all the other ones print or change the configuration, then linupdate exits without updating anything
UPDATE_OPTIONS = ('update', 'dist_upgrade', 'dry_run', 'keep_oldconf', 'clear_cache', 'check_updates', 'ignore_exclusions', 'reboot')

# Valid arguments starting with a single dash: options without value can be grouped, an option taking a value comes last and is separated
# from it (e.g. -yu nginx). Otherwise argparse would read -profile as '-p rofile' and -yes as '-y -e s', and change the configuration
SHORT_OPTIONS_REGEX = re.compile(r'-([hvy]*[hvypeu]|[peu]=.*|sc|du|cc|cu|ie)', re.DOTALL)

class Args:
    """Parse linupdate command line arguments."""
    def parse(self) -> None:
        """Parse arguments"""
        # Default values
        Args.assume_yes = False
        Args.check_updates = False
        Args.ignore_exclusions = False
        Args.packages_to_update = []
        Args.dist_upgrade = False
        Args.keep_oldconf = True
        Args.clear_cache = False
        Args.dry_run = False
        Args.reboot = False
        Args.debug = False

        my_app       = App()
        my_app_config = Config()
        my_module    = Module()
        my_exit      = Exit()

        try:
            # Parse arguments
            parser = argparse.ArgumentParser(add_help=False)

            # Define valid arguments
            # Help
            parser.add_argument("--help", "-h", action="store_true", default=NOT_SET)
            # Version
            parser.add_argument("--version", "-v", action="store_true", default=NOT_SET)
            # Debug
            parser.add_argument("--debug", action="store_true", default=NOT_SET)
            # Show raw config
            parser.add_argument("--show-config", "-sc", action="store_true", default=NOT_SET)
            # Reset configuration options
            parser.add_argument("--reset", action=JoinAction, nargs='?', default=NOT_SET)

            # Profile
            parser.add_argument("--profile", "-p", action="store", nargs='?', default=NOT_SET)
            # Environment
            parser.add_argument("--env", "-e", action="store", nargs='?', default=NOT_SET)
            # Mail alert enable
            parser.add_argument("--mail-enable", action="store", nargs='?', default=NOT_SET)
            # Set mail recipient
            parser.add_argument("--mail-recipient", action=JoinAction, nargs='?', default=NOT_SET)
            # Set mail smtp host
            parser.add_argument("--mail-smtp-host", action="store", nargs='?', default=NOT_SET)
            # Set mail smtp port
            parser.add_argument("--mail-smtp-port", action="store", nargs='?', default=NOT_SET)
            # Log retention period (days)
            parser.add_argument("--log-retention-days", action="store", nargs='?', default=NOT_SET)
            # Hostname
            parser.add_argument("--hostname", action="store", nargs='?', default=NOT_SET)

            # Packages to update list
            parser.add_argument("--update", "-u", action=JoinAction, nargs='?', default=NOT_SET)
            # Dist upgrade
            parser.add_argument("--dist-upgrade", "-du", action="store_true", default=NOT_SET)
            # Dry run
            parser.add_argument("--dry-run", action="store_true", default=NOT_SET)
            # Keep oldconf
            parser.add_argument("--keep-oldconf", action="store", nargs='?', const='true', default=NOT_SET)
            # Clear cache
            parser.add_argument("--clear-cache", "-cc", action="store_true", default=NOT_SET)
            # Force / assume-yes
            parser.add_argument("--assume-yes", "-y", action="store_true", default=NOT_SET)
            # Check updates
            parser.add_argument("--check-updates", "-cu", action="store_true", default=NOT_SET)
            # Ignore exclude
            parser.add_argument("--ignore-exclusions", "-ie", action="store_true", default=NOT_SET)
            # Exit on package update error
            parser.add_argument("--exit-on-package-update-error", action="store", nargs='?', default=NOT_SET)
            # Reboot
            parser.add_argument("--reboot", action="store_true", default=NOT_SET)

            # Exclude
            parser.add_argument("--exclude", action=JoinAction, nargs='?', default=NOT_SET)
            # Exclude on major update
            parser.add_argument("--exclude-major", action=JoinAction, nargs='?', default=NOT_SET)
            # Get services to reload after package update
            parser.add_argument("--service-reload", action=JoinAction, nargs='?', default=NOT_SET)
            # Services to restart after package update
            parser.add_argument("--service-restart", action=JoinAction, nargs='?', default=NOT_SET)

            # List modules
            parser.add_argument("--mod-list", action="store_true", default=NOT_SET)
            # Module enable
            parser.add_argument("--mod-enable", action=JoinAction, nargs='?', default=NOT_SET)
            # Module disable
            parser.add_argument("--mod-disable", action=JoinAction, nargs='?', default=NOT_SET)

            # Service tuning
            parser.add_argument("--cpu-priority", action="store", nargs='?', default=NOT_SET)
            parser.add_argument("--memory-limit", action="store", nargs='?', default=NOT_SET)
            parser.add_argument("--oom-score", action="store", nargs='?', default=NOT_SET)

            # Separate the arguments of linupdate from the ones of the module
            arguments, mod_name, mod_args = self.split_module_arguments(sys.argv[1:])

            # Check if module exists
            if mod_name and not my_module.exists(mod_name):
                raise ArgsException('Module ' + mod_name + ' does not exist')

            # If there are invalid short options, print help and raise an exception
            invalid_args = [arg for arg in arguments if re.match(r'-[^-\d.]', arg) and not SHORT_OPTIONS_REGEX.fullmatch(arg)]

            if invalid_args:
                self.help()
                raise ArgsException('Unknown argument(s): ' + str(invalid_args) + '. The value of a short option must be separated from it (e.g. -p web)')

            # Parse arguments
            args, remaining_args = parser.parse_known_args(arguments)

            # If there are remaining arguments, print help and raise an exception
            if remaining_args:
                self.help()
                raise ArgsException('Unknown argument(s): ' + str(remaining_args))

        # Catch exceptions
        # Either ArgsException or Exception, it will always raise an ArgsException to the main script, this to avoid sending an email when an argument error occurs
        except (ArgsException, Exception) as e:
            raise ArgsException(str(e)) from e

        try:
            #
            # If --help param has been set
            #
            if args.help is not NOT_SET:
                if args.help:
                    self.help()
                    my_exit.clean_exit()

            #
            # If --version param has been set
            #
            if args.version is not NOT_SET:
                if args.version:
                    print('Current version: ' + Fore.GREEN + my_app.get_version() + Style.RESET_ALL, end='\n\n')
                    my_exit.clean_exit()

            #
            # If --debug param has been set
            #
            if args.debug is not NOT_SET:
                if args.debug:
                    Args.debug = True

            # Check that the options passed can be used together
            configuration = self.check_compatibility(args, mod_name)

            #
            # If --mod-configure or --mod-exec param has been set
            #
            if mod_name:
                # Pass the arguments to the module
                try:
                    my_module.configure(mod_name, mod_args)
                    my_exit.clean_exit()
                except Exception as e:
                    if str(e):
                        raise ArgsException('Could not configure ' + mod_name + ' module: ' + str(e)) from e

                    raise ArgsException('Could not configure ' + mod_name + ' module') from e

            #
            # Check the values of all the configuration options before changing anything
            #
            settings = Settings(self.get_settings(my_app_config), args)

            for modules, action in [(args.mod_enable, 'enable'), (args.mod_disable, 'disable')]:
                if modules is NOT_SET:
                    continue

                if not modules:
                    raise ArgsException('Module name is required')

                try:
                    my_module.get_names(modules)
                except Exception as e:
                    raise ArgsException('Could not ' + action + ' module: ' + str(e)) from e

            #
            # Print, change or reset the configuration options
            #
            changed = settings.apply()

            if 'exclude' in changed or 'exclude-major' in changed:
                self.warn_exclusions_replaced_by_reposerver(my_app_config)

            #
            # If --update param has been set
            #
            if args.update is not NOT_SET:
                Args.packages_to_update = [{'name': package.strip()} for package in (args.update or '').split(',') if package.strip()]

                # An empty list would update all the packages
                if not Args.packages_to_update:
                    raise ArgsException('Package(s) name must be specified when using --update')

            #
            # If --dry-run param has been set
            #
            if args.dry_run is not NOT_SET:
                Args.dry_run = True

            #
            # If --ignore-exclusions param has been set
            #
            if args.ignore_exclusions is not NOT_SET:
                Args.ignore_exclusions = True

            #
            # If --check-updates param has been set
            #
            if args.check_updates is not NOT_SET:
                Args.check_updates = True

            #
            # If --dist-upgrade param has been set
            #
            if args.dist_upgrade is not NOT_SET:
                Args.dist_upgrade = True

            #
            # If --keep-oldconf param has been set
            #
            if args.keep_oldconf is not NOT_SET:
                Args.keep_oldconf = boolean('--keep-oldconf', args.keep_oldconf)

            #
            # If --clear-cache param has been set
            #
            if args.clear_cache is not NOT_SET:
                Args.clear_cache = True

            #
            # If --assume-yes param has been set
            #
            if args.assume_yes is not NOT_SET:
                Args.assume_yes = True

            #
            # If --reboot param has been set, set reboot to True
            #
            if args.reboot is not NOT_SET:
                Args.reboot = True

            #
            # If --mod-enable param has been set
            #
            if args.mod_enable is not NOT_SET:
                try:
                    my_module.enable(args.mod_enable)
                except Exception as e:
                    raise ArgsException('Could not enable module: ' + str(e)) from e

            #
            # If --mod-disable param has been set
            #
            if args.mod_disable is not NOT_SET:
                try:
                    my_module.disable(args.mod_disable)
                except Exception as e:
                    raise ArgsException('Could not disable module: ' + str(e)) from e

            #
            # If --mod-list param has been set
            #
            if args.mod_list is not NOT_SET:
                my_module.list()

            #
            # If --show-config param has been set
            #
            if args.show_config is not NOT_SET:
                my_app_config.show_config()

            # The configuration has been printed or changed: exit, nothing must be updated
            if configuration:
                my_exit.clean_exit()

        # Catch exceptions
        # Either ArgsException or Exception, it will always raise an ArgsException to the main script, this to avoid sending an email when an argument error occurs
        except (ArgsException, Exception) as e:
            raise ArgsException(str(e)) from e


    @staticmethod
    def split_module_arguments(arguments: List[str]) -> Tuple[List[str], Optional[str], List[str]]:
        """Return the arguments of linupdate, the name of the module to configure (None if there is none) and its arguments"""
        for index, option in enumerate(arguments):
            if option not in MODULE_OPTIONS:
                continue

            # Everything after --mod-configure (or -mc, etc.) belongs to the module, except the options accepted in any command
            common_args = [arg for arg in arguments[index + 1:] if arg in COMMON_OPTIONS]
            mod_args = [arg for arg in arguments[index + 1:] if arg not in COMMON_OPTIONS]

            # If no module is passed after --mod-configure, print an error
            if not mod_args or mod_args[0].startswith('-'):
                raise ArgsException(option + ' requires additional arguments')

            return arguments[:index] + common_args, mod_args[0], mod_args[1:]

        return arguments, None, []


    @staticmethod
    def check_compatibility(args: argparse.Namespace, mod_name: Optional[str]) -> bool:
        """Return True if the options passed print or change the configuration, False if they run an update

        Raise an exception if they cannot be used together: some of them would be ignored
        """
        # Options passed, in the order of their declaration
        passed = [name for name, value in vars(args).items() if value is not NOT_SET and name not in ('debug', 'assume_yes')]
        update_options = ['--' + name.replace('_', '-') for name in passed if name in UPDATE_OPTIONS]
        configuration_options = ['--' + name.replace('_', '-') for name in passed if name not in UPDATE_OPTIONS]

        if mod_name and passed:
            raise ArgsException((configuration_options + update_options)[0] + ' cannot be used with the configuration of a module, use separate commands')

        if update_options and configuration_options:
            raise ArgsException(configuration_options[0] + ' prints or changes the configuration, it cannot be used with the update option '
                                + update_options[0] + ', use separate commands')

        return bool(configuration_options)


    @staticmethod
    def get_settings(my_app_config: Config) -> List[Setting]:
        """Return the options changing the configuration. To add one, also declare it in parse(), in help() and in the bash completion"""
        # Note: the service controller handles the signals once instantiated, this must only be done when one of its options is passed
        return [
            Setting('profile', 'host', my_app_config.get_profile, my_app_config.set_profile,
                    'Current profile: {}', 'Switching from profile {old} to {}',
                    error='could not switch profile: '),
            Setting('env', 'prod', my_app_config.get_environment, my_app_config.set_environment,
                    'Current environment: {}', 'Switching from environment {old} to {}',
                    error='could not switch environment: '),
            BooleanSetting('mail-enable', False, my_app_config.get_mail_enabled, my_app_config.set_mail_enable,
                           'Mail sending is currently {}', 'Mail sending is now {}',
                           error='Could not configure mail: '),
            ListSetting('mail-recipient', my_app_config.get_mail_recipient, my_app_config.set_mail_recipient,
                        'Current mail recipient(s): ', 'Mail recipient set to:',
                        error='Could not set mail recipient(s): '),
            Setting('mail-smtp-host', 'localhost', my_app_config.get_mail_smtp_host, my_app_config.set_mail_smtp_host,
                    'Current mail SMTP host: {}', 'Mail SMTP host set to {}',
                    error='Could not set mail SMTP host: '),
            Setting('mail-smtp-port', 25, my_app_config.get_mail_smtp_port, my_app_config.set_mail_smtp_port,
                    'Current mail SMTP port: {}', 'Mail SMTP port set to {}',
                    check=my_app_config.check_mail_smtp_port, error='Could not set mail SMTP port: '),
            Setting('log-retention-days', 180, my_app_config.get_log_retention_days, my_app_config.set_log_retention_days,
                    'Current log retention period (days): {}', 'Log retention period set to {} days',
                    check=my_app_config.check_log_retention_days, error='Could not set log retention days: '),
            Setting('hostname', '', my_app_config.get_hostname, my_app_config.set_hostname,
                    'Current hostname: {}', 'Hostname set to {}',
                    check=my_app_config.check_hostname, text=lambda hostname: hostname or my_app_config.get_hostname() + ' (auto-detected)',
                    error='Could not set hostname: '),
            BooleanSetting('exit-on-package-update-error', True,
                           my_app_config.get_exit_on_package_update_error, my_app_config.set_exit_on_package_update_error,
                           'Exit on package update error is currently {}', 'Exit on package update error {}',
                           error='Could not configure exit on package update error: '),
            ListSetting('exclude', my_app_config.get_exclusion, my_app_config.set_exclusion,
                        'Currently excluded packages: ', 'Excluding packages: ',
                        error='Could not exclude packages: '),
            ListSetting('exclude-major', my_app_config.get_major_exclusion, my_app_config.set_major_exclusion,
                        'Currently excluded packages on major update: ', 'Excluding packages on major update: ',
                        error='Could not exclude packages on major update: '),
            ListSetting('service-reload', my_app_config.get_service_to_reload, my_app_config.set_service_to_reload,
                        'Services to reload after package update: ', 'Setting services to reload after package update: ',
                        error='Could not set services to reload after package update: '),
            ListSetting('service-restart', my_app_config.get_service_to_restart, my_app_config.set_service_to_restart,
                        'Services to restart after package update: ', 'Setting services to restart after package update: ',
                        error='Could not set services to restart after package update: '),
            Setting('cpu-priority', 'high', lambda: AppService().get_cpu_priority(), lambda priority: AppService().set_cpu_priority(priority),
                    'Current CPU priority is {}', 'CPU priority set to {}',
                    check=AppService.check_cpu_priority, text=lambda priority: priority or 'custom'),
            Setting('memory-limit', '1G', lambda: AppService().get_memory_limit(), lambda limit: AppService().set_memory_limit(limit),
                    'Current memory limit is {}', 'Memory limit set to {}',
                    check=AppService.check_memory_limit),
            Setting('oom-score', 500, lambda: AppService().get_oom_score(), lambda score: AppService().set_oom_score(score),
                    'Current OOM score is {}', 'OOM score set to {}',
                    check=AppService.check_oom_score),
        ]


    def warn_exclusions_replaced_by_reposerver(self, my_app_config) -> None:
        """Warn that the exclusions just set will be replaced by the reposerver profile ones before the next update"""
        # Imported here: the reposerver module imports the package controller, which imports the app controller
        from src.controllers.module.reposerver.config import Config as ReposerverConfig # pylint: disable=import-outside-toplevel

        if ReposerverConfig.packages_conf_from_reposerver_enabled(my_app_config.get_conf()):
            print(Fore.YELLOW + 'Warning: the packages configuration is retrieved from the reposerver, these exclusions will be replaced by the reposerver profile ones before the next update' + Style.RESET_ALL + '\n')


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
                    'description': 'Show help',
                },
                {
                    'args': [
                        '--show-config',
                        '-sc'
                    ],
                    'description': 'Show raw configuration (the token of the reposerver is masked)',
                },
                {
                    'args': [
                        '--reset'
                    ],
                    'option': 'OPTION',
                    'description': 'Reset configuration options to their default value (names without dashes, separated by commas). Example: --reset hostname,exclude\nIf a new value is also passed, it replaces the list instead of being added to it. Example: --reset exclude --exclude "php*"',
                },
                {
                    'args': [
                        '--version',
                        '-v'
                    ],
                    'description': 'Show version',
                },
                {
                    'args': [
                        '--debug'
                    ],
                    'description': 'Enable debug mode',
                },
                {
                    'title': 'Global configuration options'
                },
                {
                    'args': [
                        '--profile',
                        '-p'
                    ],
                    'option': 'PROFILE',
                    'description': 'Print or set profile'
                },
                {
                    'args': [
                        '--env',
                        '-e'
                    ],
                    'option': 'ENVIRONMENT',
                    'description': 'Print or set environment'
                },
                {
                    'args': [
                        '--mail-enable'
                    ],
                    'option': 'true|false',
                    'description': 'Enable or disable mail reports'
                },
                {
                    'args': [
                        '--mail-recipient'
                    ],
                    'option': 'EMAIL',
                    'description': 'Print or add mail recipient(s) (separated by commas), use --reset mail-recipient to clear the list'
                },
                {
                    'args': [
                        '--mail-smtp-host'
                    ],
                    'option': 'HOST',
                    'description': 'Print or set mail SMTP host'
                },
                {
                    'args': [
                        '--mail-smtp-port'
                    ],
                    'option': 'PORT',
                    'description': 'Print or set mail SMTP port'
                },
                {
                    'args': [
                        '--log-retention-days'
                    ],
                    'option': 'DAYS',
                    'description': 'Print or set linupdate log retention period in days (default: 180)'
                },
                {
                    'args': [
                        '--hostname'
                    ],
                    'option': 'HOSTNAME',
                    'description': 'Print or set the hostname identifying this host (reposerver, mail, logs) (default: auto-detected)'
                },
                {
                    'args': [
                        '--exit-on-package-update-error',
                    ],
                    'option': 'true|false',
                    'description': 'Immediately exit if an error occurs during package update and do not update the remaining packages'
                },
                {
                    'title': 'Update options'
                },
                {
                    'args': [
                        '--update',
                        '-u'
                    ],
                    'option': 'PACKAGE',
                    'description': 'Update only the specified packages (separated by commas)'
                },
                {
                    'args': [
                        '--dist-upgrade',
                        '-du'
                    ],
                    'description': 'Enable distribution upgrade when updating packages (Debian based OS only)'
                },
                {
                    'args': [
                        '--keep-oldconf'
                    ],
                    'option': 'true|false',
                    'description': 'Keep the modified configuration files when updating packages, or replace them with the ones of the packages (default: true) (Debian based OS only)\nThe replaced files are saved with the .dpkg-old suffix'
                },
                {
                    'args': [
                        '--clear-cache',
                        '-cc'
                    ],
                    'description': 'Force clearing of package cache before updating, this can help to solve some update issues'
                },
                {
                    'args': [
                        '--dry-run'
                    ],
                    'description': 'Simulate the update process (do not update packages)'
                },
                {
                    'args': [
                        '--assume-yes',
                        '-y'
                    ],
                    'description': 'Answer yes to all questions, useful for non-interactive updates (cron jobs, etc.)'
                },
                {
                    'args': [
                        '--check-updates',
                        '-cu'
                    ],
                    'description': 'Only check for updates and exit'
                },
                {
                    'args': [
                        '--ignore-exclusions',
                        '-ie'
                    ],
                    'description': 'Ignore all package exclusions (packages held or excluded at system level by the administrator are never updated)'
                },
                {
                    'args': [
                        '--reboot',
                    ],
                    'description': 'Automatically reboot the system if a reboot is required after the update'
                },
                {
                    'title': 'Packages exclusion and services restart'
                },
                {
                    'args': [
                        '--exclude'
                    ],
                    'option': 'PACKAGE',
                    'description': 'Print or add packages to exclude from update (separated by commas), use --reset exclude to clear the list\nWildcard "*" can be used to match multiple packages (quote it to prevent shell expansion). Example: --exclude "php*"'
                },
                {
                    'args': [
                        '--exclude-major'
                    ],
                    'option': 'PACKAGE',
                    'description': 'Print or add packages to exclude from update (if package has a major version update) (separated by commas), use --reset exclude-major to clear the list\nWildcard "*" can be used to match multiple packages (quote it to prevent shell expansion). Example: --exclude-major "php*"'
                },
                {
                    'args': [
                        '--service-reload'
                    ],
                    'option': 'SERVICE',
                    'description': 'Print or add services to reload after package update (separated by commas), use --reset service-reload to clear the list'
                },
                {
                    'args': [
                        '--service-restart'
                    ],
                    'option': 'SERVICE',
                    'description': 'Print or add services to restart after package update (separated by commas), use --reset service-restart to clear the list'
                },
                {
                    'title': 'Modules'
                },
                {
                    'args': [
                        '--mod-list'
                    ],
                    'description': 'List available modules'
                },
                {
                    'args': [
                        '--mod-enable'
                    ],
                    'option': 'MODULE',
                    'description': 'Enable a module'
                },
                {
                    'args': [
                        '--mod-disable'
                    ],
                    'option': 'MODULE',
                    'description': 'Disable a module'
                },
                {
                    'args': [
                        '--mod-configure',
                        '--mod-exec',
                        '-mc',
                        '-me'
                    ],
                    'option': 'MODULE [ARGS]',
                    'description': 'Configure/execute a module with the specified arguments'
                },
                {
                    'title': 'Service tuning'
                },
                {
                    'args': [
                        '--cpu-priority'
                    ],
                    'option': 'high, medium, low',
                    'description': 'Print or set CPU priority for the linupdate service. Lower priority means less CPU usage but also more time to complete service operations - default is high'
                },
                {
                    'args': [
                        '--memory-limit'
                    ],
                    'option': 'bytes',
                    'description': 'Print or set memory limit for the linupdate service in bytes, with an optional K, M, G or T suffix (e.g. 512M), or infinity - default is 1G'
                },
                {
                    'args': [
                        '--oom-score'
                    ],
                    'option': '-1000 to 1000',
                    'description': 'Print or set OOM (Out Of Memory) score for the linupdate service - the higher the value, the more likely the service will be killed by the OOM killer - default is 500'
                },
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


            print('Available options:', end='\n\n')

            # Print table
            print(tabulate(table, headers=["", "Name", "Description"], tablefmt="simple"), end='\n\n')

            print('Usage: linupdate [OPTIONS]', end='\n\n')
            print('Several configuration options can be passed in the same command, but not with update options.', end='\n\n')

            del table, options, args_str

        # Catch exceptions
        # Either ArgsException or Exception, it will always raise an ArgsException to the main script, this to avoid sending an email when an argument error occurs
        except (ArgsException, Exception) as e:
            raise ArgsException('Printing help error: ' + str(e)) from e
