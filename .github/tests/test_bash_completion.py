"""Tests of the bash completion script (templates/linupdate.bash-completion), run through bash"""

import os
import re
import subprocess
from unittest.mock import MagicMock

from src.controllers import args as main_args
from src.controllers.module.reposerver import args as reposerver_args

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
COMPLETION = os.path.join(ROOT, 'templates', 'linupdate.bash-completion')

# Source the completion script, simulate a command line (last word = word being completed) and print the proposals
BASH_SCRIPT = (
    'source "$1"; shift; '
    'COMP_WORDS=("$@"); COMP_CWORD=$(( ${#COMP_WORDS[@]} - 1 )); '
    '_linupdate; printf "%s\\n" "${COMPREPLY[@]}"'
)


def complete(*words):
    """Return the proposals of the completion for 'linupdate WORDS...'"""
    result = subprocess.run(['bash', '-c', BASH_SCRIPT, 'bash', COMPLETION, 'linupdate'] + list(words),
                            stdout=subprocess.PIPE, check=True, universal_newlines=True)
    return set(result.stdout.split())


def declared_options(path):
    """Return the long options declared with add_argument() in a python file"""
    with open(os.path.join(ROOT, path), encoding='utf-8') as file:
        return set(re.findall(r'add_argument\("(--[a-z0-9-]+)"', file.read()))


def test_main_options_match_args():
    """Every linupdate option is proposed, and only those (--mod-configure/--mod-exec are parsed by hand)"""
    expected = declared_options('src/controllers/args.py') | {'--mod-configure', '--mod-exec'}
    assert complete('--') == expected


def test_reposerver_options_match_args():
    """Every reposerver module option is proposed after --mod-configure reposerver, and only those"""
    expected = declared_options('src/controllers/module/reposerver/args.py')
    assert complete('--mod-configure', 'reposerver', '--') == expected
    assert complete('-mc', 'reposerver', '--url', 'https://example.com', '--') == expected


def test_values():
    """Options with a fixed set of values propose them, options with a free value propose nothing"""
    assert complete('--mail-enable', '') == {'true', 'false'}
    assert complete('--keep-oldconf', '') == {'true', 'false'}
    assert complete('--cpu-priority', 'l') == {'low'}
    assert complete('--profile', '') == set()
    assert complete('--mod-configure', 'reposerver', '--source-repo-format', '') == {'legacy', 'deb822'}
    assert complete('--mod-configure', 'reposerver', '--url', '') == set()


def test_reset_values(monkeypatch):
    """--reset proposes the options that can be reset, and only those"""
    monkeypatch.setattr(reposerver_args, 'Config', MagicMock())

    assert complete('--reset', '') == {setting.name for setting in main_args.Args.get_settings(MagicMock())}
    assert complete('--mod-configure', 'reposerver', '--reset', '') == {setting.name for setting in reposerver_args.Args().get_settings()}


def test_unknown_module():
    """Nothing is proposed for an unknown module"""
    assert complete('--mod-configure', 'unknown', '--') == set()
