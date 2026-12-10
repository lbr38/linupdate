# coding: utf-8

"""Informations sent by the reposerver agent to the reposerver."""

# Import libraries
import time

# Import classes
from src.controllers.app.trigger import Trigger

class Sender:
    """Informations sent by the agent to the reposerver: all of them at startup then every hour, the packages
    informations when triggered (package event, end of an update)

    Not while requests are received or processed: with dnf, a request triggers the packages informations (its commands
    write the watched log), and the commands of the sending would delay those of the request. The trigger is kept until then.

    A failed sending (e.g. reposerver unavailable or under maintenance, host deleted from the reposerver) does not stop
    the agent: the sending is tried again 1 minute later, then twice as long after each new failure, up to 1 hour
    """
    PERIOD = 3600
    FIRST_RETRY_DELAY = 60
    MAX_RETRY_DELAY = 3600

    def __init__(self, status_controller) -> None:
        self.status_controller = status_controller
        self.next_periodic_sending = 0.0
        self.failures = 0
        self.next_try = 0.0


    def send(self, requests_active: bool) -> None:
        """Send the informations due, unless requests are active or a failed sending is not to be tried again yet"""
        if requests_active or time.monotonic() < self.next_try:
            return

        periodic = time.monotonic() >= self.next_periodic_sending

        if periodic:
            print('[reposerver-agent] Periodically sending informations about this host to the repomanager server')
            sendings = (self.status_controller.send_general_info, self.status_controller.send_packages_info)
        elif Trigger().exists('package-info'):
            print('[reposerver-agent] Package informations triggered. Sending them to the reposerver')
            sendings = (self.status_controller.send_packages_info,)
        else:
            return

        try:
            for sending in sendings:
                sending()
        except Exception as e:
            delay = min(self.FIRST_RETRY_DELAY * 2 ** self.failures, self.MAX_RETRY_DELAY)
            self.failures += 1
            self.next_try = time.monotonic() + delay
            print('[reposerver-agent] Error while sending informations to the reposerver, next try in ' + str(delay // 60) + ' minute(s): ' + str(e))
            return

        self.failures = 0

        if periodic:
            self.next_periodic_sending = time.monotonic() + self.PERIOD

        # The packages informations sent are up to date: the trigger, also created by the commands of this sending (dnf
        # writes its log even for queries), is removed once their events are received
        time.sleep(5)
        Trigger().remove('package-info')


    def reset_retry(self) -> None:
        """The reposerver is reachable again (the agent is authenticated): a failed sending is tried again at once"""
        self.failures = 0
        self.next_try = 0.0
