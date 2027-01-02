"""Unit tests for the reposerver agent websocket handling."""

import copy
import errno
import json
import os
import queue
import ssl
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import websocket

from src.controllers.lock import Lock
from src.controllers.status import status_manager
from src.controllers.module.reposerver import agent as agent_module
from src.controllers.module.reposerver import sender as sender_module
from src.controllers.module.reposerver.agent import Agent
from src.controllers.module.reposerver.sender import Sender
from src.controllers.linupdate_exception import LinupdateException

# Locks taken by the agent go to a temporary directory
pytestmark = pytest.mark.usefixtures('lock_dir')


class FakeWebsocket:
    """Websocket stub recording the messages sent by the agent"""
    def __init__(self) -> None:
        self.sent = []

    def send(self, message) -> None:
        """Record a message sent by the agent"""
        self.sent.append(json.loads(message))


@pytest.fixture(name='agent')
def fixture_agent(tmp_path) -> Agent:
    """Return an agent authenticated on a fake websocket, with mocked controllers"""
    agent = Agent.__new__(Agent)
    agent.request_dir = str(tmp_path / 'requests')
    agent.configuration = {
        'agent': {'enabled': True, 'listen': {'enabled': True}},
        'client': {'auth': {'id': 'host-id', 'token': 'host-token'}},
        'reposerver': {'url': 'https://repo.example.com'}
    }
    agent.connection_settings = None
    agent.websocket = FakeWebsocket()
    agent.authenticated = True
    agent.websocket_thread = None
    agent.websocket_stop = threading.Event()
    agent.websocket_opened_at = None
    agent.heartbeat_thread = None
    agent.request_queue = queue.Queue()
    agent.request_worker_thread = None
    agent.requests_lock = threading.Lock()
    agent.active_requests = set()
    agent.response_sendings = {}
    agent.remaining_logs_lock = threading.Lock()
    agent.server_capabilities = ['request-log']
    agent.live_log_lock = threading.Lock()
    agent.live_log_thread = None
    agent.processing_request = None
    agent.processing_thread_id = None
    agent.reposerver_status_controller = MagicMock()
    agent.config_controller = MagicMock()
    agent.package_controller = MagicMock()
    agent.package_controller.get_database_state.return_value = []
    agent.sender = Sender(agent.reposerver_status_controller, agent.package_controller)
    return agent


def receive(agent, message) -> None:
    """Simulate a message received from the reposerver"""
    agent.websocket_on_message(None, json.dumps(message))


def process(agent, message) -> None:
    """Simulate a request received from the reposerver, then processed by the request worker thread"""
    receive(agent, message)
    agent.process_requests(agent.request_queue.get_nowait())


def record_threads(agent, monkeypatch, run: bool) -> list:
    """Record the names of the functions the agent starts in a thread, and run them in the calling thread if run is
    True (deterministic tests)"""
    targets = []

    def start_thread(thread, target):
        targets.append(target.__name__)
        if run:
            target()
        return thread

    monkeypatch.setattr(agent, 'start_thread', start_thread)
    return targets


def test_authenticate_request_sends_credentials(agent) -> None:
    """The agent answers an authenticate request with its id, token and capabilities"""
    agent.authenticated = False

    receive(agent, {'request': 'authenticate'})

    assert agent.websocket.sent == [
        {'response-to-request': {'request': 'authenticate', 'auth-id': 'host-id', 'token': 'host-token',
                                 'capabilities': ['request-ack', 'heartbeat']}}
    ]


def test_authentication_successful(agent, monkeypatch) -> None:
    """The agent is authenticated once the reposerver confirms it, older reposervers send no capabilities"""
    record_threads(agent, monkeypatch, run=True)
    agent.authenticated = False

    receive(agent, {'info': 'Authentication successful'})

    assert agent.authenticated
    assert agent.server_capabilities == []


def test_authentication_successful_with_server_capabilities(agent, monkeypatch) -> None:
    """The capabilities sent by the reposerver with the authentication success are kept"""
    record_threads(agent, monkeypatch, run=True)

    receive(agent, {'info': 'Authentication successful', 'capabilities': ['request-log', 42, 'other']})

    assert agent.server_capabilities == ['request-log', 'other']


def test_remaining_responses_are_sent_as_soon_as_authenticated(agent, monkeypatch) -> None:
    """The responses not sent yet (here a request interrupted by a stop of the agent) are sent in another thread as
    soon as the agent is authenticated, without waiting for the main loop"""
    threads = record_threads(agent, monkeypatch, run=True)
    agent.authenticated = False
    write_log(agent, '12', 'partial output')

    receive(agent, {'info': 'Authentication successful'})

    assert threads == ['send_remaining_requests_logs']
    response = agent.websocket.sent[-1]['response-to-request']
    assert response['request-id'] == '12'
    assert 'interrupted' in response['error']


