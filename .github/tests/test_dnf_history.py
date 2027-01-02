"""Unit tests for dnf history parsing (packages history sent to the reposerver)."""

import subprocess

import pytest

from src.controllers.linupdate_exception import LinupdateException
from src.controllers.package import dnf as dnf_module
from src.controllers.package.dnf import Dnf
from src.controllers.package.history import History


@pytest.fixture(name='utc', autouse=True)
def fixture_utc(set_timezone) -> None:
    """Host in UTC"""
    set_timezone('UTC')


@pytest.fixture(name='dnf4', autouse=True)
def fixture_dnf4(monkeypatch) -> None:
    """Host with dnf4"""
    monkeypatch.setattr(Dnf, 'is_dnf5', lambda _self=None: False)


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

# dnf5 (Fedora 41+): 'Packages altered' and a 'Reason' column before the repository
DNF5_HISTORY = """Transaction ID : 3
Begin time     : 2026-12-07 10:15:30
End time       : 2026-12-07 10:15:31
Status         : Ok
Description    : dnf upgrade python3-pip
Packages altered:
  Action   Package                                   Reason       Repository
  Upgrade  python3-pip-wheel-24.3.1-2.fc41.noarch    Dependency   updates
  Replaced python3-pip-wheel-24.2-1.fc41.noarch      Dependency   @System
"""


def use_history(monkeypatch, output) -> None:
    """Make run_command() return the given 'dnf history info' output"""
    monkeypatch.setattr(dnf_module, 'run_command', lambda command, **_kwargs: subprocess.CompletedProcess(command, 0, stdout=output, stderr=''))


def changes(events: list) -> list:
    """Start time of each event, with its packages by state: {state: 'name version, ...'}"""
    return [
        (event['time_start'], {
            state: ', '.join(package['name'] + ' ' + package['version'] for package in event[state])
            for state in History.INSTALLED + History.REMOVED if state in event
        })
        for event in events
    ]


def use_installed_packages(monkeypatch, packages: dict) -> None:
    """Packages installed on the host: {name: version}"""
    monkeypatch.setattr(Dnf, 'get_installed_packages', lambda _self: [{'name': name, 'version': version} for name, version in packages.items()])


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


# dnf5 5.2 (Fedora 41) 'history info' output of a group install, only part of the packages is kept
DNF5_GROUP_HISTORY = """Transaction ID : 4
Begin time     : 2026-12-29 17:03:32
Begin rpmdb    : 18f84af9c35ab1c4b53f013d65ef853d4dd4bc4e18c41c9998f9e03a038e90a1
End time       : 2026-12-29 17:03:32
End rpmdb      : 6d9d8c3dccbc266e3265eac9d45364c144bc91b1886365dfc405043e1c77540b
User           : 0 Super User <root>
Status         : Ok
Releasever     : 41
Description    : dnf group install -y guest-agents
Comment        :
Packages altered:
  Action  Package                                   Reason     Repository
  Install open-vm-tools-0:13.0.0-1.fc41.x86_64      Group      updates
  Install qemu-guest-agent-2:9.1.3-2.fc41.x86_64    Group      updates
Groups altered:
  Action  Package      Reason Repository
  Install guest-agents User   fedora
"""

# 'history info' outputs without any package installed, updated or removed: 'dnf group install --no-packages' (dnf5) and
# 'dnf mark' (dnf4, then dnf5)
DNF5_GROUP_ONLY_HISTORY = DNF5_GROUP_HISTORY[:DNF5_GROUP_HISTORY.index('Packages altered:')] + """Groups altered:
  Action  Package           Reason Repository
  Install development-tools User   fedora
"""
DNF4_MARK_HISTORY = """Transaction ID : 10
Begin time     : Tue Dec 29 17:03:38 2026
End time       : Tue Dec 29 17:03:38 2026 (0 seconds)
User           : System <unset>
Return-Code    : Success
Releasever     : 9
Command Line   :
Persistence    : Unknown
Comment        :
Packages Altered:
    Reason Change tree-1.8.0-10.el9.x86_64 @baseos
"""
DNF5_MARK_HISTORY = DNF5_GROUP_HISTORY[:DNF5_GROUP_HISTORY.index('Packages altered:')] + """Packages altered:
  Action        Package                    Reason     Repository
  Reason Change tree-0:2.1.0-6.fc41.x86_64 Dependency @System
"""


