"""Unit tests for the dnf backend: installed packages read from the rpm database, queries and packages to update."""

import io
import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.controllers.linupdate_exception import LinupdateException
from src.controllers.lock import Lock
from src.controllers.package import dnf as dnf_module
from src.controllers.package.dnf import Dnf, run_command

ROCKY = 'Rocky Enterprise Software Foundation'
NGINX_RELEASE = '9.module+el9.9.0+40426+33f86305.1.rocky.0.1'
NGINX_MODULE = 'nginx:1.24:9090020261111140603:9'
TAGS = ['NAME', 'EPOCH', 'VERSION', 'RELEASE', 'ARCH', 'SOURCERPM', 'VENDOR', 'MODULARITYLABEL']

# Start of the queries with dnf4
DNF = '/usr/bin/dnf --disableplugin subscription-manager --setopt=color=never --setopt=exit_on_lock=1 '

# Packages of the rpm database (values as read on Rocky Linux 9), a tag missing here is printed '(none)' by rpm
RPM_DATABASE = [
    {'NAME': 'openssl-libs', 'EPOCH': '1', 'VERSION': '3.5.9', 'RELEASE': '1.el9_9', 'ARCH': 'x86_64',
     'SOURCERPM': 'openssl-3.5.9-1.el9_9.src.rpm', 'VENDOR': ROCKY},
    {'NAME': 'gpg-pubkey', 'VERSION': '350d275d', 'RELEASE': '6279464b'},
    {'NAME': 'nginx', 'EPOCH': '1', 'VERSION': '1.24.0', 'RELEASE': NGINX_RELEASE, 'ARCH': 'x86_64',
     'SOURCERPM': 'nginx-1.24.0-' + NGINX_RELEASE + '.src.rpm', 'VENDOR': ROCKY, 'MODULARITYLABEL': NGINX_MODULE},
    {'NAME': 'zlib', 'EPOCH': '0', 'VERSION': '1.2.11', 'RELEASE': '41.el9', 'ARCH': 'x86_64',
     'SOURCERPM': 'zlib-1.2.11-41.el9.src.rpm', 'VENDOR': ROCKY},
    {'NAME': 'xorg-x11-fonts-75dpi', 'VERSION': '7.5', 'RELEASE': '33.el9', 'ARCH': 'noarch',
     'SOURCERPM': 'xorg-x11-fonts-7.5-33.el9.src.rpm', 'VENDOR': ROCKY},
    {'NAME': 'custom-tool', 'VERSION': '2.0', 'RELEASE': '1', 'ARCH': 'x86_64'},
]


@pytest.fixture(name='utc', autouse=True)
def fixture_utc(set_timezone) -> None:
    """Host in UTC"""
    set_timezone('UTC')


@pytest.fixture(name='dnf4', autouse=True)
def fixture_dnf4(monkeypatch) -> None:
    """Host with dnf4"""
    monkeypatch.setattr(Dnf, 'is_dnf5', lambda _self=None: False)


class FakeRpm:
    """Replacement for run_command(): 'rpm -qa --queryformat' printing the requested tags of RPM_DATABASE.
    Like rpm, an unknown tag prints an error for each package but exits with 0"""
    def __init__(self, returncode=0) -> None:
        self.returncode = returncode
        self.queries = []

    def run(self, command, **_kwargs) -> subprocess.CompletedProcess:
        """Replacement for run_command()"""
        assert command[:-1] == ['/usr/bin/rpm', '--nodigest', '--nosignature', '-qa', '--queryformat']
        tags = re.findall(r'%\{(\w+)\}', command[-1])
        self.queries.append(tags)

        if self.returncode != 0:
            return subprocess.CompletedProcess(command, self.returncode, stdout='', stderr='error: cannot open Packages database in /var/lib/rpm\n')

        if any(tag not in TAGS for tag in tags):
            return subprocess.CompletedProcess(command, 0, stdout='', stderr='error: incorrect format: unknown tag\n' * len(RPM_DATABASE))

        stdout = ''.join('\t'.join(package.get(tag, '(none)') for tag in tags) + '\n' for package in RPM_DATABASE)
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr='')


def use_rpm(monkeypatch, rpm) -> FakeRpm:
    """Make run_command() run the given fake rpm"""
    monkeypatch.setattr(dnf_module, 'run_command', rpm.run)
    return rpm