def test_remaining_responses_are_sent_by_one_thread_at_a_time(agent) -> None:
    """A sending of the remaining responses started while another one is running returns at once: the same response is
    not sent twice"""
    write_log(agent, '12', 'partial output')

    with agent.remaining_logs_lock:
        agent.send_remaining_requests_logs()

    assert agent.websocket.sent == []

    agent.send_remaining_requests_logs()

    assert agent.websocket.sent[-1]['response-to-request']['request-id'] == '12'


class StopLoop(Exception):
    """Raised by the patched time.sleep() to leave the agent main loop"""


def run_main_loop(agent, monkeypatch, calls: list) -> None:
    """Run the agent main loop until its first sleep, without the general checks"""
    monkeypatch.setattr(agent, 'run_general_checks', lambda: None)
    monkeypatch.setattr(agent, 'send_remaining_requests_logs', lambda: calls.append('send_remaining_requests_logs'))
    monkeypatch.setattr(sender_module, 'Trigger', MagicMock())

    def sleep(_seconds) -> None:
        raise StopLoop

    monkeypatch.setattr(agent_module.time, 'sleep', sleep)

    with pytest.raises(StopLoop):
        agent.main()


def test_main_loop_connects_before_sending_informations(agent, monkeypatch) -> None:
    """The websocket and the request threads are started before the hourly sending of the informations (long with
    dnf): at startup, the agent is connected and reports the interrupted requests meanwhile"""
    calls = record_threads(agent, monkeypatch, run=False)
    agent.reposerver_status_controller.send_general_info.side_effect = lambda: calls.append('send_general_info')

    run_main_loop(agent, monkeypatch, calls)

    assert calls == ['websocket_client', 'request_worker', 'heartbeat', 'live_log', 'send_remaining_requests_logs',
                     'send_general_info']


def test_main_loop_loads_strptime_module_at_startup(agent, monkeypatch) -> None:
    """The module of strptime() is loaded at startup, not when a packages change is sent: the history was not sent anymore after an
    upgrade of the distribution that replaced Python (No module named '_strptime')"""
    monkeypatch.delitem(sys.modules, '_strptime', raising=False)

    run_main_loop(agent, monkeypatch, record_threads(agent, monkeypatch, run=False))

    assert '_strptime' in sys.modules


def test_main_loop_keeps_running_when_a_sending_fails(agent, monkeypatch, capsys) -> None:
    """A sending that fails (e.g. reposerver under maintenance) does not stop the agent: the error used to leave the main
    loop, the agent stopped with the request being processed, and was started again up to 2 minutes later"""
    calls = record_threads(agent, monkeypatch, run=False)
    agent.reposerver_status_controller.send_general_info.side_effect = LinupdateException('Reposerver is under maintenance. Please try again later.')

    # Left by the sleep at the end of the loop, not by the error
    run_main_loop(agent, monkeypatch, calls)

    assert 'next try in 1 minute(s): Reposerver is under maintenance' in capsys.readouterr().out
    agent.reposerver_status_controller.send_packages_info.assert_not_called()


def configure(agent, section: str, key: str, value) -> None:
    """Change a setting of the configuration file of the module, read by the next general checks of the agent"""
    configuration = copy.deepcopy(agent.configuration)
    configuration[section][key] = value
    agent.module_controller = MagicMock()
    agent.module_controller.get_enabled.return_value = ['reposerver']
    agent.config_controller.get_conf.return_value = configuration


@pytest.mark.parametrize('section, key, value', [
    ('reposerver', 'url', 'https://other.example.com'),
    ('client', 'auth', {'id': 'other-id', 'token': 'host-token'}),
    ('client', 'auth', {'id': 'host-id', 'token': 'other-token'}),
    ('client', 'verify_ssl', False),
    ('agent', 'listen', {'enabled': False})
])
def test_agent_quits_when_the_connection_settings_change(agent, section, key, value) -> None:
    """The agent quits, without error, when the settings of its connections change: they were ignored until its restart. The
    service starts it again"""
    configure(agent, 'client', 'verify_ssl', True)
    agent.run_general_checks()
    agent.run_general_checks()
    configure(agent, section, key, value)

    with pytest.raises(SystemExit) as error:
        agent.run_general_checks()

    assert error.value.code == 0


