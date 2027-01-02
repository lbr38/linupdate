"""Stop of the linupdate service while one of its agents is updating packages: finish the current package, not the next ones"""

import configparser
import io
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.controllers.app import service_stop as service_stop_module
from src.controllers.app.service_stop import ServiceStop
from src.controllers.linupdate_exception import LinupdateException, ServiceStopException
from src.controllers.lock import Lock
from src.controllers.package import apt as apt_module
from src.controllers.package import dnf as dnf_module
from src.controllers.package.apt import Apt
from src.controllers.package.dnf import Dnf
from src.controllers.package.package import Package

pytestmark = pytest.mark.usefixtures('lock_dir', 'stop_file')

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))

# Processes of the service: {PID: (PID of the parent, arguments)}
MAIN = {1: (0, ['/usr/bin/python3', '-u', '/opt/linupdate/service.py', ''])}
AGENT = {**MAIN, 2: (1, ['/usr/bin/python3', '-u', '/opt/linupdate/service.py', 'reposerver', ''])}
UPDATE = {
    **AGENT,
    10: (2, ['/bin/sh', '-c', 'DEBIAN_FRONTEND=noninteractive /usr/bin/apt-get install nginx=1.1 -y', '']),
    11: (10, ['/usr/bin/apt-get', 'install', 'nginx=1.1', '-y', '']),
    12: (11, ['/usr/bin/dpkg', '--configure', 'nginx', ''])
}


@pytest.fixture(name='stop_file')
def fixture_stop_file(monkeypatch, tmp_path) -> Path:
    """Processes run by the service, whose request to stop is written in a temporary directory"""
    path = tmp_path / 'tmp' / 'stop-requested'
    monkeypatch.setattr(ServiceStop, 'STOP_FILE', str(path))
    monkeypatch.setenv('INVOCATION_ID', 'current-run')
    return path


@pytest.fixture(name='waiting')
def fixture_waiting(monkeypatch):
    """Return a function running the wait made before the stop of the service, and returning how long it has waited (seconds)

    The states of the service are given with the time (seconds) when they begin: {time: (processes, owner of the lock of the package
    manager, is a request being processed?)}. others: processes that have not been run by the service
    """
    def wait(states, others=()) -> float:
        clock = SimpleNamespace(now=1000.0)

        def sleep(seconds) -> None:
            clock.now += seconds
            assert clock.now < 1100, 'endless wait'

        def state() -> tuple:
            return states[max(begin for begin in states if begin <= clock.now - 1000)]

        monkeypatch.setattr(service_stop_module, 'time', SimpleNamespace(sleep=sleep, monotonic=lambda: clock.now))
        monkeypatch.setattr(ServiceStop, 'get_processes', lambda: state()[0])
        monkeypatch.setattr(Lock, 'get_posix_lock_owner', lambda path: state()[1] if path == '/var/lib/dpkg/lock-frontend' else None)
        monkeypatch.setattr(Lock, 'is_locked', lambda name: name == 'reposerver-request' and state()[2])
        monkeypatch.setattr(ServiceStop, 'is_in_service', lambda pid: pid not in others)

        ServiceStop.wait_for_update()

        return clock.now - 1000

    return wait


def test_no_request_to_stop() -> None:
    """The packages are updated as long as nobody has requested the stop of the service"""
    ServiceStop.check()


def test_request_to_stop() -> None:
    """Once the stop of the service has been requested, its agents do not update the next packages"""
    ServiceStop.request()

    with pytest.raises(ServiceStopException):
        ServiceStop.check()


@pytest.mark.parametrize('invocation_id', ['next-run', None])
def test_request_to_stop_of_another_run(monkeypatch, invocation_id) -> None:
    """A request to stop concerns neither the next runs of the service, nor the commands run by an administrator"""
    ServiceStop.request()

    if invocation_id is None:
        monkeypatch.delenv('INVOCATION_ID')
    else:
        monkeypatch.setenv('INVOCATION_ID', invocation_id)

    ServiceStop.check()


