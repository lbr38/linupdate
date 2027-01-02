"""Unit tests for the command line arguments: configuration options, options that can be combined and update options"""

import configparser
import re
import shutil
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from src.controllers import args as main_args
from src.controllers.app.config import Config
from src.controllers.app.service import Service
from src.controllers.args_exception import ArgsException
from src.controllers.linupdate_exception import LinupdateException
from src.controllers.module.module import Module
from src.controllers.setting import BooleanSetting, ListSetting
from src.controllers.system import System

ROOT_DIR = Path(__file__).resolve().parents[2]
TEMPLATES_DIR = ROOT_DIR / 'templates'

# Configuration options, and a valid value for each of them
SETTINGS = main_args.Args.get_settings(MagicMock())
VALUES = {
    'profile': 'web',
    'env': 'dev',
    'mail-enable': 'true',
    'mail-recipient': 'a@example.com,b@example.com',
    'mail-smtp-host': 'smtp.example.com',
    'mail-smtp-port': '587',
    'log-retention-days': '30',
    'hostname': 'app.prod.local',
    'exit-on-package-update-error': 'false',
    'exclude': 'nginx,php.*',
    'exclude-major': 'mysql.*',
    'service-reload': 'nginx',
    'service-restart': 'php-fpm,mysql',
    'cpu-priority': 'low',
    'memory-limit': '512M',
    'oom-score': '-500',
}
LISTS = [setting.name for setting in SETTINGS if isinstance(setting, ListSetting)]
BOOLEANS = [setting.name for setting in SETTINGS if isinstance(setting, BooleanSetting)]


class Linupdate:
    """Run the arguments parser on copies of the default configuration files"""
    def __init__(self, directory, monkeypatch) -> None:
        self.monkeypatch = monkeypatch
        self.module = None  # Module controller
        self.unit_file = directory / 'linupdate.service'
        self.config = Config.__new__(Config)
        self.config.config_file = str(directory / 'linupdate.yml')
        self.config.update_file = str(directory / 'update.yml')

        shutil.copy(str(TEMPLATES_DIR / 'linupdate.template.yml'), self.config.config_file)
        shutil.copy(str(TEMPLATES_DIR / 'update.template.yml'), self.config.update_file)
        shutil.copy(str(TEMPLATES_DIR / 'linupdate.systemd.template'), str(self.unit_file))

    def parse(self, *arguments) -> None:
        """Parse the arguments of a command that goes on with an update"""
        self.monkeypatch.setattr(sys, 'argv', ['linupdate'] + list(arguments))
        main_args.Args().parse()

    def configure(self, *arguments) -> None:
        """Parse the arguments of a command that exits without updating anything"""
        with pytest.raises(SystemExit):
            self.parse(*arguments)

    def fail(self, error, *arguments) -> None:
        """Parse the arguments of a refused command: it must not change the configuration"""
        before = self.state()

        with pytest.raises(ArgsException, match=error):
            self.parse(*arguments)

        assert self.state() == before
        self.module.enable.assert_not_called()
        self.module.disable.assert_not_called()
        self.module.configure.assert_not_called()

    def state(self) -> tuple:
        """Return the content of the configuration files and of the systemd unit"""
        unit = configparser.ConfigParser(interpolation=None)
        unit.read(str(self.unit_file))

        return self.config.get_conf(), dict(unit['Service'])


@pytest.fixture(name='linupdate')
def fixture_linupdate(tmp_path, monkeypatch) -> Linupdate:
    """Return the arguments parser working on a temporary configuration, 'reposerver' is the only module available"""
    linupdate = Linupdate(tmp_path, monkeypatch)

    module = MagicMock()
    module.exists.side_effect = lambda name: name == 'reposerver'
    module.get_names.side_effect = lambda names: Module.get_names(module, names)
    linupdate.module = module

    monkeypatch.setattr(main_args, 'App', MagicMock())
    monkeypatch.setattr(main_args, 'Config', lambda: linupdate.config)
    monkeypatch.setattr(main_args, 'Module', lambda: module)
    monkeypatch.setattr(main_args, 'Exit', lambda: MagicMock(clean_exit=MagicMock(side_effect=SystemExit)))
    monkeypatch.setattr(System, 'get_fqdn', lambda self: 'detected.example.com')

    # The constructor of the service handles the signals of the process
    monkeypatch.setattr(Service, '__init__', lambda self: None)
    monkeypatch.setattr(Service, 'systemd_unit_file', str(linupdate.unit_file), raising=False)
    monkeypatch.setattr(Service, 'reload_system_unit', lambda self: None)

    return linupdate


