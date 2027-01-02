"""Responses of the reposerver API v3 parsed by the HTTP client"""

import json

import pytest
import requests

from src.controllers import http_request as http_request_module
from src.controllers.http_request import HttpRequest, HttpRequestError
from src.controllers.linupdate_exception import LinupdateException

URL = 'https://repo.example.com/api/v3/hosts/me/status'

REASONS = {200: 'OK', 201: 'Created', 403: 'Forbidden', 404: 'Not Found', 502: 'Bad Gateway'}


def make_response(status: int, body=None, text: str = '', url: str = URL, history=()) -> requests.Response:
    """Response received from url, with a JSON body (or a text one), after the redirections in history"""
    response = requests.Response()
    response.status_code = status
    response.reason = REASONS.get(status, '')
    response.url = url
    response.history = list(history)
    response._content = (json.dumps(body) if body is not None else text).encode() # pylint: disable=protected-access
    response.headers['Content-Type'] = 'application/json' if body is not None else 'text/html'
    return response


def test_success_returns_data_and_prints_message(capsys) -> None:
    """The data of the response is returned, its message printed"""
    response = make_response(201, {'data': {'id': 'host-id', 'token': 'host-token'}, 'meta': {'message': 'Host successfully registered.'}})

    assert HttpRequest().request_parse_result(response) == {'id': 'host-id', 'token': 'host-token'}
    assert 'Host successfully registered.' in capsys.readouterr().out


def test_quiet_success_prints_nothing(capsys) -> None:
    """A response without data (null) is a success, its message is not printed when quiet"""
    http_request = HttpRequest()
    http_request.quiet = True

    assert http_request.request_parse_result(make_response(200, {'data': None, 'meta': {'message': 'Host status updated'}})) is None
    assert capsys.readouterr().out == ''


def test_error_message_is_the_problem_detail() -> None:
    """The message of an error is the detail of the Problem Details object returned"""
    response = make_response(403, {'type': 'https://docs.repomanager.net/reference/api/#forbidden', 'title': 'Forbidden', 'status': 403,
                                   'detail': 'Hosts management is disabled', 'code': 'forbidden'})

    with pytest.raises(LinupdateException) as error:
        HttpRequest().request_parse_result(response)

    assert str(error.value) == 'Hosts management is disabled'


def test_error_without_problem_details() -> None:
    """An error not returned by the API (e.g. reverse proxy) is reported with its status"""
    with pytest.raises(LinupdateException, match='HTTP request error: 502 Server Error: Bad Gateway'):
        HttpRequest().request_parse_result(make_response(502, text='<html>Bad Gateway</html>'))


@pytest.mark.parametrize('response', [
    # Older reposerver: the API v3 routes lead to its web interface (login page, after a redirection)
    make_response(200, text='<html>login</html>', url='https://repo.example.com/login', history=[make_response(302, text='', url=URL)]),
    # API v2 response format
    make_response(200, {'results': [], 'message': ['Host status updated successfully.']}),
], ids=['web-interface', 'api-v2-format'])
def test_response_without_data_requires_api_v3(response) -> None:
    """A response without the data of the API v3 is an error, older reposervers do not provide this API"""
    with pytest.raises(LinupdateException) as error:
        HttpRequest().request_parse_result(response)

    assert str(error.value) == 'unexpected response from ' + URL + ', the reposerver must be Repomanager 6.3.0 or later (API v3)'


@pytest.mark.parametrize('response, status_code', [
    (make_response(403, {'title': 'Forbidden', 'status': 403, 'detail': 'Hosts management is disabled', 'code': 'forbidden'}), 403),
    (make_response(404, {'title': 'Not found', 'status': 404, 'detail': 'No matching route', 'code': 'not_found'}), 404),
    (make_response(404, text='<html>Not Found</html>'), 404),
    (make_response(502, text='<html>Bad Gateway</html>'), 502),
    (make_response(200, text='<html>Maintenance</html>'), 200),
], ids=['problem-detail', 'route-unknown', 'not-found-without-problem-details', 'without-problem-details', 'unexpected-response'])
def test_errors_have_their_status_code(response, status_code) -> None:
    """The errors have the status code of the response, e.g. to recognize a route that an older reposerver does not provide, or the
    maintenance page of a reverse proxy"""
    with pytest.raises(HttpRequestError) as error:
        HttpRequest().request_parse_result(response)

    assert error.value.status_code == status_code


def test_route_not_found_requires_api_v3() -> None:
    """A 404 error not returned by the API: no API v3 on this reposerver"""
    with pytest.raises(LinupdateException, match='404 for url ' + URL + ', the reposerver must be Repomanager 6.3.0 or later'):
        HttpRequest().request_parse_result(make_response(404, text='<html>Not Found</html>'))


def test_put_sends_json_with_host_authentication(monkeypatch) -> None:
    """Data sent as JSON, the host authenticated with its Id and token"""
    sent = {}

    def fake_put(url, **kwargs) -> requests.Response:
        sent.update(kwargs, url=url)
        return make_response(200, {'data': {'updated': ['hostname']}, 'meta': {'message': 'Host status updated'}})

    monkeypatch.setattr(http_request_module.requests, 'put', fake_put)

    assert HttpRequest().put(URL, 'host-id', 'host-token', {'hostname': 'web1'}) == {'updated': ['hostname']}
    assert sent['url'] == URL
    assert sent['headers'] == {'Authorization': 'Host host-id:host-token', 'Content-Type': 'application/json'}
    assert json.loads(sent['data']) == {'hostname': 'web1'}


def test_get_text_outside_of_the_api(monkeypatch) -> None:
    """The content of a response outside of the API (e.g. public IP service) is returned as is, an HTTP error raised"""
    responses = [make_response(200, text='192.0.2.10\n'), make_response(502, text='')]
    monkeypatch.setattr(http_request_module.requests, 'get', lambda url, **kwargs: responses.pop(0))

    assert HttpRequest().get_text('https://api.ipify.org', 2) == '192.0.2.10\n'

    with pytest.raises(LinupdateException, match='HTTP request error: 502'):
        HttpRequest().get_text('https://api.ipify.org', 2)