def test_history_dnf5_groups_are_not_packages(monkeypatch) -> None:
    """Only the packages are read, not the groups listed after them, and their epoch is omitted when it is 0, as in the
    installed and available packages: the reposerver compares their versions"""
    use_history(monkeypatch, DNF5_GROUP_HISTORY)

    events = Dnf().parse_history(['4'])

    assert events[0]['installed'] == [
        {'name': 'open-vm-tools', 'version': '13.0.0-1.fc41.x86_64', 'repo': 'updates'},
        {'name': 'qemu-guest-agent', 'version': '2:9.1.3-2.fc41.x86_64', 'repo': 'updates'}
    ]


@pytest.mark.parametrize('output', [DNF5_GROUP_ONLY_HISTORY, DNF4_MARK_HISTORY, DNF5_MARK_HISTORY])
def test_history_entry_without_package_operation_is_ignored(monkeypatch, output) -> None:
    """An entry without any package installed, updated or removed is ignored, the other ones are returned: it used to raise an
    error, no packages informations were sent anymore"""
    use_history(monkeypatch, output + '\n' + DNF4_HISTORY)

    events = Dnf().parse_history(['2', '1'])

    assert [event['command'] for event in events] == ['install java-17-openjdk-headless xorg-x11-fonts-75dpi']


# Begin time of each transaction of the history, by Id
TRANSACTIONS = {'3': 'Thu 03 Dec 2026 10:15:30 AM UTC', '2': 'Wed 02 Dec 2026 10:15:30 AM UTC', '1': 'Tue 01 Dec 2026 10:15:30 AM UTC'}


def use_transactions(monkeypatch, begin_times: dict) -> list:
    """Make 'dnf history info' return DNF4_HISTORY with the begin time of each transaction, separated by an empty line, as dnf does:
    in the order of the ids with dnf4, the newest first with dnf5, whose first versions refuse several ids but accept a range.
    Return the ids read by each command"""
    ids_read = []

    def run(command, **_kwargs) -> subprocess.CompletedProcess:
        ids = command[0].partition(' history info ')[2].split()

        if Dnf.is_dnf5():
            # Other command ('--dump-main-config')
            if not ids:
                return subprocess.CompletedProcess(command, 0, stdout='', stderr='')

            assert len(ids) == 1, 'Unknown argument "' + ids[1] + '" for command "info"'
            oldest, newest = ids[0].split('..')
            ids = [str(history_id) for history_id in range(int(newest), int(oldest) - 1, -1) if str(history_id) in begin_times]

        ids_read.append(ids)
        output = '\n'.join(
            DNF4_HISTORY.replace('Transaction ID : 7', 'Transaction ID : ' + history_id).replace('Mon 07 Dec 2026 10:15:30 AM UTC', begin_times[history_id])
            for history_id in ids
        )
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr='')

    monkeypatch.setattr(dnf_module, 'run_command', run)
    return ids_read


def dates(events: list) -> list:
    """Start date of each event"""
    return [event['date_start'] for event in events]


def test_history_ids_newest_first(monkeypatch) -> None:
    """History Ids sorted by number, the newest first, whatever the order of 'dnf history list', other lines ignored"""
    monkeypatch.setattr(dnf_module, 'run_command', lambda command, **_kwargs: subprocess.CompletedProcess(command, 0, stdout=' 9 | a\n 10 | b\nID | c\n 100 | d\n 2 | e\n\n', stderr=''))

    assert Dnf().get_history() == ['100', '10', '9', '2']


