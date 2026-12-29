"""Unit tests for the command updating a package with apt."""

import re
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