@pytest.mark.parametrize('invocation_id', ['', None])
def test_request_to_stop_out_of_the_service(monkeypatch, invocation_id) -> None:
    """The command of the unit file run by hand does not prevent any update"""
    monkeypatch.delenv('INVOCATION_ID')
    ServiceStop.request()

    if invocation_id is not None:
        monkeypatch.setenv('INVOCATION_ID', invocation_id)

    ServiceStop.check()


def test_stop_without_request_of_the_reposerver(waiting, stop_file, capsys) -> None:
    """The service is stopped at once when its agent is not processing a request, the next packages would not be updated"""
    assert waiting({0: (AGENT, None, False)}) == 0
    assert capsys.readouterr().out == ''
    assert stop_file.read_text(encoding='utf-8') == 'current-run'


def test_stop_during_an_update(waiting, capsys) -> None:
    """The service is stopped once the current package is updated and the result of the request reported. The log of the service tells
    why its stop takes so long"""
    assert waiting({0: (UPDATE, 11, True), 8: (AGENT, None, True), 9.2: (AGENT, None, False)}) == 9.5
    assert capsys.readouterr().out.count('A package is being updated') == 1


def test_stop_between_two_packages(waiting) -> None:
    """The agent may have checked the request to stop just before it was written: the command that it then runs is not interrupted"""
    assert waiting({0: (AGENT, None, True), 0.3: (UPDATE, 11, True), 20: (AGENT, None, False)}) == 20


def test_stop_during_another_task_of_the_agent(waiting) -> None:
    """The service is stopped after a few seconds when the agent is not changing packages (e.g. update of the cache)"""
    assert waiting({0: (AGENT, None, True)}) == ServiceStop.END_OF_REQUEST_TIMEOUT
    assert waiting({0: (UPDATE, 11, True), 3: (AGENT, None, True)}) == 2.5 + ServiceStop.END_OF_REQUEST_TIMEOUT


def test_stop_after_the_death_of_the_agent(waiting) -> None:
    """The command updating a package is not interrupted when the agent that has run it has been killed (e.g. lack of memory)"""
    orphan = {**MAIN, 11: (1, UPDATE[11][1])}

    assert waiting({0: (orphan, 11, False), 4: (MAIN, None, False)}) == 4


def test_stop_when_the_request_cannot_be_written(waiting, stop_file) -> None:
    """The current package is finished even if the agent cannot be told to stop (e.g. no space left)"""
    stop_file.parent.parent.joinpath('tmp').write_text('not a directory', encoding='utf-8')

    assert waiting({0: (UPDATE, 11, True), 8: (AGENT, None, False)}) == 8


@pytest.mark.parametrize('hook', [
    {13: (11, ['/usr/bin/systemctl', 'restart', 'linupdate.service', ''])},
    {13: (12, ['/bin/sh', '-c', 'systemctl restart linupdate', '']), 14: (13, ['systemctl', 'restart', 'linupdate', ''])}
])
def test_stop_requested_by_the_update_itself(waiting, hook) -> None:
    """The update waits for the stop that it has requested (e.g. hook of apt): waiting for its end would never end"""
    assert waiting({0: ({**UPDATE, **hook}, 11, True)}) == 0


@pytest.mark.parametrize('processes', [
    # The service restarts itself, linupdate having been updated
    {13: (1, ['/usr/bin/systemctl', 'restart', 'linupdate', ''])},
    # Another service restarted by the update
    {13: (12, ['/usr/bin/systemctl', 'restart', 'nginx', ''])},
    # Command run in background by a script, whose parent has ended
    {13: (999, ['/usr/bin/systemctl', 'restart', 'linupdate', ''])}
])
def test_stop_that_is_not_requested_by_the_update(waiting, processes) -> None:
    """The update of the current package is not interrupted when it does not wait for the stop"""
    assert waiting({0: ({**UPDATE, **processes}, 11, True), 6: (AGENT, None, False)}) == 6


