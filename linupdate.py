#!/usr/bin/python3
# coding: utf-8

"""linupdate command line entry point: parse arguments and run package updates."""

# Import libraries
import signal
import traceback
import sys
from datetime import datetime
from rich.console import Console
from colorama import Fore, Style

# Import classes
from src.controllers.logging import StreamToLogger, replace_unprintable_characters
from src.controllers.app.app import App
from src.controllers.app.config import Config
from src.controllers.args import Args
from src.controllers.system import System
from src.controllers.module.module import Module
from src.controllers.package.package import Package
from src.controllers.service.service import Service
from src.controllers.exit import Exit
from src.controllers.args_exception import ArgsException
from src.controllers.status import status_manager


def main() -> None:
    """Main function"""
    exit_code = 0
    send_mail = True
    reboot = False
    logfile = ''

    try:
        # Handle Ctrl+C (KeyboardInterrupt)
        signal.signal(signal.SIGINT, signal.default_int_handler)

        # Exit if the user is not root
        if not System().is_root():
            print(Fore.YELLOW + 'Must be executed as root' + Style.RESET_ALL)
            sys.exit(1)

        # Instanciate classes
        my_exit       = Exit()
        my_app        = App()
        my_config     = Config()  # instanciate to generate and check config
        my_args       = Args()
        my_system     = System()
        my_module     = Module()
        my_package    = Package()
        my_service    = Service()

        # Define logfile
        logfile = '/var/log/linupdate/' + datetime.now().strftime('%Y-%m-%d') + '_' + datetime.now().strftime('%Hh%Mm%Ss') + '_linupdate_' + my_config.get_hostname() + '.log'

        # Use logging context manager to redirect stdout and stderr to log file
        with StreamToLogger(logfile):
            # Print Logo
            my_app.print_logo()

            # Check if the system is supported
            my_system.check()

            # Create lock file
            my_app.set_lock()

            # Create base directories
            my_app.initialize()

            # Parse arguments
            my_args.parse()

            # Print system & app summary
            my_app.print_summary(my_args)

            # Load modules
            my_module.load()

            # Execute pre-update modules functions
            my_module.pre()

            # Execute packages update
            my_package.update(my_args.packages_to_update,
                              my_args.assume_yes,
                              my_args.ignore_exclusions,
                              my_args.check_updates,
                              my_args.dist_upgrade,
                              my_args.keep_oldconf,
                              my_args.clear_cache,
                              my_args.dry_run)

            # Save the last update date (full update without any failure, not on dry run)
            if (not my_args.dry_run
                    and not my_args.packages_to_update
                    and my_package.summary['update']['status'] in ['done', 'nothing-to-do']
                    and my_package.summary['update']['failed']['count'] == 0):
                my_app.set_last_update()

            # Execute post-update modules functions
            my_module.post(my_package.summary)

            # Reload services
            my_service.reload(my_package.summary, my_args.dry_run)

            # Restart services
            my_service.restart(my_package.summary, my_args.dry_run)

            # Check if reboot is required
            if System().reboot_required():
                print(' ' + Fore.YELLOW + 'Reboot is required' + Style.RESET_ALL)

                # If auto reboot is enabled
                if my_args.reboot:
                    reboot = True

                    # Do not reboot on dry run
                    if my_args.dry_run:
                        reboot = False

                # Print a message if the system will reboot automatically
                if reboot:
                    print(' ' + Fore.YELLOW + 'System will reboot automatically' + Style.RESET_ALL)

    # If an ArgsException is raised, print the error message and do not send an email
    except ArgsException as e:
        send_mail = False
        exit_code = 1

        print('\n' + Fore.RED + ' ✕ ' + Style.RESET_ALL + str(e) + '\n')
        # If debug mode is enabled, print the stack trace
        if getattr(Args, 'debug', False):
            print('Stack trace:' + '\n' + traceback.format_exc())

    # If an exception is raised, print the error message and send an email
    except Exception as e:
        exit_code = 1

        print('\n' + Fore.RED + ' ✕ ' + Style.RESET_ALL + str(e) + '\n')
        # If debug mode is enabled, print the stack trace
        if getattr(Args, 'debug', False):
            print('Stack trace:' + '\n' + traceback.format_exc())

    # If the user presses Ctrl+C or the script is killed, do not send an email and exit with code 2
    except KeyboardInterrupt as e:
        send_mail = False
        exit_code = 2

    # Exit with exit code and logfile for email report
    my_exit.clean_exit(exit_code, send_mail, reboot, logfile)

# Before the status is created: it displays such characters, and copies there what is printed
replace_unprintable_characters()

# Run main function
console = Console(file=sys.stdout)

# Create status and register it with StatusManager
rich_status = console.status("Running...")
status_manager.set_status(rich_status)

with rich_status:
    main()

# Clear status when done
status_manager.clear()