def test_installed_packages_from_the_rpm_database(monkeypatch) -> None:
    """GPG keys skipped, sorted by name: name and version as before (epoch omitted when 0), then the package details"""
    rpm = use_rpm(monkeypatch, FakeRpm())

    assert Dnf().get_installed_packages() == [
        {'name': 'custom-tool', 'version': '2.0-1.x86_64', 'arch': 'x86_64', 'source_name': '', 'source_version': '',
         'vendor': '', 'modularity_label': ''},
        {'name': 'nginx', 'version': '1:1.24.0-' + NGINX_RELEASE + '.x86_64', 'arch': 'x86_64', 'source_name': 'nginx',
         'source_version': '1:1.24.0-' + NGINX_RELEASE, 'vendor': ROCKY, 'modularity_label': NGINX_MODULE},
        {'name': 'openssl-libs', 'version': '1:3.5.9-1.el9_9.x86_64', 'arch': 'x86_64', 'source_name': 'openssl',
         'source_version': '1:3.5.9-1.el9_9', 'vendor': ROCKY, 'modularity_label': ''},
        {'name': 'xorg-x11-fonts-75dpi', 'version': '7.5-33.el9.noarch', 'arch': 'noarch', 'source_name': 'xorg-x11-fonts',
         'source_version': '7.5-33.el9', 'vendor': ROCKY, 'modularity_label': ''},
        {'name': 'zlib', 'version': '1.2.11-41.el9.x86_64', 'arch': 'x86_64', 'source_name': 'zlib',
         'source_version': '1.2.11-41.el9', 'vendor': ROCKY, 'modularity_label': ''},
    ]
    assert rpm.queries == [TAGS]


def test_rpm_errors_with_a_zero_exit_code(monkeypatch) -> None:
    """No package read: error, an empty inventory is never returned"""
    use_rpm(monkeypatch, FakeRpm())

    with pytest.raises(LinupdateException, match='could not query the rpm database: error: incorrect format: unknown tag'):
        Dnf().query_rpm_database(['NAME', 'UNKNOWNTAG'])


def test_installed_packages_rpm_error(monkeypatch) -> None:
    """The error of rpm is reported"""
    use_rpm(monkeypatch, FakeRpm(returncode=1))

    with pytest.raises(LinupdateException, match='could not get installed packages: could not query the rpm database: error: cannot open'):
        Dnf().get_installed_packages()


@pytest.mark.parametrize('package_string, expected', [
    ('java-17-openjdk-headless-1:17.0.9.0.9-2.el9.x86_64', ('java-17-openjdk-headless', '1:17.0.9.0.9-2.el9.x86_64')),
    ('xorg-x11-fonts-75dpi-7.5-33.el9.noarch', ('xorg-x11-fonts-75dpi', '7.5-33.el9.noarch')),
    ('python3-3.9.18-1.el9.x86_64', ('python3', '3.9.18-1.el9.x86_64')),
    ('openssl-3.5.9-1.el9_9', ('openssl', '3.5.9-1.el9_9')),
    ('gpg-pubkey', ('', '')),
    ('broken-1.0', ('', '')),
    ('-1.0-1', ('', '')),
    ('', ('', '')),
])
def test_split_package_string(package_string, expected) -> None:
    """Name and version of a 'name-[epoch:]version-release[.arch]' string, empty values when not in this format"""
    assert Dnf.split_package_string(package_string) == expected


@pytest.mark.parametrize('path, dnf5', [('/usr/bin/dnf5', True), ('/usr/bin/dnf-3', False), ('/usr/bin/dnf', False)])
def test_dnf_version(monkeypatch, path, dnf5) -> None:
    """dnf is a link to dnf5 on Fedora 41+"""
    monkeypatch.undo()
    monkeypatch.setattr(dnf_module.os.path, 'realpath', lambda _path: path)

    assert Dnf.is_dnf5() == dnf5


def test_dnf4_queries_do_not_wait_for_other_dnf_commands(monkeypatch) -> None:
    """dnf4 gives up when another command has locked the metadata, it waits without limit by default"""
    commands = []

    def run(command, **_kwargs) -> subprocess.CompletedProcess:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout='', stderr='')

    monkeypatch.setattr(dnf_module, 'run_command', run)

    Dnf().run_dnf('history list')

    assert commands == [[DNF + 'history list']]


class FakeDnf5:
    """Host with dnf5: replacement for run_command(), records what each command finds in its own directory"""
    STATE = {
        'packages.toml': 'packages', 'nevras.toml': 'nevras', 'modules.toml': 'modules', 'system.toml': 'system',
        # Being written by a transaction
        'packages.toml.new': 'new packages',
        'groups.toml': 'groups', 'environments.toml': 'environments', 'transaction_history.sqlite': 'history'
    }

    def __init__(self, state_dir, options: str) -> None:
        self.config = 'skip_if_unavailable = 1\n' + options.format(state_dir=state_dir)
        self.state_dir = state_dir
        self.commands = []
        self.directories = []

        for name, content in self.STATE.items():
            (state_dir / name).write_text(content, encoding='utf-8')

    def run(self, command, env, **_kwargs) -> subprocess.CompletedProcess:
        """Replacement for run_command()"""
        directory = Path(env['XDG_CONFIG_HOME'])
        files = {str(path.relative_to(directory)): path.read_text(encoding='utf-8') for path in directory.rglob('*') if path.is_file()}
        self.directories.append(directory)

        # Its own lock file instead of the one of the transactions, for all the dnf commands
        assert files.pop('rpm/macros') == f'%_rpmlock_path {directory}/.rpm.lock\n'
        assert directory.stat().st_mode & 0o777 == 0o700

        if command == ['/usr/bin/dnf', '--dump-main-config']:
            return subprocess.CompletedProcess(command, 0, stdout=self.config, stderr='')

        self.commands.append((command[0].replace(str(directory), 'DIRECTORY'), files))
        return subprocess.CompletedProcess(command, 0, stdout='', stderr='')