def test_stop_during_the_transaction_of_another_command(waiting) -> None:
    """The update of the agent has not started yet, and the other command may be waiting for the stop (e.g. update of linupdate)"""
    assert waiting({0: (UPDATE, 99, True)}, others=[99]) == 0


def test_lock_owner_that_ends_is_not_another_command(monkeypatch) -> None:
    """The control group of a process of the update that is ending cannot be read"""
    owners = iter([2 ** 30, None, None, None])
    monkeypatch.setattr(Lock, 'get_posix_lock_owner', lambda _path: next(owners))

    assert not ServiceStop.is_locked_by_another_command()


@pytest.mark.parametrize('own, other, same', [
    # cgroup v2
    ('0::/system.slice/linupdate.service', '0::/system.slice/linupdate.service', True),
    ('0::/system.slice/linupdate.service', '0::/system.slice/nginx.service', False),
    ('0::/system.slice/linupdate.service', '0::/user.slice/user-0.slice/session-3.scope', False),
    # Command run by systemd when the control of the group is delegated to the service
    ('0::/system.slice/linupdate.service/.control', '0::/system.slice/linupdate.service', True),
    # Service of a container, seen from the host
    ('0::/system.slice/linupdate.service', '0::/lxc/100/ns/system.slice/linupdate.service', False),
    # Two containers, seen from one of them (without cgroup namespace)
    ('0::/lxc/100/system.slice/linupdate.service', '0::/lxc/100/system.slice/linupdate.service', True),
    ('0::/lxc/100/system.slice/linupdate.service', '0::/lxc/101/system.slice/linupdate.service', False),
    # cgroup v1 (default of Red Hat 8): one line per hierarchy
    ('12:memory:/system.slice/linupdate.service\n11:cpuset:/\n1:name=systemd:/system.slice/linupdate.service', '12:memory:/system.slice\n11:cpuset:/\n1:name=systemd:/system.slice/linupdate.service', True),
    ('11:cpuset:/\n1:name=systemd:/system.slice/linupdate.service', '11:cpuset:/\n1:name=systemd:/system.slice/crond.service', False),
    # Command run by hand: there is no service
    ('0::/user.slice/user-0.slice/session-3.scope', '0::/system.slice/linupdate.service', False),
    ('0::/user.slice/user-0.slice/session-3.scope', '0::/user.slice/user-0.slice/session-3.scope', False),
    ('0::/system.slice/ssh.service', '0::/system.slice/ssh.service', False)
])
def test_processes_of_the_service(monkeypatch, tmp_path, own, other, same) -> None:
    """The processes of the service are found with their control group, given with their parent and arguments"""
    for name, cgroups in (('self', own), ('42', other)):
        (tmp_path / name).mkdir()
        (tmp_path / name / 'cgroup').write_text(cgroups + '\n', encoding='utf-8')

    # Name of process with spaces and parentheses
    (tmp_path / '42' / 'stat').write_text('42 (a) S 1 (b) R 7 42 0', encoding='utf-8')
    (tmp_path / '42' / 'cmdline').write_bytes(b'/usr/bin/apt-get\0install\0caf\xe9\0')

    # Ended before or after the reading of its control group
    (tmp_path / '43').mkdir()
    (tmp_path / '44').mkdir()
    (tmp_path / '44' / 'cgroup').write_text(own + '\n', encoding='utf-8')

    monkeypatch.setattr(ServiceStop, 'PROC_DIR', str(tmp_path))

    assert ServiceStop.is_in_service(42) is same
    assert not ServiceStop.is_in_service(43)
    assert ServiceStop.get_processes() == ({42: (7, ['/usr/bin/apt-get', 'install', 'caf\ufffd', ''])} if same else {})


