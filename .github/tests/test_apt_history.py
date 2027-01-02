"""Unit tests for apt history parsing (packages history sent to the reposerver)."""

import bz2
import gzip
import lzma
import os

import pytest

from src.controllers.package import apt as apt_module
from src.controllers.package.apt import Apt
from src.controllers.package.history import History

# Excerpt of /var/log/apt/history.log, the last event is incomplete (still being written)
HISTORY = '''
Start-Date: 2024-05-02  10:00:01
Commandline: apt-get install -y cowsay
Install: cowsay:all (3.03+dfsg2-8), libtext-charwidth-perl:amd64 (0.04-11, automatic)
End-Date: 2024-05-02  10:00:05

Start-Date: 2024-05-03  11:00:01
Commandline: /usr/bin/apt-get -y upgrade
Requested-By: admin (1000)
Upgrade: libc6:amd64 (2.36-9+deb12u4, 2.36-9+deb12u7), curl:amd64 (7.88.1-10+deb12u5, 7.88.1-10+deb12u8)
End-Date: 2024-05-03  11:00:30

Start-Date: 2024-05-04  12:00:01
Commandline: apt-get purge -y cowsay
Purge: cowsay:all (3.03+dfsg2-8)
End-Date: 2024-05-04  12:00:02

Start-Date: 2024-05-05  13:00:01
Commandline: apt-get install -y nginx
'''

EXPECTED_EVENTS = [
    {
        'date_start': '2024-05-02', 'time_start': '10:00:01',
        'date_end': '2024-05-02', 'time_end': '10:00:05',
        'command': 'apt-get install -y cowsay',
        'installed': [
            {'name': 'cowsay', 'version': '3.03+dfsg2-8'},
            {'name': 'libtext-charwidth-perl', 'version': '0.04-11'}
        ]
    },
    {
        'date_start': '2024-05-03', 'time_start': '11:00:01',
        'date_end': '2024-05-03', 'time_end': '11:00:30',
        'command': '/usr/bin/apt-get -y upgrade',
        'upgraded': [
            {'name': 'libc6', 'version': '2.36-9+deb12u7'},
            {'name': 'curl', 'version': '7.88.1-10+deb12u8'}
        ]
    },
    {
        'date_start': '2024-05-04', 'time_start': '12:00:01',
        'date_end': '2024-05-04', 'time_end': '12:00:02',
        'command': 'apt-get purge -y cowsay',
        'purged': [
            {'name': 'cowsay', 'version': '3.03+dfsg2-8'}
        ]
    }
]


# history.log written after the rotation of the HISTORY file
CURRENT_HISTORY = '''
Start-Date: 2024-06-01  09:00:01
Commandline: apt-get install -y curl
Install: curl:amd64 (7.88.1-10+deb12u8)
End-Date: 2024-06-01  09:00:03
'''

CURRENT_EVENT = {
    'date_start': '2024-06-01', 'time_start': '09:00:01',
    'date_end': '2024-06-01', 'time_end': '09:00:03',
    'command': 'apt-get install -y curl',
    'installed': [
        {'name': 'curl', 'version': '7.88.1-10+deb12u8'}
    ]
}


def latest(event: dict) -> dict:
    """Start date and time of an event, as returned by the reposerver for the last event it received"""
    return {'date': event['date_start'], 'time': event['time_start']}


def write_history(tmp_path, current: str = CURRENT_HISTORY) -> list:
    """Rotated history file (HISTORY) and current one, the newest first as returned by get_history()"""
    rotated = tmp_path / 'history.log.1.gz'
    with gzip.open(str(rotated), 'wt', encoding='utf-8') as file:
        file.write(HISTORY)
    history = tmp_path / 'history.log'
    history.write_text(current, encoding='utf-8')
    return [str(history), str(rotated)]


def use_installed_packages(monkeypatch, packages: dict) -> None:
    """Packages installed on the host: {name: version}"""
    monkeypatch.setattr(Apt, 'get_installed_packages', lambda _self: [{'name': name, 'version': version} for name, version in packages.items()])


@pytest.fixture(autouse=True)
def fixture_host(monkeypatch) -> None:
    """Host whose architecture is amd64, without the packages of the history"""
    monkeypatch.setattr(Apt, 'get_native_architecture', lambda _self: 'amd64')
    use_installed_packages(monkeypatch, {})


def changes(events: list) -> list:
    """Start time of each event, with its packages by state: {state: 'name version, ...'}"""
    return [
        (event['time_start'], {
            state: ', '.join(package['name'] + ' ' + package['version'] for package in event[state])
            for state in History.INSTALLED + History.REMOVED if state in event
        })
        for event in events
    ]


