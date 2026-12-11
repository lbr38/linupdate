"""Unit tests for apt history parsing (packages history sent to the reposerver)."""

import gzip
import os

import pytest

from src.controllers.package import apt as apt_module
from src.controllers.package.apt import Apt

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


def record_commands(monkeypatch) -> list:
    """Record the commands run by the apt backend, still running them"""
    commands = []
    real_run = apt_module.subprocess.run

    def run(command, **kwargs):
        commands.append(command[0])
        # check is given by the caller, in kwargs
        return real_run(command, **kwargs) # pylint: disable=subprocess-run-check

    monkeypatch.setattr(apt_module.subprocess, 'run', run)
    return commands


@pytest.mark.parametrize('line, action, expected', [
    # Single package
    ('nginx:amd64 (1.22.1-9)', 'remove', [('nginx', '1.22.1-9')]),
    # Several packages, the target version is the second one for upgrades
    ('libc6:amd64 (2.35-0ubuntu3.7, 2.35-0ubuntu3.8), libc6-dev:amd64 (2.35-0ubuntu3.7, 2.35-0ubuntu3.8)', 'upgrade',
     [('libc6', '2.35-0ubuntu3.8'), ('libc6-dev', '2.35-0ubuntu3.8')]),
    # Automatically installed dependency
    ('cowsay:all (3.03+dfsg2-8), libtext-charwidth-perl:amd64 (0.04-11, automatic)', 'install',
     [('cowsay', '3.03+dfsg2-8'), ('libtext-charwidth-perl', '0.04-11')]),
    # Downgrade: the target version is the second one
    ('openssl:amd64 (3.0.13-1, 3.0.11-1)', 'downgrade', [('openssl', '3.0.11-1')]),
    # Architectures whose name starts with another architecture name
    ('libfoo:mips64el (1.0, 1.1), bar:powerpcspe (3.0, 3.1), baz:sparc64 (2.0, 2.1), qux:mipsel (4.0, 4.1)', 'upgrade',
     [('libfoo', '1.1'), ('bar', '3.1'), ('baz', '2.1'), ('qux', '4.1')]),
])
def test_parse_packages_line(line, action, expected) -> None:
    """Package name (without architecture) and version are extracted from a history line"""
    result = Apt().parse_packages_line_to_json(line, action)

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


def test_parse_history_older_entries_not_read(tmp_path, monkeypatch) -> None:
    """Nothing to send when the last event received is the newest one: only its entry is read, not the older entries
    nor the rotated file"""
    files = write_history(tmp_path)
    commands = record_commands(monkeypatch)

    assert not Apt().parse_history(files, latest(CURRENT_EVENT))
    assert not [command for command in commands if files[1] in command]
    assert len([command for command in commands if command.startswith('sed ')]) == 1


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