@pytest.mark.parametrize('output', [
    # dnf4: two header lines
    """ID     | Command line             | Date and time    | Action(s)      | Altered
-------------------------------------------------------------------------------
     3 | install -y tree          | 2026-12-29 16:40 | Install        |    1
     2 | update                   | 2026-12-29 16:40 | I, U           |  100
     1 |                          | 2026-12-29 16:39 | Install        |  160 EE
""",
    # dnf5: only one
    """ID Command line                           Date and time       Action(s) Altered
 3 dnf install -y tree                    2026-12-29 16:40:38                 1
 2 dnf upgrade -y                         2026-12-29 16:40:33                82
 1 dnf5 --config /kiwi_dnf5.config -y --d 2026-11-01 05:47:41                 1
"""
])
def test_history_ids_of_dnf4_and_dnf5(tmp_path, output) -> None:
    """All the entries are returned whatever the number of header lines: the newest one was missing with dnf5"""
    fake_dnf = tmp_path / 'dnf'
    fake_dnf.write_text("#!/bin/sh\ncat << 'EOF'\n" + output + 'EOF\n', encoding='utf-8')
    fake_dnf.chmod(0o755)

    dnf = Dnf()
    dnf.dnf_command = str(fake_dnf)

    assert dnf.get_history() == ['3', '2', '1']


def test_history_whole_oldest_first(monkeypatch) -> None:
    """Without the last event received by the reposerver, every entry is read, the events are returned the oldest first"""
    ids_read = use_transactions(monkeypatch, TRANSACTIONS)

    assert dates(Dnf().parse_history(['3', '2', '1'])) == ['2026-12-01', '2026-12-02', '2026-12-03']
    assert ids_read == [['3', '2', '1']]


@pytest.mark.parametrize('dnf5', [False, True])
def test_history_stops_at_the_latest_event_received(monkeypatch, dnf5) -> None:
    """Several entries are read by each command, and none older than the command reading the last event received"""
    monkeypatch.setattr(Dnf, 'is_dnf5', staticmethod(lambda: dnf5))
    monkeypatch.setattr(Dnf, 'HISTORY_BATCH', 2)
    begin_times = dict(TRANSACTIONS, **{'5': 'Sat 05 Dec 2026 10:15:30 AM UTC', '4': 'Fri 04 Dec 2026 10:15:30 AM UTC'})
    ids_read = use_transactions(monkeypatch, begin_times)

    assert dates(Dnf().parse_history(['5', '4', '3', '2', '1'], {'date': '2026-12-02', 'time': '10:15:30'})) == ['2026-12-03', '2026-12-04', '2026-12-05']
    assert ids_read == [['5', '4'], ['3', '2']]


def test_history_nothing_new(monkeypatch) -> None:
    """Nothing to send when the last event received by the reposerver is the newest entry"""
    use_transactions(monkeypatch, TRANSACTIONS)

    assert not Dnf().parse_history(['3', '2', '1'], {'date': '2026-12-03', 'time': '10:15:30'})


def test_history_does_not_compare_dates(monkeypatch) -> None:
    """An entry made after the last event received is returned even with an older date (clock set back): the parsing
    stops at the entry of this event, not at the first older date"""
    use_transactions(monkeypatch, dict(TRANSACTIONS, **{'3': 'Sun 01 Nov 2026 10:15:30 AM UTC'}))

    assert dates(Dnf().parse_history(['3', '2', '1'], {'date': '2026-12-02', 'time': '10:15:30'})) == ['2026-11-01']


def test_history_latest_event_not_found(monkeypatch) -> None:
    """Whole history when the last event received by the reposerver is not in it (e.g. dnf history database reset)"""
    use_transactions(monkeypatch, TRANSACTIONS)

    assert dates(Dnf().parse_history(['3', '2', '1'], {'date': '2026-01-01', 'time': '00:00:00'})) == ['2026-12-01', '2026-12-02', '2026-12-03']


def test_history_in_the_time_zone_of_the_host(monkeypatch, set_timezone) -> None:
    """dnf is run in UTC, the dates sent are those of the host: also with dnf5, which only prints UTC dates"""
    use_history(monkeypatch, DNF5_GROUP_HISTORY)
    set_timezone('Europe/Paris')

    assert [(event['date_start'], event['time_start'], event['date_end'], event['time_end']) for event in Dnf().parse_history(['4'])] == [
        ('2026-12-29', '18:03:32', '2026-12-29', '18:03:32')
    ]