def test_agent_does_not_quit_when_another_setting_changes(agent) -> None:
    """The other settings are read again each time they are used"""
    agent.config_controller.get_conf.return_value = agent.configuration
    agent.module_controller = MagicMock()
    agent.module_controller.get_enabled.return_value = ['reposerver']
    agent.run_general_checks()
    configure(agent, 'client', 'nat', {'enabled': True, 'public_ip': ''})

    agent.run_general_checks()

    assert agent.configuration['client']['nat']['enabled']


def test_agent_neither_quits_nor_sends_while_a_request_is_processed(agent, monkeypatch) -> None:
    """A change of the configuration (e.g. module disabled) waits for the end of the requests: the agent stopped at once, in the
    middle of the update that it was running. The hourly sending waits too"""
    record_threads(agent, monkeypatch, run=False)
    agent.active_requests = {'12'}
    agent.module_controller = MagicMock()
    agent.module_controller.get_enabled.return_value = []
    monkeypatch.setattr(sender_module, 'Trigger', MagicMock())
    monkeypatch.setattr(agent_module.time, 'sleep', MagicMock(side_effect=[None, StopLoop]))

    with pytest.raises(StopLoop):
        agent.main()

    agent.reposerver_status_controller.send_general_info.assert_not_called()
    agent.active_requests = set()

    with pytest.raises(SystemExit):
        agent.main()


def test_authentication_lets_a_failed_sending_be_tried_again_at_once(agent, monkeypatch) -> None:
    """Once the agent is authenticated, the reposerver is reachable again: a failed sending is tried again without waiting"""
    record_threads(agent, monkeypatch, run=False)
    agent.authenticated = False
    agent.sender.failures = 3
    agent.sender.next_try = time.monotonic() + 3600

    receive(agent, {'info': 'Authentication successful'})

    assert (agent.sender.failures, agent.sender.next_try) == (0, 0.0)


def test_invalid_message_is_ignored(agent, capsys) -> None:
    """A message that is not a JSON object is printed and ignored, without raising"""
    agent.websocket_on_message(None, 'not json')
    agent.websocket_on_message(None, '[1, 2]')

    output = capsys.readouterr().out
    assert output.count('Received an invalid message from reposerver') == 2
    assert agent.websocket.sent == []


def test_request_is_acknowledged_and_queued(agent) -> None:
    """A request is acknowledged at once and queued for the request worker, not processed in the websocket thread"""
    receive(agent, {'request': 'request-general-infos', 'request-id': 7})

    assert agent.websocket.sent == [{'request-received': {'request-id': '7'}}]
    assert agent.request_queue.qsize() == 1
    assert agent.active_requests == {'7'}
    assert json.loads(Path(agent.request_dir, '7', 'request').read_text(encoding='utf-8'))['request'] == 'request-general-infos'
    agent.reposerver_status_controller.send_general_info.assert_not_called()


def test_request_received_again_is_processed_once(agent) -> None:
    """A request sent again by the reposerver (acknowledgement lost) is acknowledged again but processed only once,
    also when it was received by a previous agent process (its directory remains until its response is acknowledged)"""
    receive(agent, {'request': 'request-general-infos', 'request-id': 7})
    receive(agent, {'request': 'request-general-infos', 'request-id': 7})
    Path(agent.request_dir, '8').mkdir(parents=True)
    receive(agent, {'request': 'request-general-infos', 'request-id': 8})

    assert agent.websocket.sent == [{'request-received': {'request-id': request_id}} for request_id in ('7', '7', '8')]
    assert agent.request_queue.qsize() == 1


@pytest.mark.parametrize('message', [
    {'request': 'request-general-infos', 'request-id': '../7'},
    {'request': 'request-general-infos', 'request-id': '7\n'},
    {'request': 'request-general-infos'},
])
def test_request_without_valid_id_is_ignored(agent, message) -> None:
    """A request without a valid Id (it names the request directory) is neither acknowledged nor processed"""
    receive(agent, message)

    assert agent.websocket.sent == []
    assert agent.request_queue.empty()
    assert not Path(agent.request_dir).exists()


def test_general_infos_request(agent) -> None:
    """General informations are sent and the request goes from running to completed with its log"""
    agent.reposerver_status_controller.send_general_info.side_effect = lambda: print('general informations sent')

    process(agent, {'request': 'request-general-infos', 'request-id': 7})

    agent.reposerver_status_controller.send_general_info.assert_called_once()
    assert agent.websocket.sent[1] == {'response-to-request': {'request-id': '7', 'status': 'running'}}
    response = agent.websocket.sent[-1]['response-to-request']
    assert response['request-id'] == '7'
    assert response['status'] == 'completed'
    assert 'general informations sent' in response['log']
    assert Path(agent.request_dir, '7', 'status').read_text(encoding='utf-8') == 'completed'
    assert not agent.active_requests


