"""Informations sent by the reposerver agent: periodic sendings, packages changes, tried again after a failure"""

from unittest.mock import MagicMock

import pytest

from src.controllers.app.trigger import Trigger
from src.controllers.linupdate_exception import LinupdateException, PartialSendingException
from src.controllers.module.reposerver import sender as sender_module
from src.controllers.module.reposerver.sender import Sender

ALL = ['send_general_info', 'send_packages_info']
CHANGES = ['send_changes']


class Host:
    """Host on which the agent runs, called every 5 seconds: its package database and the informations sent"""
    def __init__(self) -> None:
        self.now = 1000.0
        self.state = ['initial']
        self.status = MagicMock()
        self.sender = Sender(self.status, self)

    def monotonic(self) -> float:
        """Replacement for time.monotonic()"""
        return self.now

    def get_database_state(self):
        """Replacement for Package.get_database_state()"""
        return self.state

    def loop(self, requests_active: bool = False) -> list:
        """Run the sender as a loop of the agent does, return the sendings made"""
        self.sender.send(requests_active)
        names = [name for name, _args, _kwargs in self.status.method_calls]
        self.status.reset_mock()
        self.now += 5
        return names


@pytest.fixture(name='host')
def fixture_host(monkeypatch) -> Host:
    """Host whose clock is moved by the tests"""
    host = Host()
    monkeypatch.setattr(sender_module.time, 'monotonic', host.monotonic)
    return host


@pytest.fixture(name='trigger', autouse=True)
def fixture_trigger(monkeypatch, tmp_path) -> Trigger:
    """Trigger files in a temporary directory"""
    trigger = Trigger()
    trigger.trigger_path = str(tmp_path / 'trigger')
    monkeypatch.setattr(sender_module, 'Trigger', lambda: trigger)
    return trigger


def test_all_informations_sent_at_startup_then_every_hour(host) -> None:
    """All the informations are sent at the first call, then once an hour has passed"""
    start = host.now
    assert host.loop() == ALL

    host.now = start + 3599
    assert host.loop() == []

    host.now = start + 3600
    assert host.loop() == ALL


def test_packages_change_is_sent_once(host) -> None:
    """A change of the package database is sent once nothing has changed since the previous call, and only once"""
    host.loop()
    host.state = ['changed']

    assert [host.loop() for _ in range(5)] == [[], CHANGES, [], [], []]


def test_successive_changes_are_sent_together(host) -> None:
    """Transactions following each other are sent once they are all over"""
    host.loop()

    for number in range(10):
        host.state = [number]
        assert host.loop() == []

    assert [host.loop() for _ in range(3)] == [CHANGES, [], []]


def test_nothing_sent_during_a_transaction(host) -> None:
    """Nothing is sent while a transaction is running (no state), even a long one, the packages are sent at its end"""
    host.loop()
    host.state = None

    assert [host.loop() for _ in range(100)] == [[]] * 100

    host.state = ['changed']

    assert [host.loop() for _ in range(3)] == [[], CHANGES, []]


def test_transaction_without_change(host) -> None:
    """Nothing is sent after a transaction that has changed nothing (e.g. apt waiting for a confirmation, then cancelled)"""
    host.loop()
    host.state = None
    host.loop()
    host.state = ['initial']

    assert [host.loop() for _ in range(3)] == [[], [], []]


def test_periodic_sending_during_a_transaction(host) -> None:
    """The packages informations are not read during a transaction (e.g. the one updating linupdate, which starts the agent):
    the general informations are sent, then the packages ones at the end of the transaction"""
    host.state = None

    assert [host.loop() for _ in range(3)] == [['send_general_info'], [], []]

    host.state = ['changed']

    assert [host.loop() for _ in range(3)] == [[], CHANGES, []]


def test_periodic_sending_during_a_transaction_that_does_not_end(host) -> None:
    """A transaction that does not end (e.g. waiting for an answer) does not prevent the packages informations from being
    sent by the next periodic sendings"""
    host.state = None
    sendings = []

    for _ in range(3):
        sendings.append(host.loop())
        host.now += 3600

    assert sendings == [['send_general_info'], ALL, ALL]


def test_change_during_a_sending_is_sent_too(host) -> None:
    """A change made while the informations are sent is not lost: it is sent by another sending, 1 minute later"""
    host.loop()
    host.state = ['first change']

    def send_changes() -> None:
        host.state = ['second change']
        host.status.send_changes.side_effect = None

    host.status.send_changes.side_effect = send_changes

    assert [host.loop() for _ in range(2)] == [[], CHANGES]

    # 55 seconds without sending
    assert [host.loop() for _ in range(11)] == [[]] * 11
    assert [host.loop() for _ in range(3)] == [CHANGES, [], []]


def test_sending_that_changes_the_package_database(host, capsys) -> None:
    """If the sending itself changes the package database, the agent does not send in a loop: the sendings are more and more
    spaced out, up to 1 hour, until one of them does not change it"""
    changes = iter(range(1000))

    def change_state() -> None:
        host.state = [next(changes)]

    host.status.send_packages_info.side_effect = change_state
    host.status.send_changes.side_effect = change_state
    times = []

    while len(times) < 9:
        now = host.now
        if host.loop():
            times.append(now)

    delays = [after - before for before, after in zip(times, times[1:])]
    assert delays == [60, 120, 240, 480, 960, 1920, 3600, 3600]
    assert 'Packages have changed during the sending, next one in 1 minute(s)' in capsys.readouterr().out

    host.status.send_packages_info.side_effect = None
    host.status.send_changes.side_effect = None
    host.now += 3600
    assert host.loop() == ALL
    assert host.sender.failures == 0