def parse_text(tmp_path, text: str) -> list:
    """Events of a history.log holding the given text"""
    history = tmp_path / 'history.log'
    history.write_text(text, encoding='utf-8')
    return Apt().parse_history([str(history)])


@pytest.mark.parametrize('line, position, expected', [
    # Single package
    ('nginx:amd64 (1.22.1-9)', 0, [('nginx', '1.22.1-9')]),
    # Several packages: with an upgrade, the new version is the second one, after the previous one
    ('libc6:amd64 (2.35-0ubuntu3.7, 2.35-0ubuntu3.8), libc6-dev:amd64 (2.35-0ubuntu3.7, 2.35-0ubuntu3.8)', 1,
     [('libc6', '2.35-0ubuntu3.8'), ('libc6-dev', '2.35-0ubuntu3.8')]),
    # Automatically installed dependency
    ('cowsay:all (3.03+dfsg2-8), libtext-charwidth-perl:amd64 (0.04-11, automatic)', 0,
     [('cowsay', '3.03+dfsg2-8'), ('libtext-charwidth-perl', '0.04-11')]),
    # Downgrade: new version, then previous one
    ('openssl:amd64 (3.0.13-1, 3.0.11-1)', 1, [('openssl', '3.0.11-1')]),
    ('openssl:amd64 (3.0.13-1, 3.0.11-1)', 0, [('openssl', '3.0.13-1')]),
    # Packages of a foreign architecture: named as in the inventory, they can be installed besides those of the host
    ('libc6:amd64 (2.36-9, 2.36-10), libc6:i386 (2.36-9, 2.36-10), gcc-12-base:i386 (12.2.0-13, 12.2.0-14)', 1,
     [('libc6', '2.36-10'), ('libc6:i386', '2.36-10'), ('gcc-12-base:i386', '12.2.0-14')]),
    # Special characters
    ('libstdc++6:amd64 (12.2.0-14), python3.11:amd64 (3.11.2-6+deb12u4), foo:all (1:2.0~rc1-1)', 0,
     [('libstdc++6', '12.2.0-14'), ('python3.11', '3.11.2-6+deb12u4'), ('foo', '1:2.0~rc1-1')]),
    # Package whose files have all been replaced by those of another one: apt does not write its architecture
    ('lab-dis (1.0)', 0, [('lab-dis', '1.0')]),
    # Empty version
    ('foo:amd64 ()', 0, [('foo', 'unknown')]),
])
def test_parse_packages_line(line, position, expected) -> None:
    """Package name (with its architecture if it is a foreign one) and version are extracted from a history line"""
    result = Apt().parse_packages_line_to_json(line, position)

    assert [(package['name'], package['version']) for package in result] == expected


def test_parse_history_plain_file(tmp_path) -> None:
    """Complete events are parsed, the incomplete last one is ignored"""
    history = tmp_path / 'history.log'
    history.write_text(HISTORY, encoding='utf-8')

    assert Apt().parse_history([str(history)]) == EXPECTED_EVENTS


def test_parse_history_rotated_gzip_file(tmp_path) -> None:
    """Rotated (gzip compressed) history files are parsed the same way"""
    history = tmp_path / 'history.log.1.gz'
    with gzip.open(str(history), 'wt', encoding='utf-8') as file:
        file.write(HISTORY)

    assert Apt().parse_history([str(history)]) == EXPECTED_EVENTS


def test_parse_history_several_files(tmp_path) -> None:
    """Files given the newest first, the events of every file are returned the oldest first"""
    assert Apt().parse_history(write_history(tmp_path)) == EXPECTED_EVENTS + [CURRENT_EVENT]


def test_parse_history_ignores_empty_file(tmp_path) -> None:
    """An empty history file (just rotated) is ignored"""
    history = tmp_path / 'history.log'
    history.write_text('', encoding='utf-8')

    assert not Apt().parse_history([str(history)])


@pytest.mark.parametrize('index', range(len(EXPECTED_EVENTS)))
def test_parse_history_stops_at_the_latest_event_received(tmp_path, index) -> None:
    """Only the events more recent than the last one received by the reposerver are returned, the oldest first"""
    assert Apt().parse_history(write_history(tmp_path), latest(EXPECTED_EVENTS[index])) == EXPECTED_EVENTS[index + 1:] + [CURRENT_EVENT]


