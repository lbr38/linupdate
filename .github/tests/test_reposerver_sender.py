"""Informations sent by the reposerver agent: periodic and triggered sendings, tried again after a failure"""

from unittest.mock import MagicMock

import pytest

from src.controllers.linupdate_exception import LinupdateException
from src.controllers.module.reposerver import sender as sender_module
from src.controllers.module.reposerver.sender import Sender

ALL = ['send_general_info', 'send_packages_info']


class Clock:
    """Monotonic clock moved by the tests"""
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        """Replacement for time.monotonic()"""
        return self.now


@pytest.fixture(name='clock')
def fixture_clock(monkeypatch) -> Clock:
    """Clock of the sender, which does not sleep"""
    clock = Clock()
    monkeypatch.setattr(sender_module.time, 'monotonic', clock.monotonic)
    monkeypatch.setattr(sender_module.time, 'sleep', lambda _seconds: None)
    return clock


@pytest.fixture(name='trigger')
def fixture_trigger(monkeypatch) -> MagicMock:
    """Trigger files, without package-info trigger"""
    trigger = MagicMock()
    trigger.return_value.exists.return_value = False
    monkeypatch.setattr(sender_module, 'Trigger', trigger)
    return trigger


def sent(status) -> list:
    """Sendings made, in order, then forgotten"""
    names = [name for name, _args, _kwargs in status.method_calls]
    status.reset_mock()
    return names


@pytest.mark.usefixtures('trigger')
def test_all_informations_sent_at_startup_then_every_hour(clock) -> None:
    """All the informations are sent at the first call, then once an hour has passed"""
    status = MagicMock()
    sender = Sender(status)

    sender.send(False)
    assert sent(status) == ALL

    clock.now += 3599
    sender.send(False)
    assert sent(status) == []

    clock.now += 1
    sender.send(False)
    assert sent(status) == ALL


def test_triggered_packages_informations(clock, trigger) -> None:
    """Between the periodic sendings, the packages informations are sent when triggered, then the trigger is removed"""
    status = MagicMock()
    sender = Sender(status)
    sender.send(False)
    sent(status)
    trigger.reset_mock()
    trigger.return_value.exists.return_value = True
    clock.now += 60

    sender.send(False)

    assert sent(status) == ['send_packages_info']
    trigger.return_value.remove.assert_called_once_with('package-info')


@pytest.mark.usefixtures('clock')
def test_trigger_created_by_the_periodic_sending_is_removed(trigger) -> None:
    """The periodic sending includes the packages informations: the trigger (also created by its own dnf commands) is
    removed, the packages informations are not sent again right after"""
    status = MagicMock()
    sender = Sender(status)

    sender.send(False)

    trigger.return_value.remove.assert_called_once_with('package-info')


@pytest.mark.usefixtures('clock')
def test_no_sending_while_requests_are_active(trigger) -> None:
    """Nothing is sent while requests are received or processed, the trigger is kept until then: with dnf, the commands of
    the sending would delay those of an update"""
    status = MagicMock()
    trigger.return_value.exists.return_value = True
    sender = Sender(status)

    sender.send(True)

    assert sent(status) == []
    trigger.return_value.remove.assert_not_called()

    sender.send(False)

    assert sent(status) == ALL


@pytest.mark.usefixtures('trigger')
def test_failed_sending_is_tried_again_later(clock, capsys) -> None:
    """A failed sending is tried again 1 minute later, then twice as long after each new failure, up to 1 hour, without
    raising: the agent keeps running. A successful sending resets the delay"""
    status = MagicMock()
    status.send_general_info.side_effect = LinupdateException('Authentication error: invalid host Id and token')
    sender = Sender(status)
    delays = []

    for _ in range(8):
        failed_at = clock.now
        sender.send(False)
        assert sent(status) == ['send_general_info']
        delays.append(sender.next_try - failed_at)

        clock.now = sender.next_try - 1
        sender.send(False)
        assert sent(status) == []

        clock.now = sender.next_try

    assert delays == [60, 120, 240, 480, 960, 1920, 3600, 3600]
    assert 'next try in 1 minute(s): Authentication error: invalid host Id and token' in capsys.readouterr().out

    status.send_general_info.side_effect = None
    sender.send(False)
    assert sent(status) == ALL
    assert sender.failures == 0


def test_trigger_kept_when_the_sending_fails(clock, trigger) -> None:
    """A triggered sending that fails keeps its trigger, to be tried again"""
    status = MagicMock()
    sender = Sender(status)
    sender.send(False)
    trigger.reset_mock()
    trigger.return_value.exists.return_value = True
    status.send_packages_info.side_effect = LinupdateException('Reposerver is under maintenance. Please try again later.')

    sender.send(False)

    trigger.return_value.remove.assert_not_called()
    assert sender.next_try == clock.now + 60


@pytest.mark.usefixtures('clock', 'trigger')
def test_reset_retry_tries_again_at_once() -> None:
    """Once the reposerver is reachable again, a failed sending is tried again without waiting"""
    status = MagicMock()
    status.send_general_info.side_effect = [LinupdateException('Connection refused'), None]
    sender = Sender(status)
    sender.send(False)
    sent(status)

    sender.reset_retry()
    sender.send(False)

    assert sent(status) == ALL
