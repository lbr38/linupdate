# coding: utf-8

"""Redirection of stdout and stderr to the console and a log file."""

import contextlib
import io
import logging
import sys
from pathlib import Path
from src.controllers.app.utils import Utils

# By default, an error while writing a line (console closed, full disk...) is printed to stderr. It is redirected here too: this
# error would also have to be written, and so on until there is no memory left. Ignore it, linupdate must finish what it is doing
logging.raiseExceptions = False


def replace_unprintable_characters() -> None:
    """Print '?' instead of the characters the console does not know (locale without UTF-8), rather than raising an exception"""
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(errors='replace')

    # Python 3.6 (RHEL 8)
    elif sys.stdout is not None:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, sys.stdout.encoding, 'replace', line_buffering=True)


def ignore_output_errors() -> None:
    """Lose what cannot be written to stdout and stderr, rather than raising an exception (linupdate service)

    The outputs of the services are closed when the journal of systemd is stopped, until they are restarted. The service and its
    agents must go on, and finish what they are doing (e.g. the update of a package)
    """
    if sys.stdout is not None:
        sys.stdout = SafeStream(sys.stdout)

    if sys.stderr is not None:
        sys.stderr = SafeStream(sys.stderr)


class SafeStream:
    """Output stream whose write errors are ignored."""
    def __init__(self, stream) -> None:
        self.stream = stream

    def write(self, data) -> int:
        """Write data to the stream, if it is possible."""
        with contextlib.suppress(OSError):
            self.stream.write(data)

        return len(data)

    def flush(self) -> None:
        """Flush the stream, if it is possible."""
        with contextlib.suppress(OSError):
            self.stream.flush()

    def __getattr__(self, name):
        # Same as the stream for everything else (e.g. fileno(), to start a process with the same output)
        return getattr(self.stream, name)


class StreamToLogger:
    """Redirect stdout and stderr to the console and to a log file (without ANSI codes)."""
    def __init__(self, log_file_path, level=logging.INFO) -> None:
        # Create logs directory if it doesn't exist
        Path(log_file_path).parent.mkdir(parents=True, exist_ok=True)
        Path(log_file_path).parent.chmod(0o750)

        # Create log file with correct permissions
        Path(log_file_path).touch()
        Path(log_file_path).chmod(0o640)

        self.logger = logging.getLogger("StreamToLogger")
        self.level = level
        self.buffer = ''  # Used to accumulate partial messages

        # Detect if we're running in interactive mode (TTY)
        # Use original streams for TTY detection (not modified by Rich or other libraries)
        self.is_interactive = sys.__stdout__.isatty()

        # Clean existing handlers to avoid accumulation
        for handler in self.logger.handlers[:]:
            handler.close()
            self.logger.removeHandler(handler)

        # Save original streams BEFORE redirection
        self.original_stdout = sys.stdout
        self.original_stderr = sys.stderr

        # Logger configuration
        self.logger.setLevel(level)
        formatter = logging.Formatter('%(message)s')

        # File handler
        self.file_handler = logging.FileHandler(log_file_path, encoding='utf-8')
        self.file_handler.setFormatter(formatter)
        self.logger.addHandler(self.file_handler)

        # Console handler (uses original streams)
        self.console_handler = logging.StreamHandler(self.original_stdout)
        self.console_handler.setFormatter(formatter)
        self.logger.addHandler(self.console_handler)

    def write(self, message) -> None:
        """Buffer the message and emit each complete line to the console and the log file."""
        # Accumulate partial messages
        self.buffer += message
        while '\n' in self.buffer:  # If a newline is detected
            line, self.buffer = self.buffer.split('\n', 1)

            # Clean the line for file output (always without ANSI)
            cleaned_line = Utils().clean_log(line)

            if self.is_interactive:
                # Interactive mode: console gets original line (with ANSI), file gets cleaned line
                record_console = self.logger.makeRecord(self.logger.name, self.level, '', 0, line, (), None)
            else:
                # Non-interactive mode: console also gets cleaned line (without ANSI)
                record_console = self.logger.makeRecord(self.logger.name, self.level, '', 0, cleaned_line, (), None)

            # Emit to console
            self.console_handler.emit(record_console)

            # Emit to file (always cleaned line)
            record_file = self.logger.makeRecord(self.logger.name, self.level, '', 0, cleaned_line, (), None)
            self.file_handler.emit(record_file)

    def flush(self) -> None:
        """Emit the remaining buffered data."""
        if self.buffer:  # If the buffer still contains data
            # Clean the buffer for file output (always without ANSI)
            cleaned_buffer = Utils().clean_log(self.buffer)

            if self.is_interactive:
                # Interactive mode: console gets original buffer (with ANSI), file gets cleaned buffer
                record_console = self.logger.makeRecord(self.logger.name, self.level, '', 0, self.buffer, (), None)
            else:
                # Non-interactive mode: console also gets cleaned buffer (without ANSI)
                record_console = self.logger.makeRecord(self.logger.name, self.level, '', 0, cleaned_buffer, (), None)

            # Emit to console
            self.console_handler.emit(record_console)

            # Emit to file (always cleaned buffer)
            record_file = self.logger.makeRecord(self.logger.name, self.level, '', 0, cleaned_buffer, (), None)
            self.file_handler.emit(record_file)
            self.buffer = ''

    def __enter__(self) -> 'StreamToLogger':
        # Perform redirection only when entering the context
        sys.stdout = self
        sys.stderr = self
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        # Flush the buffer if data remains
        self.flush()

        # Restore standard streams
        sys.stdout = self.original_stdout
        sys.stderr = self.original_stderr

        # Properly close handlers to avoid resource leaks
        # The end of the log is lost if the disk is full, this is not an error of what was logged
        with contextlib.suppress(OSError):
            self.file_handler.close()

        self.console_handler.close()

        # Do not log SystemExit and KeyboardInterrupt which are normal exits
        # if exc_type is not None and exc_type not in (SystemExit, KeyboardInterrupt):
        #     self.logger.error("Exception occurred", exc_info=(exc_type, exc_value, traceback))
