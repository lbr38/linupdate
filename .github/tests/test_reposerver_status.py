"""Unit tests for the data sent to the reposerver: general status, installed and available packages, packages history."""

import calendar
import time
from types import SimpleNamespace
from typing import Optional
from unittest.mock import MagicMock

import pytest
import requests

from src.controllers import system as system_module
from src.controllers.http_request import HttpRequestError
from src.controllers.linupdate_exception import LinupdateException, PartialSendingException
from src.controllers.module.reposerver import status as status_module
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
        # Error raised by the requests to each route: {end of the URL: exception}
        self.put_errors = {}

    def get(self, url, _auth_id, _token, *_args):
        """Replacement for HttpRequest.get(): return get_response, raised if it is an exception"""
        self.gets.append(url)
        if isinstance(self.get_response, Exception):
            raise self.get_response
        return self.get_response

    def put(self, url, _auth_id, _token, data, *_args) -> None:
        """Replacement for HttpRequest.put()"""
        self.requests.append((url, data))
        for route, error in self.put_errors.items():
            if url.endswith(route):
                raise error


def make_status(installed_packages=()) -> Status:
    """Status without its constructor (it reads the reposerver configuration), with fake controllers"""
    status = Status.__new__(Status)
    status.system_controller = MagicMock()
    status.system_controller.reboot_required.return_value = False
    status.config_controller = MagicMock()
    status.app_controller = MagicMock()
    status.reposerver_config_controller = MagicMock()
    status.reposerver_config_controller.get_url.return_value = URL
    status.reposerver_config_controller.get_behind_nat.return_value = False
    status.package_controller = SimpleNamespace(get_installed_packages=lambda: list(installed_packages))
    status.http_request_controller = FakeHttpRequest()
    return status


@pytest.fixture(name='clock', autouse=True)
def fixture_clock(monkeypatch) -> None:
    """Fixed time (5 minutes after a quarter of an hour), whatever the time of the tests: an event that has just started, modulo a
    quarter of an hour, is not sent at once"""
    monkeypatch.setattr(status_module, 'time', SimpleNamespace(time=lambda: 1800000300.0, strptime=time.strptime))


def test_os_release_identification_fields(monkeypatch) -> None:
    """Only the fields identifying the distribution and its release, and only those set"""
    monkeypatch.setattr(system_module.distro, 'LinuxDistribution', lambda: SimpleNamespace(os_release_info=lambda: dict(MINT_OS_RELEASE)))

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


STATUS_URL = URL + '/api/v3/hosts/me/status'
AVAILABLE_URL = URL + '/api/v3/hosts/me/packages/available'
INSTALLED_URL = URL + '/api/v3/hosts/me/packages/installed'
AVAILABLE = [{'name': 'nginx', 'current_version': '1.0', 'target_version': '1.1', 'repository': 'main', 'security': True}]


class FakePackages:
    """Packages of the host, records the calls in 'calls'. An attribute set to an exception is raised by its method"""
    def __init__(self) -> None:
        self.calls = []
        self.history = ['3', '2', '1']
        self.events = EVENTS
        self.available = AVAILABLE
        self.installed = [{'name': 'nginx', 'version': '1.0'}]
        self.cache_update = None

    def read(self, call: str, value):
        """Record the call, then return or raise the value"""
        self.calls.append(call)
        if isinstance(value, Exception):
            raise value
        return value

    def get_history(self) -> list:
        """History entries"""
        return self.read('history', self.history)

    def parse_history(self, _entries: list, _latest_event=None) -> list:
        """Events of the history"""
        return list(self.events)

    def update_cache(self) -> None:
        """Refresh of the packages lists of the repositories"""
        self.read('refresh', self.cache_update)

    def get_available_packages(self, dist_upgrade: bool, cached: bool) -> list:
        """Available packages, from the cache"""
        assert (dist_upgrade, cached) == (True, True)
        return self.read('available', self.available)

    def get_installed_packages(self) -> list:
        """Installed packages"""
        return self.read('installed', self.installed)


@pytest.fixture(name='status')
def fixture_status() -> Status:
    """Status of a host with packages"""
    status = make_status()
    status.package_controller = FakePackages()
    return status


def urls(status: Status) -> list:
    """URLs of the requests sent"""
    return [url for url, _ in status.http_request_controller.requests]


def test_all_the_packages_informations(status) -> None:
    """The history is sent first, the packages lists of the repositories are refreshed before the available packages are read"""
    status.send_packages_info()

    assert status.package_controller.calls == ['history', 'refresh', 'available', 'installed']
    assert status.http_request_controller.requests == [
        (EVENTS_URL, {'events': EVENTS}),
        (AVAILABLE_URL, {'available_packages': [{'name': 'nginx', 'version': '1.1', 'repository': 'main', 'security': 'true'}]}),
        (INSTALLED_URL, {'installed_packages': [{'name': 'nginx', 'version': '1.0'}]})
    ]