@pytest.mark.parametrize('latest_event, expected', [
    # Sent in Europe/Paris (winter time), Asia/Kolkata, Asia/Kathmandu, America/St_Johns
    ('2026-12-02 11:15:30', ['2026-12-03']),
    ('2026-12-02 15:45:30', ['2026-12-03']),
    ('2026-12-02 16:00:30', ['2026-12-03']),
    ('2026-12-02 06:45:30', ['2026-12-03']),
    # Another event: whole history
    ('2026-12-02 11:15:31', ['2026-12-01', '2026-12-02', '2026-12-03']),
    ('2026-11-20 10:15:30', ['2026-12-01', '2026-12-02', '2026-12-03']),
    ('unknown date', ['2026-12-01', '2026-12-02', '2026-12-03']),
])
def test_history_after_a_change_of_time_zone(monkeypatch, latest_event, expected) -> None:
    """dnf does not record the local time of the transactions: the last event received by the reposerver is recognized even if the
    time zone of the host has changed, the whole history is not sent again under other dates"""
    use_transactions(monkeypatch, TRANSACTIONS)
    date, event_time = latest_event.split()

    assert dates(Dnf().parse_history(['3', '2', '1'], {'date': date, 'time': event_time})) == expected


def test_history_same_time_preferred_to_another_time_zone(monkeypatch) -> None:
    """Transactions made at the same time on several days (e.g. cron): the entry with the exact start date and time is the one of the
    last event received"""
    begin_times = {'3': 'Wed 02 Dec 2026 12:15:30 PM UTC', '2': 'Wed 02 Dec 2026 11:15:30 AM UTC', '1': 'Wed 02 Dec 2026 10:15:30 AM UTC'}
    use_transactions(monkeypatch, begin_times)

    events = Dnf().parse_history(['3', '2', '1'], {'date': '2026-12-02', 'time': '11:15:30'})

    assert [event['time_start'] for event in events] == ['12:15:30']


# dnf4: package replaced by another one (lab-old by lab-new), downgraded, reinstalled, updated and removed packages. The previous
# versions of the packages are listed too
DNF4_ACTIONS_HISTORY = """Transaction ID : 12
Begin time     : Tue Dec 29 20:27:06 2026
End time       : Tue Dec 29 20:27:07 2026 (1 seconds)
User           : System <unset>
Return-Code    : Success
Releasever     : 9
Command Line   : shell
Persistence    : Persist
Comment        :
Packages Altered:
    Install     lab-new-1.0-1.noarch   @lab
    Obsoleted   lab-old-1.0-1.noarch   @@System
    Downgrade   lab-app-1.0-1.noarch   @lab
    Downgraded  lab-app-1.1-1.noarch   @@System
    Reinstall   lab-dep-1.0-1.noarch   @lab
    Reinstalled lab-dep-1.0-1.noarch   @@System
    Upgrade     lab-bug-1.1-1.noarch   @lab
    Upgraded    lab-bug-1.0-1.noarch   @@System
    Removed     lab-raw-1.0-1.noarch   @@System
Scriptlet output:
   1 warning: Install of a package is not a line of the packages section
"""

# dnf5: 'Replaced' is used both for the previous version of a package and for a package replaced by another one
DNF5_ACTIONS_HISTORY = """Transaction ID : 12
Begin time     : 2026-12-29 20:27:06
End time       : 2026-12-29 20:27:07
User           : 0 Super User <root>
Status         : Ok
Releasever     : 44
Description    : dnf shell
Comment        :
Packages altered:
  Action    Package                 Reason Repository
  Install   lab-new-0:1.0-1.noarch  User   lab
  Replaced  lab-old-0:1.0-1.noarch  User   @System
  Downgrade lab-app-0:1.0-1.noarch  User   lab
  Replaced  lab-app-0:1.1-1.noarch  User   @System
  Reinstall lab-dep-0:1.0-1.noarch  User   lab
  Replaced  lab-dep-0:1.0-1.noarch  User   @System
  Upgrade   lab-bug-0:1.1-1.noarch  User   lab
  Replaced  lab-bug-0:1.0-1.noarch  User   @System
  Remove    lab-raw-0:1.0-1.noarch  User   @System
"""


