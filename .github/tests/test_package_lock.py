"""Package manager lock taken by the package queries"""

from unittest.mock import MagicMock

import pytest

from src.controllers.lock import Lock
from src.controllers.package.package import Package

pytestmark = pytest.mark.usefixtures('lock_dir')


def held_lock_mode() -> str:
    """Mode in which the package manager lock is held: 'exclusive', 'shared' or 'none'"""
    if Lock.is_locked('package', exclusive_only=True):
        return 'exclusive'
    return 'shared' if Lock.is_locked('package') else 'none'


@pytest.mark.parametrize('method, args', [
    ('get_history', ()),
    ('parse_history', (['2', '1'], {'date': '2026-12-01', 'time': '10:15:30'})),
])
def test_package_history_is_read_under_the_shared_lock(method, args) -> None:
    """The history is read under the shared lock, as the other package queries: with dnf, one command per history
    entry, which would make the commands of an update running meanwhile wait for each of them"""
    controller = Package.__new__(Package)
    controller.my_package_manager_controller = MagicMock()
    modes = []

    def read_history(*_args) -> list:
        modes.append(held_lock_mode())
        return []

    getattr(controller.my_package_manager_controller, method).side_effect = read_history

    getattr(controller, method)(*args)

    assert modes == ['shared']
    assert held_lock_mode() == 'none'