def without_colors(text) -> str:
    """Return a text without its colors"""
    return re.sub(r'\x1b\[[0-9;]*m', '', text)


# Configuration options: change, print and reset their value

def test_values_are_complete() -> None:
    """All the configuration options are tested below"""
    assert list(VALUES) == [setting.name for setting in SETTINGS]


@pytest.mark.parametrize('option, getter, expected', [
    ('--profile', 'get_profile', 'null'),
    ('--env', 'get_environment', 'null'),
    ('--mail-recipient', 'get_mail_recipient', ['null']),
    ('--mail-smtp-host', 'get_mail_smtp_host', 'null'),
    ('--hostname', 'get_hostname', 'null'),
    ('--exclude', 'get_exclusion', ['null']),
    ('--exclude-major', 'get_major_exclusion', ['null']),
    ('--service-reload', 'get_service_to_reload', ['null']),
    ('--service-restart', 'get_service_to_restart', ['null']),
])
def test_null_is_a_value(linupdate, option, getter, expected) -> None:
    """The value 'null' is set as any other one and linupdate exits, it does not go on with the packages update"""
    linupdate.configure(option, 'null')

    assert getattr(linupdate.config, getter)() == expected


def test_all_options_in_one_command(linupdate, capsys) -> None:
    """All the configuration options passed in a command are changed"""
    linupdate.configure(*[argument for name, value in VALUES.items() for argument in ('--' + name, value)])

    configuration, unit = linupdate.state()
    assert configuration == {
        'main': {
            'profile': 'web',
            'environment': 'dev',
            'mail': {'enabled': True, 'recipient': ['a@example.com', 'b@example.com'], 'smtp_host': 'smtp.example.com', 'smtp_port': 587},
            'log_retention_days': 30,
            'hostname': 'app.prod.local',
        },
        'modules': {'enabled': []},
        'update': {'exit_on_package_update_error': False, 'packages': {'exclude': {'always': ['nginx', 'php.*'], 'on_major_update': ['mysql.*']}}},
        'post_update': {'services': {'reload': ['nginx'], 'restart': ['php-fpm', 'mysql']}},
    }
    assert (unit['cpuquota'], unit['cpuweight'], unit['memorymax'], unit['oomscoreadjust']) == ('50%', '50', '512M', '-500')

    output = without_colors(capsys.readouterr().out)
    assert 'Switching from profile host to web\n' in output
    assert 'Switching from environment prod to dev\n' in output
    assert 'Mail sending is now enabled\n' in output
    assert 'Exit on package update error disabled\n' in output


@pytest.mark.parametrize('name', list(VALUES))
def test_option_without_value_prints_it(linupdate, capsys, name) -> None:
    """An option passed without value prints the current one, without changing anything"""
    before = linupdate.state()
    linupdate.configure('--' + name)
    default = capsys.readouterr().out

    assert linupdate.state() == before
    assert default

    # The value printed is the configured one
    linupdate.configure('--' + name, VALUES[name])
    capsys.readouterr()
    linupdate.configure('--' + name)
    assert capsys.readouterr().out != default


@pytest.mark.parametrize('value', ['', ' ', ',', ' , '])
@pytest.mark.parametrize('name', list(VALUES))
def test_empty_value_changes_nothing(linupdate, capsys, name, value) -> None:
    """An empty value (e.g. an empty variable in a script) prints the current one with a warning, without changing anything"""
    linupdate.configure('--' + name, VALUES[name])
    before = linupdate.state()
    capsys.readouterr()

    linupdate.configure('--' + name)
    current = capsys.readouterr().out
    linupdate.configure('--' + name, value)
    output = capsys.readouterr().out

    assert linupdate.state() == before
    assert 'Warning: the empty value of --' + name + ' is ignored' in output
    assert output.endswith(current)