def test_update_profile_request(agent) -> None:
    """The profile configuration is retrieved, the request goes from running to completed"""
    process(agent, {'request': 'update-profile', 'request-id': 9})

    agent.config_controller.get_profile_packages_conf.assert_called_once()
    agent.config_controller.get_profile_repos.assert_called_once()
    assert agent.websocket.sent[1] == {'response-to-request': {'request-id': '9', 'status': 'running'}}
    assert agent.websocket.sent[-1]['response-to-request']['status'] == 'completed'


def test_packages_update_request(agent, monkeypatch) -> None:
    """The requested packages are updated with the update parameters sent, the summary is sent with the response"""
    trigger = MagicMock()
    monkeypatch.setattr(agent_module, 'Trigger', trigger)
    agent.package_controller.summary = {'update': {'success': {'count': 1}}}

    process(agent, {'request': 'request-packages-update', 'request-id': 11, 'data': {
        'packages': [{'name': 'curl'}],
        'update-params': {'dry-run': 'true', 'keep-config-files': 'false'}
    }})

    agent.package_controller.update.assert_called_once_with([{'name': 'curl'}], True, False, False, False, False, False, True)
    trigger.return_value.create.assert_called_once_with('package-info')
    response = agent.websocket.sent[-1]['response-to-request']
    assert response['status'] == 'completed'
    assert response['summary'] == {'update': {'success': {'count': 1}}}


def test_unknown_request_is_reported_as_failed(agent) -> None:
    """An unknown request fails, the error is saved and sent, and the request lock is released"""
    process(agent, {'request': 'do-something-weird', 'request-id': 42})

    response = agent.websocket.sent[-1]['response-to-request']
    assert response['request-id'] == '42'
    assert response['status'] == 'failed'
    assert 'unknown request sent by reposerver: do-something-weird' in response['error']

    request_dir = Path(agent.request_dir, '42')
    assert (request_dir / 'status').read_text(encoding='utf-8') == 'failed'
    assert 'unknown request' in (request_dir / 'error').read_text(encoding='utf-8')

    assert not Lock.is_locked('reposerver-request')


def test_failing_request_is_reported_as_failed(agent) -> None:
    """An exception while processing a request marks it as failed"""
    agent.reposerver_status_controller.send_packages_info.side_effect = RuntimeError('reposerver unreachable')

    process(agent, {'request': 'request-packages-infos', 'request-id': 3})

    response = agent.websocket.sent[-1]['response-to-request']
    assert response['status'] == 'failed'
    assert response['error'] == 'reposerver unreachable'
    assert not Lock.is_locked('reposerver-request')


def raise_disk_full(*_args) -> None:
    """Write to a full disk"""
    raise OSError(errno.ENOSPC, 'No space left on device')


def test_request_that_cannot_be_saved_is_reported_as_failed(agent, monkeypatch) -> None:
    """The reposerver knows at once that a request will not be processed (e.g. full disk). The agent forgets it: the sendings are
    not delayed, and it is processed if it is received again"""
    message = {'request': 'request-general-infos', 'request-id': 3}

    with monkeypatch.context() as patch:
        patch.setattr(agent_module.json, 'dump', raise_disk_full)
        receive(agent, message)

    response = agent.websocket.sent[-1]['response-to-request']
    assert (response['request-id'], response['status']) == ('3', 'failed')
    assert 'No space left on device' in response['error']
    assert agent.request_queue.empty()
    assert agent.active_requests == set()
    assert not list(Path(agent.request_dir).iterdir())

    process(agent, message)

    assert agent.websocket.sent[-1]['response-to-request']['status'] == 'completed'


def test_response_that_cannot_be_saved_is_sent(agent, monkeypatch) -> None:
    """The response of a request that filled the disk is sent to the reposerver"""
    monkeypatch.setattr(agent_module, 'Trigger', MagicMock())
    agent.package_controller.summary = {'update': {'status': 'done'}}

    with monkeypatch.context() as patch:
        patch.setattr(agent, 'save_request_response', raise_disk_full)
        process(agent, {'request': 'request-all-packages-update', 'request-id': 3})

    assert agent.websocket.sent[-1] == {
        'response-to-request': {'request-id': '3', 'status': 'completed', 'summary': {'update': {'status': 'done'}}}
    }
    assert agent.active_requests == set()

    # And not as an interrupted request afterwards
    agent.send_remaining_requests_logs()

    assert len(agent.websocket.sent) == 3


