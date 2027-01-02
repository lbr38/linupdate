"""Shared pytest configuration: import path, optional system module and common fixtures."""

import importlib
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator

import pytest

# Make the 'src' package importable from the repository root
ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))

# python3-apt is only available as a distribution package. Stub it when missing so that the
# pure logic can be tested anywhere (not with a mock: since pytest 9, monkeypatch deletes the
# attribute of a mock when it restores it).
try:
    importlib.import_module('apt')
except Exception:
    sys.modules['apt'] = SimpleNamespace(Cache=None)
    sys.modules['apt_pkg'] = SimpleNamespace(config=SimpleNamespace(set=lambda _name, _value: None))

# Imported after the stub above on purpose
from src.controllers.lock import Lock  # pylint: disable=wrong-import-position


@pytest.fixture(name='lock_dir')
def fixture_lock_dir(tmp_path, monkeypatch) -> Iterator[Path]:
    """Redirect lock files to a temporary directory and drop locks left by a failed test"""
    path = tmp_path / 'locks'
    monkeypatch.setattr(Lock, 'LOCK_DIR', str(path))

    yield path

    held = Lock._held_locks()  # pylint: disable=protected-access
    for lock in held.values():
        os.close(lock['fd'])
    held.clear()


@pytest.fixture(name='set_timezone')
def fixture_set_timezone(monkeypatch) -> Iterator:
    """Return a function changing the time zone of the host"""
    def set_timezone(name: str) -> None:
        monkeypatch.setenv('TZ', name)
        time.tzset()

    yield set_timezone

    monkeypatch.undo()
    time.tzset()