COPIED_STATE = {name: FakeDnf5.STATE[name] for name in ('packages.toml', 'nevras.toml', 'modules.toml', 'system.toml')}


@pytest.mark.parametrize('arguments, options, expected, files', [
    # Fedora 41 to 43
    ('-q check-update', 'system_state_dir = {state_dir}\n', '--setopt=system_state_dir=DIRECTORY ', COPIED_STATE),
    # Fedora 44+
    ('-q check-update', 'skip_system_repo_lock = 0\nsystem_state_dir = {state_dir}\n', '--setopt=skip_system_repo_lock=1 --setopt=system_state_dir=DIRECTORY ', COPIED_STATE),
    # The history database is in the same directory
    ('history list', 'skip_system_repo_lock = 0\nsystem_state_dir = {state_dir}\n', '--setopt=skip_system_repo_lock=1 ', {}),
    # dnf5 exits with an error if an option is unknown
    ('-q check-update', '', '', {})
], ids=['fedora41', 'fedora44', 'history', 'unknown-options'])
def test_dnf5_queries_are_isolated_from_the_transactions(tmp_path, monkeypatch, arguments, options, expected, files) -> None:
    """The queries must not be blocked by the other dnf5 commands, or make them fail: they have their own lock, and a copy of the state
    files, without the ones being written by a transaction"""
    dnf5 = FakeDnf5(tmp_path, options)
    monkeypatch.setattr(Dnf, 'is_dnf5', lambda _self: True)
    monkeypatch.setattr(dnf_module, 'run_command', dnf5.run)

    Dnf().run_dnf(arguments)

    assert dnf5.commands == [('/usr/bin/dnf --disableplugin subscription-manager --setopt=color=never ' + expected + arguments, files)]
    assert {path.name: path.read_text(encoding='utf-8') for path in tmp_path.iterdir()} == FakeDnf5.STATE

    # The files of the query are removed
    assert len(dnf5.directories) == 2 and dnf5.directories[0] == dnf5.directories[1] and not dnf5.directories[0].exists()


def test_dnf5_query_without_state_file(tmp_path, monkeypatch) -> None:
    """No dnf5 transaction has been made yet: nothing to copy"""
    dnf5 = FakeDnf5(tmp_path, 'system_state_dir = {state_dir}/absent\n')
    monkeypatch.setattr(Dnf, 'is_dnf5', lambda _self: True)
    monkeypatch.setattr(dnf_module, 'run_command', dnf5.run)

    Dnf().run_dnf('-q check-update')

    assert dnf5.commands == [('/usr/bin/dnf --disableplugin subscription-manager --setopt=color=never --setopt=system_state_dir=DIRECTORY -q check-update', {})]


def test_queries_in_english_and_in_utc(monkeypatch, set_timezone) -> None:
    """The output of dnf does not depend on the language and the time zone of the host"""
    environments = []

    def run(command, **kwargs) -> subprocess.CompletedProcess:
        environments.append(kwargs['env'])
        return subprocess.CompletedProcess(command, 0, stdout='', stderr='')

    monkeypatch.setattr(dnf_module, 'run_command', run)
    set_timezone('Europe/Paris')
    monkeypatch.setenv('LC_ALL', 'fr_FR.UTF-8')
    monkeypatch.setenv('LANGUAGE', 'fr')
    monkeypatch.setenv('PATH', '/usr/bin')

    Dnf().run_dnf('history list')

    # The other variables are kept (e.g. proxy)
    assert {name: environments[0].get(name) for name in ('LC_ALL', 'LANGUAGE', 'TZ', 'PATH')} == {'LC_ALL': 'C.UTF-8', 'LANGUAGE': None, 'TZ': 'UTC', 'PATH': '/usr/bin'}


class FakeClock:
    """Replacement for the time module: the time only passes when sleeping"""
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        """Replacement for time.monotonic()"""
        return self.now

    def sleep(self, delay) -> None:
        """Replacement for time.sleep()"""
        self.now += delay


@pytest.fixture(name='clock')
def fixture_clock(monkeypatch) -> FakeClock:
    """Clock of the dnf backend"""
    clock = FakeClock()
    monkeypatch.setattr(dnf_module, 'time', clock)
    return clock


