"""Unit tests for the main linupdate configuration (linupdate.yml and update.yml)."""

import shutil
from pathlib import Path

import pytest
import yaml

from src.controllers.app.config import Config
from src.controllers.system import System
from src.controllers.linupdate_exception import LinupdateException
TEMPLATES_DIR = Path(__file__).resolve().parents[2] / 'templates'


@pytest.fixture(name='app_config')
def fixture_app_config(tmp_path) -> Config:
    """Return a Config controller working on copies of the default configuration templates"""
    config = Config.__new__(Config)
    config.config_file = str(tmp_path / 'linupdate.yml')
    config.update_file = str(tmp_path / 'update.yml')
    shutil.copy(str(TEMPLATES_DIR / 'linupdate.template.yml'), config.config_file)
    shutil.copy(str(TEMPLATES_DIR / 'update.template.yml'), config.update_file)
    return config


def read_yaml(path) -> dict:
    """Return the content of a YAML file"""
    with open(path, encoding='utf-8') as file:
        return yaml.safe_load(file)


def edit_yaml(path, edit) -> None:
    """Apply edit() to the content of a YAML file"""
    content = read_yaml(path)
    edit(content)
    with open(path, 'w', encoding='utf-8') as file:
        yaml.safe_dump(content, file)


def test_templates_are_valid(app_config) -> None:
    """The default templates pass the configuration checks"""
    app_config.check_conf()

    assert app_config.get_profile() == 'host'
    assert app_config.get_environment() == 'prod'


def test_configuration_stays_split_in_two_files(app_config) -> None:
    """Writing the configuration keeps main/modules and update/post_update in their own file"""
    app_config.set_profile('web-servers')

    assert set(read_yaml(app_config.config_file)) == {'main', 'modules'}
    assert set(read_yaml(app_config.update_file)) == {'update', 'post_update'}
    assert app_config.get_profile() == 'web-servers'


@pytest.fixture(name='module_file')
def fixture_module_file(app_config, tmp_path, monkeypatch) -> Path:
    """Enable the reposerver module, with a temporary configuration file"""
    module_file = tmp_path / 'modules' / 'reposerver.yml'
    module_file.parent.mkdir()
    shutil.copy(str(TEMPLATES_DIR / 'modules' / 'reposerver.template.yml'), str(module_file))
    app_config.append_module('reposerver')

    def open_temporary(path, encoding):
        return open(path.replace('/etc/linupdate', str(tmp_path)), encoding=encoding)  # pylint: disable=consider-using-with

    monkeypatch.setattr('src.controllers.app.config.open', open_temporary, raising=False)
    return module_file


@pytest.mark.parametrize('token, printed', [('host-token', '********'), ('', '')], ids=['registered', 'not registered'])
def test_show_config_masks_the_token(app_config, module_file, capsys, token, printed) -> None:
    """The token of the reposerver is masked, unless there is none, and the other settings are printed"""
    edit_yaml(module_file, lambda content: content['client']['auth'].update(id='host-id', token=token))
    configuration = read_yaml(module_file)

    app_config.show_config()

    output = capsys.readouterr().out
    assert 'host-token' not in output
    assert read_yaml(module_file) == configuration

    configuration['client']['auth']['token'] = printed
    assert yaml.safe_load(output[output.index('agent:'):]) == configuration


def test_show_config_with_an_empty_module_file(app_config, module_file, capsys) -> None:
    """An empty module configuration file does not prevent from printing the configuration"""
    module_file.write_text('', encoding='utf-8')

    app_config.show_config()

    assert 'Module reposerver configuration' in capsys.readouterr().out


def test_set_exclusion_appends_without_duplicates(app_config) -> None:
    """Exclusions are appended once, 'None' clears them"""
    app_config.set_exclusion('kernel.*,nginx')
    app_config.set_exclusion('nginx,mysql.*')
    assert app_config.get_exclusion() == ['kernel.*', 'nginx', 'mysql.*']

    app_config.set_exclusion('None')
    assert app_config.get_exclusion() == []


def test_set_major_exclusion(app_config) -> None:
    """Exclusions on major update are appended once, 'None' clears them"""
    app_config.set_major_exclusion('nginx,mysql.*')
    app_config.set_major_exclusion('nginx')
    assert app_config.get_major_exclusion() == ['nginx', 'mysql.*']

    app_config.set_major_exclusion('None')
    assert app_config.get_major_exclusion() == []


def test_set_mail_recipient(app_config) -> None:
    """Recipients are appended once, 'None' clears them"""
    app_config.set_mail_recipient('a@example.com,b@example.com')
    app_config.set_mail_recipient('b@example.com')
    assert app_config.get_mail_recipient() == ['a@example.com', 'b@example.com']

    app_config.set_mail_recipient('None')
    assert app_config.get_mail_recipient() == []


@pytest.mark.parametrize('setter, getter', [
    ('set_mail_recipient', 'get_mail_recipient'),
    ('set_exclusion', 'get_exclusion'),
    ('set_major_exclusion', 'get_major_exclusion'),
    ('set_service_to_reload', 'get_service_to_reload'),
    ('set_service_to_restart', 'get_service_to_restart'),
])
def test_replace_a_list(app_config, setter, getter) -> None:
    """The items passed replace the list, without the spaces around them, the empty ones and the duplicates"""
    getattr(app_config, setter)('a,b')

    getattr(app_config, setter)(' b, c ,,b', replace=True)
    assert getattr(app_config, getter)() == ['b', 'c']

    getattr(app_config, setter)('', replace=True)
    assert getattr(app_config, getter)() == []


