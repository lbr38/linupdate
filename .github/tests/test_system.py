"""Unit tests for the system information (FQDN detection, reboot required)."""

import socket
import subprocess

import pytest

from src.controllers import system as system_module
from src.controllers.package.dnf import Dnf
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


@pytest.mark.parametrize('returncode, stdout, expected', [
    # dnf4, then dnf5
    (0, 'No core libraries or services have been updated since boot-up.\nReboot should not be necessary.\n', False),
    (1, 'Core libraries or services have been updated since boot-up:\n  * linux-firmware\n\nReboot is required to fully utilize these updates.\n', True),
    # Plugin not installed, or error: the exit code is the same as if a reboot was required
    (1, 'No such command: needs-restarting. Please use /usr/bin/dnf --help\n', None),
    (1, '', None),
    (2, 'Unknown argument "needs-restarting" for command "dnf5".\n', None)
])
def test_reboot_required_with_dnf(monkeypatch, returncode, stdout, expected) -> None:
    """True or False only if the needs-restarting plugin of dnf has answered, None otherwise"""
    commands = []

    def run_dnf(_self, arguments) -> subprocess.CompletedProcess:
        commands.append(arguments)
        return subprocess.CompletedProcess(arguments, returncode, stdout=stdout, stderr='')

    monkeypatch.setattr(System, 'get_os_family', lambda _self: 'Redhat')
    monkeypatch.setattr(Dnf, 'run_dnf', run_dnf)

    assert System().reboot_required() is expected
    assert commands == [Dnf.CACHE_ONLY + 'needs-restarting -r']


@pytest.mark.parametrize('exists', [True, False])
def test_reboot_required_with_apt(monkeypatch, exists) -> None:
    """File created by the packages that require a reboot"""
    monkeypatch.setattr(System, 'get_os_family', lambda _self: 'Debian')
    monkeypatch.setattr(system_module.os.path, 'isfile', lambda path: exists and path == '/var/run/reboot-required')

    assert System().reboot_required() is exists


def test_distribution_upgraded(monkeypatch, tmp_path) -> None:
    """The distribution is read again each time: the agent keeps running while the host is upgraded"""
    os_release = tmp_path / 'os-release'
    distribution = system_module.distro.LinuxDistribution
    monkeypatch.setattr(system_module.distro, 'LinuxDistribution', lambda: distribution(False, str(os_release), str(tmp_path / 'none')))

    for version, codename in (('12', 'bookworm'), ('13', 'trixie')):
        os_release.write_text('NAME="Debian GNU/Linux"\nID=debian\nVERSION_ID="' + version + '"\nVERSION_CODENAME=' + codename + '\n', encoding='utf-8')

        assert (System().get_os_name(), System().get_os_version()) == ('Debian GNU/Linux', version)
        assert System().get_os_release() == {'id': 'debian', 'version_id': version, 'version_codename': codename}
