# coding: utf-8

"""Stop of the linupdate service, without interrupting the update of a package."""

# Import libraries
import contextlib
import os
import re
import time
from pathlib import Path

# Import classes
from src.controllers.lock import Lock
from src.controllers.linupdate_exception import ServiceStopException

# Files locked by the package managers while they change packages (apt, dpkg, rpm)
PACKAGES_LOCKS = ['/var/lib/dpkg/lock-frontend', '/var/lib/dpkg/lock', '/var/lib/rpm/.rpm.lock']

class ServiceStop:
    """Stop of the service while a module agent is updating packages: the current package is finished, the next ones are not updated

    systemd stops all the processes of the service at the same time. A package manager stopped while it changes a package leaves it
    half installed, or installed twice: dpkg then refuses to do anything until it is repaired
    """
    # Request to stop: identifier of the current run of the service, given by systemd to its processes (a new one at each start)
    STOP_FILE = '/opt/linupdate/tmp/stop-requested'

    # Time given to the agent to report the result of its request, once the current package is updated (seconds)
    END_OF_REQUEST_TIMEOUT = 5

    # Processes of the host
    PROC_DIR = '/proc'

    @classmethod
    def request(cls) -> None:
        """Ask the agents not to update the next packages"""
        Path(cls.STOP_FILE).parent.mkdir(parents=True, exist_ok=True)
        Path(cls.STOP_FILE).write_text(os.environ.get('INVOCATION_ID', ''), encoding='utf-8')


    @classmethod
    def check(cls) -> None:
        """Raise an exception if the service is being stopped. Checked by its agents before updating each package

        A request to stop left by a previous run of the service is ignored, and it does not concern the linupdate commands run by an
        administrator: they do not have the identifier of the current run
        """
        try:
            stopped = Path(cls.STOP_FILE).read_text(encoding='utf-8')
        except OSError:
            return

        if stopped and stopped == os.environ.get('INVOCATION_ID'):
            raise ServiceStopException('the linupdate service is being stopped, the next packages have not been updated')


    @classmethod
    def get_service(cls, pid) -> str:
        """Return the control group of the linupdate service that has run a process, empty if it has not been run by such a service, or
        has ended

        e.g. '/system.slice/linupdate.service'. If the host has containers, their processes are also seen from the host, and the
        path of their own service is longer (e.g. '/lxc/100/system.slice/linupdate.service')
        """
        try:
            cgroups = Path(cls.PROC_DIR, str(pid), 'cgroup').read_text(encoding='utf-8')
        except OSError:
            return ''

        # One line per hierarchy, e.g. '0::/system.slice/linupdate.service'
        match = re.search(r'^[^:]*:[^:]*:(/.*linupdate\.service)', cgroups, re.MULTILINE)

        return match.group(1) if match else ''


    @classmethod
    def is_in_service(cls, pid) -> bool:
        """Return True if a process has been run by the same linupdate service as this one"""
        service = cls.get_service(pid)

        return service != '' and service == cls.get_service('self')


    @classmethod
    def get_processes(cls) -> dict:
        """Return the processes of the service: {PID: (PID of its parent, arguments of its command line)}"""
        processes = {}

        for path in Path(cls.PROC_DIR).glob('[0-9]*'):
            if not cls.is_in_service(path.name):
                continue

            # Ignore the ones that have ended meanwhile
            with contextlib.suppress(OSError, IndexError):
                # PID (name) state parent...: the name may contain spaces and parentheses
                parent = (path / 'stat').read_text(encoding='utf-8', errors='replace').rsplit(')', 1)[1].split()[1]
                arguments = (path / 'cmdline').read_text(encoding='utf-8', errors='replace').split('\0')
                processes[int(path.name)] = (int(parent), arguments)

        return processes


    @staticmethod
    def is_update_command(arguments: list) -> bool:
        """Return True if a command line is the one of the update of a package by linupdate"""
        return ('/usr/bin/apt-get' in arguments and 'install' in arguments) or ('/usr/bin/dnf' in arguments and 'update' in arguments)


    @staticmethod
    def is_requested_by_update(processes: dict, updates: list) -> bool:
        """Return True if the stop has been requested by an update, which waits for it (e.g. hook of apt restarting the services)"""
        for pid, (_, arguments) in processes.items():
            if os.path.basename(arguments[0]) != 'systemctl' or 'linupdate' not in ' '.join(arguments):
                continue

            # Go up to the command that has run it. Each process is read once: this always ends
            ancestors = dict(processes)

            while pid in ancestors:
                if pid in updates:
                    return True

                pid = ancestors.pop(pid)[0]

        return False


    @classmethod
    def is_locked_by_another_command(cls) -> bool:
        """Return True if a package manager that has not been run by the service is changing packages"""
        for path in PACKAGES_LOCKS:
            pid = Lock.get_posix_lock_owner(path)

            # Same owner after reading its control group: it cannot be read if it was ending
            if pid is not None and not cls.is_in_service(pid) and Lock.get_posix_lock_owner(path) == pid:
                return True

        return False


    @classmethod
    def wait_for_update(cls) -> None:
        """Wait for the end of the update of the current package by a module agent, if any, before the stop of the service

        Run by systemd before stopping the service (ExecStop), which limits its duration (TimeoutStopSec)
        """
        # If it cannot be written (e.g. no space left), the agent may still be updating the next package when it is stopped
        with contextlib.suppress(OSError):
            cls.request()

        last_update = time.monotonic()
        waiting = False

        while True:
            processes = cls.get_processes()
            updates = [pid for pid, (_, arguments) in processes.items() if cls.is_update_command(arguments)]

            if updates:
                # Waiting would be useless: the update is waiting for the stop, or for another command and has not changed anything
                # yet. This other command may be waiting for the stop (e.g. update of linupdate by the administrator)
                if cls.is_requested_by_update(processes, updates) or cls.is_locked_by_another_command():
                    return

                if not waiting:
                    waiting = True
                    print('[linupdate] A package is being updated, the service will be stopped at the end of its update')

                last_update = time.monotonic()

            # The agent has nothing to do anymore, or something else than an update (e.g. reading the packages)
            elif not Lock.is_locked('reposerver-request') or time.monotonic() - last_update >= cls.END_OF_REQUEST_TIMEOUT:
                return

            time.sleep(0.5)
