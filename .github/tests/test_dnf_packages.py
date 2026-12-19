"""Unit tests for the dnf backend: installed packages read from the rpm database and packages of the dnf history."""

import re
import subprocess

import pytest

from src.controllers.linupdate_exception import LinupdateException
from src.controllers.package import dnf as dnf_module
from src.controllers.package.dnf import Dnf

ROCKY = 'Rocky Enterprise Software Foundation'
NGINX_RELEASE = '9.module+el9.9.0+40426+33f86305.1.rocky.0.1'
NGINX_MODULE = 'nginx:1.24:9090020261111140603:9'
TAGS = ['NAME', 'EPOCH', 'VERSION', 'RELEASE', 'ARCH', 'SOURCERPM', 'VENDOR', 'MODULARITYLABEL']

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


class FakeRpm:
    """Replacement for subprocess.run(): 'rpm -qa --queryformat' printing the requested tags of RPM_DATABASE.
    Like rpm, an unknown tag prints an error for each package but exits with 0"""
    def __init__(self, returncode=0) -> None:
        self.returncode = returncode
        self.queries = []

    def run(self, command, **_kwargs) -> subprocess.CompletedProcess:
        """Replacement for subprocess.run()"""
        assert command[:3] == ['/usr/bin/rpm', '-qa', '--queryformat']
        tags = re.findall(r'%\{(\w+)\}', command[3])
        self.queries.append(tags)

        if self.returncode != 0:
            return subprocess.CompletedProcess(command, self.returncode, stdout='', stderr='error: cannot open Packages database in /var/lib/rpm\n')

        if any(tag not in TAGS for tag in tags):
            return subprocess.CompletedProcess(command, 0, stdout='', stderr='error: incorrect format: unknown tag\n' * len(RPM_DATABASE))

        stdout = ''.join('\t'.join(package.get(tag, '(none)') for tag in tags) + '\n' for package in RPM_DATABASE)
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr='')


def use_rpm(monkeypatch, rpm) -> FakeRpm:
    """Make subprocess.run() run the given fake rpm"""
    monkeypatch.setattr(dnf_module.subprocess, 'run', rpm.run)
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


# dnf4 'history info' output (spaces are kept as printed by dnf)
DNF4_HISTORY = """Transaction ID : 7
Begin time     : Mon 07 Dec 2026 10:15:30 AM UTC
Begin rpmdb    : 545:91a1c6ab5e4b4ff2a08d8ac2b1d2f60a2c4e2d0f
End time       : Mon 07 Dec 2026 10:16:02 AM UTC (32 seconds)
End rpmdb      : 549:0c8fe2d11a1b3e1d5b0e8d1f5c4d55a1c9e8f7a6
User           : root <root>
Return-Code    : Success
Releasever     : 9
Command Line   : install java-17-openjdk-headless xorg-x11-fonts-75dpi
Comment        :
Packages Altered:
    Install       java-17-openjdk-headless-1:17.0.9.0.9-2.el9.x86_64 @appstream
    Dep-Install   xorg-x11-fonts-75dpi-7.5-33.el9.noarch            @appstream
    Upgrade       nginx-2:1.26.2-1.el9.ngx.x86_64                   @nginx-stable
    Upgraded      nginx-2:1.26.1-1.el9.ngx.x86_64                   @@System
"""

# dnf5 (Fedora 41+) layout handled by parse_history(): 'Packages altered' and a 'Reason' column before the repository
DNF5_HISTORY = """Transaction ID : 3
Begin time     : Mon 07 Dec 2026 10:15:30 AM UTC
Description    : dnf upgrade python3-pip
Packages altered:
  Action   Package                                   Reason       Repository
  Upgrade  python3-pip-wheel-24.3.1-2.fc41.noarch    Dependency   updates
  Replaced python3-pip-wheel-24.2-1.fc41.noarch      Dependency   @System
"""


def use_history(monkeypatch, output) -> None:
    """Make subprocess.run() return the given 'dnf history info' output"""
    monkeypatch.setattr(dnf_module.subprocess, 'run', lambda command, **_kwargs: subprocess.CompletedProcess(command, 0, stdout=output, stderr=''))


def test_history_names_containing_digits_and_repository_containing_the_name(monkeypatch) -> None:
    """Name followed by a dash and a digit kept whole, repository not altered by the package name"""
    use_history(monkeypatch, DNF4_HISTORY)

    events = Dnf().parse_history(['7'])

    assert len(events) == 1
    assert events[0]['date_start'] == '2026-12-07'
    assert events[0]['command'] == 'install java-17-openjdk-headless xorg-x11-fonts-75dpi'
    assert events[0]['installed'] == [{'name': 'java-17-openjdk-headless', 'version': '1:17.0.9.0.9-2.el9.x86_64', 'repo': '@appstream'}]
    assert events[0]['dep_installed'] == [{'name': 'xorg-x11-fonts-75dpi', 'version': '7.5-33.el9.noarch', 'repo': '@appstream'}]
    assert events[0]['upgraded'] == [{'name': 'nginx', 'version': '2:1.26.2-1.el9.ngx.x86_64', 'repo': '@nginx-stable'}]


def test_history_dnf5_repository_is_the_last_field(monkeypatch) -> None:
    """dnf5 'Reason' column skipped"""
    use_history(monkeypatch, DNF5_HISTORY)

    events = Dnf().parse_history(['3'])

    assert events[0]['upgraded'] == [{'name': 'python3-pip-wheel', 'version': '24.3.1-2.fc41.noarch', 'repo': 'updates'}]


# Begin time of each transaction of the history, by Id
TRANSACTIONS = {'3': 'Thu 03 Dec 2026 10:15:30 AM UTC', '2': 'Wed 02 Dec 2026 10:15:30 AM UTC', '1': 'Tue 01 Dec 2026 10:15:30 AM UTC'}