@pytest.mark.parametrize('value', ['yes', 'no', 'True', 'FALSE', '1', 'on', 'enabled', 'None'])
@pytest.mark.parametrize('name', BOOLEANS)
def test_booleans_are_strict(linupdate, name, value) -> None:
    """A boolean is true or false: another value is not taken for its opposite"""
    linupdate.fail('--' + name + ' must be true or false, not "' + value + '"', '--' + name, value)


@pytest.mark.parametrize('name', LISTS)
def test_values_are_added_to_a_list(linupdate, name) -> None:
    """The values are added to the list, without the spaces around them, the empty ones and the duplicates"""
    getter = next(setting.getter.__name__ for setting in main_args.Args.get_settings(linupdate.config) if setting.name == name)

    linupdate.configure('--' + name, 'nginx, php ,,nginx,')
    assert getattr(linupdate.config, getter)() == ['nginx', 'php']

    linupdate.configure('--' + name, 'php,mysql.*')
    assert getattr(linupdate.config, getter)() == ['nginx', 'php', 'mysql.*']

    # Former syntax to clear a list
    linupdate.configure('--' + name, 'None')
    assert getattr(linupdate.config, getter)() == []


@pytest.mark.parametrize('arguments, expected', [
    (['--exclude', 'nginx', '--exclude', 'php,nginx'], ['base', 'nginx', 'php']),
    (['--exclude', 'nginx', '--exclude'], ['base', 'nginx']),
    (['--exclude', '--exclude', '', '--exclude', 'nginx'], ['base', 'nginx']),
    (['--exclude', 'nginx', '--reset', 'env', '--reset', 'exclude', '--exclude', 'php'], ['nginx', 'php']),
    (['--exclude', 'nginx', '--exclude', 'None', '--exclude', 'php'], ['php']),
    (['--exclude', 'None,php'], ['php']),
])
def test_repeated_list(linupdate, arguments, expected) -> None:
    """The values of a list passed several times are all taken into account, as if they were passed in several commands"""
    linupdate.configure('--exclude', 'base')
    linupdate.configure(*arguments)

    assert linupdate.config.get_exclusion() == expected


def test_repeated_option(linupdate) -> None:
    """The last value is kept for the other options: a script can pass its default value first"""
    linupdate.configure('--profile', 'web', '--mail-enable', 'true', '--profile', 'db', '-p', 'app')

    assert linupdate.config.get_profile() == 'app'
    assert linupdate.config.get_mail_enabled() is True


def test_reset_all_options(linupdate) -> None:
    """The values set by --reset are the ones of the default configuration files"""
    default = linupdate.state()
    linupdate.configure(*[argument for name, value in VALUES.items() for argument in ('--' + name, value)])
    assert linupdate.state() != default

    linupdate.configure('--reset', ','.join(VALUES))
    assert linupdate.state() == default


@pytest.mark.parametrize('name', list(VALUES))
def test_reset_one_option(linupdate, capsys, name) -> None:
    """--reset only changes the options passed, and prints their new value"""
    default = linupdate.state()
    linupdate.configure('--profile', 'other', '--exclude', 'other', '--oom-score', '100')
    linupdate.configure('--reset', 'profile,exclude,oom-score')
    linupdate.configure('--' + name, VALUES[name])
    capsys.readouterr()

    linupdate.configure('--reset', name)
    assert linupdate.state() == default
    assert capsys.readouterr().out


def test_reset_keeps_the_other_options(linupdate) -> None:
    """--reset does not change the options that are not passed"""
    linupdate.configure('--profile', 'web', '--env', 'dev', '--exclude', 'nginx')
    linupdate.configure('--reset', ' env , exclude ')

    assert linupdate.config.get_profile() == 'web'
    assert linupdate.config.get_environment() == 'prod'
    assert linupdate.config.get_exclusion() == []