def test_parse_history_older_files_not_read(tmp_path, monkeypatch) -> None:
    """Nothing to send when the last event received is the newest one: the rotated file is not read"""
    files = write_history(tmp_path)
    files_read = []
    read_history_file = Apt.read_history_file

    def read(apt, history_file) -> str:
        files_read.append(history_file)
        return read_history_file(apt, history_file)

    monkeypatch.setattr(Apt, 'read_history_file', read)

    assert not Apt().parse_history(files, latest(CURRENT_EVENT))
    assert files_read == files[:1]


@pytest.mark.parametrize('extension, open_file', [('.gz', gzip.open), ('.xz', lzma.open), ('.bz2', bz2.open), ('', gzip.open)])
def test_parse_history_compressed_files(tmp_path, extension, open_file) -> None:
    """The rotated files are read whatever the compression set in the configuration of logrotate, recognized by the content of
    the file, not by its name"""
    history = tmp_path / ('history.log.1' + extension)
    with open_file(str(history), 'wt', encoding='utf-8') as file:
        file.write(HISTORY)

    assert Apt().parse_history([str(history)]) == EXPECTED_EVENTS


def test_parse_history_unreadable_file_is_ignored(tmp_path, capsys) -> None:
    """A truncated or corrupted file does not prevent the events of the other ones from being sent"""
    files = write_history(tmp_path)
    with open(files[1], 'r+b') as file:
        file.truncate(100)
    missing = str(tmp_path / 'history.log.2.gz')

    assert Apt().parse_history(files + [missing]) == [CURRENT_EVENT]

    output = capsys.readouterr().out
    assert 'could not read ' + files[1] in output
    assert 'could not read ' + missing in output


def test_parse_history_transaction_without_command_line(tmp_path) -> None:
    """A tool using the library of apt (e.g. aptitude, unattended-upgrades) does not always write its command line"""
    events = parse_text(tmp_path, '''
Start-Date: 2026-12-29  20:06:44
Requested-By: admin (1000)
Install: lab-raw:amd64 (1.1)
Upgrade: lab-app:amd64 (1.0, 1.1)
End-Date: 2026-12-29  20:06:45
''')

    assert events == [{
        'date_start': '2026-12-29', 'time_start': '20:06:44', 'date_end': '2026-12-29', 'time_end': '20:06:45', 'command': '',
        'installed': [{'name': 'lab-raw', 'version': '1.1'}],
        'upgraded': [{'name': 'lab-app', 'version': '1.1'}]
    }]


@pytest.mark.parametrize('packages, expected', [
    ('Install: lab-dis2:amd64 (1.0)\nDisappeared: lab-dis (1.0)', {'installed': 'lab-dis2 1.0', 'removed': 'lab-dis 1.0'}),
    # Installed by the same transaction: without version, nothing has changed for this package
    ('Install: lab-dis:amd64 (1.0), lab-dis2:amd64 (1.0)\nDisappeared: lab-dis ()', {'installed': 'lab-dis2 1.0'}),
    # Updated by the same transaction
    ('Install: lab-dis2:amd64 (1.0)\nUpgrade: lab-dis:amd64 (1.0, 1.1)\nDisappeared: lab-dis (1.0)', {'installed': 'lab-dis2 1.0', 'removed': 'lab-dis 1.0'})
], ids=['installed-before', 'just-installed', 'just-updated'])
def test_parse_history_package_that_disappeared(tmp_path, packages, expected) -> None:
    """A package whose files have all been replaced by those of another one is removed by dpkg"""
    events = parse_text(tmp_path, '''
Start-Date: 2026-12-29  21:53:56
Commandline: apt-get install -y lab-dis2
''' + packages + '''
End-Date: 2026-12-29  21:53:56
''')

    assert changes(events) == [('21:53:56', expected)]
    assert all(events[0].get(state) != [] for state in History.INSTALLED + History.REMOVED)


# dpkg returned an error: lab-ok was installed, not lab-prefail (its preinst script failed), and lab-old was not removed
FAILED_HISTORY = '''
Start-Date: 2026-12-29  21:54:13
Commandline: apt-get install -y lab-prefail lab-ok lab-old-
Install: lab-prefail:amd64 (1.0), lab-ok:amd64 (1.0)
Remove: lab-old:amd64 (1.0)
Error: Sub-process /usr/bin/dpkg returned an error code (1)
End-Date: 2026-12-29  21:54:13
'''


def test_parse_history_failed_transaction(tmp_path, monkeypatch) -> None:
    """apt writes the packages before changing them: only those really changed by a transaction in error are kept"""
    use_installed_packages(monkeypatch, {'lab-ok': '1.0', 'lab-old': '1.0'})

    events = parse_text(tmp_path, FAILED_HISTORY)

    assert len(events) == 1
    assert events[0]['installed'] == [{'name': 'lab-ok', 'version': '1.0'}]
    assert 'removed' not in events[0]


