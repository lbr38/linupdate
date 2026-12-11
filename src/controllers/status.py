# coding: utf-8

"""Console status message shared across the application."""

import threading

class StatusManager:
    """Singleton holding the current console status message."""
    _instance = None
    _status = None
    _saved_message = None
    _current_message = None  # To track the current message
    _thread_messages = {}  # Last message of each thread, even without status displayed

    def __new__(cls) -> 'StatusManager':
        """Singleton pattern to ensure only one instance exists"""
        if cls._instance is None:
            cls._instance = super(StatusManager, cls).__new__(cls)
        return cls._instance

    def set_status(self, status) -> None:
        """Set or update the status message"""
        self._status = status

    def update(self, message: str) -> None:
        """Update the status message"""
        # Also kept for the current thread when no status is displayed (e.g. progress of a reposerver agent request)
        self._thread_messages[threading.get_ident()] = message

        if self._status:
            self._status.update(message)
            self._current_message = message  # Save the current message

    def save_current_message(self) -> None:
        """
        Save the current status message
        """
        if self._current_message:
            self._saved_message = self._current_message

    def restore_saved_message(self) -> None:
        """
        Restore the previously saved status message
        """
        if self._saved_message and self._status:
            self._status.update(self._saved_message)
            self._current_message = self._saved_message
            self._saved_message = None  # Clear saved message after restore

    def get_thread_message(self, thread_id: int) -> str:
        """Return the last status message of a thread, None if it has none"""
        return self._thread_messages.get(thread_id)

    def clear_thread_message(self) -> None:
        """Forget the last status message of the current thread"""
        self._thread_messages.pop(threading.get_ident(), None)

    def clear(self) -> None:
        """Clear the status object reference"""
        self._status = None
        self._current_message = None
        self._saved_message = None


# Global instance - this ensures the same instance is used everywhere
status_manager = StatusManager()

def update_status(message: str) -> None:
    """Update status message"""
    status_manager.update(message)

def save_status() -> None:
    """
    Save the current status message
    """
    status_manager.save_current_message()

def restore_status() -> None:
    """
    Restore the previously saved status message
    """
    status_manager.restore_saved_message()
