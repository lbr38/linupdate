"""Unit tests for the console and log file output"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.controllers.log_to_file import LogToFile

ROOT = Path(__file__).resolve().parents[2]

# An error of a log file or of the console must not be logged in turn without end: limit the memory this would use
START = '''
import os, resource, sys
resource.setrlimit(resource.RLIMIT_AS, (2 ** 30, 2 ** 30))
from src.controllers.logging import StreamToLogger, replace_unprintable_characters
replace_unprintable_characters()
logger = StreamToLogger(sys.argv[1])
'''

# service.py with a fake agent, which starts a process with the same outputs, as the service does, and logs an update
SERVICE = '''
import runpy, subprocess, sys
from src.controllers.app import service
from src.controllers.log_to_file import LogToFile

class Service:
    def run_agent(self, log):
        subprocess.run([sys.executable, '-c', 'print("process")'], stdout=sys.stdout, stderr=sys.stderr, check=False)
        with LogToFile(log):
            print('Updating foo')
            print('warning', file=sys.stderr, flush=True)
            print('Updating bar', flush=True)

service.Service = Service
sys.argv[0] = 'service.py'
runpy.run_path('service.py', run_name='__main__')
'''


def run(tmp_path, script: str, **env):
    """Run a script in another process, return its result and the content of its log file"""
    log = tmp_path / 'logs' / 'linupdate.log'
    result = subprocess.run(
        [sys.executable, '-c', START + script, str(log)],
        stdout = subprocess.PIPE,
        stderr = subprocess.PIPE,
        cwd = str(ROOT),
        env = {**os.environ, 'PYTHONIOENCODING': '', **env},
        timeout = 60,
        check = False
    )

    return result, log.read_text(encoding='utf-8')


def test_characters_unknown_to_the_console(tmp_path) -> None:
    """Host without UTF-8 locale: the characters that cannot be printed are replaced, the log file has the real ones"""
    result, log = run(tmp_path, '''
print('\\u25aa Before')
with logger:
    print('\\u25aa Updating caf\\u00e9')
''', LC_ALL='C', PYTHONCOERCECLOCALE='0', PYTHONUTF8='0')

    assert (result.returncode, result.stdout, result.stderr) == (0, b'? Before\n? Updating caf?\n', b'')
    assert log == '▪ Updating café\n'


@pytest.mark.skipif(not os.path.exists('/dev/full'), reason='no /dev/full')
def test_log_file_on_a_full_disk(tmp_path) -> None:
    """The output is still printed when the log file cannot be written, and this is not an error of what is logged"""
    result, _ = run(tmp_path, '''
logger.file_handler.close()
logger.file_handler.stream = open('/dev/full', 'w')
with logger:
    print('Updating foo')
    print('Updating bar')
print('end')
''')

    assert (result.returncode, result.stdout, result.stderr) == (0, b'Updating foo\nUpdating bar\nend\n', b'')


def test_closed_console(tmp_path) -> None:
    """What is running goes on, and is logged, when the console is closed (e.g. connection lost)"""
    _, log = run(tmp_path, '''
read, write = os.pipe()
os.close(read)
os.dup2(write, sys.stdout.fileno())
with logger:
    print('Updating foo')
    print('Updating bar')
''')

    assert log == 'Updating foo\nUpdating bar\n'


@pytest.mark.skipif(not os.path.exists('/dev/full'), reason='no /dev/full')
def test_command_log_on_a_full_disk(capsys) -> None:
    """The update of a package is not interrupted when its log file cannot be written"""
    with LogToFile('/dev/full'):
        print('Updating foo')
        print('Updating bar', flush=True)

    assert capsys.readouterr().out == 'Updating foo\nUpdating bar\n'


@pytest.mark.parametrize('closed', [False, True])
def test_output_of_the_service(tmp_path, closed) -> None:
    """The service goes on, and finishes the update of the packages, when its outputs are closed (journal of systemd stopped)"""
    log = tmp_path / 'request.log'
    read, write = os.pipe()

    if closed:
        os.close(read)

    result = subprocess.run([sys.executable, '-u', '-c', SERVICE, str(log)], stdout=write, stderr=write, cwd=str(ROOT), timeout=60, check=False)
    os.close(write)

    assert result.returncode == 0
    assert log.read_text(encoding='utf-8') == 'Updating foo\nUpdating bar\n'

    if not closed:
        with open(read, encoding='utf-8') as output:
            assert output.read() == 'process\nUpdating foo\nwarning\nUpdating bar\n'