@pytest.fixture(name='statuses')
def fixture_statuses(monkeypatch) -> list:
    """Status messages printed by the dnf backend, without the repeated ones"""
    statuses = []

    def record(message: str) -> None:
        if statuses[-1:] != [message]:
            statuses.append(message)

    monkeypatch.setattr(dnf_module, 'save_status', lambda: record('saved'))
    monkeypatch.setattr(dnf_module, 'update_status', record)
    monkeypatch.setattr(dnf_module, 'restore_status', lambda: record('restored'))
    return statuses


WAITING_STATUSES = ['saved', 'Waiting for rpm or dnf lock to be released', 'restored']


@pytest.mark.parametrize('locked, returncode, waited', [
    (0, 0, 0),
    (3, 0, 3),
    # Another dnf command waiting for an answer: the error of dnf is returned after 60 seconds
    (10000, 200, 60)
])
def test_query_when_the_metadata_are_locked(monkeypatch, clock, statuses, locked, returncode, waited) -> None:
    """dnf4 exits with the code 200 when another dnf command has locked the metadata: tried again for a while, not without limit"""
    results = iter([200] * locked + [0])

    def run(command, **_kwargs) -> subprocess.CompletedProcess:
        code = next(results)
        return subprocess.CompletedProcess(command, code, stdout='', stderr='metadata already locked by 67\n' if code == 200 else '')

    monkeypatch.setattr(dnf_module, 'run_command', run)

    result = Dnf().run_dnf('history list')

    assert (result.returncode, result.stderr) == (returncode, 'metadata already locked by 67' if returncode == 200 else '')
    assert clock.now == 1000 + waited
    assert statuses == (WAITING_STATUSES if waited else [])


def test_run_command() -> None:
    """The output is returned as text, even if it is not valid UTF-8, with the exit code"""
    result = run_command([r"printf 'caf\303\251 caf\351'; echo error >&2; exit 3"], shell=True)

    assert (result.stdout, result.stderr, result.returncode) == ('caf\u00e9 caf\ufffd', 'error\n', 3)


@pytest.mark.parametrize('trap, timeout, expected', [
    # Like rpm, it closes its database before exiting: its end is waited for
    ("trap 'sleep 0.2; echo closed > result; exit 1' TERM", 60, 'closed'),
    # Still running after the delay (e.g. slow host): left alone, linupdate does not wait any longer
    ("trap '' TERM", 0.2, 'end')
])
def test_interrupted_command_is_not_killed(tmp_path, monkeypatch, trap, timeout, expected) -> None:
    """When linupdate is interrupted, the running command is asked to terminate and never killed: on EL8, an rpm command killed while
    it reads the rpm database leaves it locked for all the next ones"""
    script = trap + '; touch ready; while [ ! -e continue ]; do sleep 0.02; done; echo end > result'

    def interrupt() -> None:
        while not (tmp_path / 'ready').exists():
            time.sleep(0.01)

        os.kill(os.getpid(), signal.SIGUSR1)

    def stop(_signal, _frame) -> None:
        raise SystemExit(0)

    monkeypatch.setattr(dnf_module, 'INTERRUPTED_COMMAND_TIMEOUT', timeout)
    handler = signal.signal(signal.SIGUSR1, stop)

    try:
        threading.Thread(target=interrupt, daemon=True).start()

        with pytest.raises(SystemExit):
            run_command(['sh', '-c', script], cwd=str(tmp_path))
    finally:
        signal.signal(signal.SIGUSR1, handler)

    assert (tmp_path / 'result').exists() == (expected == 'closed')

    (tmp_path / 'continue').touch()

    for _ in range(3000):
        if (tmp_path / 'result').exists() and (tmp_path / 'result').stat().st_size > 0:
            break

        time.sleep(0.01)

    assert (tmp_path / 'result').read_text(encoding='utf-8') == expected + '\n'


def test_queries_have_no_input(tmp_path, monkeypatch) -> None:
    """The output of the queries is not displayed: a question of dnf (e.g. to accept the key of a repository) gets no answer instead
    of waiting for one nobody knows about"""
    fake_dnf = tmp_path / 'dnf'
    fake_dnf.write_text('#!/bin/sh\nread answer && echo "answer: $answer" || echo "no answer"\n', encoding='utf-8')
    fake_dnf.chmod(0o755)

    # Standard input of linupdate: something that could be read as an answer
    answers = tmp_path / 'answers'
    answers.write_text('y\n', encoding='utf-8')

    dnf = Dnf()
    dnf.dnf_command = str(fake_dnf)

    with open(str(answers), encoding='utf-8') as file:
        monkeypatch.setattr(dnf_module, 'run_command', lambda command, **options: run_command(command, **dict({'stdin': file}, **options)))

        assert dnf.run_dnf('makecache').stdout == 'no answer\n'


