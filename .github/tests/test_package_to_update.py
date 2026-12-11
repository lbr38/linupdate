"""Unit tests for the preparation of a list of specific packages to update (--update parameter, reposerver request)."""

from unittest.mock import MagicMock

import pytest

from src.controllers.package.package import Package


def get_controller(installed=True, current='1.0.0-1', available='1.0.1-1') -> Package:
    """Return a Package controller with a mocked package manager"""
    controller = Package.__new__(Package)
    controller.my_package_manager_controller = MagicMock()
    controller.my_package_manager_controller.is_installed.return_value = installed
    controller.my_package_manager_controller.get_current_version.return_value = current
    controller.my_package_manager_controller.get_available_version.return_value = available
    controller.my_package_manager_controller.get_source_repository.return_value = 'http://archive.example.org/debian'

    return controller


def test_name_only_uses_available_version() -> None:
    """Without a target version, the package is updated to the available version"""
    controller = get_controller()

    result = controller.get_package_to_update({'name': 'nginx'}, {'nginx'})

    assert result == {
        'name': 'nginx',
        'current_version': '1.0.0-1',
        'target_version': '1.0.1-1',
        'repository': 'http://archive.example.org/debian',
        'security': True,
        'install': True,
        'install_decision_message': ''
    }
    controller.my_package_manager_controller.get_source_repository.assert_called_once_with('nginx', '1.0.1-1')


def test_target_version_is_used() -> None:
    """A target version given with the package (name=version in a reposerver request) is used, not the available one"""
    controller = get_controller(available='1.0.2-1')

    result = controller.get_package_to_update({'name': 'nginx', 'target_version': '1:1.0.1-1+deb12u1'}, set())

    assert result['install']
    assert result['current_version'] == '1.0.0-1'
    assert result['target_version'] == '1:1.0.1-1+deb12u1'
    controller.my_package_manager_controller.get_available_version.assert_not_called()
    controller.my_package_manager_controller.get_source_repository.assert_called_once_with('nginx', '1:1.0.1-1+deb12u1')


def test_rpm_target_version_is_used() -> None:
    """An rpm version with its release and architecture is allowed"""
    controller = get_controller(current='1.20.1-14.el9.x86_64')

    result = controller.get_package_to_update({'name': 'nginx', 'target_version': '1.20.1-16.el9_4.1.x86_64'}, set())

    assert result['install']
    assert result['target_version'] == '1.20.1-16.el9_4.1.x86_64'


def test_empty_target_version_uses_available_version() -> None:
    """An empty target version ('name=' in a reposerver request) falls back to the available version"""
    controller = get_controller()

    result = controller.get_package_to_update({'name': 'nginx', 'target_version': ''}, set())

    assert result['target_version'] == '1.0.1-1'


@pytest.mark.parametrize('version', ['1.0; id', '$(id)', '1.0 -o foo', '-1.0', '1.0\n', '`id`', "1.0'", 1])
def test_invalid_target_version_is_not_installed(version) -> None:
    """A target version with characters that a deb or rpm version cannot hold is never passed to the package manager"""
    controller = get_controller()

    result = controller.get_package_to_update({'name': 'nginx', 'target_version': version}, set())

    assert not result['install']
    assert result['target_version'] == '-'
    assert result['install_decision_message'] == '✕ Invalid target version'
    controller.my_package_manager_controller.get_source_repository.assert_not_called()


@pytest.mark.parametrize('name', ['NetworkManager', 'libstdc++', 'perl-Text-Tabs+Wrap', 'python3.11', 'libc6:i386', 'java-17-openjdk_x'])
def test_valid_package_name(name) -> None:
    """Names of deb and rpm packages are allowed"""
    controller = get_controller()

    result = controller.get_package_to_update({'name': name}, set())

    assert result['install']
    assert result['name'] == name


@pytest.mark.parametrize('name', ['wget; id', 'wget$(id)', '`id`', '--pipe=id', '-q', 'wget id', "wget'", 'wget\n', '', 1, None])
def test_invalid_package_name_is_not_installed(name) -> None:
    """A package name with characters that a deb or rpm package name cannot hold, or that would be taken as an option, is
    never passed to the package manager"""
    controller = get_controller()

    result = controller.get_package_to_update({'name': name}, set())

    assert not result['install']
    assert result['name'] == '-'
    assert result['install_decision_message'] == '✕ Invalid package name'
    controller.my_package_manager_controller.is_installed.assert_not_called()
    controller.my_package_manager_controller.get_current_version.assert_not_called()
    controller.my_package_manager_controller.get_available_version.assert_not_called()


def test_current_version_given_is_ignored() -> None:
    """The current version is always read on the system"""
    controller = get_controller()

    result = controller.get_package_to_update({'name': 'nginx', 'current_version': '0.1', 'target_version': '1.0.1-1'}, set())

    assert result['current_version'] == '1.0.0-1'


def test_not_installed() -> None:
    """A package that is not installed is listed as not to install"""
    controller = get_controller(installed=False)

    result = controller.get_package_to_update({'name': 'nginx', 'target_version': '1.0.1-1'}, set())

    assert not result['install']
    assert result['install_decision_message'] == '✕ Package is not installed'


@pytest.mark.parametrize('package, current, available', [
    ({'name': 'nginx'}, '1.0.0-1', '1.0.0-1'),
    ({'name': 'nginx', 'target_version': '1.0.0-1'}, '1.0.0-1', '1.0.1-1'),
    ({'name': 'nginx'}, '1.0.0-1', ''),
    ({'name': 'nginx'}, '', '1.0.1-1'),
])
def test_nothing_to_update(package, current, available) -> None:
    """Nothing to update when the target version is the current one, or a version cannot be found"""
    controller = get_controller(current=current, available=available)

    assert controller.get_package_to_update(package, set()) is None