def test_queued_requests_are_processed_under_the_request_lock(agent) -> None:
    """The requests already received are processed one after the other without releasing the request lock (the
    service waits for it before restarting), released once the queue is empty"""
    locked = []
    agent.reposerver_status_controller.send_general_info.side_effect = lambda: locked.append(Lock.is_locked('reposerver-request'))
    receive(agent, {'request': 'request-general-infos', 'request-id': 1})
    receive(agent, {'request': 'request-general-infos', 'request-id': 2})

    agent.process_requests(agent.request_queue.get_nowait())

    assert locked == [True, True]
    assert agent.request_queue.empty()
    assert not Lock.is_locked('reposerver-request')
    assert [message['response-to-request']['status'] for message in agent.websocket.sent if 'response-to-request' in message] == \
        ['running', 'completed', 'running', 'completed']


def test_output_of_other_threads_is_not_in_request_log(agent) -> None:
    """Only the output of the request worker goes to the request log, not what the other threads print meanwhile"""
    def send_general_info() -> None:
        thread = threading.Thread(target=lambda: print('printed by another thread'))
        thread.start()
        thread.join()
        print('general informations sent')

    agent.reposerver_status_controller.send_general_info.side_effect = send_general_info

    process(agent, {'request': 'request-general-infos', 'request-id': 7})

    log = agent.websocket.sent[-1]['response-to-request']['log']
    assert 'general informations sent' in log
    assert 'printed by another thread' not in log


def test_response_files_are_deleted_once_acknowledged(agent) -> None:
    """The files of a request are kept until the reposerver acknowledges its response: the acknowledgement of the
    running status, received while the request is processed, does not delete them"""
    def send_general_info() -> None:
        receive(agent, {'info': 'Request response received', 'request-id': 5, 'data': ['status']})

    agent.reposerver_status_controller.send_general_info.side_effect = send_general_info

    process(agent, {'request': 'request-general-infos', 'request-id': 5})

    request_dir = Path(agent.request_dir, '5')
    assert (request_dir / 'status').is_file()
    assert (request_dir / 'log').is_file()

    receive(agent, {'info': 'Request response received', 'request-id': 5, 'data': ['status', 'log']})

    assert not request_dir.exists()
    assert not agent.response_sendings


def test_response_not_sent_is_sent_once_authenticated(agent) -> None:
    """A response that could not be sent (connection lost while the request was processed) is sent as soon as the
    agent is authenticated again"""
    def send_general_info() -> None:
        agent.authenticated = False

    agent.reposerver_status_controller.send_general_info.side_effect = send_general_info

    process(agent, {'request': 'request-general-infos', 'request-id': 6})

    assert agent.websocket.sent == [
        {'request-received': {'request-id': '6'}},
        {'response-to-request': {'request-id': '6', 'status': 'running'}}
    ]
    agent.send_remaining_requests_logs()
    assert len(agent.websocket.sent) == 2

    agent.authenticated = True
    agent.send_remaining_requests_logs()

    assert agent.websocket.sent[-1]['response-to-request']['status'] == 'completed'


def test_unacknowledged_response_is_sent_again_then_given_up(agent, capsys) -> None:
    """A response not acknowledged is sent again after a delay, and given up after the maximum number of sendings"""
    def responses() -> list:
        return [message for message in agent.websocket.sent if message.get('response-to-request', {}).get('status') == 'completed']

    process(agent, {'request': 'request-general-infos', 'request-id': 4})

    agent.send_remaining_requests_logs()
    assert len(responses()) == 1

    for count in range(2, Agent.REQUEST_RESPONSE_MAX_SENDINGS + 1):
        agent.response_sendings['4']['time'] -= Agent.REQUEST_RESPONSE_RESEND_DELAY
        agent.send_remaining_requests_logs()
        assert len(responses()) == count

    agent.response_sendings['4']['time'] -= Agent.REQUEST_RESPONSE_RESEND_DELAY
    agent.send_remaining_requests_logs()

    assert len(responses()) == Agent.REQUEST_RESPONSE_MAX_SENDINGS
    assert not Path(agent.request_dir, '4').exists()
    assert 'Response to request #4 sent 10 times without acknowledgement from the reposerver, giving up' in capsys.readouterr().out


def test_request_being_processed_is_not_sent_as_remaining(agent) -> None:
    """A request received and not processed yet, or being processed, is never sent as a remaining request, even after
    a long time (it was sent with its partial log, its directory deleted and its final response lost)"""
    receive(agent, {'request': 'request-all-packages-update', 'request-id': 13})
    request_dir = Path(agent.request_dir, '13')
    (request_dir / 'log').write_text('updating...', encoding='utf-8')
    old = time.time() - 3600
    os.utime(request_dir, (old, old))

    agent.send_remaining_requests_logs()

    assert agent.websocket.sent == [{'request-received': {'request-id': '13'}}]
    assert (request_dir / 'log').is_file()