def test_format_of_the_processes(monkeypatch) -> None:
    """The real processes of the host are read: here, all of them are considered as run by the service"""
    monkeypatch.setattr(ServiceStop, 'is_in_service', lambda _pid: True)

    parent, arguments = ServiceStop.get_processes()[os.getpid()]

    assert parent == os.getppid()
    assert 'pytest' in ' '.join(arguments)


def update_with_apt(monkeypatch, tmp_path, run) -> Apt:
    """Return the backend, whose commands are given to the run function"""
    def popen(command, **_options) -> MagicMock:
        run(command)
        process = MagicMock()
        process.__enter__.return_value = SimpleNamespace(stdout=[], returncode=0)
        return process

    monkeypatch.setattr(apt_module.subprocess, 'Popen', popen)
    monkeypatch.setattr(Apt, 'get_current_version', lambda self, package: '1.0')

    apt = Apt()
    apt.update_log = str(tmp_path / 'update.log')
    return apt


def update_with_dnf(monkeypatch, tmp_path, run) -> Dnf:
    """Return the backend, whose commands are given to the run function"""
    def popen(command, **_options) -> SimpleNamespace:
        run(command)
        return SimpleNamespace(returncode=0, stdout=io.StringIO(''), wait=lambda: 0)

    monkeypatch.setattr(dnf_module.subprocess, 'Popen', popen)
    monkeypatch.setattr(Dnf, 'get_installed_versions', lambda self, package: ['1.0'])
    monkeypatch.setattr(Dnf, 'wait_for_lock', lambda self: None)

    dnf = Dnf()
    dnf.excluded_packages = ['kernel*']
    dnf.update_log = str(tmp_path / 'update.log')
    return dnf


@pytest.mark.parametrize('exit_on_package_update_error', [True, False])
@pytest.mark.parametrize('get_backend', [update_with_apt, update_with_dnf])
def test_next_packages_are_not_updated(monkeypatch, tmp_path, capsys, get_backend, exit_on_package_update_error) -> None:
    """The update stops after the current package once the stop of the service is requested, and is always reported as failed"""
    commands = []

    def run(command) -> None:
        commands.append(command)

        if 'curl' in command:
            ServiceStop.request()

    package = Package.__new__(Package)
    package.app_config_controller = MagicMock()
    package.app_config_controller.get_conf.return_value = {'update': {'exit_on_package_update_error': exit_on_package_update_error}}
    package.my_package_manager_controller = get_backend(monkeypatch, tmp_path, run)
    package.remove_all_exclusions = MagicMock()
    package.update_cache = MagicMock()
    package.exclude = MagicMock()
    package.get_available_packages = lambda _dist_upgrade: [
        {'name': name, 'current_version': '1.0', 'target_version': '1.1', 'repository': '', 'security': False, 'install': True} for name in ('bash', 'curl', 'nginx', 'vim')
    ]

    with pytest.raises(ServiceStopException) as error:
        package.update(assume_yes=True)

    assert 'being stopped' in str(error.value)
    assert [re.search('bash|curl|nginx|vim', command).group() for command in commands] == ['bash', 'curl']
    assert list(package.my_package_manager_controller.summary['update']['success']['packages']) == ['bash', 'curl']
    assert package.summary['update']['status'] == 'failed'
    assert 'being stopped' in capsys.readouterr().out
    # Before the update, then whatever its result
    assert package.remove_all_exclusions.call_count == 2


def test_stop_is_an_error_of_linupdate() -> None:
    """The exception is handled as the other errors of linupdate"""
    assert issubclass(ServiceStopException, LinupdateException)