@pytest.mark.parametrize('returncode', [0, 1])
def test_clear_cache(monkeypatch, returncode) -> None:
    """The cache is cleared by dnf, its error is reported"""
    commands = []

    def run_dnf(_self, arguments) -> subprocess.CompletedProcess:
        commands.append(arguments)
        return subprocess.CompletedProcess(arguments, returncode, stdout='', stderr='clean command already locked')

    monkeypatch.setattr(Dnf, 'run_dnf', run_dnf)

    if returncode == 0:
        Dnf().clear_cache()
    else:
        with pytest.raises(LinupdateException, match='Error while clearing dnf cache: clean command already locked'):
            Dnf().clear_cache()

    assert commands == ['clean all']


@pytest.mark.parametrize('lock_file, exclusive', [
    # Transaction of any tool, unlike the queries of rpm
    ('/var/lib/rpm/.rpm.lock', True),
    # Command of dnf5 5.4+, even a query
    ('/var/lib/dnf/system-repo.lock', False),
    ('/usr/lib/sysimage/libdnf5/system-repo.lock', False)
])
def test_wait_for_lock(monkeypatch, clock, statuses, lock_file, exclusive) -> None:
    """An update waits for the other rpm and dnf commands to end, but not without limit (one may be waiting for an answer)"""
    monkeypatch.setattr(Lock, 'is_posix_locked', lambda path, exclusive_only=True: (path, exclusive_only) == (lock_file, exclusive) and clock.now < 1300)

    Dnf().wait_for_lock()

    assert clock.now == 1300
    assert statuses == WAITING_STATUSES

    monkeypatch.setattr(Lock, 'is_posix_locked', lambda path, exclusive_only=True: (path, exclusive_only) == (lock_file, exclusive))

    with pytest.raises(LinupdateException, match='another rpm or dnf command has been running, or waiting for an answer, for more than 10 minutes'):
        Dnf().wait_for_lock()

    assert clock.now == 1900


def test_update_waits_for_the_lock_before_each_package(tmp_path, monkeypatch) -> None:
    """The lock is checked before each package: another dnf command can start between two of them"""
    steps = []
    fake_dnf = tmp_path / 'dnf'
    fake_dnf.write_text('#!/bin/sh\necho "$2" >> ' + str(tmp_path / 'updated') + '\n', encoding='utf-8')
    fake_dnf.chmod(0o755)

    def wait_for_lock(_self) -> None:
        updated = tmp_path / 'updated'
        steps.append(updated.read_text(encoding='utf-8').split() if updated.exists() else [])

        if len(steps) == 3:
            raise LinupdateException('another dnf command is running')

    monkeypatch.setattr(Dnf, 'wait_for_lock', wait_for_lock)
    monkeypatch.setattr(Dnf, 'get_installed_versions', lambda _self, _name: [])

    dnf = Dnf()
    dnf.dnf_command = str(fake_dnf)
    dnf.update_log = str(tmp_path / 'log')
    packages = [{'name': name, 'current_version': '1-1', 'target_version': '2-1', 'install': True} for name in ('bash', 'curl', 'zlib')]

    with pytest.raises(LinupdateException, match='another dnf command is running'):
        dnf.update(packages)

    assert steps == [[], ['bash-2-1'], ['bash-2-1', 'curl-2-1']]
    assert dnf.summary['update']['success']['count'] == 2


class FakeDnf:
    """Replacement for run_command(): dnf and rpm commands, records those of dnf"""
    def __init__(self, check_update='', advisories='', installed=(), returncode=None, stderr='') -> None:
        self.check_update = check_update
        self.advisories = advisories
        # (install time, name, epoch, version, release, architecture)
        self.installed = installed
        self.returncode = returncode
        self.stderr = stderr
        # Packages of the repositories
        self.repoquery = 'baseos\n'
        self.commands = []

    def run(self, command, **kwargs) -> subprocess.CompletedProcess:
        """Replacement for run_command()"""
        if command[0] == '/usr/bin/rpm':
            return subprocess.CompletedProcess(command, 0, stdout=''.join('\t'.join(package) + '\n' for package in self.installed), stderr='')

        # Output in English and dates in UTC, whatever the configuration of the host
        assert (kwargs['env']['LC_ALL'], kwargs['env']['TZ'], 'LANGUAGE' in kwargs['env']) == ('C.UTF-8', 'UTC', False)
        assert command[0].startswith(DNF)

        self.commands.append(command[0][len(DNF):])

        if 'check-update' in command[0]:
            # Exit code of dnf: 100 if there are updates
            returncode = self.returncode if self.returncode is not None else 100 if self.check_update.strip() else 0
            return subprocess.CompletedProcess(command, returncode, stdout=self.check_update, stderr=self.stderr)

        output = self.advisories if 'updateinfo' in command[0] else self.repoquery
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr=self.stderr)


