"""Unit tests for the reposerver module configuration."""

import shutil
from pathlib import Path
from unittest.mock import MagicMock, call

import pytest
import yaml

from src.controllers.linupdate_exception import LinupdateException
from src.controllers.module.reposerver.config import Config

TEMPLATE = Path(__file__).resolve().parents[2] / 'templates' / 'modules' / 'reposerver.template.yml'


@pytest.fixture(name='reposerver_config')
def fixture_reposerver_config(tmp_path) -> Config:
    """Return a registered reposerver Config controller working on a copy of the template, with a mocked HTTP client"""
    config = Config.__new__(Config)
    config.config_file = str(tmp_path / 'reposerver.yml')
    shutil.copy(str(TEMPLATE), config.config_file)
    config.http_request_controller = MagicMock()
    config.app_config_controller = MagicMock()
    config.app_config_controller.get_hostname.return_value = 'app.prod.local'

    config.set_url('https://repo.example.com/')
    config.set_id('host-id')
    config.set_token('host-token')

    return config


@pytest.fixture(name='new_config_file')
def fixture_new_config_file(tmp_path, monkeypatch) -> Path:
    """Return the path of the configuration file, not created yet, that a new Config controller uses"""
    config_file = tmp_path / 'reposerver.yml'
    monkeypatch.setattr(Config, 'CONFIG_FILE', str(config_file))

    for name in ('System', 'appConfig', 'Package'):
        monkeypatch.setattr('src.controllers.module.reposerver.config.' + name, MagicMock())

    # The template is installed in /opt/linupdate by the packages, use the one of the repository
    copy2 = shutil.copy2

    def copy_template(source, destination) -> None:
        assert source == '/opt/linupdate/templates/modules/reposerver.template.yml'
        copy2(str(TEMPLATE), destination)

    monkeypatch.setattr('src.controllers.module.reposerver.config.shutil.copy2', copy_template)

    return config_file


def read_auth(config) -> dict:
    """Return the auth section of the configuration file"""
    with open(config.config_file, encoding='utf-8') as file:
        return yaml.safe_load(file)['client']['auth']


@pytest.mark.parametrize('empty_file', [False, True])
def test_configuration_file_is_generated(new_config_file, empty_file) -> None:
    """The module can be configured even if it has never been enabled: its default configuration file is generated"""
    if empty_file:
        new_config_file.touch()

    config = Config()

    assert new_config_file.read_text(encoding='utf-8') == TEMPLATE.read_text(encoding='utf-8')

    config.set_url('https://repo.example.com')
    assert config.get_url() == 'https://repo.example.com'


def test_existing_configuration_file_is_kept(new_config_file) -> None:
    """An existing configuration file is not replaced by the default one"""
    Config().set_url('https://repo.example.com')
    content = new_config_file.read_text(encoding='utf-8')

    assert Config().get_url() == 'https://repo.example.com'
    assert new_config_file.read_text(encoding='utf-8') == content


def test_set_url_removes_final_slash(reposerver_config) -> None:
    """The final slash of the reposerver URL is removed"""
    assert reposerver_config.get_url() == 'https://repo.example.com'


def test_set_url_rejects_other_schemes(reposerver_config) -> None:
    """Only http:// and https:// URLs are accepted"""
    with pytest.raises(LinupdateException, match='must start with http'):
        reposerver_config.set_url('ftp://repo.example.com')

    assert reposerver_config.get_url() == 'https://repo.example.com'


def test_set_verify_ssl_applies_to_the_next_requests(reposerver_config, monkeypatch) -> None:
    """The HTTP client follows the new setting: the host can be registered in the same command"""
    client = MagicMock()
    monkeypatch.setattr('src.controllers.module.reposerver.config.HttpRequest', client)

    reposerver_config.set_verify_ssl(False)

    client.assert_called_once_with(False)
    assert reposerver_config.http_request_controller is client.return_value
    assert reposerver_config.get_verify_ssl() is False


def test_unregister_forgets_credentials(reposerver_config) -> None:
    """Once unregistered, the id and token (not valid anymore) are removed from the configuration"""
    reposerver_config.unregister()

    reposerver_config.http_request_controller.delete.assert_called_once_with(
        'https://repo.example.com/api/v3/hosts/me', 'host-id', 'host-token')
    assert read_auth(reposerver_config) == {'id': '', 'token': ''}