@pytest.mark.parametrize('name', LISTS)
def test_reset_and_set_replaces_a_list(linupdate, monkeypatch, name) -> None:
    """A list is replaced in a single write: an update started meanwhile by the agent cannot read an empty list"""
    getter = next(setting.getter.__name__ for setting in main_args.Args.get_settings(linupdate.config) if setting.name == name)
    linupdate.configure('--' + name, 'nginx,php')

    write_conf = MagicMock(side_effect=linupdate.config.write_conf)
    monkeypatch.setattr(linupdate.config, 'write_conf', write_conf)
    linupdate.configure('--reset', name, '--' + name, 'php,mysql')

    assert getattr(linupdate.config, getter)() == ['php', 'mysql']
    write_conf.assert_called_once()


def test_reset_and_empty_value_clears_a_list(linupdate, capsys) -> None:
    """In a script, --reset exclude --exclude "$LIST" also works with an empty list"""
    linupdate.configure('--exclude', 'nginx')
    capsys.readouterr()
    linupdate.configure('--reset', 'exclude', '--exclude', '')

    assert linupdate.config.get_exclusion() == []
    assert 'Warning' not in capsys.readouterr().out


@pytest.mark.parametrize('arguments, error', [
    (['--reset'], 'requires the name of the options to reset'),
    (['--reset', ''], 'requires the name of the options to reset'),
    (['--reset', 'profil'], 'cannot reset unknown option profil .available: profile, env'),
    (['--reset', '--profile'], 'requires the name of the options to reset'),
    (['--reset', 'profile,url'], 'cannot reset unknown option url'),
])
def test_reset_rejects_unknown_options(linupdate, arguments, error) -> None:
    """Nothing is reset if one of the options does not exist"""
    linupdate.configure('--profile', 'web')
    linupdate.fail(error, *arguments)


@pytest.mark.parametrize('hostname', ['--reset=hostname', '--hostname=None'])
def test_reset_hostname(linupdate, capsys, hostname) -> None:
    """The hostname is auto-detected again once reset"""
    linupdate.configure('--hostname', 'app.prod.local')
    linupdate.configure(hostname)

    assert linupdate.state()[0]['main']['hostname'] == ''
    assert 'Hostname set to detected.example.com (auto-detected)' in without_colors(capsys.readouterr().out)


@pytest.mark.parametrize('name, value, error', [
    ('mail-smtp-port', 'smtp', 'Could not set mail SMTP port: port must be an integer'),
    ('mail-smtp-port', '0', 'port must be between 1 and 65535'),
    ('mail-smtp-port', '65536', 'port must be between 1 and 65535'),
    ('log-retention-days', 'abc', 'must be an integer'),
    ('log-retention-days', '-1', 'must be >= 0'),
    ('hostname', 'app/prod', 'invalid hostname app/prod'),
    ('cpu-priority', 'highest', 'Priority must be low, medium or high'),
    ('memory-limit', '512Mo', 'Memory limit must be a number of bytes'),
    ('oom-score', '1001', 'OOM score must be between -1000 and 1000'),
    ('oom-score', 'high', 'OOM score must be between -1000 and 1000'),
    ('mod-enable', 'unknown', 'Could not enable module: Module unknown does not exist'),
    ('mod-disable', 'unknown', 'Could not disable module: Module unknown does not exist'),
    ('mod-enable', 'reposerver,unknown', 'Module unknown does not exist'),
    ('mod-enable', '', 'Module name is required'),
    ('mod-enable', ',', 'Module name is required'),
])
def test_invalid_value_changes_nothing(linupdate, name, value, error) -> None:
    """If a value is refused, the other options of the command are not changed either"""
    linupdate.fail(error, '--profile', 'web', '--' + name, value, '--env', 'dev')