def use_dnf(monkeypatch, *args, **kwargs) -> FakeDnf:
    """Make run_command() run the given fake dnf"""
    dnf = FakeDnf(*args, **kwargs)
    monkeypatch.setattr(dnf_module, 'run_command', dnf.run)
    monkeypatch.setattr(dnf_module.platform, 'machine', lambda: 'x86_64')
    return dnf


# Outputs of 'dnf check-update': dnf4 begins with an empty line and can end with other lines, dnf5 begins with a title. A package present
# in two repositories is listed twice. nginx is installed for two architectures
DNF4_CHECK_UPDATE = """
Security: kernel-core-5.14.0-503.el9.x86_64 is an installed security update
Security: kernel-core-5.14.0-427.el9.x86_64 is the currently running version
curl.x86_64                       8.11.1-4.el9                       updates
curl.x86_64                       8.11.1-4.el9                       baseos
nginx.i686                        2:1.28.0-1.el9                     updates
nginx.x86_64                      2:1.28.0-1.el9                     updates
zlib-ng.x86_64                    2.2.4-3.el9                        baseos
Obsoleting Packages
lab-new.noarch                    1.0-1                              lab
    lab-old.noarch                1.0-1                              @System
"""
DNF5_CHECK_UPDATE = """Upgrades
curl.x86_64    8.11.1-4.el9   baseos
curl.x86_64    8.11.1-4.el9   updates
nginx.i686     2:1.28.0-1.el9 updates
nginx.x86_64   2:1.28.0-1.el9 updates
zlib-ng.x86_64 2.2.4-3.el9    baseos

Obsoletes
lab-new.noarch 1.0-1          lab
  lab-old.noarch 1.0-1        @System
"""

# Security updates not installed yet, by advisory: also the versions older than the one an update would install
DNF4_ADVISORIES = """RHSA-2026:1234 Important/Sec. curl-8.11.1-3.el9.x86_64
RHSA-2026:1240 Moderate/Sec.  curl-8.11.1-4.el9.x86_64
RHSA-2026:1236 Low/Sec.       zlib-ng-1:2.2.4-3.el9.x86_64
"""
DNF5_ADVISORIES = """FEDORA-2026-1234 security Important curl-8.11.1-3.el9.x86_64    2026-12-01 00:00:00
FEDORA-2026-1240 security Moderate  curl-8.11.1-4.el9.x86_64    2026-12-02 00:00:00
FEDORA-2026-1236 security Low       zlib-ng-1:2.2.4-3.el9.x86_64 2026-12-01 00:00:00
"""

# nginx.x86_64 was installed first
INSTALLED = [
    ('1700000000', 'nginx', '2', '1.26.0', '1.el9', 'x86_64'), ('1700000009', 'nginx', '2', '1.26.0', '1.el9', 'i686'),
    ('1700000000', 'curl', '(none)', '8.11.1', '2.el9', 'x86_64'), ('1700000000', 'zlib-ng', '0', '2.2.3', '1.el9', 'x86_64'),
    ('1700000000', 'lab-old', '(none)', '1.0', '1', 'noarch')
]


@pytest.mark.parametrize('check_update, advisories', [(DNF4_CHECK_UPDATE, DNF4_ADVISORIES), (DNF5_CHECK_UPDATE, DNF5_ADVISORIES)], ids=['dnf4', 'dnf5'])
def test_available_packages(monkeypatch, check_update, advisories) -> None:
    """Updates of the installed packages, each one once, the main architecture of the host first: the reposerver keeps one version per
    name. The epoch is omitted when it is 0 or not set. The packages replacing other ones are not updates"""
    use_dnf(monkeypatch, check_update, advisories, INSTALLED)

    assert Dnf().get_available_packages() == [
        {'name': 'curl', 'current_version': '8.11.1-2.el9.x86_64', 'target_version': '8.11.1-4.el9.x86_64', 'repository': 'baseos', 'security': True},
        {'name': 'nginx', 'current_version': '2:1.26.0-1.el9.x86_64', 'target_version': '2:1.28.0-1.el9.x86_64', 'repository': 'updates', 'security': False},
        {'name': 'nginx', 'current_version': '2:1.26.0-1.el9.i686', 'target_version': '2:1.28.0-1.el9.i686', 'repository': 'updates', 'security': False},
        {'name': 'zlib-ng', 'current_version': '2.2.3-1.el9.x86_64', 'target_version': '2.2.4-3.el9.x86_64', 'repository': 'baseos', 'security': True}
    ]