def test_changes(status) -> None:
    """After a transaction: the packages lists of the repositories are not refreshed, and the reboot status is sent too"""
    status.system_controller.reboot_required.return_value = True

    status.send_changes()

    assert status.package_controller.calls == ['history', 'available', 'installed']
    assert urls(status) == [EVENTS_URL, AVAILABLE_URL, INSTALLED_URL, STATUS_URL]
    assert status.http_request_controller.requests[-1] == (STATUS_URL, {'reboot_required': 'true'})


@pytest.mark.parametrize('part, sent, message', [
    ('history', [AVAILABLE_URL, INSTALLED_URL, STATUS_URL], 'packages history: error while retrieving history: broken'),
    ('available', [EVENTS_URL, INSTALLED_URL, STATUS_URL], 'available packages: error while retrieving available packages: broken'),
    ('installed', [EVENTS_URL, AVAILABLE_URL, STATUS_URL], 'installed packages: error while retrieving installed packages: broken')
])
def test_informations_that_cannot_be_read(status, part, sent, message) -> None:
    """The other informations are sent, then the error is reported"""
    setattr(status.package_controller, part, LinupdateException('broken'))

    with pytest.raises(PartialSendingException, match=message):
        status.send_changes()

    assert urls(status) == sent


@pytest.mark.parametrize('error', [
    HttpRequestError('Packages events history update has failed: Date is invalid', 422),
    HttpRequestError('HTTP request error: 500 Server Error', 500),
    HttpRequestError('HTTP request error: 413 Client Error: Request Entity Too Large', 413)
])
def test_informations_refused_by_the_reposerver(status, error) -> None:
    """The other informations are sent, then the error is reported"""
    status.http_request_controller.put_errors = {'/packages/events': error}

    with pytest.raises(PartialSendingException, match='packages history: '):
        status.send_changes()

    assert urls(status) == [EVENTS_URL, AVAILABLE_URL, INSTALLED_URL, STATUS_URL]


UNAVAILABLE = [
    requests.exceptions.ConnectionError('Connection refused'),
    requests.exceptions.ReadTimeout('Read timed out'),
    requests.exceptions.SSLError('certificate verify failed'),
    HttpRequestError('Authentication error: invalid host Id and token', 401),
    HttpRequestError('Too many requests', 429),
    HttpRequestError('Reposerver is under maintenance. Please try again later.', 503),
    # Maintenance page of a reverse proxy
    HttpRequestError('unexpected response from ' + URL, 200)
]


@pytest.mark.parametrize('error', UNAVAILABLE)
def test_reposerver_unavailable(status, error) -> None:
    """Nothing else is requested, neither to the reposerver nor to the repositories, and it is not a partial sending"""
    status.http_request_controller.get_response = error

    with pytest.raises(LinupdateException) as raised:
        status.send_packages_info()

    assert not isinstance(raised.value, PartialSendingException)
    assert str(error) in str(raised.value)
    assert not status.package_controller.calls
    assert not status.http_request_controller.requests


def test_repositories_unavailable(status, capsys) -> None:
    """The available packages known by the host are sent even if the packages lists cannot be refreshed"""
    status.package_controller.cache_update = LinupdateException('could not update cache: E: broken repository')

    status.send_packages_info()

    assert urls(status) == [EVENTS_URL, AVAILABLE_URL, INSTALLED_URL]
    assert 'the available packages may be outdated, could not update cache: E: broken repository' in capsys.readouterr().out


def test_history_sent_by_batches(status) -> None:
    """The events are sent by several requests, the oldest first: if one fails, the next sending starts from its first event"""
    events = [dict(EVENTS[0], time_start=f'{number // 60:02d}:{number % 60:02d}:00') for number in range(120)]
    status.package_controller.events = events

    status.send_packages_history()

    assert [len(data['events']) for _, data in status.http_request_controller.requests] == [50, 50, 20]
    assert [event for _, data in status.http_request_controller.requests for event in data['events']] == events


