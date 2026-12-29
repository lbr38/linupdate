"""Unit tests for the modules management."""

from unittest.mock import MagicMock

import pytest

from src.controllers.linupdate_exception import LinupdateException
from src.controllers.module import module as module_controller
from src.controllers.module.module import Module


@pytest.fixture(name='module')
def fixture_module(monkeypatch) -> Module:
    """Return a Module controller with a mocked configuration, 'reposerver' and 'other' are the modules available"""
    controller = Module.__new__(Module)
    controller.config_controller = MagicMock()
    controller.config_controller.get_conf.return_value = {'modules': {'enabled': ['other']}}

    monkeypatch.setattr(controller, 'exists', lambda name: name in ('reposerver', 'other'))
    monkeypatch.setattr(module_controller.shutil, 'copy2', MagicMock())
    return controller


@pytest.mark.parametrize('names', ['reposerver', 'Reposerver', ' reposerver , reposerver,', 'other,reposerver'])
def test_enable(module, names) -> None:
    """A module is enabled once, with the name used by the configuration and the agent"""
    module.enable(names)

    module.config_controller.append_module.assert_called_once_with('reposerver')


@pytest.mark.parametrize('names', ['other', 'OTHER ', 'reposerver, other'])
def test_disable(module, names) -> None:
    """Only the enabled modules are disabled"""
    module.disable(names)

    module.config_controller.remove_module.assert_called_once_with('other')


@pytest.mark.parametrize('names, error', [
    ('reposerver,unknown,other', 'Module unknown does not exist'),
    ('', 'Module name is required'),
    (' , ', 'Module name is required'),
])
def test_unknown_module_changes_nothing(module, names, error) -> None:
    """The names are all checked first: nothing is enabled or disabled if one of them is refused"""
    for action in (module.enable, module.disable):
        with pytest.raises(LinupdateException, match=error):
            action(names)

    module.config_controller.append_module.assert_not_called()
    module.config_controller.remove_module.assert_not_called()