def test_available_packages_on_several_lines(monkeypatch) -> None:
    """dnf4 cuts the lines with the longest name or version when the columns are just too wide for 80 characters"""
    use_dnf(monkeypatch, """
curl.x86_64                              8.11.1-4.el9                  appstream
NetworkManager-initscripts-updown.noarch
                                         1:1.54.0-3.el9                appstream
python3-gobject-base-noarch.noarch       3.40.1-20260101git1234567.el9
                                                                       appstream
python3-setuptools-wheel-extended.noarch
                                         53.0.0-20260101git1234567.el9
                                                                       appstream
Obsoleting Packages
lab-new.noarch                           1.0-1                         appstream
    lab-old-with-a-very-long-name.noarch
                                         1.0-1                         @System
""", '', [
        ('1', 'curl', '0', '8.11.1', '2.el9', 'x86_64'), ('1', 'NetworkManager-initscripts-updown', '1', '1.52.0', '1.el9', 'noarch'),
        ('1', 'python3-gobject-base-noarch', '0', '3.40.1', '1.el9', 'noarch'), ('1', 'python3-setuptools-wheel-extended', '0', '53.0.0', '1.el9', 'noarch'),
        ('1', 'lab-old-with-a-very-long-name', '0', '0.9', '1', 'noarch')
    ])

    assert [(package['name'], package['target_version'], package['repository']) for package in Dnf().get_available_packages()] == [
        ('NetworkManager-initscripts-updown', '1:1.54.0-3.el9.noarch', 'appstream'),
        ('curl', '8.11.1-4.el9.x86_64', 'appstream'),
        ('python3-gobject-base-noarch', '3.40.1-20260101git1234567.el9.noarch', 'appstream'),
        ('python3-setuptools-wheel-extended', '53.0.0-20260101git1234567.el9.noarch', 'appstream')
    ]


@pytest.mark.parametrize('cached, options', [(False, ''), (True, "-C '--setopt=*.skip_if_unavailable=1' ")])
def test_available_packages_commands(monkeypatch, cached, options) -> None:
    """From the cache only when requested: a repository unavailable does not prevent the updates of the other ones from being listed"""
    dnf = use_dnf(monkeypatch, DNF4_CHECK_UPDATE, DNF4_ADVISORIES, INSTALLED)

    Dnf().get_available_packages(True, cached)

    assert dnf.commands == [options + '-q check-update', options + 'updateinfo list --updates --security -q']


def test_available_packages_error(monkeypatch) -> None:
    """Error of dnf (e.g. repository unavailable): the exit code is neither 0 nor 100"""
    use_dnf(monkeypatch, returncode=1, stderr="Error: Failed to download metadata for repo 'other'\n")

    with pytest.raises(LinupdateException, match="could not retrieve available packages list: Error: Failed to download metadata for repo 'other'"):
        Dnf().get_available_packages()


def test_no_available_package(monkeypatch) -> None:
    """No update"""
    use_dnf(monkeypatch)

    assert not Dnf().get_available_packages()
    assert not Dnf().get_available_packages(cached=True)


def test_no_available_package_without_metadata(monkeypatch) -> None:
    """Without any metadata in cache, dnf returns no update rather than an error: the updates already known by the reposerver must not
    be replaced by an empty list"""
    dnf = use_dnf(monkeypatch, stderr='Warning: cache does not exist\n')
    dnf.repoquery = ''

    with pytest.raises(LinupdateException, match='no package found in the repositories, .*\n.*cache does not exist'):
        Dnf().get_available_packages(cached=True)


def test_security_updates_error_is_not_blocking(monkeypatch, capsys) -> None:
    """The packages are just not flagged as security updates"""
    monkeypatch.setattr(dnf_module, 'run_command', lambda command, **_kwargs: subprocess.CompletedProcess(command, 1, stdout='', stderr='unknown command\n'))

    assert Dnf().get_security_update_package_names() == set()
    assert 'Could not determine security updates: unknown command' in capsys.readouterr().out


def test_available_version(monkeypatch) -> None:
    """Version an update would install, empty if there is none"""
    use_dnf(monkeypatch, DNF4_CHECK_UPDATE)

    assert Dnf().get_available_version('nginx') == '2:1.28.0-1.el9.x86_64'
    assert Dnf().get_available_version('nginx.i686') == '2:1.28.0-1.el9.i686'
    assert Dnf().get_available_version('curl') == '8.11.1-4.el9.x86_64'
    assert Dnf().get_available_version('lab-new') == ''


@pytest.mark.parametrize('output, versions', [
    ('1700000000 1:1.24.0-9.el9.x86_64\n', ['1:1.24.0-9.el9.x86_64']),
    ('1700000000 0:1.2.11-41.el9.x86_64\n', ['1.2.11-41.el9.x86_64']),
    ('1700000000 (none):2.0-1.x86_64\n', ['2.0-1.x86_64']),
    # Several kernels, in the order of the rpm database
    ('1700000000 (none):5.14.0-427.el9.x86_64\n1700000500 (none):5.14.0-503.el9.x86_64\n1690000000 (none):5.14.0-362.el9.x86_64\n',
     ['5.14.0-503.el9.x86_64', '5.14.0-427.el9.x86_64', '5.14.0-362.el9.x86_64'])
])
def test_installed_versions(monkeypatch, output, versions) -> None:
    """The versions hold the epoch, omitted when 0 or not set, as in the inventory. The current version is the last installed one"""
    monkeypatch.setattr(dnf_module, 'run_command', lambda command, **_kwargs: subprocess.CompletedProcess(command, 0, stdout=output, stderr=''))

    assert Dnf().get_installed_versions('foo') == versions
    assert Dnf().get_current_version('foo') == versions[0]


