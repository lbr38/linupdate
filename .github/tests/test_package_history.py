"""Events sent to the reposerver, built from the entries of the packages history (common to apt and dnf)"""

import pytest

from src.controllers.package.history import History

STATES = ('installed', 'dep_installed', 'upgraded', 'downgraded', 'reinstalled', 'removed', 'purged')


def parse(packages: str) -> list:
    """Packages given as 'name-version ...'"""
    return [dict(zip(('name', 'version'), package.split('-'))) for package in packages.split()]


def entry(start: str, end: str = None, failed: bool = False, command: str = 'install', replaced: str = '', **packages) -> dict:
    """History entry of 2026-12-29: packages is {state: 'name-version ...'}. Without end: transaction running or interrupted"""
    event = {'date_start': '2026-12-29', 'time_start': start, 'date_end': '2026-12-29' if end else '', 'time_end': end or '', 'command': command}

    for state, names in packages.items():
        event[state] = parse(names)

    return {'event': event, 'replaced': parse(replaced), 'failed': failed or end is None}


def get_events(entries: list, installed: str = '') -> list:
    """Events of the entries, given the newest first, as (start, end, {state: 'name-version ...'})"""
    return [
        (event['time_start'], event['time_end'], {
            state: ' '.join(package['name'] + '-' + package['version'] for package in event[state]) for state in STATES if state in event
        })
        for event in History.get_events(entries, lambda: parse(installed))
    ]


def test_events_are_returned_the_oldest_first() -> None:
    """The entries are given the newest first, the events are returned the oldest first"""
    entries = [entry('10:00:03', '10:00:03', removed='a-1'), entry('10:00:02', '10:00:02', upgraded='a-1'), entry('10:00:01', '10:00:01', installed='a-0')]

    assert get_events(entries) == [
        ('10:00:01', '10:00:01', {'installed': 'a-0'}), ('10:00:02', '10:00:02', {'upgraded': 'a-1'}), ('10:00:03', '10:00:03', {'removed': 'a-1'})
    ]


def test_no_entry() -> None:
    """No event without any entry"""
    assert not get_events([])


def test_installed_packages_read_only_if_needed() -> None:
    """The installed packages are read once, and only if a transaction has failed"""
    calls = []

    def get_installed_packages() -> list:
        calls.append('read')
        return []

    History.get_events([entry('10:00:01', '10:00:01', installed='a-1')], get_installed_packages)
    assert not calls

    failed = [entry('10:00:0' + str(number), '10:00:05', failed=True, installed='a-1') for number in (3, 2, 1)]
    assert not History.get_events(failed, get_installed_packages)
    assert calls == ['read']


def test_failed_transaction_keeps_the_packages_really_changed() -> None:
    """Failed transaction: only the packages installed in the version it had to install, and those not installed anymore"""
    failed = entry('10:00:01', '10:00:05', failed=True, installed='a-1 b-1', upgraded='c-2 d-2', downgraded='e-1', removed='f-1 g-1', purged='h-1')

    # b is not installed, d is still in its previous version, g could not be removed
    assert get_events([failed], 'a-1 c-2 d-1 e-1 g-1') == [
        ('10:00:01', '10:00:05', {'installed': 'a-1', 'upgraded': 'c-2', 'downgraded': 'e-1', 'removed': 'f-1', 'purged': 'h-1'})
    ]


def test_failed_transaction_made_again() -> None:
    """A failed change made again later is sent once: when it really took place"""
    entries = [
        entry('10:00:07', '10:00:07', removed='a-2'),
        entry('10:00:06', '10:00:06', failed=True, removed='a-2'),
        entry('10:00:05', '10:00:05', installed='b-1'),
        entry('10:00:04', '10:00:04', failed=True, installed='b-1 c-1', upgraded='a-3', replaced='a-2'),
        entry('10:00:03', '10:00:03', upgraded='a-2', replaced='a-1'),
        entry('10:00:02', '10:00:02', failed=True, upgraded='a-2', replaced='a-1'),
        entry('10:00:01', '10:00:01', failed=True, installed='a-1')
    ]

    assert get_events(entries, 'b-1 c-1') == [
        ('10:00:01', '10:00:01', {'installed': 'a-1'}), ('10:00:03', '10:00:03', {'upgraded': 'a-2'}),
        ('10:00:04', '10:00:04', {'installed': 'c-1'}), ('10:00:05', '10:00:05', {'installed': 'b-1'}),
        ('10:00:07', '10:00:07', {'removed': 'a-2'})
    ]


@pytest.mark.parametrize('later, installed', [
    # Updated (the version of the failed transaction is the previous one), downgraded, removed, purged
    ({'upgraded': 'a-2', 'replaced': 'a-1'}, 'a-2'), ({'downgraded': 'a-0', 'replaced': 'a-1'}, 'a-0'), ({'removed': 'a-1'}, ''), ({'purged': 'a-1'}, ''),
    # Still installed
    ({'reinstalled': 'a-1'}, 'a-1'), ({'installed': 'b-1'}, 'a-1 b-1'), ({'installed': 'b-1', 'removed': 'a-1'}, 'b-1')
])
def test_failed_transaction_with_packages_changed_later(later, installed) -> None:
    """What a failed transaction has done is known even if its packages have been changed again since then"""
    entries = [entry('10:00:02', '10:00:02', **later), entry('10:00:01', '10:00:01', failed=True, installed='a-1 c-1')]

    assert get_events(entries, installed)[0] == ('10:00:01', '10:00:01', {'installed': 'a-1'})