@pytest.mark.parametrize('output, repository', [(DNF4_ACTIONS_HISTORY, '@lab'), (DNF5_ACTIONS_HISTORY, 'lab')], ids=['dnf4', 'dnf5'])
def test_history_actions(monkeypatch, output, repository) -> None:
    """Each package is sent once, in its new version. A package replaced by another one is removed"""
    use_history(monkeypatch, output)

    events = Dnf().parse_history(['12'])

    assert len(events) == 1
    assert {state: packages for state, packages in events[0].items() if isinstance(packages, list)} == {
        'installed': [{'name': 'lab-new', 'version': '1.0-1.noarch', 'repo': repository}],
        'downgraded': [{'name': 'lab-app', 'version': '1.0-1.noarch', 'repo': repository}],
        'reinstalled': [{'name': 'lab-dep', 'version': '1.0-1.noarch', 'repo': repository}],
        'upgraded': [{'name': 'lab-bug', 'version': '1.1-1.noarch', 'repo': repository}],
        'removed': [{'name': 'lab-raw', 'version': '1.0-1.noarch'}, {'name': 'lab-old', 'version': '1.0-1.noarch'}]
    }


# Transactions in error: lab-dep was installed, not lab-fail. dnf4 marks the packages not changed, dnf5 does not
DNF4_FAILED_HISTORY = """Transaction ID : 8
Begin time     : Tue Dec 29 20:06:38 2026
End time       : Tue Dec 29 20:06:38 2026 (0 seconds)
User           : System <unset>
Return-Code    : Failure: 1
Releasever     : 9
Command Line   : install -y lab-fail lab-dep
Persistence    : Persist
Comment        :
Packages Altered:
    Install lab-dep-1.0-1.noarch  @lab
 ** Install lab-fail-1.0-1.noarch @lab
Scriptlet output:
   1 error: %prein(lab-fail-1.0-1.noarch) scriptlet failed, exit status 1
   2 error: lab-fail-1.0-1.noarch: install failed
"""
DNF5_FAILED_HISTORY = """Transaction ID : 8
Begin time     : 2026-12-29 20:06:38
End time       : 2026-12-29 20:06:38
User           : 0 Super User <root>
Status         : Error
Releasever     : 44
Description    : dnf install -y lab-fail lab-dep
Comment        :
Packages altered:
  Action  Package                 Reason Repository
  Install lab-fail-0:1.0-1.noarch User   lab
  Install lab-dep-0:1.0-1.noarch  User   lab
"""


@pytest.mark.parametrize('output', [DNF4_FAILED_HISTORY, DNF5_FAILED_HISTORY], ids=['dnf4', 'dnf5'])
def test_history_failed_transaction(monkeypatch, output) -> None:
    """Only the packages really changed by a transaction in error are sent"""
    use_history(monkeypatch, output)
    use_installed_packages(monkeypatch, {'lab-dep': '1.0-1.noarch'})

    events = Dnf().parse_history(['8'])

    assert [[package['name'] for package in event['installed']] for event in events] == [['lab-dep']]