def test_interrupted_request_is_reported_as_failed(agent) -> None:
    """A request directory without status left by a previous agent process (stopped while processing the request) is
    reported as failed, with its partial log"""
    request_dir = Path(agent.request_dir, '12')
    request_dir.mkdir(parents=True)
    (request_dir / 'log').write_text('partial output', encoding='utf-8')

    agent.send_remaining_requests_logs()

    response = agent.websocket.sent[-1]['response-to-request']
    assert response['request-id'] == '12'
    assert response['status'] == 'failed'
    assert 'interrupted' in response['error']
    assert response['log'] == 'partial output'
    assert (request_dir / 'status').read_text(encoding='utf-8') == 'failed'


def test_request_received_and_not_started_is_reported_as_failed(agent) -> None:
    """A request received by a previous agent process, stopped before processing it, is reported as failed"""
    receive(agent, {'request': 'request-general-infos', 'request-id': 15})
    agent.active_requests.clear()

    agent.send_remaining_requests_logs()

    response = agent.websocket.sent[-1]['response-to-request']
    assert response['request-id'] == '15'
    assert response['status'] == 'failed'
    assert 'interrupted' in response['error']


def test_empty_request_directory_is_deleted(agent) -> None:
    """An empty request directory (left by a previous agent version) is deleted without sending anything"""
    request_dir = Path(agent.request_dir, '14')
    request_dir.mkdir(parents=True)

    agent.send_remaining_requests_logs()

    assert not request_dir.exists()
    assert agent.websocket.sent == []


def test_send_failure_does_not_raise(agent, capsys) -> None:
    """A message that cannot be sent (connection closed meanwhile) is reported, without raising"""
    agent.websocket.send = MagicMock(side_effect=websocket.WebSocketConnectionClosedException('Connection is already closed.'))

    assert not agent.send_message({'heartbeat': {}})
    assert 'Could not send message to reposerver: WebSocketConnectionClosedException: Connection is already closed.' in capsys.readouterr().out


def test_heartbeat_is_sent_while_authenticated(agent) -> None:
    """A heartbeat message is sent at regular intervals, only while authenticated"""
    class StopAfter:
        """Stop event set after 4 intervals, the agent is not authenticated during the 2nd one"""
        def __init__(self) -> None:
            self.waits = []

        def wait(self, timeout) -> bool:
            """Record the delay instead of waiting"""
            self.waits.append(timeout)
            agent.authenticated = len(self.waits) != 2
            return len(self.waits) > 3

    agent.websocket_stop = StopAfter()

    agent.heartbeat()

    assert agent.websocket_stop.waits == [30, 30, 30, 30]
    assert agent.websocket.sent == [{'heartbeat': {}}, {'heartbeat': {}}]


@pytest.mark.parametrize('url, expected', [
    ('https://repo.example.com', 'wss://repo.example.com/ws'),
    ('http://repo.example.com', 'ws://repo.example.com/ws'),
    ('https://repo.http-lab.local', 'wss://repo.http-lab.local/ws'),
    ('https://http.example.com:8443', 'wss://http.example.com:8443/ws'),
])
def test_websocket_url_only_replaces_scheme(agent, monkeypatch, url, expected) -> None:
    """Only the URL scheme is converted to its websocket equivalent"""
    websocket_app = MagicMock()
    monkeypatch.setattr(agent_module.websocket, 'WebSocketApp', websocket_app)
    agent.configuration['reposerver']['url'] = url

    agent.websocket_connect()

    assert websocket_app.call_args[0][0] == expected
    websocket_app.return_value.run_forever.assert_called_once()


@pytest.mark.parametrize('verify_ssl, sslopt', [
    (True, None),
    (False, {'cert_reqs': ssl.CERT_NONE}),
])
def test_websocket_certificate_verification(agent, monkeypatch, verify_ssl, sslopt) -> None:
    """The reposerver certificate is verified only if verify_ssl is enabled, as for the HTTP requests"""
    websocket_app = MagicMock()
    monkeypatch.setattr(agent_module.websocket, 'WebSocketApp', websocket_app)
    agent.config_controller.get_verify_ssl.return_value = verify_ssl

    agent.websocket_connect()

    websocket_app.return_value.run_forever.assert_called_once_with(sslopt=sslopt, ping_interval=30, ping_timeout=15)