def test_add_to_a_null_list(app_config) -> None:
    """A list without value in the configuration file (null) is an empty one"""
    edit_yaml(app_config.update_file, lambda content: content['update']['packages']['exclude'].update(always=None))
    app_config.set_exclusion('nginx')

    assert app_config.get_exclusion() == ['nginx']


@pytest.mark.parametrize('port, error', [
    ('smtp', 'port must be an integer'),
    (None, 'port must be an integer'),
    ('0', 'port must be between 1 and 65535'),
    (65536, 'port must be between 1 and 65535'),
])
def test_set_mail_smtp_port_rejects_invalid_values(app_config, port, error) -> None:
    """An invalid port is rejected and the configuration is left untouched"""
    with pytest.raises(LinupdateException, match=error):
        app_config.set_mail_smtp_port(port)

    assert app_config.get_mail_smtp_port() == 25


def test_set_log_retention_days(app_config) -> None:
    """A valid retention period is stored as an integer"""
    app_config.set_log_retention_days('30')

    assert app_config.get_log_retention_days() == 30
    assert read_yaml(app_config.config_file)['main']['log_retention_days'] == 30


@pytest.mark.parametrize('days, error', [
    ('abc', 'must be an integer'),
    ('-1', 'must be >= 0'),
])
def test_set_log_retention_days_rejects_invalid_values(app_config, days, error) -> None:
    """An invalid retention period is rejected and the configuration is left untouched"""
    with pytest.raises(LinupdateException, match=error):
        app_config.set_log_retention_days(days)

    assert app_config.get_log_retention_days() == 180


def test_check_conf_adds_missing_defaults(app_config) -> None:
    """Optional keys missing from an old configuration file are added with their default value"""
    def remove_optional_keys(content) -> None:
        del content['main']['mail']['smtp_host']
        del content['main']['mail']['smtp_port']
        del content['main']['log_retention_days']
        del content['main']['hostname']

    edit_yaml(app_config.config_file, remove_optional_keys)

    app_config.check_conf()

    main = read_yaml(app_config.config_file)['main']
    assert main['mail']['smtp_host'] == 'localhost'
    assert main['mail']['smtp_port'] == 25
    assert main['log_retention_days'] == 180
    assert main['hostname'] == ''


@pytest.mark.parametrize('key', ['profile', 'environment'])
@pytest.mark.parametrize('value', [None, ''])
def test_check_conf_rejects_empty_profile_or_environment(app_config, key, value) -> None:
    """An empty profile or environment (no value or empty string) is a fatal configuration error"""
    def empty_key(content) -> None:
        content['main'][key] = value

    edit_yaml(app_config.config_file, empty_key)

    with pytest.raises(LinupdateException, match='main.' + key + ' key is empty'):
        app_config.check_conf()


def test_check_conf_rejects_missing_update_file(app_config, tmp_path) -> None:
    """A missing update.yml is a fatal configuration error"""
    app_config.update_file = str(tmp_path / 'missing.yml')

    with pytest.raises(LinupdateException, match='is missing'):
        app_config.check_conf()


@pytest.mark.parametrize('configured', ['', None])
def test_hostname_auto_detected_by_default(app_config, monkeypatch, configured) -> None:
    """Without main.hostname (empty or null), the hostname is the detected FQDN"""
    edit_yaml(app_config.config_file, lambda content: content['main'].update(hostname=configured))
    monkeypatch.setattr(System, 'get_fqdn', lambda self: 'detected.example.com')

    app_config.check_conf()

    assert app_config.get_hostname() == 'detected.example.com'


def test_set_hostname_overrides_detection(app_config, monkeypatch) -> None:
    """main.hostname replaces the detected FQDN, 'None' restores the detection"""
    monkeypatch.setattr(System, 'get_fqdn', lambda self: 'detected.example.com')

    app_config.set_hostname('app.prod.local')
    assert app_config.get_hostname() == 'app.prod.local'
    assert read_yaml(app_config.config_file)['main']['hostname'] == 'app.prod.local'

    app_config.set_hostname('None')
    assert app_config.get_hostname() == 'detected.example.com'
    assert read_yaml(app_config.config_file)['main']['hostname'] == ''


@pytest.mark.parametrize('hostname', ['app', 'app.prod.local', 'app-1.prod_2.local', 'a' * 63 + '.local'])
def test_valid_hostnames(app_config, hostname) -> None:
    """Hostnames and FQDNs are accepted"""
    assert app_config.is_valid_hostname(hostname)


@pytest.mark.parametrize('hostname', ['app/../x', 'app prod', '-app', 'app-', 'app..local', '.app', 'app.', 'a' * 64,
                                      ('a' * 63 + '.') * 4 + 'local', 123])
def test_set_hostname_rejects_invalid_values(app_config, hostname) -> None:
    """An invalid hostname is refused and the configuration is left unchanged"""
    with pytest.raises(LinupdateException):
        app_config.set_hostname(hostname)

    assert read_yaml(app_config.config_file)['main']['hostname'] == ''


def test_check_conf_rejects_invalid_hostname(app_config) -> None:
    """An invalid main.hostname in the configuration file is reported"""
    edit_yaml(app_config.config_file, lambda content: content['main'].update(hostname='app/prod'))

    with pytest.raises(LinupdateException, match='main.hostname'):
        app_config.check_conf()