# Transactions in error, then made again once their cause is fixed: lab-retry cannot be updated by the transactions 11 (to 1.1) nor 13 (to 1.2,
# whereas lab-ok is installed), nor removed by the 14
DNF4_RETRIED_HISTORY = """Transaction ID : 15
Begin time     : Tue Dec 29 21:42:08 2026
End time       : Tue Dec 29 21:42:08 2026 (0 seconds)
User           : System <unset>
Return-Code    : Success
Releasever     : 9
Command Line   : remove -y lab-retry
Persistence    : Persist
Comment        :
Packages Altered:
    Removed lab-retry-1.1-1.noarch @@System
Transaction ID : 14
Begin time     : Tue Dec 29 21:42:06 2026
End time       : Tue Dec 29 21:42:06 2026 (0 seconds)
User           : System <unset>
Return-Code    : Failure: 1
Releasever     : 9
Command Line   : remove -y lab-retry
Persistence    : Persist
Comment        :
Packages Altered:
 ** Removed lab-retry-1.1-1.noarch @@System
Scriptlet output:
   1 error: %preun(lab-retry-1.1-1.noarch) scriptlet failed, exit status 1
Transaction ID : 13
Begin time     : Tue Dec 29 21:42:04 2026
End time       : Tue Dec 29 21:42:04 2026 (0 seconds)
User           : System <unset>
Return-Code    : Failure: 1
Releasever     : 9
Command Line   : install -y lab-retry-1.2 lab-ok
Persistence    : Persist
Comment        :
Packages Altered:
    Install  lab-ok-1.0-1.noarch    @lab
 ** Upgrade  lab-retry-1.2-1.noarch @lab
 ** Upgraded lab-retry-1.1-1.noarch @@System
Scriptlet output:
   1 error: %prein(lab-retry-1.2-1.noarch) scriptlet failed, exit status 1
   2 error: lab-retry-1.2-1.noarch: install failed
Transaction ID : 12
Begin time     : Tue Dec 29 21:42:03 2026
End time       : Tue Dec 29 21:42:03 2026 (0 seconds)
User           : System <unset>
Return-Code    : Success
Releasever     : 9
Command Line   : upgrade -y lab-retry-1.1
Persistence    : Persist
Comment        :
Packages Altered:
    Upgrade  lab-retry-1.1-1.noarch @lab
    Upgraded lab-retry-1.0-1.noarch @@System
Transaction ID : 11
Begin time     : Tue Dec 29 21:42:02 2026
End time       : Tue Dec 29 21:42:02 2026 (0 seconds)
User           : System <unset>
Return-Code    : Failure: 1
Releasever     : 9
Command Line   : upgrade -y lab-retry-1.1
Persistence    : Persist
Comment        :
Packages Altered:
 ** Upgrade  lab-retry-1.1-1.noarch @lab
 ** Upgraded lab-retry-1.0-1.noarch @@System
Scriptlet output:
   1 error: %prein(lab-retry-1.1-1.noarch) scriptlet failed, exit status 1
Transaction ID : 10
Begin time     : Tue Dec 29 21:42:01 2026
End time       : Tue Dec 29 21:42:01 2026 (0 seconds)
User           : System <unset>
Return-Code    : Success
Releasever     : 9
Command Line   : install -y lab-retry-1.0
Persistence    : Persist
Comment        :
Packages Altered:
    Install lab-retry-1.0-1.noarch @lab
"""
DNF5_RETRIED_HISTORY = """Transaction ID : 15
Begin time     : 2026-12-29 21:42:08
End time       : 2026-12-29 21:42:08
User           : 0 Super User <root>
Status         : Ok
Releasever     : 44
Description    : dnf remove -y lab-retry
Comment        :
Packages altered:
  Action Package                  Reason Repository
  Remove lab-retry-0:1.1-1.noarch User   @System

Transaction ID : 14
Begin time     : 2026-12-29 21:42:06
End time       : 2026-12-29 21:42:06
User           : 0 Super User <root>
Status         : Error
Releasever     : 44
Description    : dnf remove -y lab-retry
Comment        :
Packages altered:
  Action Package                  Reason Repository
  Remove lab-retry-0:1.1-1.noarch User   @System

Transaction ID : 13
Begin time     : 2026-12-29 21:42:04
End time       : 2026-12-29 21:42:04
User           : 0 Super User <root>
Status         : Error
Releasever     : 44
Description    : dnf install -y lab-retry-1.2 lab-ok
Comment        :
Packages altered:
  Action   Package                  Reason Repository
  Install  lab-ok-0:1.0-1.noarch    User   lab
  Upgrade  lab-retry-0:1.2-1.noarch User   lab
  Replaced lab-retry-0:1.1-1.noarch User   @System

Transaction ID : 12
Begin time     : 2026-12-29 21:42:03
End time       : 2026-12-29 21:42:03
User           : 0 Super User <root>
Status         : Ok
Releasever     : 44
Description    : dnf upgrade -y lab-retry-1.1
Comment        :
Packages altered:
  Action   Package                  Reason Repository
  Upgrade  lab-retry-0:1.1-1.noarch User   lab
  Replaced lab-retry-0:1.0-1.noarch User   @System

Transaction ID : 11
Begin time     : 2026-12-29 21:42:02
End time       : 2026-12-29 21:42:02
User           : 0 Super User <root>
Status         : Error
Releasever     : 44
Description    : dnf upgrade -y lab-retry-1.1
Comment        :
Packages altered:
  Action   Package                  Reason Repository
  Upgrade  lab-retry-0:1.1-1.noarch User   lab
  Replaced lab-retry-0:1.0-1.noarch User   @System

Transaction ID : 10
Begin time     : 2026-12-29 21:42:01
End time       : 2026-12-29 21:42:01
User           : 0 Super User <root>
Status         : Ok
Releasever     : 44
Description    : dnf install -y lab-retry-1.0
Comment        :
Packages altered:
  Action  Package                  Reason Repository
  Install lab-retry-0:1.0-1.noarch User   lab
"""
RETRIED_IDS = ['15', '14', '13', '12', '11', '10']
RETRIED_CHANGES = [
    ('21:42:01', {'installed': 'lab-retry 1.0-1.noarch'}),
    ('21:42:03', {'upgraded': 'lab-retry 1.1-1.noarch'}),
    ('21:42:04', {'installed': 'lab-ok 1.0-1.noarch'}),
    ('21:42:08', {'removed': 'lab-retry 1.1-1.noarch'})
]


