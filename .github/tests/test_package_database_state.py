"""State of the package database, which tells the reposerver agent that packages have changed"""

import fcntl
import os
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

from src.controllers.lock import Lock
from src.controllers.package.apt import Apt
from src.controllers.package.dnf import Dnf
from src.controllers.package.package import Package

pytestmark = pytest.mark.usefixtures('lock_dir')

# Small program holding the lock of the package manager until it is killed, to simulate a transaction
TRANSACTION_SCRIPT = '''
import fcntl, sys, time
file = open(sys.argv[1], 'w')
fcntl.lockf(file, fcntl.LOCK_EX)
print('locked', flush=True)
time.sleep(60)
'''


@pytest.fixture(name='package')
def fixture_package(tmp_path) -> Package:
    """Package controller whose package manager has two database files, the second one missing"""
    package = Package.__new__(Package)
    package.my_package_manager_controller = MagicMock()
    package.my_package_manager_controller.database_files = [str(tmp_path / 'database'), str(tmp_path / 'journal')]
    package.my_package_manager_controller.database_locks = [str(tmp_path / 'frontend-lock'), str(tmp_path / 'lock')]
    (tmp_path / 'database').write_text('content', encoding='utf-8')
    return package


def test_state_changes_with_the_files(package, tmp_path) -> None:
    """The state is the same until one of the files is written or replaced"""
    states = [package.get_database_state()]
    assert package.get_database_state() == states[0]

    # Same size, only the modification time differs
    database = tmp_path / 'database'
    os.utime(str(database), ns=(database.stat().st_atime_ns, database.stat().st_mtime_ns + 1))
    states.append(package.get_database_state())

    # Same modification time, only the size differs
    modified = database.stat().st_mtime_ns
    database.write_text('other content', encoding='utf-8')
    os.utime(str(database), ns=(modified, modified))
    states.append(package.get_database_state())

    (tmp_path / 'journal').write_text('transaction', encoding='utf-8')
    states.append(package.get_database_state())

    assert len({str(state) for state in states}) == 4


def test_empty_journal_is_not_a_change(package, tmp_path) -> None:
    """The journal of the rpm database can be created empty by a query"""
    state = package.get_database_state()
    (tmp_path / 'journal').touch()

    assert package.get_database_state() == state


def test_no_state_during_a_transaction(package, tmp_path) -> None:
    """There is no state while another process holds one of the locks of the package manager"""
    assert package.get_database_state() is not None

    with subprocess.Popen([sys.executable, '-c', TRANSACTION_SCRIPT, str(tmp_path / 'lock')], stdout=subprocess.PIPE, universal_newlines=True) as process:
        assert process.stdout.readline().strip() == 'locked'
        assert package.get_database_state() is None
        process.kill()

    assert package.get_database_state() is not None


def test_no_state_during_an_update_by_linupdate(package) -> None:
    """There is no state while linupdate updates packages, one transaction per package, but there is one during its queries"""
    with Lock('package'):
        assert package.get_database_state() is None

    with Lock('package', shared=True):
        assert package.get_database_state() is not None


def test_testing_the_locks_does_not_take_them(package, tmp_path, monkeypatch) -> None:
    """The locks of the package manager are never taken, even for a moment: apt or dpkg started at this moment would fail"""
    (tmp_path / 'lock').touch()
    commands = []
    real_fcntl = fcntl.fcntl

    def record(fd, command, *args):
        commands.append(command)
        return real_fcntl(fd, command, *args)

    monkeypatch.setattr(fcntl, 'fcntl', record)
    monkeypatch.setattr(fcntl, 'lockf', MagicMock(side_effect=AssertionError('lock taken')))

    assert package.get_database_state() is not None
    assert commands == [fcntl.F_GETLK]


@pytest.mark.parametrize('backend', [Apt, Dnf])
def test_backends_have_database_files_and_locks(backend) -> None:
    """Both package managers give the files and the locks of their database"""
    package_manager = backend()

    assert package_manager.database_files and package_manager.database_locks
    assert all(path.startswith('/var/') for path in package_manager.database_files + package_manager.database_locks)