def use_transactions(monkeypatch, begin_times: dict) -> list:
    """Make 'dnf history info <id>' return DNF4_HISTORY with the begin time of this id, return the list of the ids read"""
    ids_read = []

    def run(command, **_kwargs) -> subprocess.CompletedProcess:
        history_id = command[0].split()[-1]
        ids_read.append(history_id)
        output = DNF4_HISTORY.replace('Transaction ID : 7', 'Transaction ID : ' + history_id).replace('Mon 07 Dec 2026 10:15:30 AM UTC', begin_times[history_id])
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr='')

    monkeypatch.setattr(dnf_module.subprocess, 'run', run)
    return ids_read


def dates(events: list) -> list:
    """Start date of each event"""
    return [event['date_start'] for event in events]


def test_history_ids_newest_first(monkeypatch) -> None:
    """History Ids sorted by number, the newest first, whatever the order of 'dnf history list', other lines ignored"""
    monkeypatch.setattr(dnf_module.subprocess, 'run', lambda command, **_kwargs: subprocess.CompletedProcess(command, 0, stdout='9\n10\nID\n100\n2\n\n', stderr=''))

    assert Dnf().get_history() == ['100', '10', '9', '2']


def test_history_whole_oldest_first(monkeypatch) -> None:
    """Without the last event received by the reposerver, every entry is read, the events are returned the oldest first"""
    ids_read = use_transactions(monkeypatch, TRANSACTIONS)

    assert dates(Dnf().parse_history(['3', '2', '1'])) == ['2026-12-01', '2026-12-02', '2026-12-03']
    assert ids_read == ['3', '2', '1']


def test_history_stops_at_the_latest_event_received(monkeypatch) -> None:
    """The entries older than the last event received by the reposerver are not read"""
    ids_read = use_transactions(monkeypatch, TRANSACTIONS)

    assert dates(Dnf().parse_history(['3', '2', '1'], {'date': '2026-12-02', 'time': '10:15:30'})) == ['2026-12-03']
    assert ids_read == ['3', '2']


def test_history_nothing_new(monkeypatch) -> None:
    """Nothing to send when the last event received by the reposerver is the newest entry, only this entry is read"""
    ids_read = use_transactions(monkeypatch, TRANSACTIONS)

    assert not Dnf().parse_history(['3', '2', '1'], {'date': '2026-12-03', 'time': '10:15:30'})
    assert ids_read == ['3']


def test_history_does_not_compare_dates(monkeypatch) -> None:
    """An entry made after the last event received is returned even with an older date (clock set back): the parsing
    stops at the entry of this event, not at the first older date"""
    use_transactions(monkeypatch, dict(TRANSACTIONS, **{'3': 'Sun 01 Nov 2026 10:15:30 AM UTC'}))

    assert dates(Dnf().parse_history(['3', '2', '1'], {'date': '2026-12-02', 'time': '10:15:30'})) == ['2026-11-01']


def test_history_latest_event_not_found(monkeypatch) -> None:
    """Whole history when the last event received by the reposerver is not in it (e.g. dnf history database reset)"""
    use_transactions(monkeypatch, TRANSACTIONS)

    assert dates(Dnf().parse_history(['3', '2', '1'], {'date': '2026-01-01', 'time': '00:00:00'})) == ['2026-12-01', '2026-12-02', '2026-12-03']


@pytest.mark.parametrize('output, version', [
    ('1:1.24.0-9.el9.x86_64', '1:1.24.0-9.el9.x86_64'),
    ('0:1.2.11-41.el9.x86_64', '1.2.11-41.el9.x86_64'),
    ('(none):2.0-1.x86_64', '2.0-1.x86_64'),
])
def test_current_and_available_versions_hold_the_epoch(monkeypatch, output, version) -> None:
    """The current and available versions hold the epoch, omitted when 0 or not set, as in the inventory"""
    commands = []

    def run(command, **_kwargs) -> subprocess.CompletedProcess:
        commands.append(command[0])
        return subprocess.CompletedProcess(command, 0, stdout=output + '\n', stderr='')

    monkeypatch.setattr(dnf_module.subprocess, 'run', run)

    assert Dnf().get_current_version('nginx') == version
    assert Dnf().get_available_version('nginx') == version
    assert all('%{epoch}:%{version}' in command for command in commands)


def test_available_packages_hold_the_epoch(monkeypatch) -> None:
    """The current and target versions of the packages to update hold the epoch, omitted when 0"""
    repoquery = 'nginx 1:1.24.0-9.el9.x86_64 appstream\nzlib 0:1.2.13-1.el9.x86_64 baseos\n'
    installed = {'nginx': '1:1.22.1-1.el9.x86_64', 'zlib': '(none):1.2.11-41.el9.x86_64'}

    def run(command, **_kwargs) -> subprocess.CompletedProcess:
        if command[0].startswith('/usr/bin/rpm'):
            return subprocess.CompletedProcess(command, 0, stdout=installed[command[0].split(' ')[-1]], stderr='')
        return subprocess.CompletedProcess(command, 0, stdout=repoquery, stderr='')

    monkeypatch.setattr(dnf_module.subprocess, 'run', run)
    monkeypatch.setattr(Dnf, 'get_security_update_package_names', lambda _self: set())

    assert [(package['name'], package['current_version'], package['target_version']) for package in Dnf().get_available_packages()] == [
        ('nginx', '1:1.22.1-1.el9.x86_64', '1:1.24.0-9.el9.x86_64'),
        ('zlib', '1.2.11-41.el9.x86_64', '1.2.13-1.el9.x86_64'),
    ]
