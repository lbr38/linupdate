"""Unit tests for the data sent to the reposerver: general status and installed packages."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.controllers import system as system_module
from src.controllers.http_request import HttpRequestError
from src.controllers.module.reposerver.status import Status
from src.controllers.system import System

URL = 'https://reposerver.example.com'
MINT_OS_RELEASE = {
    'name': 'Linux Mint', 'version': '22 (Wilma)', 'id': 'linuxmint', 'id_like': 'ubuntu debian', 'pretty_name': 'Linux Mint 22',
    'version_id': '22', 'version_codename': 'wilma', 'ubuntu_codename': 'noble', 'debian_codename': '', 'codename': 'wilma',
}


class FakeHttpRequest:
    """Records the requests instead of sending them"""
    def __init__(self) -> None:
        self.quiet = True
        self.requests = []
        self.gets = []
        self.get_response = None

    def get(self, url, _auth_id, _token, *_args):
        """Replacement for HttpRequest.get(): return get_response, raised if it is an exception"""
        self.gets.append(url)
        if isinstance(self.get_response, Exception):
            raise self.get_response
        return self.get_response

    def put(self, url, _auth_id, _token, data, *_args) -> None:
        """Replacement for HttpRequest.put()"""
        self.requests.append((url, data))


def make_status(installed_packages=()) -> Status:
    """Status without its constructor (it reads the reposerver configuration), with fake controllers"""
    status = Status.__new__(Status)
    status.system_controller = MagicMock()
    status.config_controller = MagicMock()
    status.app_controller = MagicMock()
    status.reposerver_config_controller = MagicMock()
    status.reposerver_config_controller.get_url.return_value = URL
    status.reposerver_config_controller.get_behind_nat.return_value = False
    status.package_controller = SimpleNamespace(get_installed_packages=lambda: list(installed_packages))
    status.http_request_controller = FakeHttpRequest()
    return status


def test_os_release_identification_fields(monkeypatch) -> None:
    """Only the fields identifying the distribution and its release, and only those set"""
    monkeypatch.setattr(system_module.distro, 'os_release_info', lambda: dict(MINT_OS_RELEASE))

    assert System().get_os_release() == {
        'id': 'linuxmint', 'id_like': 'ubuntu debian', 'version_id': '22', 'version_codename': 'wilma', 'ubuntu_codename': 'noble',
    }


def test_general_status_sends_os_release() -> None:
    """os-release fields sent with the general status (ignored by older reposervers)"""
    status = make_status()
    status.system_controller.get_os_release.return_value = {'id': 'debian', 'version_id': '12', 'version_codename': 'bookworm'}
    status.config_controller.get_hostname.return_value = 'app.prod.local'

    status.send_general_info()

    url, data = status.http_request_controller.requests[0]
    assert url == URL + '/api/v3/hosts/me/status'
    assert data['os_release'] == {'id': 'debian', 'version_id': '12', 'version_codename': 'bookworm'}
    assert data['hostname'] == 'app.prod.local'


def test_installed_packages_sent_with_their_details() -> None:
    """Name, version and the known details only, packages without name or version skipped"""
    status = make_status([
        {'name': 'bash', 'version': '5.1.8-9.el9.x86_64', 'arch': 'x86_64', 'source_name': 'bash', 'source_version': '5.1.8-9.el9',
         'vendor': 'Rocky Enterprise Software Foundation', 'modularity_label': '', 'unknown': 'not sent'},
        {'name': 'nginx', 'version': '1.0'},
        {'name': '', 'version': '1.0'},
    ])

    status.send_installed_packages_status()

    assert status.http_request_controller.requests == [(URL + '/api/v3/hosts/me/packages/installed', {'installed_packages': [
        {'name': 'bash', 'version': '5.1.8-9.el9.x86_64', 'arch': 'x86_64', 'source_name': 'bash', 'source_version': '5.1.8-9.el9',
         'vendor': 'Rocky Enterprise Software Foundation', 'modularity_label': ''},
        {'name': 'nginx', 'version': '1.0'},
    ]})]


LATEST_EVENT_URL = URL + '/api/v3/hosts/me/packages/events/latest'
EVENTS_URL = URL + '/api/v3/hosts/me/packages/events'
EVENTS = [{'date_start': '2026-12-03', 'time_start': '10:15:30', 'date_end': '2026-12-03', 'time_end': '10:16:02', 'command': 'upgrade',
           'upgraded': [{'name': 'nginx', 'version': '1.26.2-1.el9.ngx.x86_64', 'repo': '@nginx-stable'}]}]


class FakeHistory:
    """Packages history returning the given events, records the last event received given to parse_history()"""
    def __init__(self, events: list) -> None:
        self.events = events
        self.latest_events = []

    @staticmethod
    def get_history() -> list:
        """History entries, the newest first"""
        return ['3', '2', '1']

    def parse_history(self, _entries: list, latest_event=None) -> list:
        """Events of the entries more recent than latest_event"""
        self.latest_events.append(latest_event)
        return list(self.events)


def make_history_status(latest_event_response, events: list = None) -> Status:
    """Status whose reposerver answers latest_event_response to the request of its last received event"""
    status = make_status()
    status.http_request_controller.get_response = latest_event_response
    status.package_controller = FakeHistory(EVENTS if events is None else events)
    return status


def test_history_sent_from_the_latest_event_received() -> None:
    """The history is parsed up to the last event received by the reposerver, the newer events are sent"""
    status = make_history_status({'date': '2026-12-02', 'time': '10:15:30'})

    status.send_packages_history()

    assert status.http_request_controller.gets == [LATEST_EVENT_URL]
    assert status.package_controller.latest_events == [{'date': '2026-12-02', 'time': '10:15:30'}]
    assert status.http_request_controller.requests == [(EVENTS_URL, {'events': EVENTS})]


@pytest.mark.parametrize('response', [
    None,
    HttpRequestError('No matching route', 404),
    HttpRequestError('Method GET is not allowed on this route (allowed: PUT)', 405),
    ['2026-12-02', '10:15:30'],
    {'date': '2026-12-02'},
], ids=['no-event', 'route-unknown', 'method-not-allowed', 'unexpected-list', 'unexpected-dict'])
def test_whole_history_sent_without_latest_event(response) -> None:
    """Whole history sent when the reposerver has no event (new or reset host), does not provide the route (Repomanager
    older than 6.5.0) or returns an unexpected value: it ignores the events it already has"""
    status = make_history_status(response)

    status.send_packages_history()

    assert status.package_controller.latest_events == [None]
    assert status.http_request_controller.requests == [(EVENTS_URL, {'events': EVENTS})]


def test_nothing_sent_without_new_history_entry(capsys) -> None:
    """No request when the history has no entry more recent than the last event received by the reposerver"""
    status = make_history_status({'date': '2026-12-03', 'time': '10:15:30'}, events=[])

    status.send_packages_history()

    assert not status.http_request_controller.requests
    assert 'no new history entry to send' in capsys.readouterr().out


def test_history_not_read_when_the_latest_event_cannot_be_retrieved() -> None:
    """Another error (e.g. host unknown by the reposerver) fails the sending before the history is read"""
    status = make_history_status(HttpRequestError('Authentication error: invalid host Id and token', 401))

    with pytest.raises(HttpRequestError, match='invalid host Id and token'):
        status.send_packages_history()

    assert status.package_controller.latest_events == []
    assert not status.http_request_controller.requests