@pytest.mark.parametrize('later, installed', [
    ({'upgraded': 'a-3', 'replaced': 'a-1'}, 'a-3'), ({'downgraded': 'a-0', 'replaced': 'a-1'}, 'a-0'), ({'removed': 'a-1'}, ''),
    ({'reinstalled': 'a-1'}, 'a-1'), ({'installed': 'b-1'}, 'a-1 b-1')
])
def test_failed_transaction_without_change_with_packages_changed_later(later, installed) -> None:
    """The same when the failed transaction has changed nothing"""
    entries = [entry('10:00:02', '10:00:02', **later), entry('10:00:01', '10:00:01', failed=True, upgraded='a-2', replaced='a-1')]

    assert [event[0] for event in get_events(entries, installed)] == ['10:00:02']


def test_failed_transactions_of_packages_installed_in_several_versions() -> None:
    """Kernels: a new version is installed besides the other ones, the oldest one is removed"""
    entries = [
        entry('10:00:04', '10:00:04', installed='k-4', removed='k-2'),
        entry('10:00:03', '10:00:03', failed=True, installed='k-4', removed='k-2'),
        entry('10:00:02', '10:00:02', failed=True, installed='k-3', removed='k-1'),
        entry('10:00:01', '10:00:01', installed='k-2')
    ]

    assert get_events(entries, 'k-3 k-4') == [
        ('10:00:01', '10:00:01', {'installed': 'k-2'}), ('10:00:02', '10:00:02', {'installed': 'k-3', 'removed': 'k-1'}),
        ('10:00:04', '10:00:04', {'installed': 'k-4', 'removed': 'k-2'})
    ]


def test_transaction_not_sent_yet_is_undone_too() -> None:
    """The changes of the newest transaction, not sent until it is followed by another one, are not those of a previous failed one"""
    entries = [entry('10:00:02', upgraded='a-2', replaced='a-1', installed='b-1'), entry('10:00:01', '10:00:01', failed=True, upgraded='a-2', installed='b-1 c-1')]

    assert get_events(entries, 'a-2 b-1 c-1') == [('10:00:01', '10:00:01', {'installed': 'c-1'})]


def test_newest_transaction_without_end_is_not_sent_yet() -> None:
    """The newest transaction may still be running, it is sent once followed by another one"""
    entries = [entry('10:00:02', installed='b-1'), entry('10:00:01', '10:00:01', installed='a-1')]

    assert get_events(entries, 'a-1 b-1') == [('10:00:01', '10:00:01', {'installed': 'a-1'})]

    entries.insert(0, entry('10:00:03', '10:00:03', installed='c-1'))

    assert get_events(entries, 'a-1 b-1 c-1') == [
        ('10:00:01', '10:00:01', {'installed': 'a-1'}), ('10:00:02', '', {'installed': 'b-1'}), ('10:00:03', '10:00:03', {'installed': 'c-1'})
    ]


def test_transactions_of_the_same_second_as_the_running_one_are_not_sent_yet() -> None:
    """They must be sent together: once one of them is received, the reposerver ignores the other ones"""
    entries = [entry('10:00:02', installed='c-1'), entry('10:00:02', '10:00:02', installed='b-1'), entry('10:00:01', '10:00:01', installed='a-1')]

    assert get_events(entries, 'a-1 b-1 c-1') == [('10:00:01', '10:00:01', {'installed': 'a-1'})]


def test_transactions_of_the_same_second_are_merged() -> None:
    """Same start: a single event, with the packages in the order of the transactions, without duplicate, and the last end"""
    entries = [
        entry('10:00:01', '10:00:04', command='remove', removed='b-1', installed='c-1'),
        entry('10:00:01', '10:00:02', installed='a-1 b-1 c-1')
    ]

    assert get_events(entries) == [('10:00:01', '10:00:04', {'installed': 'a-1 b-1 c-1', 'removed': 'b-1'})]
    assert [event['command'] for event in History.get_events(entries, list)] == ['install; remove']


@pytest.mark.parametrize('first, second, expected', [
    ('upgrade', 'upgrade', 'upgrade'), ('', 'upgrade', 'upgrade'), ('upgrade', '', 'upgrade'), ('', '', '')
])
def test_command_of_merged_transactions(first, second, expected) -> None:
    """The same command is not repeated, an unknown one (e.g. aptitude) is omitted"""
    entries = [entry('10:00:01', '10:00:01', command=second, installed='b-1'), entry('10:00:01', '10:00:01', command=first, installed='a-1')]

    assert [event['command'] for event in History.get_events(entries, list)] == [expected]


def test_entry_without_package_is_ignored(capsys) -> None:
    """An entry without any package (e.g. dnf mark) is not an event"""
    entries = [entry('10:00:02', '10:00:02'), entry('10:00:01', '10:00:01', installed='a-1')]

    assert get_events(entries) == [('10:00:01', '10:00:01', {'installed': 'a-1'})]
    assert 'ignoring transaction of 2026-12-29 10:00:02' in capsys.readouterr().out