class FakeTransactions:
    """Transactions made while the history is read, with a clock that only moves with the readings and the pauses

    transactions: {start time of a transaction: time from which it is in the history}, in seconds
    duration: duration of a reading, in seconds
    """
    MIDNIGHT = calendar.timegm((2026, 12, 29, 0, 0, 0))

    def __init__(self, transactions: dict, now: float, duration: float, utc_offset: int) -> None:
        self.transactions = transactions
        self.now = self.MIDNIGHT + now
        self.duration = duration
        self.utc_offset = utc_offset
        self.readings = 0

    def time(self) -> float:
        """Replacement for time.time()"""
        return self.now

    def sleep(self, delay: float) -> None:
        """Replacement for time.sleep()"""
        self.now += delay

    def read(self, _entries: list, _latest_event: Optional[dict] = None) -> list:
        """Replacement for parse_history(): one event for the transactions started in the same second, with their start times as
        packages names"""
        events = {}

        for start, recorded in sorted(self.transactions.items()):
            if self.MIDNIGHT + recorded <= self.now:
                date = time.gmtime(self.MIDNIGHT + start + self.utc_offset)
                event = dict(EVENTS[0], date_start=time.strftime('%Y-%m-%d', date), time_start=time.strftime('%H:%M:%S', date), upgraded=[])
                events.setdefault(int(start), event)['upgraded'].append({'name': str(start), 'version': '1.0'})

        self.readings += 1
        self.now += self.duration
        return list(events.values())


@pytest.mark.parametrize('utc_offset', [0, 3600, -12600, 20700], ids=['utc', 'paris', 'st-john-s', 'kathmandu'])
@pytest.mark.parametrize('transactions, now, duration, expected, readings', [
    # Ended before: nothing more can start in its second
    ({-60: -58, 0: 1}, 5, 1, [['-60'], ['0']], 1),
    ({0: 1}, 2, 0, [['0']], 1),
    # Read in its start second, another one follows
    ({0: 0.2, 0.5: 0.7}, 0.3, 0, [['0', '0.5']], 2),
    # The reading ends in the next second: the other transaction has started since
    ({0: 0.2, 0.5: 1.2}, 0.3, 1, [['0', '0.5']], 2),
    ({0: 0.2, 0.5: 0.7}, 0.3, 4, [['0', '0.5']], 2),
    # Read in the next second, the other transaction is recorded a little after its start
    ({0: 0.2, 0.9: 1.1}, 1.05, 0, [['0', '0.9']], 2),
    # Started during the reading, alone
    ({-60: -58, 0: 0.2}, 0.3, 4, [['-60'], ['0']], 2),
    ({0: 0.2}, 0.3, 0, [['0']], 2),
    # One transaction after another: the last one is left for the next sending
    ({0: 0.2, 1.5: 1.7, 2.1: 2.2}, 0.3, 0, [['0'], ['1.5']], 2),
    ({0: 0.2, 3.1: 3.2}, 0.3, 1, [['0']], 2),
    # Clock set back since the transaction
    ({100: -10}, 0, 1, [['100']], 1)
], ids=[
    'old', 'previous-seconds', 'same-second', 'during-the-reading', 'long-reading', 'recorded-later', 'alone', 'alone-same-second', 'continuous',
    'continuous-slow', 'future'
])
def test_history_read_between_two_transactions_of_the_same_second(status, monkeypatch, transactions, now, duration, expected, readings, utc_offset) -> None:
    """The reposerver ignores an event that has the start date and time of an event already received: a transaction is sent once no
    other one can start in the same second, whatever the time zone of its date"""
    fake = FakeTransactions(transactions, now, duration, utc_offset)
    status.package_controller.parse_history = fake.read
    monkeypatch.setattr(status_module, 'time', SimpleNamespace(time=fake.time, sleep=fake.sleep, strptime=time.strptime))

    status.send_packages_history()

    [(url, data)] = status.http_request_controller.requests
    assert url == EVENTS_URL
    assert [[package['name'] for package in event['upgraded']] for event in data['events']] == expected
    assert fake.readings == readings


def test_reboot_status_unknown(status, capsys) -> None:
    """If it cannot be checked, it is not sent: the reposerver keeps the last known one"""
    status.system_controller.reboot_required.return_value = None
    status.config_controller.get_hostname.return_value = 'app.prod.local'

    status.send_reboot_status()
    status.send_general_info()

    assert urls(status) == [STATUS_URL]
    data = status.http_request_controller.requests[0][1]
    assert data['hostname'] == 'app.prod.local'
    assert 'reboot_required' not in data
    assert 'could not check if a reboot is required' in capsys.readouterr().out


def test_general_status_not_readable(status) -> None:
    """An information of the host that cannot be read must not be seen as a reposerver unavailable"""
    status.system_controller.get_uptime.side_effect = OSError('broken')

    with pytest.raises(PartialSendingException, match='could not build general status data: broken'):
        status.send_general_info()


@pytest.mark.parametrize('error, partial', [(HttpRequestError('Hostname is invalid', 422), True)] + [(error, False) for error in UNAVAILABLE])
def test_general_status_error(status, error, partial) -> None:
    """A refusal of the reposerver does not prevent the other informations from being sent, unlike a reposerver unavailable"""
    status.http_request_controller.put_errors = {'/status': error}

    with pytest.raises(LinupdateException, match='error while sending general status to reposerver: ') as raised:
        status.send_general_info()

    assert isinstance(raised.value, PartialSendingException) is partial