def test_parse_history_failed_transaction_without_change(tmp_path, monkeypatch) -> None:
    """A transaction in error that has changed nothing is not an event"""
    use_installed_packages(monkeypatch, {'lab-old': '1.0'})

    assert not parse_text(tmp_path, FAILED_HISTORY)


# Transactions in error, then made again once their cause is fixed: lab-retry cannot be updated at 21:42:02 (to 1.1) nor at 21:42:04 (to
# 1.2, whereas lab-ok is installed), nor removed at 21:42:06
RETRIED_HISTORY = '''
Start-Date: 2026-12-29  21:42:01
Commandline: apt-get install -y lab-retry=1.0
Install: lab-retry:amd64 (1.0)
End-Date: 2026-12-29  21:42:01

Start-Date: 2026-12-29  21:42:02
Commandline: apt-get install -y lab-retry=1.1
Upgrade: lab-retry:amd64 (1.0, 1.1)
Error: Sub-process /usr/bin/dpkg returned an error code (1)
End-Date: 2026-12-29  21:42:02

Start-Date: 2026-12-29  21:42:03
Commandline: apt-get install -y lab-retry=1.1
Upgrade: lab-retry:amd64 (1.0, 1.1)
End-Date: 2026-12-29  21:42:03

Start-Date: 2026-12-29  21:42:04
Commandline: apt-get install -y lab-retry=1.2 lab-ok
Install: lab-ok:amd64 (1.0)
Upgrade: lab-retry:amd64 (1.1, 1.2)
Error: Sub-process /usr/bin/dpkg returned an error code (1)
End-Date: 2026-12-29  21:42:04

Start-Date: 2026-12-29  21:42:06
Commandline: apt-get remove -y lab-retry
Remove: lab-retry:amd64 (1.1)
Error: Sub-process /usr/bin/dpkg returned an error code (1)
End-Date: 2026-12-29  21:42:06

Start-Date: 2026-12-29  21:42:08
Commandline: apt-get remove -y lab-retry
Remove: lab-retry:amd64 (1.1)
End-Date: 2026-12-29  21:42:08
'''


INTERRUPTED_THEN_UPDATED_HISTORY = '''
Start-Date: 2026-12-29  21:53:57
Commandline: apt-get install -y lab-app lab-slow
Install: lab-app:amd64 (1.0), lab-slow:amd64 (1.0), lab-dep:amd64 (1.0, automatic)
Downgrade: lab-old:amd64 (1.1, 1.0)

Start-Date: 2026-12-29  21:55:00
Commandline: apt-get dist-upgrade -y
Upgrade: lab-app:amd64 (1.0, 1.1), lab-dep:amd64 (1.0, 1.1), lab-old:amd64 (1.0, 1.1)
End-Date: 2026-12-29  21:55:01
'''


def test_parse_history_interrupted_transaction_followed_by_an_update(tmp_path, monkeypatch) -> None:
    """The versions replaced by the following update tell what the interrupted transaction had done"""
    use_installed_packages(monkeypatch, {'lab-app': '1.1', 'lab-dep': '1.1', 'lab-old': '1.1'})

    assert changes(parse_text(tmp_path, INTERRUPTED_THEN_UPDATED_HISTORY)) == [
        ('21:53:57', {'installed': 'lab-app 1.0, lab-dep 1.0', 'downgraded': 'lab-old 1.0'}),
        ('21:55:00', {'upgraded': 'lab-app 1.1, lab-dep 1.1, lab-old 1.1'})
    ]


def test_parse_history_failed_transactions_made_again(tmp_path, monkeypatch) -> None:
    """A failed update or removal made again later is sent once: when it really took place"""
    use_installed_packages(monkeypatch, {'lab-ok': '1.0'})

    assert changes(parse_text(tmp_path, RETRIED_HISTORY)) == [
        ('21:42:01', {'installed': 'lab-retry 1.0'}),
        ('21:42:03', {'upgraded': 'lab-retry 1.1'}),
        ('21:42:04', {'installed': 'lab-ok 1.0'}),
        ('21:42:08', {'removed': 'lab-retry 1.1'})
    ]