@pytest.mark.parametrize('output', [DNF4_RETRIED_HISTORY, DNF5_RETRIED_HISTORY], ids=['dnf4', 'dnf5'])
def test_history_failed_transactions_made_again(monkeypatch, output) -> None:
    """A failed update or removal made again later is sent once: when it really took place"""
    use_history(monkeypatch, output)
    use_installed_packages(monkeypatch, {'lab-ok': '1.0-1.noarch'})

    assert changes(Dnf().parse_history(RETRIED_IDS)) == RETRIED_CHANGES


# Transactions interrupted (dnf killed, host powered off): they have no end. dnf4 marks all the packages as not changed, even those
# already installed
DNF4_INTERRUPTED_HISTORY = """Transaction ID : 9
Begin time     : Tue Dec 29 20:27:06 2026
End time       : Thu Jan  1 00:00:00 1970 (-1798576026 seconds)
User           : System <unset>
Return-Code    : Failure: 1
Releasever     :
Command Line   : install -y lab-ok lab-slow lab-app-2.0-1
Persistence    : Unknown
Comment        :
Packages Altered:
 ** Install  lab-ok-1.0-1.noarch    @lab
 ** Install  lab-slow-1.0-1.noarch  @lab
 ** Upgrade  lab-app-2.0-1.noarch   @lab
 ** Upgraded lab-app-1.0-1.noarch   @@System
"""
DNF5_INTERRUPTED_HISTORY = """Transaction ID : 9
Begin time     : 2026-12-29 20:27:06
End time       : 1970-01-01 00:00:00
User           : 0 Super User <root>
Status         : Started
Releasever     : 44
Description    : dnf install -y lab-ok lab-slow lab-app-2.0-1
Comment        :
Packages altered:
  Action   Package                  Reason Repository
  Install  lab-ok-0:1.0-1.noarch    User   lab
  Install  lab-slow-0:1.0-1.noarch  User   lab
  Upgrade  lab-app-0:2.0-1.noarch   User   lab
  Replaced lab-app-0:1.0-1.noarch   User   @System
"""


@pytest.mark.parametrize('output, following', [
    (DNF4_INTERRUPTED_HISTORY, DNF4_RETRIED_HISTORY), (DNF5_INTERRUPTED_HISTORY, DNF5_RETRIED_HISTORY)
], ids=['dnf4', 'dnf5'])
def test_history_interrupted_transaction(monkeypatch, output, following) -> None:
    """A transaction without end may still be running: it is sent once followed by another one, without end date and with the
    packages really changed: not lab-ok, installed by a following transaction"""
    use_installed_packages(monkeypatch, {'lab-slow': '1.0-1.noarch', 'lab-app': '2.0-1.noarch', 'lab-ok': '1.0-1.noarch'})
    use_history(monkeypatch, output)

    assert not Dnf().parse_history(['9'])

    use_history(monkeypatch, following + '\n' + output)

    events = Dnf().parse_history(RETRIED_IDS + ['9'])

    assert changes(events) == [('20:27:06', {'installed': 'lab-slow 1.0-1.noarch', 'upgraded': 'lab-app 2.0-1.noarch'})] + RETRIED_CHANGES
    assert (events[0]['date_start'], events[0]['date_end'], events[0]['time_end']) == ('2026-12-29', '', '')


