"""Unit tests for the linupdate service (module agents supervision)"""

import os
import signal
import time
from unittest.mock import MagicMock

import pytest

from src.controllers.app import service as service_module
from src.controllers.app.service import Service
from src.controllers.app.service_stop import ServiceStop


@pytest.fixture(name='service')
def fixture_service():
    """Service handling the signals of the process, whose handlers are restored afterwards"""
    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    service = Service.__new__(Service)
    service.child_processes = []

    for sig in handlers:
        signal.signal(sig, service.signal_handler)

    yield service

    for sig, handler in handlers.items():
        signal.signal(sig, handler)


@pytest.mark.usefixtures('service')
@pytest.mark.parametrize('second_signal', [signal.SIGTERM, signal.SIGINT])
def test_second_signal_does_not_interrupt_the_end(second_signal) -> None:
    """A module agent is stopped by systemd, then by the service: the second signal must not interrupt what it does to end properly"""
    ended = []

    with pytest.raises(SystemExit) as error:
        try:
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(1)
            ended.append('first signal ignored')
        finally:
            os.kill(os.getpid(), second_signal)
            time.sleep(0.1)
            ended.append('temporary files removed')

    assert error.value.code == 0
    assert ended == ['temporary files removed']


def test_failure_does_not_interrupt_an_update(monkeypatch, capsys) -> None:
    """systemd stops the agents at once when the main process fails: it first waits for the end of the update of the current package"""
    steps = []
    service = Service.__new__(Service)
    service.child_processes = []
    service.module_controller = MagicMock()
    service.module_controller.get_enabled.side_effect = ValueError('invalid configuration file')
    monkeypatch.setattr(service_module.time, 'sleep', lambda _seconds: None)
    monkeypatch.setattr(ServiceStop, 'wait_for_update', lambda: steps.append('update finished'))

    with pytest.raises(SystemExit) as error:
        service.main()

    assert (error.value.code, steps) == (1, ['update finished'])
    assert 'invalid configuration file' in capsys.readouterr().out