def test_failed_unregister_keeps_credentials(reposerver_config) -> None:
    """If the reposerver could not unregister the host, the credentials are kept, the error of the reposerver is shown"""
    reposerver_config.http_request_controller.delete.side_effect = LinupdateException('Hosts management is disabled')

    with pytest.raises(LinupdateException, match='Unregistering failed: Hosts management is disabled'):
        reposerver_config.unregister()

    assert read_auth(reposerver_config) == {'id': 'host-id', 'token': 'host-token'}


def test_register_sets_credentials(reposerver_config) -> None:
    """The host registers with an API key (API v3), the id and token returned are saved in the configuration"""
    reposerver_config.set_id('')
    reposerver_config.set_token('')
    reposerver_config.http_request_controller.post_token.return_value = {'id': 'new-id', 'token': 'new-token'}

    reposerver_config.register('api-key', '192.0.2.10')

    url, api_key, data = reposerver_config.http_request_controller.post_token.call_args[0]
    assert (url, api_key, data['ip']) == ('https://repo.example.com/api/v3/hosts', 'api-key', '192.0.2.10')
    assert data['hostname'] == 'app.prod.local'
    assert read_auth(reposerver_config) == {'id': 'new-id', 'token': 'new-token'}


def test_register_without_api_key(reposerver_config) -> None:
    """An API key is required to register, no request is sent without it"""
    with pytest.raises(LinupdateException, match='you must specify an API key'):
        reposerver_config.register(None, '192.0.2.10')

    reposerver_config.http_request_controller.post_token.assert_not_called()


def test_register_without_ip(reposerver_config, monkeypatch) -> None:
    """Without IP specified, the public IP of the host is used"""
    monkeypatch.setattr(reposerver_config, 'retrieve_public_ip', lambda: '203.0.113.5')
    reposerver_config.http_request_controller.post_token.return_value = {'id': 'new-id', 'token': 'new-token'}

    reposerver_config.register('api-key', None)

    assert reposerver_config.http_request_controller.post_token.call_args[0][2]['ip'] == '203.0.113.5'


def test_profile_packages_configuration(reposerver_config) -> None:
    """The profile configuration (API v3: one object, lowercase keys) replaces the local exclusions and services in a
    single write (never empty meanwhile), an empty value leaves none, a null value keeps the local one"""
    reposerver_config.app_config_controller = MagicMock()
    reposerver_config.app_config_controller.get_profile.return_value = 'web servers'
    reposerver_config.http_request_controller.get.return_value = {
        'name': 'web servers', 'package_exclude': 'kernel*,nginx', 'package_exclude_major': '', 'service_reload': None,
        'service_restart': 'nginx', 'notes': None
    }

    reposerver_config.get_profile_packages_conf()

    reposerver_config.http_request_controller.get.assert_called_once_with(
        'https://repo.example.com/api/v3/profiles/web%20servers', 'host-id', 'host-token', 2)
    app_config = reposerver_config.app_config_controller
    assert app_config.set_exclusion.call_args_list == [call('kernel*,nginx', replace=True)]
    assert app_config.set_major_exclusion.call_args_list == [call('', replace=True)]
    app_config.set_service_to_reload.assert_not_called()
    assert app_config.set_service_to_restart.call_args_list == [call('nginx', replace=True)]


def test_profile_repositories_url(reposerver_config) -> None:
    """The repositories of the profile are retrieved from the API v3"""
    reposerver_config.app_config_controller = MagicMock()
    reposerver_config.app_config_controller.get_profile.return_value = 'web servers'
    reposerver_config.app_config_controller.get_environment.return_value = 'prod'
    reposerver_config.http_request_controller.get.return_value = {'repos': [], 'reposerver': {}}

    reposerver_config.get_profile_repos()

    reposerver_config.http_request_controller.get.assert_called_once_with(
        'https://repo.example.com/api/v3/profiles/web%20servers/repositories', 'host-id', 'host-token', 2)


@pytest.mark.parametrize('repo_format', ['legacy', 'deb822'])
def test_set_source_repo_format(reposerver_config, repo_format) -> None:
    """legacy and deb822 formats are accepted"""
    reposerver_config.set_source_repo_format(repo_format)

    assert reposerver_config.get_source_repo_format() == repo_format


def test_set_source_repo_format_rejects_unknown_format(reposerver_config) -> None:
    """Unknown formats are rejected"""
    with pytest.raises(LinupdateException, match='source repo format must be set'):
        reposerver_config.set_source_repo_format('foo')
