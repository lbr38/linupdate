# coding: utf-8

"""Informations sent by the reposerver agent to the reposerver."""

# Import libraries
import time

# Import classes
from src.controllers.app.trigger import Trigger
from src.controllers.linupdate_exception import PartialSendingException

class Sender:
    """Informations sent by the agent to the reposerver: all of them at startup then every hour, the packages
    informations when packages have changed on the host, or when triggered (end of an update)

    The changes are detected with the files of the package database (see Package.get_database_state), whatever the tool
    that made them. They are sent once no transaction is running and nothing has changed since the previous call.

    Not while requests are received or processed: the commands of the sending would delay those of the request. The
    changes made meanwhile are sent afterwards.

    A failed sending (e.g. reposerver unavailable or under maintenance, host deleted from the reposerver) does not stop
    the agent: the sending is tried again 1 minute later, then twice as long after each new failure, up to 1 hour

    If only some of the informations could not be sent (e.g. no metadata of the repositories to list the available packages),
    all of them are sent again after the same delays, and the next changes are still sent at once
    """
    PERIOD = 3600
    FIRST_RETRY_DELAY = 60
    MAX_RETRY_DELAY = 3600

    def __init__(self, status_controller, package_controller) -> None:
        self.status_controller = status_controller
        self.package_controller = package_controller
        self.next_periodic_sending = 0.0
        self.failures = 0
        self.next_try = 0.0

        # Sendings in a row that were partial
        self.partial_failures = 0

        # State of the package database at the previous call, and when the last packages informations sent were read
        # (None: packages informations to send)
        self.previous_state = None
        self.sent_state = None

        # True if the last periodic sending was made without the packages informations, a transaction was running
        self.packages_postponed = False


    def send(self, requests_active: bool) -> None:
        """Send the informations due, unless requests are active or a failed sending is not to be tried again yet"""
        # Removed before the informations are read: a trigger created during the sending is kept for the next one
        if Trigger().exists('package-info'):
            Trigger().remove('package-info')
            self.sent_state = None

        state = self.package_controller.get_database_state()
        changed = state is not None and state == self.previous_state and state != self.sent_state
        self.previous_state = state

        if requests_active or time.monotonic() < self.next_try:
            return

        periodic = time.monotonic() >= self.next_periodic_sending

        if periodic:
            print('[reposerver-agent] Periodically sending informations about this host to the repomanager server')
            sendings = [self.status_controller.send_general_info]

            # During a transaction, the packages informations are sent at its end, or by the next periodic sending if it is
            # still running (e.g. waiting for an answer)
            if state is not None or self.packages_postponed:
                sendings.append(self.status_controller.send_packages_info)
        elif changed:
            print('[reposerver-agent] Packages have changed. Sending packages informations to the reposerver')
            sendings = [self.status_controller.send_changes]
        else:
            return

        errors = []

        for sending in sendings:
            try:
                sending()
            except PartialSendingException as e:
                errors.append(str(e))
            except Exception as e:
                print('[reposerver-agent] Error while sending informations to the reposerver, next try in ' + str(self.delay_next_try()) + ' minute(s): ' + str(e))
                return

        if periodic:
            self.next_periodic_sending = time.monotonic() + self.PERIOD
            self.packages_postponed = state is None

        if errors:
            # Everything is sent again by the next periodic sending, sooner than usual
            delay = self.get_delay(self.partial_failures)
            self.partial_failures += 1
            self.next_periodic_sending = min(self.next_periodic_sending, time.monotonic() + delay)
            print('[reposerver-agent] Some informations could not be sent to the reposerver, next try in ' + str(delay // 60) + ' minute(s): ' + ', '.join(errors))
        elif periodic:
            self.partial_failures = 0

        # State read before the informations: a change made during the sending is then sent too
        self.sent_state = state

        # But later, and later each time this happens again: the agent must never send in a loop, whatever changes the
        # package database (e.g. a hook run by the commands of the sending)
        if state is not None and self.package_controller.get_database_state() != state:
            print('[reposerver-agent] Packages have changed during the sending, next one in ' + str(self.delay_next_try()) + ' minute(s)')
            return

        self.failures = 0


    def get_delay(self, failures: int) -> int:
        """Return the delay before the next try, in seconds: twice as long after each failure in a row"""
        return min(self.FIRST_RETRY_DELAY * 2 ** failures, self.MAX_RETRY_DELAY)


    def delay_next_try(self) -> int:
        """Delay the next sending, twice as long each time in a row. Return the delay in minutes"""
        delay = self.get_delay(self.failures)
        self.failures += 1
        self.next_try = time.monotonic() + delay

        return delay // 60


    def reset_retry(self) -> None:
        """The reposerver is reachable again (the agent is authenticated): a failed sending is tried again at once"""
        self.failures = 0
        self.next_try = 0.0
