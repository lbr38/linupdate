"""Unit tests for the system information (FQDN detection)."""

import socket

import pytest

from src.controllers.system import System


def mock_resolution(monkeypatch, hostname: str, canonname=None, reverse: str = 'ptr.example.com') -> list:
    """Mock the hostname and its resolution, return the list of the resolutions done ('forward', 'reverse')"""
    calls = []

    def getaddrinfo(host, *_args) -> list:
        calls.append('forward')
        assert host == hostname
        if canonname is None:
            raise socket.gaierror(socket.EAI_NONAME, 'Name or service not known')
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, canonname, ('10.0.0.1', 0)),
                (socket.AF_INET, socket.SOCK_DGRAM, 17, '', ('10.0.0.1', 0))]

    def getfqdn(name='') -> str:
        calls.append('reverse')
        assert name == hostname
        return reverse

    monkeypatch.setattr(socket, 'gethostname', lambda: hostname)
    monkeypatch.setattr(socket, 'getaddrinfo', getaddrinfo)
    monkeypatch.setattr(socket, 'getfqdn', getfqdn)

    return calls


def test_fqdn_configured_as_hostname(monkeypatch) -> None:
    """A hostname configured as a FQDN is returned as is, without any resolution"""
    calls = mock_resolution(monkeypatch, 'test.prod.local', 'test.prod.local')

    assert System().get_fqdn() == 'test.prod.local'
    assert not calls


def test_fqdn_from_forward_resolution(monkeypatch) -> None:
    """The canonical name of the hostname is returned, the (wrong) PTR record is not used"""
    calls = mock_resolution(monkeypatch, 'test', 'test.prod.local', reverse='foobar.prod.local')

    assert System().get_fqdn() == 'test.prod.local'
    assert calls == ['forward']


@pytest.mark.parametrize('canonname', [None, 'test'])
def test_fqdn_falls_back_to_reverse_lookup(monkeypatch, canonname) -> None:
    """Without canonical name with a domain (unresolved or short name), the reverse lookup is used"""
    calls = mock_resolution(monkeypatch, 'test', canonname, reverse='test.prod.local')

    assert System().get_fqdn() == 'test.prod.local'
    assert calls == ['forward', 'reverse']
