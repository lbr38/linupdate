"""Unit tests for the arguments of the reposerver module: configuration options, registration and order of the actions"""

import re
import shutil
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.controllers.args_exception import ArgsException
from src.controllers.module.reposerver import args as reposerver_args
from src.controllers.module.reposerver import config as reposerver_config
from src.controllers.setting import BooleanSetting

ROOT_DIR = Path(__file__).resolve().parents[2]
URL = 'https://repo.example.com'

# Configuration options, and a valid value for each of them: not the default one
VALUES = {
    'verify-ssl': 'false',
    'url': URL,
    'behind-nat': 'true',
    'public-ip': '203.0.113.5',
    'get-packages-conf-from-reposerver': 'false',
    'get-repos-from-reposerver': 'false',
    'remove-existing-repos': 'true',
    'source-repo-format': 'deb822',
    'agent-enable': 'true',
    'agent-listen-enable': 'false',
}


class Reposerver:
    """Run the arguments parser of the module on a copy of its default configuration file, with a mocked HTTP client"""
    def __init__(self, directory) -> None:
        config = reposerver_config.Config.__new__(reposerver_config.Config)
        config.config_file = str(directory / 'reposerver.yml')
        shutil.copy(str(ROOT_DIR / 'templates' / 'modules' / 'reposerver.template.yml'), config.config_file)

        config.http_request_controller = MagicMock()
        config.app_config_controller = MagicMock()
        config.app_config_controller.get_hostname.return_value = 'app.prod.local'

        # Done when the module is loaded
        config.check_conf()

        self.config = config

    def parse(self, *arguments) -> None:
        """Parse the arguments of a command, always followed by the exit of linupdate"""
        with pytest.raises(SystemExit):
            reposerver_args.Args().parse(list(arguments))

    def fail(self, error, *arguments) -> None:
        """Parse the arguments of a refused command: it must neither change the configuration nor send any request"""
        before = self.config.get_conf()

        with pytest.raises(ArgsException, match=error):
            reposerver_args.Args().parse(list(arguments))

        assert self.config.get_conf() == before
        assert not self.config.http_request_controller.method_calls


@pytest.fixture(name='reposerver')
def fixture_reposerver(tmp_path, monkeypatch) -> Reposerver:
    """Return the arguments parser working on a temporary configuration"""
    monkeypatch.delenv('LINUPDATE_API_KEY', raising=False)
    monkeypatch.setattr(reposerver_config, 'HttpRequest', MagicMock())
    reposerver = Reposerver(tmp_path)

    monkeypatch.setattr(reposerver_args, 'Config', lambda: reposerver.config)
    monkeypatch.setattr(reposerver_args, 'Status', MagicMock())
    monkeypatch.setattr(reposerver_args, 'Exit', lambda: MagicMock(clean_exit=MagicMock(side_effect=SystemExit)))

    return reposerver


def without_colors(text) -> str:
    """Return a text without its colors"""
    return re.sub(r'\x1b\[[0-9;]*m', '', text)


def record_actions(reposerver, monkeypatch) -> list:
    """Replace the actions of the module by mocks, return the list in which their name is recorded"""
    actions = []

    for name in ('set_verify_ssl', 'unregister', 'set_url', 'set_public_ip', 'register', 'set_agent_enable',
                 'get_profile_packages_conf', 'get_profile_repos'):
        monkeypatch.setattr(reposerver.config, name, MagicMock(side_effect=lambda *_args, name=name: actions.append(name)))

    return actions


# Configuration options

def test_values_are_complete(reposerver) -> None:
    """All the configuration options are tested below"""
    assert reposerver.config
    assert list(VALUES) == [setting.name for setting in reposerver_args.Args().get_settings()]


def test_all_options_in_one_command(reposerver) -> None:
    """All the configuration options passed in a command are changed"""
    reposerver.parse(*[argument for name, value in VALUES.items() for argument in ('--' + name, value)])

    assert reposerver.config.get_conf() == {
        'agent': {'enabled': True, 'listen': {'enabled': False}},
        'client': {
            'auth': {'id': '', 'token': ''},
            'get_packages_conf_from_reposerver': {'enabled': False},
            'get_repos_from_reposerver': {'enabled': False, 'remove_existing_repos': True, 'format': 'deb822'},
            'verify_ssl': False,
            'nat': {'enabled': True, 'public_ip': '203.0.113.5'},
        },
        'reposerver': {'url': URL},
    }


