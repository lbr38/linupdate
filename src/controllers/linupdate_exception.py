# coding: utf-8

"""Exceptions raised on linupdate errors."""

class LinupdateException(Exception):
    """Custom exception class for linupdate errors"""

class PartialSendingException(LinupdateException):
    """Some informations could not be sent to the reposerver (not readable on the host, or refused), the other ones have been"""

class ServiceStopException(LinupdateException):
    """The linupdate service is being stopped, the next packages are not updated"""