def test_websocket_close_without_close_frame(agent, capsys) -> None:
    """A connection lost without close frame (no status code nor message) is reported without raising"""
    agent.authenticated = True
    agent.websocket_opened_at = time.time()

    agent.websocket_on_close(None, None, None)

    assert not agent.authenticated
    assert 'Reposerver websocket connection closed\n' in capsys.readouterr().out


@pytest.mark.parametrize('error, expected', [
    (ConnectionResetError(104, 'Connection reset by peer'),
     'Reposerver websocket error: ConnectionResetError: [Errno 104] Connection reset by peer'),
    # Close frame sent by the reposerver, passed as error by websocket-client >= 1.9.0
    (websocket.ABNF(fin=1, opcode=websocket.ABNF.OPCODE_CLOSE, data=b'\x03\xe9Going Away'),
     'Reposerver has closed the websocket connection with status code 1001 and message: Going Away'),
    # Connection refused by the reverse proxy: the response headers and body are not printed
    (websocket.WebSocketBadStatusException('Handshake status %d %s', 502, 'Bad Gateway'),
     'Reposerver websocket error: connection refused with HTTP status 502'),
])
def test_websocket_error_is_printed_without_raising(agent, capsys, error, expected) -> None:
    """A websocket error is only printed, the reconnection is up to the websocket client loop"""
    agent.websocket_on_error(None, error)

    assert capsys.readouterr().out == '[reposerver-agent] ' + expected + '\n'


class FakeStopEvent:
    """Stop event recording the delays waited by the websocket client, set after a number of connections"""
    def __init__(self, connections) -> None:
        self.connections = connections
        self.waits = []

    def is_set(self) -> bool:
        """The client stops once the expected number of connections is reached"""
        return len(self.waits) >= self.connections

    def wait(self, timeout) -> bool:
        """Record the delay instead of waiting"""
        self.waits.append(timeout)
        return self.is_set()


def test_websocket_client_reconnects_with_backoff(agent, monkeypatch) -> None:
    """A new connection is opened each time the previous one ends or fails, after a delay doubled each time up to
    5 minutes, and back to 5 seconds after a connection that lasted"""
    stop = FakeStopEvent(connections=9)
    agent.websocket_stop = stop
    monkeypatch.setattr(agent_module.random, 'uniform', lambda low, high: 1)

    def connect() -> None:
        agent.authenticated = True
        # The 8th connection lasts 2 minutes, the others fail
        if len(stop.waits) == 7:
            agent.websocket_opened_at = time.time() - 120
            return
        raise ConnectionRefusedError(111, 'Connection refused')

    monkeypatch.setattr(agent, 'websocket_connect', connect)

    agent.websocket_client()

    assert stop.waits == [5, 10, 20, 40, 80, 160, 300, 5, 10]
    assert not agent.authenticated


def write_log(agent, request_id, content, mode='w') -> None:
    """Write the log of a request, as the request worker does"""
    Path(agent.request_dir, request_id).mkdir(parents=True, exist_ok=True)
    with open(Path(agent.request_dir, request_id, 'log'), mode, encoding='utf-8') as file:
        file.write(content)


def live_logs(agent) -> list:
    """Live log messages sent by the agent"""
    return [message['request-log'] for message in agent.websocket.sent if 'request-log' in message]


def test_live_log_sends_new_complete_lines(agent) -> None:
    """The complete lines added to the log of the request being processed are sent with their offset in the log sent,
    without ANSI escape codes"""
    agent.processing_request = '7'
    write_log(agent, '7', 'line 1\n\x1b[32mline 2\x1b[0m\npart')

    state = agent.send_live_log(None)
    write_log(agent, '7', 'ial line \u2192 ok\n', mode='a')
    state = agent.send_live_log(state)
    agent.send_live_log(state)

    assert live_logs(agent) == [
        {'request-id': '7', 'offset': 0, 'data': 'line 1\nline 2\n'},
        {'request-id': '7', 'offset': 14, 'data': 'partial line \u2192 ok\n'},
    ]


def test_live_log_long_line_is_cut_between_characters(agent, monkeypatch) -> None:
    """A line longer than a chunk is sent in several parts, never cut inside a character"""
    monkeypatch.setattr(Agent, 'LIVE_LOG_MAX_CHUNK', 8)
    agent.processing_request = '7'
    write_log(agent, '7', 'abcdef\u2192\u2192\n')

    state = None
    for _ in range(4):
        state = agent.send_live_log(state)

    chunks = live_logs(agent)
    assert [chunk['data'] for chunk in chunks] == ['abcdef', '\u2192\u2192\n']
    assert [chunk['offset'] for chunk in chunks] == [0, 6]