@pytest.mark.parametrize('name', list(VALUES))
def test_option_without_value_prints_it(reposerver, capsys, name) -> None:
    """An option passed without value prints the current one: it does not disable a boolean anymore"""
    reposerver.parse('--url', URL)
    before = reposerver.config.get_conf()
    capsys.readouterr()

    reposerver.parse('--' + name)
    first = capsys.readouterr().out
    assert reposerver.config.get_conf() == before
    assert first

    # The value printed is the configured one
    reposerver.parse('--' + name, URL + '/other' if name == 'url' else VALUES[name])
    capsys.readouterr()
    reposerver.parse('--' + name)
    assert capsys.readouterr().out != first


@pytest.mark.parametrize('name', list(VALUES))
def test_empty_value_changes_nothing(reposerver, capsys, name) -> None:
    """An empty value (e.g. an empty variable in a script) prints the current one with a warning, without changing anything"""
    reposerver.parse('--url', URL)
    reposerver.parse('--' + name, VALUES[name])
    before = reposerver.config.get_conf()
    capsys.readouterr()
    reposerver.parse('--' + name, '')

    assert reposerver.config.get_conf() == before
    assert 'Warning: the empty value of --' + name + ' is ignored' in capsys.readouterr().out


def test_booleans_are_strict(reposerver) -> None:
    """A boolean is true or false: another value is not taken for its opposite"""
    booleans = [setting.name for setting in reposerver_args.Args().get_settings() if isinstance(setting, BooleanSetting)]
    assert len(booleans) == 7

    for name in booleans:
        for value in ('yes', 'no', 'True', 'FALSE', '1', 'on'):
            reposerver.fail('--' + name + ' must be true or false, not "' + value + '"', '--' + name, value)


def test_reset_all_options(reposerver) -> None:
    """The values set by --reset are the ones of the default configuration file, the credentials are kept"""
    default = reposerver.config.get_conf()
    reposerver.parse(*[argument for name, value in VALUES.items() for argument in ('--' + name, value)])
    assert reposerver.config.get_conf() != default

    reposerver.config.set_id('host-id')
    reposerver.config.set_token('host-token')
    reposerver.parse('--reset', ','.join(VALUES))

    default['client']['auth'] = {'id': 'host-id', 'token': 'host-token'}
    assert reposerver.config.get_conf() == default


@pytest.mark.parametrize('arguments, expected', [
    (['--public-ip', 'auto'], ''),
    (['--reset', 'public-ip'], ''),
    (['--reset', 'public-ip', '--public-ip', '203.0.113.9'], '203.0.113.9'),
])
def test_reset_public_ip(reposerver, capsys, arguments, expected) -> None:
    """The public IP is retrieved automatically once reset"""
    reposerver.parse('--public-ip', '203.0.113.5')
    capsys.readouterr()
    reposerver.parse(*arguments)

    assert reposerver.config.get_public_ip() == expected
    assert 'Public IP set to ' + (expected or 'auto') in without_colors(capsys.readouterr().out)


@pytest.mark.parametrize('arguments, error', [
    (['--url', 'null'], 'reposerver URL must start with http'),
    (['--public-ip', '203.0.113'], 'invalid IP address 203.0.113'),
    (['--source-repo-format', 'standard'], 'source repo format must be set to "legacy" or "deb822"'),
    (['--reset', 'profile'], 'cannot reset unknown option profile .available: verify-ssl, url'),
    (['--reset'], 'requires the name of the options to reset'),
    (['--foo'], r"Unknown argument\(s\): \['--foo'\]"),
    (['foo'], r"Unknown argument\(s\): \['foo'\]"),
])
def test_invalid_value_changes_nothing(reposerver, arguments, error) -> None:
    """If a value is refused, the other options of the command are not applied either"""
    reposerver.fail(error, '--behind-nat', 'true', *arguments, '--unregister', '--agent-enable', 'true')


# Registration