def test_installed_versions_of_a_package_not_installed(monkeypatch) -> None:
    """Error with the message of rpm, printed on its standard output"""
    monkeypatch.setattr(dnf_module, 'run_command', lambda command, **_kwargs: subprocess.CompletedProcess(command, 1, stdout='package foo is not installed\n', stderr=''))

    with pytest.raises(LinupdateException, match='could not retrieve current version of package foo: package foo is not installed'):
        Dnf().get_current_version('foo')


@pytest.mark.parametrize('output, repository', [('updates\nbaseos\n', 'baseos'), ('updates\n', 'updates'), ('', 'Unknown')])
def test_source_repository(monkeypatch, output, repository) -> None:
    """A package can be in several repositories: the same one is always returned"""
    dnf = use_dnf(monkeypatch)
    dnf.repoquery = output

    assert Dnf().get_source_repository('nginx', '2:1.28.0-1.el9.x86_64') == repository


def test_update_cache(monkeypatch, capsys) -> None:
    """The metadata of all the repositories are downloaded. A repository unavailable is not an error, but it is printed, once: dnf5
    prints an error for each attempt. The other messages of dnf on its error output are not printed"""
    dnf = use_dnf(monkeypatch, stderr=(
        'Updating and loading repositories:\n other 100% |   0.0   B/s |   0.0   B |  00m00s\n'
        '>>> Status code: 404 for http://127.0.0.1/absent/repodata/repomd.xml\n>>> Status code: 404 for http://127.0.0.1/absent/repodata/repomd.xml\n'
        'Repositories loaded.\n'
    ))

    Dnf().update_cache()

    assert dnf.commands == ["makecache '--setopt=*.metadata_expire=1' '--setopt=*.skip_if_unavailable=1'"]
    output = capsys.readouterr().out
    assert output.count('Status code: 404') == 1
    assert 'epositories' not in output and '100%' not in output


def test_update_cache_is_quiet_without_warning(monkeypatch, capsys) -> None:
    """Nothing is printed when all the repositories are available. A plugin not installed that cannot be disabled is not a warning"""
    use_dnf(monkeypatch, stderr='No matches found for the following disable plugin patterns: subscription-manager\n')

    Dnf().update_cache()

    assert capsys.readouterr().out == ''


@pytest.mark.parametrize('installed_versions, updated', [
    (['1.0-1.x86_64'], True),
    (['1.1-1.x86_64'], False),
    # Last installed for another architecture, or older kernel installed again
    (['1.0-1.i686', '1.1-1.x86_64'], False)
])
def test_update_skips_a_version_already_installed(monkeypatch, tmp_path, installed_versions, updated) -> None:
    """A package already updated meanwhile (e.g. as a dependency) is not updated again"""
    dnf = Dnf()
    dnf.update_log = str(tmp_path / 'update-package.log')
    commands = []
    monkeypatch.setattr(dnf, 'get_installed_versions', lambda _package: installed_versions)

    def popen(command, **_kwargs) -> SimpleNamespace:
        commands.append(command)
        return SimpleNamespace(returncode=0, stdout=io.StringIO('Complete!\n'), wait=lambda: 0)

    monkeypatch.setattr(dnf_module.subprocess, 'Popen', popen)

    dnf.update([{'name': 'foo', 'current_version': '1.0-1.x86_64', 'target_version': '1.1-1.x86_64', 'install': True}])

    assert bool(commands) is updated
    assert dnf.summary['update']['success']['count'] == 1


def test_update_output_that_is_not_utf8(monkeypatch, tmp_path) -> None:
    """The scripts of the packages may print anything: the update must not be interrupted"""
    monkeypatch.setattr(Dnf, 'get_installed_versions', lambda self, package: ['1.0-1.x86_64'])
    monkeypatch.setattr(Dnf, 'wait_for_lock', lambda self: None)
    monkeypatch.setattr(Dnf, 'get_update_command', lambda self, pkg, dry_run: r"printf 'caf\351\n'")

    dnf = Dnf()
    dnf.update_log = str(tmp_path / 'update.log')
    dnf.update([{'name': name, 'current_version': '1.0-1.x86_64', 'target_version': '1.1-1.x86_64', 'install': True} for name in ('nginx', 'curl')])

    packages = dnf.summary['update']['success']['packages']
    assert list(packages) == ['nginx', 'curl']
    assert 'caf\ufffd' in packages['nginx']['log']
