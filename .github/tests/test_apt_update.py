"""Unit tests for the command updating a package with apt."""

import re
import subprocess
from unittest.mock import MagicMock

import pytest

from src.controllers.package import apt as apt_module
from src.controllers.package.apt import Apt


@pytest.mark.parametrize('keep_oldconf, options', [
    (True, ['--force-confdef', '--force-confold']),
    (False, ['--force-confnew']),
])
def test_configuration_files(monkeypatch, tmp_path, keep_oldconf, options) -> None:
    """dpkg is always told which configuration files to use: it would ask the question otherwise, and fail without terminal"""
    process = MagicMock(stdout=[], returncode=0)
    popen = MagicMock()
    popen.return_value.__enter__.return_value = process
    monkeypatch.setattr(apt_module.subprocess, 'Popen', popen)
    monkeypatch.setattr(Apt, 'get_current_version', lambda self, package: '1.0')

    apt = Apt()
    apt.update_log = str(tmp_path / 'update.log')
    apt.keep_oldconf = keep_oldconf
    apt.update([{'name': 'nginx', 'current_version': '1.0', 'target_version': '1.1', 'install': True}], True, False)

    assert re.findall(r'Dpkg::Options::=(\S+)', popen.call_args[0][0]) == options
    assert list(apt.summary['update']['success']['packages']) == ['nginx']


def test_output_that_is_not_utf8(monkeypatch, tmp_path) -> None:
    """The scripts of the packages may print anything: the update must not be interrupted"""
    popen = subprocess.Popen
    monkeypatch.setattr(apt_module.subprocess, 'Popen', lambda _command, **options: popen(r"printf 'caf\351\n'", **options)) # pylint: disable=consider-using-with
    monkeypatch.setattr(Apt, 'get_current_version', lambda self, package: '1.0')

    apt = Apt()
    apt.update_log = str(tmp_path / 'update.log')
    apt.update([{'name': name, 'current_version': '1.0', 'target_version': '1.1', 'install': True} for name in ('nginx', 'curl')], True, False)

    packages = apt.summary['update']['success']['packages']
    assert list(packages) == ['nginx', 'curl']
    assert 'caf\ufffd' in packages['nginx']['log']