@pytest.mark.parametrize('arguments, environment, api_key, ip', [
    (['--api-key', 'key', '--ip', '192.0.2.10'], None, 'key', '192.0.2.10'),
    (['--api-key', 'null'], None, 'null', None),
    ([], 'key-of-the-environment', 'key-of-the-environment', None),
    (['--api-key', 'key'], 'key-of-the-environment', 'key', None),
    (['--api-key', ''], 'key-of-the-environment', 'key-of-the-environment', None),
])
def test_register(reposerver, monkeypatch, arguments, environment, api_key, ip) -> None:
    """The API key can be passed in the environment, to keep it out of the list of processes. The IP is None when not specified"""
    if environment:
        monkeypatch.setenv('LINUPDATE_API_KEY', environment)

    register = MagicMock()
    monkeypatch.setattr(reposerver.config, 'register', register)
    reposerver.parse('--register', *arguments)

    register.assert_called_once_with(api_key, ip)


def test_configure_and_register(reposerver) -> None:
    """The host can be configured and registered in one command"""
    reposerver.config.http_request_controller.post_token.return_value = {'id': 'host-id', 'token': 'host-token'}
    reposerver.parse('--register', '--ip', '192.0.2.10', '--api-key', 'key', '--agent-enable', 'true', '--url', URL)

    assert reposerver.config.http_request_controller.post_token.call_args[0][0] == URL + '/api/v3/hosts'
    assert reposerver.config.get_conf()['client']['auth'] == {'id': 'host-id', 'token': 'host-token'}
    assert reposerver.config.get_agent_enable() is True


@pytest.mark.parametrize('arguments, error', [
    ([], 'you must specify an API key'),
    (['--api-key', ''], 'you must specify an API key'),
    (['--api-key', 'key', '--ip', '192.0.2'], 'invalid IP address 192.0.2'),
])
def test_refused_registration_changes_nothing(reposerver, arguments, error) -> None:
    """The arguments of the registration are checked before changing the URL and before unregistering"""
    reposerver.fail(error, '--url', URL, '--unregister', '--register', *arguments)


def test_actions_order(reposerver, monkeypatch) -> None:
    """The actions do not depend on the order of the arguments: the host is unregistered from the previous reposerver,
    registered to the new one, then the agent (that needs a registered host) is enabled"""
    actions = record_actions(reposerver, monkeypatch)
    reposerver.parse('--get-profile-repos', '--get-profile-packages-conf', '--agent-enable', 'true', '--register', '--api-key', 'key',
                     '--public-ip', '203.0.113.5', '--url', URL, '--unregister', '--verify-ssl', 'false')

    assert actions == ['set_verify_ssl', 'unregister', 'set_url', 'set_public_ip', 'register', 'set_agent_enable',
                       'get_profile_packages_conf', 'get_profile_repos']


@pytest.mark.parametrize('arguments, general, packages', [
    (['--send-general-info'], 1, 0),
    (['--send-packages-info'], 0, 1),
    (['--send-general-info', '--send-packages-info'], 1, 1),
    (['--send-all-info'], 1, 1),
    (['--send-all-info', '--send-general-info'], 1, 1),
])
def test_send_info(reposerver, monkeypatch, arguments, general, packages) -> None:
    """Each information asked is sent once"""
    status = MagicMock()
    monkeypatch.setattr(reposerver_args, 'Status', lambda: status)
    reposerver.parse(*arguments)

    assert (status.send_general_info.call_count, status.send_packages_info.call_count) == (general, packages)


# Help

@pytest.mark.parametrize('arguments', [[], ['--help'], ['-h', '--url', URL], ['--help', '--unregister']])
def test_help_changes_nothing(reposerver, capsys, arguments) -> None:
    """The help is printed without changing anything"""
    before = reposerver.config.get_conf()
    reposerver.parse(*arguments)

    assert 'Available options' in capsys.readouterr().out
    assert reposerver.config.get_conf() == before
    assert not reposerver.config.http_request_controller.method_calls


def test_help_is_complete(reposerver, capsys) -> None:
    """All the options are documented in the help"""
    source = (ROOT_DIR / 'src' / 'controllers' / 'module' / 'reposerver' / 'args.py').read_text(encoding='utf-8')
    options = re.findall(r'add_argument\("(--[a-z0-9-]+)"', source)
    reposerver.parse('--help')
    documented = re.findall(r'^ +(--[a-z0-9-]+)', without_colors(capsys.readouterr().out), re.MULTILINE)

    assert sorted(documented) == sorted(options)
