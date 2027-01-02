# coding: utf-8

"""Packages history (apt or dnf) sent to the reposerver: processing common to both package managers."""

# Import libraries
from typing import Callable

class History:
    """Events sent to the reposerver, built from the entries of the package manager history

    An entry is a dict:
    - 'event': the event to send, with its packages by state (see INSTALLED and REMOVED), without end date if the transaction is
      running or was interrupted
    - 'replaced': the packages replaced by the transaction (e.g. previous versions of the packages upgraded)
    - 'failed': True if the package manager does not tell which packages were really changed by a transaction in error or interrupted
    """
    # States of the packages present on the host after the transaction, then of those it has removed
    INSTALLED = ('installed', 'dep_installed', 'upgraded', 'downgraded', 'reinstalled')
    REMOVED = ('removed', 'purged')

    @classmethod
    def get_events(cls, entries: list, get_installed_packages: Callable) -> list:
        """Return the events of the history entries, given the newest first. The events are returned the oldest first: the
        reposerver stores them in the order received, its last received event tells from which entry the next sending starts

        get_installed_packages: function returning the packages installed, called only if a transaction has failed
        """
        events = []

        if any(entry['failed'] for entry in entries):
            cls.remove_failed_packages(entries, get_installed_packages())

        # The newest transaction has no end: it may still be running, it is sent once ended, or followed by another one. With the
        # ones started in the same second (see below)
        if entries and entries[0]['event']['date_end'] == '':
            running = cls.get_start(entries[0]['event'])
            entries = [entry for entry in entries if cls.get_start(entry['event']) != running]

        for entry in entries:
            event = entry['event']

            if not any(event.get(state) for state in cls.INSTALLED + cls.REMOVED):
                print(' ignoring transaction of ' + event['date_start'] + ' ' + event['time_start'] + ': no package installed, updated or removed')
                continue

            # The reposerver identifies an event by its start date and time: it would ignore the second of two transactions
            # started in the same second (e.g. unattended-upgrades makes one transaction per package)
            if events and cls.get_start(events[-1]) == cls.get_start(event):
                events[-1] = cls.merge(event, events[-1])
            else:
                events.append(event)

        events.reverse()

        return events


    @staticmethod
    def get_start(event: dict) -> tuple:
        """Return the start date and time of an event, which identify it for the reposerver"""
        return event['date_start'], event['time_start']


    @staticmethod
    def get_versions(packages: list) -> set:
        """Return the name and version of each package"""
        return {(package['name'], package['version']) for package in packages}


    @classmethod
    def remove_failed_packages(cls, entries: list, installed_packages: list) -> None:
        """Remove from the failed transactions the packages that they have not changed: the package manager records what it was
        about to do

        A package may have been changed again since then (e.g. update that failed, then succeeded): what was installed at the end
        of each transaction is found from what is installed now, by undoing the more recent ones
        """
        installed = cls.get_versions(installed_packages)

        for entry in entries:
            event = entry['event']

            if entry['failed']:
                for state in [state for state in cls.INSTALLED + cls.REMOVED if state in event]:
                    event[state] = [
                        package for package in event[state]
                        if ((package['name'], package['version']) in installed) == (state in cls.INSTALLED)
                    ]

                    if not event[state]:
                        del event[state]

            # Before the transaction, failed or not: without the new versions, with the previous ones
            for state in cls.INSTALLED + cls.REMOVED:
                if state in cls.INSTALLED and state != 'reinstalled':
                    installed -= cls.get_versions(event.get(state, []))
                else:
                    installed |= cls.get_versions(event.get(state, []))

            installed |= cls.get_versions(entry['replaced'])


    @classmethod
    def merge(cls, first: dict, second: dict) -> dict:
        """Return a single event for two transactions started in the same second, given in the order they were made"""
        event = dict(first, date_end=second['date_end'] or first['date_end'], time_end=second['time_end'] or first['time_end'])

        if second['command'] not in ('', first['command']):
            event['command'] = '; '.join(command for command in (first['command'], second['command']) if command)

        for state in cls.INSTALLED + cls.REMOVED:
            packages = first.get(state, []) + [package for package in second.get(state, []) if package not in first.get(state, [])]

            if packages:
                event[state] = packages

        return event