@pytest.mark.parametrize('limit', ['1073741824', '512M', '1G', '1.5G', '2T', '100K', '10 G', 'infinity'])
def test_memory_limit(limit) -> None:
    """The memory limits read by systemd are accepted"""
    assert Service.check_memory_limit(limit) == limit


@pytest.mark.parametrize('limit', ['', '0', '-1', '1Go', '512MB', '512m', 'max', '50%', 'G', '1,5G', '1G\n', '1.G'])
def test_invalid_memory_limit(limit) -> None:
    """The memory limits ignored by systemd are refused: the service would not be limited anymore"""
    with pytest.raises(LinupdateException, match='Memory limit must be a number of bytes'):
        Service.check_memory_limit(limit)


# Modules

def test_enable_modules(linupdate) -> None:
    """Modules can be enabled in the same command as other configuration options"""
    linupdate.configure('--mod-enable', 'reposerver', '--profile', 'web', '-y')

    linupdate.module.enable.assert_called_once_with('reposerver')
    assert linupdate.config.get_profile() == 'web'


def test_enable_repeated(linupdate) -> None:
    """All the modules are enabled when the option is passed several times"""
    linupdate.module.exists.side_effect = lambda name: name in ('reposerver', 'other')
    linupdate.configure('--mod-enable', 'reposerver', '--mod-enable', 'other')

    linupdate.module.enable.assert_called_once_with('reposerver,other')


@pytest.mark.parametrize('names', ['reposerver', ' Reposerver ', 'reposerver,reposerver,'])
def test_modules_names(linupdate, names) -> None:
    """The names of the modules are cleaned: an unknown name must not be added to the enabled modules"""
    assert linupdate.module.get_names(names) == ['reposerver']


@pytest.mark.parametrize('option', ['--mod-configure', '-mc', '--mod-exec', '-me'])
def test_module_arguments(linupdate, option) -> None:
    """All the arguments following the name of the module are passed to it, except the ones accepted in any command"""
    linupdate.configure(option, 'reposerver', '--url', 'https://repo.example.com', '-y', '--reset', 'public-ip', '--debug')

    linupdate.module.configure.assert_called_once_with('reposerver', ['--url', 'https://repo.example.com', '--reset', 'public-ip'])
    assert main_args.Args.debug is True


@pytest.mark.parametrize('arguments, error', [
    (['--mod-configure'], '--mod-configure requires additional arguments'),
    (['-mc', '--url', 'https://repo.example.com'], '-mc requires additional arguments'),
    (['--mod-configure', '-y'], '--mod-configure requires additional arguments'),
    (['--mod-configure', 'unknown', '--url', 'https://repo.example.com'], 'Module unknown does not exist'),
    (['--profile', 'web', '--mod-configure', 'reposerver', '--register'], '--profile cannot be used with the configuration of a module'),
    (['--dry-run', '--mod-configure', 'reposerver', '--register'], '--dry-run cannot be used with the configuration of a module'),
])
def test_module_arguments_rejected(linupdate, arguments, error) -> None:
    """The module is not configured if some of the arguments would be ignored"""
    linupdate.fail(error, *arguments)


def test_module_error(linupdate) -> None:
    """The error of a module is reported"""
    linupdate.module.configure.side_effect = LinupdateException('invalid URL')

    with pytest.raises(ArgsException, match='Could not configure reposerver module: invalid URL'):
        linupdate.parse('--mod-configure', 'reposerver', '--url', 'foo')


# Exclusions retrieved from the reposerver

@pytest.mark.parametrize('enabled, arguments, warning', [
    (True, ['--exclude', 'nginx'], True),
    (True, ['--exclude-major', 'nginx', '--profile', 'web'], True),
    (True, ['--reset', 'exclude'], True),
    (True, ['--exclude'], False),
    (True, ['--profile', 'web'], False),
    (False, ['--exclude', 'nginx'], False),
])
def test_exclusions_replaced_by_the_reposerver(linupdate, monkeypatch, capsys, enabled, arguments, warning) -> None:
    """A warning is printed when the exclusions that have been changed are replaced by the reposerver ones before each update"""
    monkeypatch.setattr('src.controllers.module.reposerver.config.Config.packages_conf_from_reposerver_enabled', lambda configuration: enabled)
    linupdate.configure(*arguments)

    assert ('will be replaced by the reposerver profile ones' in capsys.readouterr().out) is warning