def test_update_commands(monkeypatch, tmp_path) -> None:
    """The commands updating a package are recognized with both package managers, unlike the queries"""
    commands = []
    package = {'name': 'nginx', 'current_version': '1.0', 'target_version': '1.1', 'install': True}
    update_with_apt(monkeypatch, tmp_path, commands.append).update([package])
    dnf = update_with_dnf(monkeypatch, tmp_path, commands.append)
    dnf.update([package])

    assert len(commands) == 2

    for command in commands:
        assert ServiceStop.is_update_command(shlex.split(command))

    # dnf4 is a python script
    assert ServiceStop.is_update_command(['/usr/bin/python3', '-s'] + shlex.split(commands[1]))

    for command in ('apt-get update', '/usr/bin/apt-get clean', dnf.dnf_command + ' check-update', dnf.dnf_command + ' updateinfo list --updates --security', 'python3 service.py'):
        assert not ServiceStop.is_update_command(shlex.split(command))


def test_locks_are_the_ones_of_the_package_managers() -> None:
    """The locks checked before the stop are the ones of the transactions of both package managers"""
    assert set(service_stop_module.PACKAGES_LOCKS) == set(Apt().database_locks + Dnf().database_locks)


def test_unit_file() -> None:
    """The unit file runs the wait before the stop, and the packages add the same options to the unit files of the previous versions"""
    with open(os.path.join(ROOT, 'templates', 'linupdate.systemd.template'), encoding='utf-8') as file:
        options = file.read().splitlines()

    assert 'ExecStop=-/opt/linupdate/service.py wait-for-update' in options

    for script in ('deb/postinst', 'rpm/spec'):
        with open(os.path.join(ROOT, '.github', 'workflows', 'packaging', script), encoding='utf-8') as file:
            added = shlex.split(re.search(r'for option in (.*); do', file.read()).group(1))

        assert len(added) == 4
        assert set(added) <= set(options)


@pytest.mark.parametrize('customize', [
    lambda unit: unit,
    # Rewritten by linupdate (e.g. --memory-limit)
    lambda unit: re.sub(r'^(\w+)=', r'\1 = ', unit, flags=re.MULTILINE),
    # Customized by the administrator
    lambda unit: unit.replace('ExecStart=', 'ExecStartPre=/bin/true\nExecStart=').replace('[Install]', 'Restart=always\n\n[Install]')
])
@pytest.mark.parametrize('script', ['deb/postinst', 'rpm/spec'])
def test_upgrade_of_the_unit_file(tmp_path, script, customize) -> None:
    """The packages add the missing options to an existing unit file, only once, and keep the other ones"""
    def read(content) -> dict:
        # An option present twice is an error
        config = configparser.ConfigParser(interpolation=None)
        config.optionxform = str
        config.read_string(content)
        return {section: dict(config[section]) for section in config.sections()}

    new_options = ('ExecStop', 'TimeoutStopSec', 'Restart', 'RestartSec')
    template = Path(ROOT, 'templates', 'linupdate.systemd.template').read_text(encoding='utf-8')
    previous = customize(re.sub('^(' + '|'.join(new_options) + ')=.*\n', '', template, flags=re.MULTILINE))
    unit = tmp_path / 'linupdate.service'
    unit.write_text(previous, encoding='utf-8')

    commands = Path(ROOT, '.github', 'workflows', 'packaging', script).read_text(encoding='utf-8')
    commands = re.search(r'^ *for option in .*?^ *done$', commands, re.MULTILINE | re.DOTALL).group()

    # Installation of the new version, then of the next one
    for _ in range(2):
        subprocess.run(['sh', '-c', commands.replace('/lib/systemd/system/linupdate.service', str(unit))], check=True)

        expected = read(previous)
        expected['Service'] = {**{option: read(template)['Service'][option] for option in new_options}, **expected['Service']}
        assert read(unit.read_text(encoding='utf-8')) == expected


def test_command_of_the_unit_file() -> None:
    """The command of the unit file does nothing when no package is being updated"""
    result = subprocess.run([sys.executable, 'service.py', 'wait-for-update'], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)

    assert (result.returncode, result.stdout) == (0, b'')