def test_triggered_packages_informations(host, trigger) -> None:
    """The packages informations are sent when triggered, even if the packages have not changed, then the trigger is removed"""
    host.loop()
    trigger.create('package-info')

    assert [host.loop() for _ in range(3)] == [CHANGES, [], []]
    assert not trigger.exists('package-info')


def test_trigger_created_during_a_sending_is_kept(host, trigger) -> None:
    """A trigger created while the informations are sent (e.g. end of an update) causes another sending"""
    host.loop()
    trigger.create('package-info')

    def send_changes() -> None:
        trigger.create('package-info')
        host.status.send_changes.side_effect = None

    host.status.send_changes.side_effect = send_changes

    assert [host.loop() for _ in range(3)] == [CHANGES, CHANGES, []]


def test_no_sending_while_requests_are_active(host, trigger) -> None:
    """Nothing is sent while requests are received or processed: the commands of the sending would delay those of an update.
    The changes and the triggers are kept until then"""
    host.loop()
    host.state = ['changed']
    trigger.create('package-info')

    assert [host.loop(requests_active=True) for _ in range(5)] == [[]] * 5
    assert [host.loop() for _ in range(3)] == [CHANGES, [], []]


def test_failed_sending_is_tried_again_later(host, capsys) -> None:
    """A failed sending is tried again 1 minute later, then twice as long after each new failure, up to 1 hour, without
    raising: the agent keeps running. A successful sending resets the delay"""
    host.status.send_general_info.side_effect = LinupdateException('Authentication error: invalid host Id and token')
    times = []

    while len(times) < 9:
        now = host.now
        if host.loop() == ['send_general_info']:
            times.append(now)

    delays = [after - before for before, after in zip(times, times[1:])]
    assert delays == [60, 120, 240, 480, 960, 1920, 3600, 3600]
    assert 'next try in 1 minute(s): Authentication error: invalid host Id and token' in capsys.readouterr().out

    host.status.send_general_info.side_effect = None
    host.now += 3600
    assert host.loop() == ALL
    assert host.sender.failures == 0


@pytest.mark.parametrize('triggered', [False, True])
def test_change_kept_when_the_sending_fails(host, trigger, triggered) -> None:
    """A change or a trigger whose sending fails is not lost, it is sent by the next try"""
    host.loop()

    if triggered:
        trigger.create('package-info')
    else:
        host.state = ['changed']
        host.loop()

    host.status.send_changes.side_effect = LinupdateException('Reposerver is under maintenance. Please try again later.')
    assert host.loop() == CHANGES

    host.status.send_changes.side_effect = None
    assert [host.loop() for _ in range(11)] == [[]] * 11
    assert [host.loop() for _ in range(3)] == [CHANGES, [], []]


def sending_times(host, names: list, count: int) -> list:
    """Times of the next sendings, all of them being the given ones"""
    times = []

    while len(times) < count:
        now = host.now
        sendings = host.loop()
        if sendings:
            assert sendings == names
            times.append(now)

    return times


def test_partial_sending_is_completed_later(host, capsys) -> None:
    """If some informations cannot be sent (e.g. no metadata of the repositories), everything is sent again 1 minute later, then twice
    as long after each time in a row, up to 1 hour. The usual period comes back once everything has been sent"""
    host.status.send_packages_info.side_effect = PartialSendingException('available packages: no package found in the repositories')

    times = sending_times(host, ALL, 9)

    assert [after - before for before, after in zip(times, times[1:])] == [60, 120, 240, 480, 960, 1920, 3600, 3600]
    assert 'Some informations could not be sent to the reposerver, next try in 1 minute(s): available packages: no package found' in capsys.readouterr().out

    host.status.send_packages_info.side_effect = None
    times = sending_times(host, ALL, 3)

    assert [after - before for before, after in zip(times, times[1:])] == [3600, 3600]


def test_changes_are_sent_at_once_after_a_partial_sending(host) -> None:
    """The informations that cannot be sent do not delay the sending of the next changes"""
    host.status.send_packages_info.side_effect = PartialSendingException('available packages: no package found in the repositories')
    assert host.loop() == ALL

    for number in range(3):
        host.state = [number]
        assert [host.loop() for _ in range(3)] == [[], CHANGES, []]


def test_partial_sending_of_a_change(host) -> None:
    """If a part of a change could not be sent, everything is sent again 1 minute later"""
    host.loop()
    host.state = ['changed']
    host.status.send_changes.side_effect = PartialSendingException('packages history: error')
    host.loop()
    start = host.now
    assert host.loop() == CHANGES

    assert sending_times(host, ALL, 1) == [start + 60]


def test_partial_general_informations_do_not_prevent_the_packages_ones(host) -> None:
    """The informations about the packages are sent even if the general ones cannot be read, or are refused"""
    host.status.send_general_info.side_effect = PartialSendingException('could not build general status data: error')

    assert host.loop() == ALL


def test_reset_retry_tries_again_at_once(host) -> None:
    """Once the reposerver is reachable again, a failed sending is tried again without waiting"""
    host.status.send_general_info.side_effect = LinupdateException('Connection refused')
    host.loop()
    host.status.send_general_info.side_effect = None

    assert host.loop() == []

    host.sender.reset_retry()

    assert host.loop() == ALL