# Update options

def test_no_argument(linupdate) -> None:
    """Without argument, the options keep their default value and the configuration is left untouched"""
    before = linupdate.state()
    linupdate.parse()

    args = main_args.Args
    assert not args.packages_to_update
    assert (args.assume_yes, args.dry_run, args.dist_upgrade, args.check_updates) == (False, False, False, False)
    assert (args.ignore_exclusions, args.clear_cache, args.reboot, args.debug) == (False, False, False, False)
    assert args.keep_oldconf is True
    assert linupdate.state() == before


@pytest.mark.parametrize('arguments', [
    ['--assume-yes', '--dry-run', '--dist-upgrade', '--check-updates', '--ignore-exclusions', '--clear-cache', '--reboot', '--debug'],
    ['-y', '--dry-run', '-du', '-cu', '-ie', '-cc', '--reboot', '--debug'],
])
def test_update_options(linupdate, arguments) -> None:
    """The update options are enabled when passed, the configuration is left untouched"""
    before = linupdate.state()
    linupdate.parse(*arguments)

    args = main_args.Args
    assert (args.assume_yes, args.dry_run, args.dist_upgrade, args.check_updates) == (True, True, True, True)
    assert (args.ignore_exclusions, args.clear_cache, args.reboot, args.debug) == (True, True, True, True)
    assert linupdate.state() == before


@pytest.mark.parametrize('arguments, packages', [
    (['--update', 'null'], ['null']),
    (['--update', 'nginx, php ,'], ['nginx', 'php']),
    (['--update', 'nginx', '-u', 'php', '-y', '--update'], ['nginx', 'php']),
    (['-u', 'nginx', '-y'], ['nginx']),
    (['-yu', 'nginx'], ['nginx']),
    (['-u=nginx'], ['nginx']),
])
def test_update_packages(linupdate, arguments, packages) -> None:
    """Only the packages passed are updated"""
    linupdate.parse(*arguments)

    assert main_args.Args.packages_to_update == [{'name': name} for name in packages]


@pytest.mark.parametrize('arguments', [['--update'], ['--update', ''], ['--update', ' , '], ['--update', '-y']])
def test_update_without_package(linupdate, arguments) -> None:
    """An empty list of packages is refused, it must not update all of them"""
    linupdate.fail('Package.s. name must be specified when using --update', *arguments)


@pytest.mark.parametrize('arguments, keep', [
    (['--keep-oldconf'], True),
    (['--keep-oldconf', '-y'], True),
    (['--keep-oldconf', 'true'], True),
    (['--keep-oldconf', 'false'], False),
])
def test_keep_oldconf(linupdate, arguments, keep) -> None:
    """The configuration files are kept unless false is passed"""
    linupdate.parse(*arguments)

    assert main_args.Args.keep_oldconf is keep


def test_keep_oldconf_is_strict(linupdate) -> None:
    """--keep-oldconf only accepts true and false"""
    linupdate.fail('--keep-oldconf must be true or false, not "no"', '--keep-oldconf', 'no')


@pytest.mark.parametrize('arguments, configuration_option, update_option', [
    (['--dry-run', '--exclude', 'nginx'], '--exclude', '--dry-run'),
    (['--exclude', 'nginx', '--update', 'php'], '--exclude', '--update'),
    (['-y', '-u', 'nginx', '-p', 'web'], '--profile', '--update'),
    (['--reset', 'exclude', '--check-updates'], '--reset', '--check-updates'),
    (['--mod-enable', 'reposerver', '--dist-upgrade'], '--mod-enable', '--dist-upgrade'),
    (['--mod-list', '--reboot'], '--mod-list', '--reboot'),
    (['--show-config', '--clear-cache'], '--show-config', '--clear-cache'),
    (['--profile', '--ignore-exclusions'], '--profile', '--ignore-exclusions'),
    (['--exit-on-package-update-error', 'false', '--keep-oldconf', 'false'], '--exit-on-package-update-error', '--keep-oldconf'),
])
def test_configuration_and_update_options_are_incompatible(linupdate, arguments, configuration_option, update_option) -> None:
    """linupdate exits after a change of configuration: the update options would be ignored"""
    linupdate.fail(configuration_option + ' prints or changes the configuration, it cannot be used with the update option ' + update_option, *arguments)


