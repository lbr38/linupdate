# coding: utf-8

"""Context manager copying stdout and exceptions to a log file."""

import contextlib
import traceback
import sys
import threading
from typing import TextIO

# https://stackoverflow.com/a/57008553

# Context manager that copies stdout and any exceptions to a log file
class LogToFile:
    """Copy stdout and exceptions to a log file while still printing them.

    sys.stdout is replaced for the whole process, but only what the thread that entered the context prints is copied
    to the log file: the output of the other threads (e.g. the reposerver agent websocket while a request runs) is
    only printed.

    What cannot be written to the log file (full disk) is only printed: what is logged (e.g. the update of a package) must not be
    interrupted.
    """
    def __init__(self, filename) -> None:
        # Closed in __exit__
        self.file = open(filename, 'w', encoding='utf-8') # pylint: disable=consider-using-with
        self.stdout = sys.stdout
        self.thread_id = threading.get_ident()

    def __enter__(self) -> None:
        self.thread_id = threading.get_ident()
        sys.stdout = self

    def __exit__(self, exc_type, exc_value, tb) -> None:
        sys.stdout = self.stdout
        if exc_type is not None:
            self.write_to_file(traceback.format_exc())
        with contextlib.suppress(OSError):
            self.file.close()

    def write(self, data) -> None:
        """Write data to the log file (only from the thread that entered the context) and to the original stdout."""
        if threading.get_ident() == self.thread_id:
            self.write_to_file(data)
        self.stdout.write(data)

    def write_to_file(self, data) -> None:
        """Write data to the log file, if it is possible."""
        with contextlib.suppress(OSError):
            self.file.write(data)
            self.file.flush()

    def flush(self) -> None:
        """Flush the log file and the original stdout."""
        if threading.get_ident() == self.thread_id:
            self.write_to_file('')
        self.stdout.flush()

    def get_content(self) -> TextIO:
        """Return the original stdout."""
        return self.stdout