def test_parse_history_interrupted_transaction(tmp_path, monkeypatch) -> None:
    """The end of an interrupted transaction (e.g. host powered off) is never written: it is sent once followed by another one,
    with the packages really changed"""
    use_installed_packages(monkeypatch, {'lab-g1': '1.0', 'lab-ok': '1.0'})
    interrupted = '''
Start-Date: 2026-12-29  21:53:57
Commandline: apt-get install -y lab-g1 lab-slow
Install: lab-g1:amd64 (1.0), lab-slow:amd64 (1.0)
'''

    # It may still be running
    assert not parse_text(tmp_path, interrupted)

    events = parse_text(tmp_path, interrupted + '''
Start-Date: 2026-12-29  21:54:11
Commandline: apt-get install -y lab-ok
Install: lab-ok:amd64 (1.0)
End-Date: 2026-12-29  21:54:11
''')

    assert [(event['time_start'], event['time_end'], event['installed']) for event in events] == [
        ('21:53:57', '', [{'name': 'lab-g1', 'version': '1.0'}]),
        ('21:54:11', '21:54:11', [{'name': 'lab-ok', 'version': '1.0'}])
    ]


def test_parse_history_transactions_of_the_same_second(tmp_path) -> None:
    """The reposerver identifies an event by its start date and time: the transactions started in the same second (e.g. one per
    package with unattended-upgrades) are a single event"""
    transaction = '''
Start-Date: 2026-12-29  06:10:0{second}
Commandline: /usr/bin/unattended-upgrade
Upgrade: lab-u{number}:amd64 (1.0, 1.1)
End-Date: 2026-12-29  06:10:0{second}
'''

    events = parse_text(tmp_path, ''.join(transaction.format(second=number // 3, number=number) for number in range(6)))

    assert [(event['time_start'], event['command'], [package['name'] for package in event['upgraded']]) for event in events] == [
        ('06:10:00', '/usr/bin/unattended-upgrade', ['lab-u0', 'lab-u1', 'lab-u2']),
        ('06:10:01', '/usr/bin/unattended-upgrade', ['lab-u3', 'lab-u4', 'lab-u5'])
    ]


@pytest.mark.parametrize('text', [
    'Commandline: apt-get install -y foo\nInstall: foo:amd64 (1.0)\nEnd-Date: 2026-12-29  06:10:00\n',
    'Start-Date: unknown\nInstall: foo:amd64 (1.0)\nEnd-Date: 2026-12-29  06:10:00\n',
    'Start-Date: 2026-02-30  06:10:00\nInstall: foo:amd64 (1.0)\nEnd-Date: 2026-12-29  06:10:00\n',
    'Start-Date: 2026-12-29  06:10:60\nInstall: foo:amd64 (1.0)\nEnd-Date: 2026-12-29  06:10:00\n',
    'Start-Date: 2026-12-29  06:10:00\nEnd-Date: 2026-12-29  06:10:00\n',
    '\x00\x00\x00\x00\n'
], ids=['truncated', 'no-date', 'invalid-date', 'invalid-time', 'no-package', 'zeroed'])
def test_parse_history_malformed_entries_are_ignored(tmp_path, text) -> None:
    """An entry that cannot be read (e.g. file system error, manual change) does not prevent the other ones from being sent"""
    assert parse_text(tmp_path, text + CURRENT_HISTORY) == [CURRENT_EVENT]


def test_parse_history_does_not_compare_dates(tmp_path) -> None:
    """An entry written after the last event received is returned even with an older date (clock set back): the parsing
    stops at the entry of this event, not at the first older date"""
    files = write_history(tmp_path, CURRENT_HISTORY.replace('2024-06-01', '2024-04-01'))

    events = Apt().parse_history(files, latest(EXPECTED_EVENTS[-1]))

    assert [(event['date_start'], event['time_start']) for event in events] == [('2024-04-01', '09:00:01')]


def test_parse_history_latest_event_not_found(tmp_path) -> None:
    """Whole history when the last event received by the reposerver is not in it (e.g. rotated out)"""
    assert Apt().parse_history(write_history(tmp_path), {'date': '2023-01-01', 'time': '00:00:00'}) == EXPECTED_EVENTS + [CURRENT_EVENT]


def test_get_history_newest_file_first(tmp_path, monkeypatch) -> None:
    """History files sorted by modification time, the newest first: apt writes history.log, the rotated files are older"""
    newest_first = ['history.log', 'history.log.1.gz', 'history.log.2.gz']
    for age, name in enumerate(newest_first):
        path = tmp_path / name
        path.write_text('', encoding='utf-8')
        os.utime(str(path), (1700000000 - age * 86400, 1700000000 - age * 86400))
    monkeypatch.setattr(apt_module.glob, 'glob', lambda _pattern: [str(tmp_path / name) for name in ('history.log.2.gz', 'history.log', 'history.log.1.gz')])

    assert Apt().get_history() == [str(tmp_path / name) for name in newest_first]
