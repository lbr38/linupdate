# coding: utf-8

"""Inter-process locks based on flock(2)."""

# Import libraries
import os
import fcntl
import struct
import time
import threading
from pathlib import Path
from typing import Optional

# Import classes
from src.controllers.status import update_status, save_status, restore_status
from src.controllers.linupdate_exception import LinupdateException

class Lock:
    """Inter-process lock based on flock(2)

    The kernel releases the lock when the holding process dies, so no stale lock can remain.
    Lock files are never deleted: deleting a flock file while others wait on it breaks mutual exclusion.
    """
    LOCK_DIR = '/opt/linupdate/locks'

    # Locks held by the current thread: {name: {'fd': int, 'count': int, 'shared': bool}}
    _thread_data = threading.local()

    def __init__(self, name: str, shared: bool = False, timeout: int = 3600, message: str = None) -> None:
        self.name = name
        self.shared = shared
        self.timeout = timeout
        self.message = message if message else 'Waiting for ' + name + ' lock to be released...'
        self.path = self.LOCK_DIR + '/' + name + '.lock'


    def __enter__(self) -> 'Lock':
        return self.acquire()


    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.release()


    @classmethod
    def _held_locks(cls) -> dict:
        """Return locks held by the current thread"""
        if not hasattr(cls._thread_data, 'locks'):
            cls._thread_data.locks = {}
        return cls._thread_data.locks


    def acquire(self) -> 'Lock':
        """Acquire lock, waiting up to timeout seconds (None = wait forever, 0 = do not wait)"""
        held = self._held_locks()

        # Re-entrant within the same thread
        if self.name in held:
            if held[self.name]['shared'] and not self.shared:
                raise LinupdateException('cannot upgrade shared lock ' + self.name + ' to exclusive')
            held[self.name]['count'] += 1
            return self

        try:
            Path(self.LOCK_DIR).mkdir(mode=0o750, parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o640)
        except Exception as e:
            raise LinupdateException('could not open lock file ' + self.path + ': ' + str(e)) from e

        mode = fcntl.LOCK_SH if self.shared else fcntl.LOCK_EX
        start_time = time.time()
        waiting = False

        try:
            while True:
                try:
                    fcntl.flock(fd, mode | fcntl.LOCK_NB)
                    break
                except BlockingIOError as e:
                    if self.timeout is not None and time.time() - start_time >= self.timeout:
                        raise LinupdateException('could not acquire lock ' + self.path + ' within ' + str(self.timeout) + ' seconds') from e

                    if not waiting:
                        waiting = True
                        save_status()
                        update_status(self.message)

                    time.sleep(1)
        except BaseException:
            os.close(fd)
            raise
        finally:
            if waiting:
                restore_status()

        held[self.name] = {'fd': fd, 'count': 1, 'shared': self.shared}

        return self


    def release(self) -> None:
        """Release lock (no-op if not held by the current thread)"""
        held = self._held_locks()

        if self.name not in held:
            return

        held[self.name]['count'] -= 1

        if held[self.name]['count'] > 0:
            return

        fd = held.pop(self.name)['fd']

        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


    @classmethod
    def is_locked(cls, name: str, exclusive_only: bool = False) -> bool:
        """Return True if the lock is held by anyone (or only exclusively if exclusive_only is True)"""
        path = cls.LOCK_DIR + '/' + name + '.lock'

        if not Path(path).is_file():
            return False

        fd = os.open(path, os.O_RDONLY)

        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if exclusive_only else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        except BlockingIOError:
            return True
        finally:
            os.close(fd)


    @classmethod
    def is_posix_locked(cls, path: str, exclusive_only: bool = True) -> bool:
        """Return True if another process holds a POSIX lock on the file, see get_posix_lock_owner()"""
        return cls.get_posix_lock_owner(path, exclusive_only) is not None


    @staticmethod
    def get_posix_lock_owner(path: str, exclusive_only: bool = True) -> Optional[int]:
        """Return the PID of another process that holds a POSIX lock on the file, if any: an exclusive one, as apt, dpkg and rpm do
        during a transaction, or any lock if exclusive_only is False

        The lock is only tested (F_GETLK), never taken: a package manager started at the same time would fail
        """
        # struct flock: l_type, l_whence, l_start, l_len (0: up to the end of the file), l_pid, then the padding of the structure
        flock_format = 'hhqqi0q'

        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            return None

        try:
            # A shared lock could be taken unless another process holds an exclusive one, an exclusive lock unless it holds any lock
            request = struct.pack(flock_format, fcntl.F_RDLCK if exclusive_only else fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0)
            lock_type, _, _, _, pid = struct.unpack(flock_format, fcntl.fcntl(fd, fcntl.F_GETLK, request))
            return pid if lock_type != fcntl.F_UNLCK else None
        except OSError:
            return None
        finally:
            os.close(fd)