@pytest.mark.parametrize('interrupted, update', [
    (DNF4_INTERRUPTED_HISTORY, """Transaction ID : 10
Begin time     : Tue Dec 29 20:30:00 2026
End time       : Tue Dec 29 20:30:01 2026 (1 seconds)
User           : System <unset>
Return-Code    : Success
Command Line   : distro-sync -y
Packages Altered:
    Upgrade    lab-slow-1.1-1.noarch @lab
    Upgraded   lab-slow-1.0-1.noarch @@System
    Downgrade  lab-app-1.5-1.noarch  @lab
    Downgraded lab-app-2.0-1.noarch  @@System
"""),
    (DNF5_INTERRUPTED_HISTORY, """Transaction ID : 10
Begin time     : 2026-12-29 20:30:00
End time       : 2026-12-29 20:30:01
User           : 0 Super User <root>
Status         : Ok
Description    : dnf distro-sync -y
Packages altered:
  Action    Package                  Reason Repository
  Upgrade   lab-slow-0:1.1-1.noarch  User   lab
  Downgrade lab-app-0:1.5-1.noarch   User   lab
  Replaced  lab-slow-0:1.0-1.noarch  User   @System
  Replaced  lab-app-0:2.0-1.noarch   User   @System
"""),
], ids=['dnf4', 'dnf5'])
def test_history_interrupted_transaction_followed_by_an_update(monkeypatch, interrupted, update) -> None:
    """The versions replaced by the following update tell what the interrupted transaction had done"""
    use_installed_packages(monkeypatch, {'lab-slow': '1.1-1.noarch', 'lab-app': '1.5-1.noarch'})
    use_history(monkeypatch, update + '\n' + interrupted)

    assert changes(Dnf().parse_history(['10', '9'])) == [
        ('20:27:06', {'installed': 'lab-slow 1.0-1.noarch', 'upgraded': 'lab-app 2.0-1.noarch'}),
        ('20:30:00', {'upgraded': 'lab-slow 1.1-1.noarch', 'downgraded': 'lab-app 1.5-1.noarch'})
    ]


def test_history_malformed_transaction_is_ignored(monkeypatch, capsys) -> None:
    """A transaction that cannot be read does not prevent the other ones from being sent"""
    malformed = DNF4_HISTORY.replace('Transaction ID : 7', 'Transaction ID : 8').replace('Begin time     : Mon 07 Dec 2026 10:15:30 AM UTC', 'Begin time     : ???')
    use_history(monkeypatch, malformed + '\n' + DNF4_HISTORY)

    assert dates(Dnf().parse_history(['8', '7'])) == ['2026-12-07']
    assert 'ignoring a dnf transaction that could not be parsed' in capsys.readouterr().out


def test_history_in_an_unknown_format(monkeypatch) -> None:
    """If no transaction can be read, it is an error: it must not look like an empty history"""
    use_history(monkeypatch, 'Another format\n')

    with pytest.raises(LinupdateException, match='no transaction found in the dnf history'):
        Dnf().parse_history(['3', '2', '1'])


def test_history_error(monkeypatch) -> None:
    """The error of dnf is reported"""
    monkeypatch.setattr(dnf_module, 'run_command', lambda command, **_kwargs: subprocess.CompletedProcess(command, 1, stdout='', stderr='database is locked\n'))

    with pytest.raises(LinupdateException, match='could not retrieve dnf history for id 2, 1: database is locked'):
        Dnf().parse_history(['2', '1'])

    with pytest.raises(LinupdateException, match='could not retrieve dnf history: database is locked'):
        Dnf().get_history()
