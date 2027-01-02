# coding: utf-8

"""HTTP requests to the reposerver API (v3)."""

# Import libraries
import json
from typing import Any
import requests
import urllib3
from colorama import Fore, Style

# Import classes
from src.controllers.linupdate_exception import LinupdateException

# Path of the reposerver API, to append to the reposerver URL
API_PATH = '/api/v3'

# Older reposervers do not provide the API v3: their response to its routes is the web interface or a 404 error
API_REQUIREMENT = 'the reposerver must be Repomanager 6.3.0 or later (API v3)'

class HttpRequestError(LinupdateException):
    """HTTP error response, or unexpected one (e.g. maintenance page), with its status code (e.g. 404 for a route that an older
    reposerver does not provide)"""
    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code

class HttpRequest:
    """Send HTTP requests to the reposerver API and parse its JSON responses."""
    def __init__(self, verify_ssl: bool = True) -> None:
        self.quiet = False
        self.verify_ssl = verify_ssl

        # If SSL verification is disabled, disable warnings
        if not self.verify_ssl:
            urllib3.disable_warnings()

    def get(self, url: str, auth_id: str, token: str, connection_timeout: int = 5, read_timeout: int = 3) -> Any:
        """GET request to the API with Id and token, return the data of the response"""
        response = requests.get(url,
                                headers = self.host_headers(auth_id, token),
                                timeout = (connection_timeout, read_timeout),
                                verify = self.verify_ssl)

        return self.request_parse_result(response)


    def post_token(self, url: str, api_key: str, data, connection_timeout: int = 5, read_timeout: int = 3) -> Any:
        """POST request to the API with API key, return the data of the response"""
        response = requests.post(url,
                                 data = json.dumps(data),
                                 headers = {'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json'},
                                 timeout = (connection_timeout, read_timeout),
                                 verify = self.verify_ssl)

        del data, api_key, url

        return self.request_parse_result(response)


    def put(self, url: str, auth_id: str, token: str, data, connection_timeout: int = 5, read_timeout: int = 3) -> Any:
        """PUT request to the API with Id and token, return the data of the response"""
        headers = self.host_headers(auth_id, token)
        headers['Content-Type'] = 'application/json'

        response = requests.put(url,
                                data = json.dumps(data),
                                headers = headers,
                                timeout = (connection_timeout, read_timeout),
                                verify = self.verify_ssl)

        del data, auth_id, token, url, headers

        return self.request_parse_result(response)


    def delete(self, url: str, auth_id: str, token: str, connection_timeout: int = 5, read_timeout: int = 3) -> Any:
        """DELETE request to the API with Id and token, return the data of the response"""
        response = requests.delete(url,
                                   headers = self.host_headers(auth_id, token),
                                   timeout = (connection_timeout, read_timeout),
                                   verify = self.verify_ssl)

        del auth_id, token, url

        return self.request_parse_result(response)


    def get_text(self, url: str, connection_timeout: int = 5, read_timeout: int = 3) -> str:
        """GET request outside of the API (e.g. public IP service), return the content of the response"""
        response = requests.get(url, timeout = (connection_timeout, read_timeout), verify = self.verify_ssl)

        self.raise_for_status(response)

        return response.text


    def download(self, url: str, path: str, connection_timeout: int = 5, read_timeout: int = 3) -> None:
        """Download file from URL"""
        # Send GET request to URL
        response = requests.get(url, timeout = (connection_timeout, read_timeout), verify = self.verify_ssl)

        self.raise_for_status(response)

        # Write content to file
        with open(path, 'wb') as file:
            file.write(response.content)

        del path, url, response


    @staticmethod
    def host_headers(auth_id: str, token: str) -> dict:
        """Return the headers authenticating the host with its Id and token"""
        return {'Authorization': 'Host ' + auth_id + ':' + token}


    @staticmethod
    def raise_for_status(response) -> None:
        """Raise an exception if the response is an HTTP error"""
        try:
            response.raise_for_status()
        except requests.exceptions.HTTPError as e:
            raise HttpRequestError('HTTP request error: ' + str(e), response.status_code) from e


    def request_parse_result(self, response) -> Any:
        """Parse a response of the API and return its data

        Success: {"data": ..., "meta": {"message": ...}}, the message is printed if not quiet
        Error: Problem Details object (RFC 9457), its detail is the error message
        """
        try:
            body = response.json()
        except ValueError:
            body = None

        # URL requested, before redirections (e.g. an older reposerver redirects to its login page)
        url = response.history[0].url if response.history else response.url

        if not response.ok:
            if isinstance(body, dict) and isinstance(body.get('detail'), str) and body['detail'].strip() != '':
                raise HttpRequestError(body['detail'].strip(), response.status_code)

            # No route matching (reverse proxy or older reposerver)
            if response.status_code in (404, 405):
                raise HttpRequestError('HTTP request error: ' + str(response.status_code) + ' for url ' + url + ', ' + API_REQUIREMENT, response.status_code)

            self.raise_for_status(response)

        if not isinstance(body, dict) or 'data' not in body:
            raise HttpRequestError('unexpected response from ' + url + ', ' + API_REQUIREMENT, response.status_code)

        # Print response message if not quiet
        meta = body.get('meta')
        if not self.quiet and isinstance(meta, dict) and isinstance(meta.get('message'), str) and meta['message'] != '':
            print('  ' + Fore.GREEN + '✔' + Style.RESET_ALL + ' ' + meta['message'])

        return body['data']