def test_live_log_long_line_is_not_cut_inside_a_line_break(agent, monkeypatch) -> None:
    """A line longer than a chunk is never cut between the carriage return and the line feed of a line break"""
    monkeypatch.setattr(Agent, 'LIVE_LOG_MAX_CHUNK', 8)
    agent.processing_request = '7'
    write_log(agent, '7', 'abcdefg\r\nh\n')

    state = None
    for _ in range(3):
        state = agent.send_live_log(state)

    chunks = live_logs(agent)
    assert [chunk['data'] for chunk in chunks] == ['abcdefg', '\nh\n']
    assert [chunk['offset'] for chunk in chunks] == [0, 7]


@pytest.mark.parametrize('read_after_each_write', [True, False])
def test_live_log_has_the_line_breaks_of_the_final_log(agent, read_after_each_write) -> None:
    """The carriage returns of the package manager output (written by apt before each line) add no blank line to the
    live log, wherever it is cut into chunks: it is the same as the final log"""
    agent.processing_request = '7'
    state = None
    for part in ['\u25aa Updating curl:\n', '\r| Reading package lists...\n', '\r| Inst curl\n', '\r| Conf curl\n', '\r',
                 '\u2714 curl updated\n', 'line\r\nline\n']:
        write_log(agent, '7', part, mode='a')
        if read_after_each_write:
            state = agent.send_live_log(state)
    agent.send_live_log(state)

    agent.save_request_response('7', 'completed', None, None)
    final_log = agent.read_request_response('7')['log']
    assert final_log == '\u25aa Updating curl:\n| Reading package lists...\n| Inst curl\n| Conf curl\n\n\u2714 curl updated\nline\nline\n'
    assert ''.join(chunk['data'] for chunk in live_logs(agent)) == final_log


def test_live_log_sends_progress_when_it_changes(agent) -> None:
    """The last status message of the request worker is sent as progress when it changes"""
    agent.processing_request = '7'
    agent.processing_thread_id = threading.get_ident()
    status_manager.update('Updating packages (1/2)')

    state = agent.send_live_log(None)
    state = agent.send_live_log(state)
    status_manager.update('Updating packages (2/2)')
    agent.send_live_log(state)
    status_manager.clear_thread_message()

    assert live_logs(agent) == [
        {'request-id': '7', 'progress': 'Updating packages (1/2)'},
        {'request-id': '7', 'progress': 'Updating packages (2/2)'},
    ]


def test_live_log_sent_again_from_the_beginning_on_a_new_connection(agent) -> None:
    """On a new connection, the log is sent again from its beginning (chunks may have been lost)"""
    agent.processing_request = '7'
    write_log(agent, '7', 'line 1\n')
    state = agent.send_live_log(None)

    agent.websocket = FakeWebsocket()
    agent.send_live_log(state)

    assert live_logs(agent) == [{'request-id': '7', 'offset': 0, 'data': 'line 1\n'}]


@pytest.mark.parametrize('capabilities, authenticated, processing', [
    ([], True, '7'),
    (['request-log'], False, '7'),
    (['request-log'], True, None),
])
def test_live_log_not_sent(agent, capabilities, authenticated, processing) -> None:
    """No live log to a reposerver without the 'request-log' capability, while not authenticated (the log is sent later
    from its position), or without request being processed"""
    agent.server_capabilities = capabilities
    agent.authenticated = authenticated
    agent.processing_request = processing
    write_log(agent, '7', 'line 1\n')

    state = agent.send_live_log(None)

    assert agent.websocket.sent == []
    assert state is None or state['read'] == 0


def test_live_log_during_request_processing(agent) -> None:
    """The log is sent live while the request runs, not once its response has been sent"""
    def send_general_info() -> None:
        print('general informations sent')
        agent.send_live_log(None)

    agent.reposerver_status_controller.send_general_info.side_effect = send_general_info

    process(agent, {'request': 'request-general-infos', 'request-id': 7})

    assert live_logs(agent) == [{'request-id': '7', 'offset': 0, 'data': 'general informations sent\n'}]
    assert agent.processing_request is None
    assert agent.send_live_log(None) is None


def test_response_log_too_large_is_truncated(agent) -> None:
    """Only the end of a log too large to be sent with the response is sent, from the beginning of a line"""
    log = ''.join('line ' + str(number) + ' \u2192 done\n' for number in range(400000))

    truncated = agent.truncate_log(log)

    assert len(json.dumps(truncated)) <= Agent.RESPONSE_LOG_MAX_SIZE
    assert truncated.startswith('[Log too large, only its end is sent]\nline ')
    assert truncated.endswith('line 399999 \u2192 done\n')
    assert agent.truncate_log('short log\n') == 'short log\n'