# Short options

@pytest.mark.parametrize('argument', ['-yes', '-profile', '-env', '-update', '-pweb', '-edev', '-unginx', '-py', '-reset', '-z', '-dry-run', '-help'])
def test_invalid_short_options(linupdate, capsys, argument) -> None:
    """A long option passed with a single dash is not read as grouped short options (-yes: -y -e s)"""
    linupdate.fail(r"Unknown argument\(s\): \['" + argument + r"'\]. The value of a short option must be separated from it", argument)

    assert 'Available options' in capsys.readouterr().out


@pytest.mark.parametrize('arguments, profile, environment', [
    (['-p', 'web', '-e', 'dev'], 'web', 'dev'),
    (['-p=web', '-e=dev'], 'web', 'dev'),
    (['-yp', 'web'], 'web', 'prod'),
    (['-p', 'web', '-y'], 'web', 'prod'),
    (['--prof', 'web', '--env=dev'], 'web', 'dev'),
])
def test_short_options(linupdate, arguments, profile, environment) -> None:
    """The short options can be passed with their value, or grouped with -y, and the long ones can be abbreviated"""
    linupdate.configure(*arguments)

    assert (linupdate.config.get_profile(), linupdate.config.get_environment()) == (profile, environment)


def test_declared_short_options_are_accepted() -> None:
    """All the short options of the parser are accepted: the regular expression must follow it"""
    source = (ROOT_DIR / 'src' / 'controllers' / 'args.py').read_text(encoding='utf-8')
    options = re.findall(r'add_argument\("--[a-z0-9-]+", "(-[a-z]+)"', source)

    assert {'-h', '-v', '-p', '-e', '-u', '-y', '-sc', '-du', '-cc', '-cu', '-ie'} == set(options)
    assert not [option for option in options if not main_args.SHORT_OPTIONS_REGEX.fullmatch(option)]


@pytest.mark.parametrize('arguments', [['foo'], ['--foo'], ['web', '--profile'], ['--profile', 'web', 'servers'], ['--mod-configure=reposerver']])
def test_unknown_arguments(linupdate, arguments) -> None:
    """Unknown arguments are refused, nothing is changed"""
    linupdate.fail(r'Unknown argument\(s\)', *arguments)


# Help and version

@pytest.mark.parametrize('arguments', [['--help'], ['-h'], ['--help', '--profile', 'web'], ['--version'], ['-v', '--profile', 'web']])
def test_help_and_version_change_nothing(linupdate, arguments) -> None:
    """Nothing is changed when the help or the version is asked"""
    before = linupdate.state()
    linupdate.configure(*arguments)

    assert linupdate.state() == before


def test_help_is_complete(linupdate, capsys) -> None:
    """All the options are documented in the help"""
    source = (ROOT_DIR / 'src' / 'controllers' / 'args.py').read_text(encoding='utf-8')
    options = re.findall(r'add_argument\("(--[a-z0-9-]+)"', source)
    linupdate.configure('--help')
    documented = re.findall(r'^ +(--[a-z0-9-]+)', without_colors(capsys.readouterr().out), re.MULTILINE)

    assert sorted(documented) == sorted(options + ['--mod-configure'])


def test_show_config_after_a_change(linupdate, capsys) -> None:
    """--show-config prints the configuration once changed by the other options"""
    linupdate.configure('--show-config', '--profile', 'web')

    printed = without_colors(capsys.readouterr().out)
    assert yaml.safe_load(printed[printed.index('main:'):])['main']['profile'] == 'web'
