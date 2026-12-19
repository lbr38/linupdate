# coding: utf-8

"""Reposerver agent: websocket client and package events monitoring."""

# Import libraries
import sys
import re
import time
import threading
import json
import queue
import random
import ssl
from pathlib import Path
from shutil import rmtree
import pyinotify
import websocket

# Import classes
from src.controllers.log_to_file import LogToFile
from src.controllers.module.module import Module
from src.controllers.module.reposerver.status import Status
from src.controllers.module.reposerver.config import Config
from src.controllers.module.reposerver.sender import Sender
from src.controllers.package.package import Package
from src.controllers.app.utils import Utils
from src.controllers.app.trigger import Trigger
from src.controllers.lock import Lock
from src.controllers.status import status_manager
from src.controllers.linupdate_exception import LinupdateException

class Agent:
    """Reposerver agent: websocket client and package events monitoring."""
    # Delay before reconnecting to the reposerver websocket (seconds): doubled after each connection attempt that failed
    # or did not last, up to the maximum, and back to the minimum after a connection that lasted WEBSOCKET_STABLE_DURATION
    WEBSOCKET_RECONNECT_MIN_DELAY = 5
    WEBSOCKET_RECONNECT_MAX_DELAY = 300
    WEBSOCKET_STABLE_DURATION = 60

    # Websocket ping sent to the reposerver (seconds): the connection is considered lost if the pong does not come in time.
    # Also needed to send messages from several threads with websocket-client < 1.0 (thread-safe sending only with ping)
    WEBSOCKET_PING_INTERVAL = 30
    WEBSOCKET_PING_TIMEOUT = 15

    # Interval between two heartbeat messages (seconds): the reposerver closes the connection of an agent that has the
    # 'heartbeat' capability when it receives nothing from it for a while
    HEARTBEAT_INTERVAL = 30

    # Response to a request not acknowledged by the reposerver: sent again after this delay (seconds), up to this number
    # of times
    REQUEST_RESPONSE_RESEND_DELAY = 60
    REQUEST_RESPONSE_MAX_SENDINGS = 10

    # Largest log sent with the response to a request, JSON encoded (the reposerver ignores the messages larger than 4 MB):
    # only the end of a larger log is sent
    RESPONSE_LOG_MAX_SIZE = 3 * 1024 * 1024

    # Live log of the request being processed, sent to a reposerver having the 'request-log' capability: new lines sent
    # every LIVE_LOG_INTERVAL seconds, by chunks of LIVE_LOG_MAX_CHUNK bytes at most
    LIVE_LOG_INTERVAL = 1
    LIVE_LOG_MAX_CHUNK = 64 * 1024

    # Features of this agent, sent to the reposerver when authenticating:
    # - request-ack: requests are acknowledged when received ('request-received' message), processed only once
    # - heartbeat: a 'heartbeat' message is sent every HEARTBEAT_INTERVAL seconds
    CAPABILITIES = ['request-ack', 'heartbeat']

    def __init__(self) -> None:
        self.module_controller = Module()
        self.config_controller = Config()
        self.reposerver_status_controller = Status()
        self.package_controller = Package()
        self.sender = Sender(self.reposerver_status_controller)

        # Set default values
        self.authenticated = False
        self.configuration = None
        self.log_file = None
        self.websocket = None
        self.delayed_processes = []
        self.inotify_is_running = False
        self.inotify_exception = None
        self.last_inotify_event_time = None
        self.websocket_thread = None
        self.websocket_stop = threading.Event()
        self.websocket_opened_at = None
        self.heartbeat_thread = None

        # Requests received from the reposerver, processed one at a time by the request worker thread
        self.request_queue = queue.Queue()
        self.request_worker_thread = None

        # Requests received and not processed yet (their Ids), and sendings of the responses not acknowledged yet by the
        # reposerver ({request Id: {'time': last sending time, 'count': number of sendings}})
        self.requests_lock = threading.Lock()
        self.active_requests = set()
        self.response_sendings = {}
        # Held while these responses are sent (main loop, or once authenticated): one sending at a time
        self.remaining_logs_lock = threading.Lock()

        # Features of the reposerver, sent when the authentication succeeds
        self.server_capabilities = []

        # Request being processed by the request worker thread (its Id), whose log is sent live
        self.live_log_lock = threading.Lock()
        self.live_log_thread = None
        self.processing_request = None
        self.processing_thread_id = None

        # Root directory for the requests logs
        self.request_dir = '/opt/linupdate/tmp/reposerver/requests'

        # Create the directories to store the logs if they do not exist
        if not Path(self.request_dir).is_dir():
            Path(self.request_dir).mkdir(parents=True, exist_ok=True)


    def run_general_checks(self) -> None:
        """General checks for running the agent"""
        enabled_modules = self.module_controller.get_enabled()

        # Checking that reposerver module is enabled, if not quit (but with error 0 because it could have been disabled on purpose)
        if 'reposerver' not in enabled_modules:
            print('[reposerver-agent] Reposerver module is disabled, quitting.')
            sys.exit(0)

        # Retrieving configuration
        self.configuration = self.config_controller.get_conf()

        # Checking that reposerver URL is set, if not quit
        if not self.configuration['reposerver']['url']:
            print('[reposerver-agent] Reposerver URL is not set. Quitting.')
            sys.exit(1)

        # Check that this host has an auth id and token
        if not self.configuration['client']['auth']['id'] or not self.configuration['client']['auth']['token']:
            print('[reposerver-agent] No authentication id and token set, is this host registered to a Repomanager server? Quitting.')
            sys.exit(1)

        # Checking that reposerver agent is enabled, if not quit (but with error 0 because it could have been disabled on purpose)
        if not self.configuration['agent']['enabled']:
            print('[reposerver-agent] Reposerver agent is disabled. Quitting.')
            sys.exit(0)

        # Checking that a log file exists for yum/dnf or apt
        if Path('/var/log/yum.log').is_file():
            self.log_file = '/var/log/yum.log'
        elif Path('/var/log/dnf.log').is_file():
            self.log_file = '/var/log/dnf.log'
        elif Path('/var/log/apt/history.log').is_file():
            self.log_file = '/var/log/apt/history.log'
        else:
            raise LinupdateException('no log file found for yum/dnf or apt')

        del enabled_modules


    def on_inotify_change(self, _ev) -> None:
        """Run functions when an inotify event is detected"""
        # If packages are being installed, then do nothing for now (package-info is triggered after the update)
        if Lock.is_locked('package', exclusive_only=True):
            return

        # Message for debugging
        # print('[reposerver-agent][debug] New event has been detected in ' + self.log_file + ' - triggering packages informations.')
        Trigger().create('package-info')


    def run_inotify_package_event(self) -> None:
        """Run inotify process to scan for package events"""
        print('[reposerver-agent] Starting package event monitoring from ' + self.log_file)

        try:
            # Set inotify process as running to prevent multiple processes from running
            self.inotify_is_running = True
            self.last_inotify_event_time = None

            watch_manager = pyinotify.WatchManager()
            # quiet=False => raise Exception
            watch_manager.add_watch(self.log_file, pyinotify.IN_CLOSE_WRITE, self.on_inotify_change, quiet=False)
            notifier = pyinotify.Notifier(watch_manager)
            notifier.loop()

        # If an exception is raised, then set inotify process as not running and store the exception to
        # be read by the main function (cannot raise an exception to be read by the main function, it does not work, so store it instead)
        except (pyinotify.WatchManagerError, Exception) as e:
            self.inotify_is_running = False
            self.inotify_exception = str(e)


    def send_message(self, message: dict) -> bool:
        """Send a message to the reposerver, from any thread. Return False if it could not be sent

        Only sent once authenticated: the reposerver refuses the other messages before
        """
        websocket_app = self.websocket

        if not self.authenticated or websocket_app is None:
            return False

        try:
            websocket_app.send(json.dumps(message))
        except Exception as e:
            print('[reposerver-agent] Could not send message to reposerver: ' + type(e).__name__ + ': ' + str(e))
            return False

        return True


    def set_request_status(self, request_id: str, status: str) -> None:
        """Set request status"""
        self.send_message({
            'response-to-request': {
                'request-id': request_id,
                'status': status
            }
        })


    def save_request_response(self, request_id: str, status: str, summary, error) -> None:
        """Save the response of a processed request in its directory, next to its log

        The response is sent from these files, and sent again until the reposerver acknowledges it
        """
        request_dir = self.request_dir + '/' + request_id

        if summary:
            with open(request_dir + '/summary', 'w', encoding='utf-8') as file:
                json.dump(summary, file)

        if error:
            with open(request_dir + '/error', 'w', encoding='utf-8') as file:
                file.write(error)

        # Written last: a request directory without status is a request that has been interrupted
        with open(request_dir + '/status', 'w', encoding='utf-8') as file:
            file.write(status)


    def read_request_response(self, request_id: str) -> dict:
        """Return the response of a processed request, read from its files"""
        request_dir = self.request_dir + '/' + request_id
        response = {'request-id': request_id}

        with open(request_dir + '/status', 'r', encoding='utf-8') as file:
            response['status'] = file.read().strip()

        if Path(request_dir + '/summary').is_file():
            with open(request_dir + '/summary', 'r', encoding='utf-8') as file:
                response['summary'] = json.load(file)

        if Path(request_dir + '/error').is_file():
            with open(request_dir + '/error', 'r', encoding='utf-8') as file:
                response['error'] = file.read().strip()

        if Path(request_dir + '/log').is_file():
            try:
                with open(request_dir + '/log', 'r', encoding='utf-8', errors='replace') as file:
                    # Get log content and remove ANSI escape codes
                    response['log'] = self.truncate_log(Utils().clean_log(file.read()))
            except Exception as e:
                # If content could not be read, then generate an error message
                response['log'] = 'Error: could not read log file: ' + str(e)

        return response


    @classmethod
    def truncate_log(cls, log: str) -> str:
        """Return the log, or only its end if it is too large to be sent to the reposerver"""
        if len(json.dumps(log)) <= cls.RESPONSE_LOG_MAX_SIZE:
            return log

        # Some room for the note
        while len(json.dumps(log)) > cls.RESPONSE_LOG_MAX_SIZE - 100:
            log = log[len(log) // 4:]

        # From the beginning of a line
        log = log[log.find('\n') + 1:]

        return '[Log too large, only its end is sent]\n' + log


    def send_request_response(self, request_id: str) -> None:
        """Send the response of a processed request, read from its files

        The files are kept until the reposerver acknowledges the response (see request_response_received()), it is sent
        again otherwise (see send_remaining_requests_logs())
        """
        # Read before being recorded as sent: from then on, an acknowledgement deletes the files
        response = self.read_request_response(request_id)

        with self.requests_lock:
            self.active_requests.discard(request_id)
            previous_sending = self.response_sendings.get(request_id)
            self.response_sendings[request_id] = {
                'time': time.time(),
                'count': (previous_sending['count'] if previous_sending else 0) + 1
            }

        if self.send_message({'response-to-request': response}):
            return

        # Not sent (not authenticated, connection lost): sent again once authenticated (see send_remaining_requests_logs())
        with self.requests_lock:
            if previous_sending is None:
                self.response_sendings.pop(request_id, None)
            else:
                self.response_sendings[request_id] = previous_sending


    def send_remaining_requests_logs(self) -> None:
        """Send the responses of the processed requests that the reposerver has not acknowledged

        Their files remain until then: response not sent (connection lost, agent restarted...), or sent but not
        acknowledged. A response is sent again after REQUEST_RESPONSE_RESEND_DELAY seconds, up to
        REQUEST_RESPONSE_MAX_SENDINGS times. A request interrupted by the end of the agent process is reported as failed.
        Called by the main loop and once authenticated: a call made while another one is running returns at once
        """
        # Quit if not authenticated to the reposerver
        if not self.authenticated:
            return

        if not self.remaining_logs_lock.acquire(blocking=False): # pylint: disable=consider-using-with
            return

        try:
            self.send_unacknowledged_responses()
        finally:
            self.remaining_logs_lock.release()


    def send_unacknowledged_responses(self) -> None:
        """Send the responses of the requests found in the requests directory (see send_remaining_requests_logs())"""
        try:
            # Get all requests directories, ordered by name (request id)
            requests_dirs = sorted(Path(self.request_dir).iterdir(), key=lambda x: x.name)
        except Exception as e:
            print('[reposerver-agent] Error: could not list requests directories: ' + str(e))
            return

        with self.requests_lock:
            # Forget the sendings of the responses whose files have been deleted
            for request_id in list(self.response_sendings):
                if not Path(self.request_dir + '/' + request_id).is_dir():
                    del self.response_sendings[request_id]

        for request_dir in requests_dirs:
            request_id = request_dir.name

            try:
                # Only the directories of the requests (named after their Id)
                if not request_dir.is_dir() or not re.fullmatch(r'[0-9]+', request_id):
                    continue

                with self.requests_lock:
                    # Request waiting to be processed or being processed: its response is sent once it is done
                    if request_id in self.active_requests:
                        continue

                    sending = self.response_sendings.get(request_id)

                # If the directory is empty, then delete it
                if not any(request_dir.iterdir()):
                    rmtree(request_dir)
                    continue

                # Response sent recently: wait for its acknowledgement
                if sending is not None and time.time() - sending['time'] < self.REQUEST_RESPONSE_RESEND_DELAY:
                    continue

                if sending is not None and sending['count'] >= self.REQUEST_RESPONSE_MAX_SENDINGS:
                    print('[reposerver-agent] Response to request #' + request_id + ' sent ' + str(sending['count']) + ' times without acknowledgement from the reposerver, giving up')
                    with self.requests_lock:
                        self.response_sendings.pop(request_id, None)
                    rmtree(request_dir)
                    continue

                # A request is active until its status is saved: a request directory without status comes from a previous
                # agent process, stopped before the end of the request (or before it started)
                if not Path(str(request_dir) + '/status').is_file():
                    print('[reposerver-agent] Request #' + request_id + ' has been interrupted (agent stopped while processing it), reporting it as failed')
                    self.save_request_response(request_id, 'failed', None, 'request interrupted, the agent stopped while processing it')

                print('[reposerver-agent] Sending ' + ('again ' if sending else '') + 'the response to request #' + request_id)
                self.send_request_response(request_id)

            # Files deleted meanwhile: the reposerver has acknowledged the response
            except FileNotFoundError:
                continue
            except Exception as e:
                print('[reposerver-agent] Error: could not send the response to request #' + request_id + ': ' + str(e))


    def request_response_received(self, request_id: str) -> None:
        """Delete the files of a request whose response the reposerver has received"""
        with self.requests_lock:
            # Acknowledgement of a status sent while the request was processed (running): the response is still to send
            if request_id not in self.response_sendings:
                return

            del self.response_sendings[request_id]

            if Path(self.request_dir + '/' + request_id).is_dir():
                rmtree(self.request_dir + '/' + request_id)


    def websocket_on_message(self, _ws, message) -> None:
        """On message received from the websocket

        Runs in the websocket thread, which must stay free to read the next messages and answer the pings: the requests
        are processed by the request worker thread (see request_worker())
        """
        try:
            # Decode JSON message
            message = json.loads(message)

            if not isinstance(message, dict):
                raise ValueError('not a JSON object')
        except ValueError as e:
            print('[reposerver-agent] Received an invalid message from reposerver: ' + str(e))
            return

        try:
            # If the message contains 'request'
            if 'request' in message:
                # Case the request is 'authenticate', then authenticate to the reposerver
                if message['request'] == 'authenticate':
                    self.authenticate()
                else:
                    self.receive_request(message)

            # If the message contains 'info'
            if 'info' in message:
                print('[reposerver-agent] Received info message from reposerver: ' + str(message['info']))

                # If the message is 'Authentication successful', then set authenticated to True
                if message['info'] == 'Authentication successful':
                    self.server_capabilities = self.get_server_capabilities(message)
                    self.authenticated = True
                    self.sender.reset_retry()

                    # Responses not sent yet (e.g. interrupted request) sent now, the main loop may be busy sending the
                    # packages informations, and from another thread: this one must keep reading the messages
                    self.start_thread(None, self.send_remaining_requests_logs)

                # If the message is 'Request response received', then delete the files of the request
                if message['info'] == 'Request response received' and 'request-id' in message:
                    self.request_response_received(str(message['request-id']))

            # If the message contains 'error'
            if 'error' in message:
                print('[reposerver-agent] Received error message from reposerver: ' + str(message['error']))

        # Never raise: websocket-client would close the connection (older versions) or ignore the exception
        except Exception as e:
            print('[reposerver-agent] Error while processing a message from reposerver: ' + type(e).__name__ + ': ' + str(e))


    @staticmethod
    def get_server_capabilities(message: dict) -> list:
        """Return the features of the reposerver sent with the authentication success message (none for older reposervers)"""
        capabilities = message.get('capabilities')

        if not isinstance(capabilities, list):
            return []

        return [capability for capability in capabilities if isinstance(capability, str)]


    def authenticate(self) -> None:
        """Authenticate to the reposerver, with the id and token of this host"""
        print('[reposerver-agent] Authenticating to the reposerver')

        self.websocket.send(json.dumps({
            'response-to-request': {
                'request': 'authenticate',
                'auth-id': self.configuration['client']['auth']['id'],
                'token': self.configuration['client']['auth']['token'],
                # Features of this agent, the reposerver uses them if it knows them
                'capabilities': self.CAPABILITIES
            }
        }))


    def receive_request(self, message: dict) -> None:
        """Acknowledge a request received from the reposerver and queue it for the request worker"""
        if 'request-id' not in message:
            print('[reposerver-agent] Received a request without Id from reposerver, ignored: ' + str(message['request']))
            return

        request_id = str(message['request-id'])

        # The request Id names the directory of the request files
        if not re.fullmatch(r'[0-9]+', request_id):
            print('[reposerver-agent] Received a request with an invalid Id from reposerver, ignored')
            return

        with self.requests_lock:
            # A request is sent again if the reposerver has not received its acknowledgement (e.g. connection lost):
            # it is processed only once, its directory remains until the reposerver has received its response
            already_received = request_id in self.active_requests or Path(self.request_dir + '/' + request_id).is_dir()

            if not already_received:
                Path(self.request_dir + '/' + request_id).mkdir(parents=True, exist_ok=True)
                self.active_requests.add(request_id)

                # The request directory is never empty: an empty directory comes from an older agent version
                with open(self.request_dir + '/' + request_id + '/request', 'w', encoding='utf-8') as file:
                    json.dump(message, file)

        # Acknowledge the request, the reposerver sends it again otherwise
        self.send_message({'request-received': {'request-id': request_id}})

        if already_received:
            print('[reposerver-agent] Request #' + request_id + ' has already been received, not processed again')
            return

        self.request_queue.put(message)


    def request_worker(self) -> None:
        """Process the requests received from the reposerver, one at a time, in the order received"""
        while True:
            self.process_requests(self.request_queue.get())


    def process_requests(self, message: dict) -> None:
        """Process a request, then the next ones already received"""
        # Lock to prevent service restart while processing the requests
        request_lock = Lock('reposerver-request')

        try:
            request_lock.acquire()
        except Exception as e:
            print('[reposerver-agent] Error: ' + str(e))

        try:
            self.process_request(message)

            # Processed under the same lock: the service does not restart between two requests
            while not self.request_queue.empty():
                self.process_request(self.request_queue.get())

        # If all goes well or if an exception is raised, then release the lock
        finally:
            request_lock.release()


    def process_request(self, message: dict) -> None:
        """Process a request received from the reposerver, then send its response"""
        request_id = str(message['request-id'])
        summary = None
        error = None

        try:
            try:
                # The request may have waited for the previous ones
                self.set_request_status(request_id, 'running')

                # Send its log live (see live_log())
                with self.live_log_lock:
                    self.processing_request = request_id
                    self.processing_thread_id = threading.get_ident()
                    status_manager.clear_thread_message()

                summary = self.run_request(message, self.request_dir + '/' + request_id + '/log')

                # If request was successful
                status = 'completed'

            # If request failed
            except Exception as e:
                print('[reposerver-agent] Error: ' + str(e))
                status = 'failed'
                error = str(e)

            # The live log stops before the response is sent: the response carries the whole log
            finally:
                with self.live_log_lock:
                    self.processing_request = None

            # First, save the response to files, in case it cannot be sent: it will be sent later
            self.save_request_response(request_id, status, summary, error)

            # Then try to send it
            self.send_request_response(request_id)

        except Exception as e:
            print('[reposerver-agent] Error: could not save or send the response to request #' + request_id + ': ' + str(e))

        finally:
            with self.requests_lock:
                self.active_requests.discard(request_id)


    def run_request(self, message: dict, log: str):
        """Run a request received from the reposerver, logging its output to the log file. Return its summary, if any"""
        request = message['request']

        # Case the request is 'request-general-infos', then send general informations to the reposerver
        if request == 'request-general-infos':
            print('[reposerver-agent] Reposerver requested general informations')

            # Log everything to the log file
            with LogToFile(log):
                self.reposerver_status_controller.send_general_info()

            return None

        # Case the request is 'request-packages-infos', then send packages informations to the reposerver
        if request == 'request-packages-infos':
            print('[reposerver-agent] Reposerver requested packages informations')

            # Log everything to the log file
            with LogToFile(log):
                self.reposerver_status_controller.send_packages_info()

            return None

        # Case the request is 'request-all-packages-update', then update all packages
        # Case the request is 'request-packages-update', then update a list of specific packages
        # A list of packages must be provided in the message
        if request in ('request-all-packages-update', 'request-packages-update'):
            data = message['data'] if isinstance(message.get('data'), dict) else {}
            packages = []

            if request == 'request-all-packages-update':
                print('[reposerver-agent] Reposerver requested all packages update')
            else:
                print('[reposerver-agent] Reposerver requested to update a list of packages')
                packages = data.get('packages') or []

                # If no list of packages is provided, there is nothing to update
                if not packages:
                    return None

            params = self.get_update_params(data)

            # Log everything to the log file
            with LogToFile(log):
                self.package_controller.update(packages, True, params['ignore-exclusions'], False, params['full-upgrade'], params['keep-config-files'], False, params['dry-run'])

                # TODO
                # Restart/reload services if the user said so
                # Execute reposever post-update actions

            # Trigger package-info sending
            Trigger().create('package-info')

            # Send a summary to the reposerver, with the summary of the update (number of packages updated or failed)
            return self.package_controller.summary

        # Case the request is 'update-profile', then retrieve profile configuration from the reposerver
        if request == 'update-profile':
            print('[reposerver-agent] Reposerver requested to update profile configuration')

            # Log everything to the log file
            with LogToFile(log):
                self.config_controller.get_profile_packages_conf()
                self.config_controller.get_profile_repos()

            return None

        raise LinupdateException('unknown request sent by reposerver: ' + str(request))


    @staticmethod
    def get_update_params(data: dict) -> dict:
        """Return the package update parameters of a request, default values for the missing ones"""
        params = {
            'dry-run': False,
            'ignore-exclusions': False,
            'keep-config-files': True,
            'full-upgrade': False
        }

        update_params = data.get('update-params')

        if isinstance(update_params, dict):
            for param in params:
                if param in update_params:
                    params[param] = Utils().string_to_boolean(update_params[param])

        return params


    def live_log(self) -> None:
        """Send the log of the request being processed to the reposerver as it grows, with its progress"""
        state = None

        while not self.websocket_stop.wait(self.LIVE_LOG_INTERVAL):
            try:
                state = self.send_live_log(state)
            except Exception as e:
                print('[reposerver-agent] Error while sending the live log of the request: ' + type(e).__name__ + ': ' + str(e))
                state = None


    def send_live_log(self, state):
        """Send the new lines of the log of the request being processed, and its progress if it has changed, to a
        reposerver having the 'request-log' capability. Return the state of the live log, for the next call

        Each chunk has its offset in the log received by the reposerver, which writes it there: a chunk sent again
        replaces the same part of the log. The log is sent again from its beginning on a new connection
        """
        with self.live_log_lock:
            request_id = self.processing_request

            if request_id is None or 'request-log' not in self.server_capabilities:
                return None

            # New request or new connection: from the beginning of the log
            if state is None or state['request-id'] != request_id or state['websocket'] is not self.websocket:
                state = {'request-id': request_id, 'websocket': self.websocket, 'read': 0, 'sent': 0, 'progress': None}

            message = {'request-id': request_id}

            read, data = self.read_log_chunk(self.request_dir + '/' + request_id + '/log', state['read'])

            if data:
                message['offset'] = state['sent']
                message['data'] = data

            # Last status message of the request (e.g. 'Updating packages (3/12)')
            progress = status_manager.get_thread_message(self.processing_thread_id)

            if progress and progress != state['progress']:
                message['progress'] = progress

            # Nothing to send (or only ANSI escape codes read)
            if len(message) == 1:
                state['read'] += read
                return state

            if self.send_message({'request-log': message}):
                state['read'] += read
                state['sent'] += len(data.encode('utf-8'))
                state['progress'] = message.get('progress', state['progress'])

            return state


    def read_log_chunk(self, path: str, offset: int):
        """Read the complete lines of a log file from an offset, LIVE_LOG_MAX_CHUNK bytes at most. Return the number of
        bytes read and the lines read, cleaned as the final log of the request (see read_request_response)"""
        try:
            with open(path, 'rb') as file:
                # The byte before the offset too, to clean the lines read as in the whole log
                file.seek(max(offset - 1, 0))
                previous = file.read(1) if offset > 0 else b''
                data = file.read(self.LIVE_LOG_MAX_CHUNK)
        except FileNotFoundError:
            return 0, ''

        # Only the complete lines: the last one may still be written
        end = data.rfind(b'\n') + 1

        # A line longer than a chunk is sent in several parts, cut between two characters
        if end == 0 and len(data) == self.LIVE_LOG_MAX_CHUNK:
            end = len(data)
            while end > len(data) - 3:
                try:
                    data[:end].decode('utf-8')
                    break
                except UnicodeDecodeError:
                    end -= 1

            # and never inside a '\r\n' line break
            if data[end - 1:end] == b'\r':
                end -= 1

        # Line breaks of the final log, read in text mode: '\r\n' and '\r' (written by apt before each line) become '\n'
        text = data[:end].decode('utf-8', errors='replace').replace('\r\n', '\n').replace('\r', '\n')

        # Lines read after a line break: cleaned with it, clean_log removes the blank line before a '|' line
        if previous in (b'\n', b'\r'):
            return end, Utils().clean_log('\n' + text)[1:]

        return end, Utils().clean_log(text)


    def heartbeat(self) -> None:
        """Send a heartbeat message to the reposerver at regular intervals while authenticated

        The reposerver closes the connection of an agent from which it receives nothing for a while (e.g. connection lost
        without being closed, host powered off), the agent then reconnects
        """
        while not self.websocket_stop.wait(self.HEARTBEAT_INTERVAL):
            if self.authenticated:
                self.send_message({'heartbeat': {}})


    def websocket_on_error(self, _ws, error) -> None:
        """On error from the websocket"""
        # Only print the error, never raise: websocket-client ignores an exception raised here (>= 1.9.0) or stops
        # with it (older versions). If the connection is lost, websocket_client() opens a new one

        # websocket-client >= 1.9.0 passes here the close frame sent by the reposerver (and no longer passes its status
        # code and message to websocket_on_close)
        if isinstance(error, websocket.ABNF):
            close_status_code = None
            close_msg = None
            if len(error.data) >= 2:
                close_status_code = int.from_bytes(error.data[:2], 'big')
                close_msg = error.data[2:].decode('utf-8', 'replace')
            print('[reposerver-agent] Reposerver has closed the websocket connection' + self.websocket_close_details(close_status_code, close_msg))
            return

        # Connection refused by the reposerver or its reverse proxy (e.g. HTTP 502 while the reposerver websocket server
        # is stopped): only print the HTTP status, not the response headers and body
        if isinstance(error, websocket.WebSocketBadStatusException):
            print('[reposerver-agent] Reposerver websocket error: connection refused with HTTP status ' + str(error.status_code))
            return

        print('[reposerver-agent] Reposerver websocket error: ' + type(error).__name__ + ': ' + str(error))


    def websocket_on_close(self, _ws, close_status_code=None, close_msg=None) -> None:
        """On websocket connection closed"""
        self.authenticated = False

        # Also called when the connection could not be opened, the error has then already been printed
        if self.websocket_opened_at is None:
            return

        print('[reposerver-agent] Reposerver websocket connection closed' + self.websocket_close_details(close_status_code, close_msg))


    @staticmethod
    def websocket_close_details(close_status_code, close_msg) -> str:
        """Return the status code and message of a websocket close frame as text, if the reposerver has sent one"""
        details = ''
        if close_status_code is not None:
            details += ' with status code ' + str(close_status_code)
        if close_msg:
            details += ' and message: ' + str(close_msg)
        return details


    def websocket_on_open(self, _ws) -> None:
        """On websocket connection opened"""
        print('[reposerver-agent] Opened connection with reposerver')
        self.websocket_opened_at = time.time()

        # Send connection type to the reposerver
        self.websocket.send(
            json.dumps({
                'connection-type': 'host'
            })
        )


    def websocket_connect(self) -> None:
        """Open a websocket connection to the reposerver and process its messages until the connection is closed"""
        # Replace http:// by ws://, or https:// by wss:// (only the scheme, not the rest of the URL)
        reposerver_ws_url = re.sub(r'^http', 'ws', self.configuration['reposerver']['url'])

        # Verify the reposerver certificate only if the HTTP requests do (websocket-client verifies it by default)
        sslopt = None
        if not self.config_controller.get_verify_ssl():
            sslopt = {'cert_reqs': ssl.CERT_NONE}

        # Set to True for debugging
        websocket.enableTrace(False)

        # Open websocket connection
        # Using lambda to pass arguments to the functions, this is necessary for older versions of python websocket
        # pylint: disable=unnecessary-lambda
        self.websocket = websocket.WebSocketApp(reposerver_ws_url + '/ws',
                        on_open=lambda ws: self.websocket_on_open(ws),
                        on_message=lambda ws, message: self.websocket_on_message(ws, message),
                        on_error=lambda ws, error: self.websocket_on_error(ws, error),
                        on_close=lambda ws, close_status_code, close_msg: self.websocket_on_close(ws, close_status_code, close_msg))
        # pylint: enable=unnecessary-lambda

        # Clean version but not working with older versions of python websocket:
        # Open websocket connection
        # self.websocket = websocket.WebSocketApp(reposerver_ws_url + '/ws',
        #                             on_open=self.websocket_on_open,
        #                             on_message=self.websocket_on_message,
        #                             on_error=self.websocket_on_error,
        #                             on_close=self.websocket_on_close)

        # Run websocket, returns once the connection is closed or lost (including when the reposerver does not answer the pings)
        self.websocket.run_forever(sslopt=sslopt, ping_interval=self.WEBSOCKET_PING_INTERVAL, ping_timeout=self.WEBSOCKET_PING_TIMEOUT)


    def websocket_client(self) -> None:
        """Keep a websocket connection opened with the reposerver: open a new one each time it is closed or lost"""
        delay = self.WEBSOCKET_RECONNECT_MIN_DELAY

        while not self.websocket_stop.is_set():
            self.websocket_opened_at = None

            try:
                self.websocket_connect()
            except Exception as e:
                print('[reposerver-agent] Reposerver websocket connection failed: ' + type(e).__name__ + ': ' + str(e))

            self.authenticated = False

            # After a connection that lasted, reconnect quickly (e.g. reposerver restart), otherwise wait longer each time
            if self.websocket_opened_at is not None and time.time() - self.websocket_opened_at >= self.WEBSOCKET_STABLE_DURATION:
                delay = self.WEBSOCKET_RECONNECT_MIN_DELAY

            # Randomize the delay (+/- 20%) so that the agents of all hosts do not reconnect at the same time
            wait = delay * random.uniform(0.8, 1.2)
            print('[reposerver-agent] Reconnecting to reposerver websocket in ' + str(round(wait)) + ' seconds')

            if self.websocket_stop.wait(wait):
                break

            delay = min(delay * 2, self.WEBSOCKET_RECONNECT_MAX_DELAY)


    @staticmethod
    def start_thread(thread, target):
        """Start a daemon thread running target, unless the given thread is still running. Return the running thread"""
        if thread is not None and thread.is_alive():
            return thread

        thread = threading.Thread(target=target)
        thread.daemon = True
        thread.start()

        return thread


    def main(self) -> None:
        """Reposerver agent main function"""
        # Executing regular tasks
        while True:
            # Checking that all the necessary elements are present for the agent execution.
            # This is checked every time in case that a configuration change has been made in the configuration file
            self.run_general_checks()

            # If agent listening is enabled, open websocket, before sending the informations below (long with dnf, one
            # command per history entry): meanwhile, the agent receives the requests and reports the interrupted ones
            if self.configuration['agent']['listen']['enabled']:
                # The websocket client reconnects by itself, start it again only if its thread has stopped
                self.websocket_thread = self.start_thread(self.websocket_thread, self.websocket_client)

                # Requests received from the reposerver are processed in their own thread, the websocket thread
                # must stay free to receive messages and answer the pings
                self.request_worker_thread = self.start_thread(self.request_worker_thread, self.request_worker)
                self.heartbeat_thread = self.start_thread(self.heartbeat_thread, self.heartbeat)
                self.live_log_thread = self.start_thread(self.live_log_thread, self.live_log)

                # If some requests logs were not sent (because the program crashed or the reposerver was unavailable for eg), then send them now
                self.send_remaining_requests_logs()

            # Informations sent to the reposerver at startup, then every hour, and when triggered by a package event.
            # Before the start of the package events monitoring: at startup, the commands of the sending would trigger it
            with self.requests_lock:
                requests_active = bool(self.active_requests)
            self.sender.send(requests_active)

            # If no inotify process is running, then execute it in background
            if not self.inotify_is_running:
                try:
                    # If there was an exception in the last inotify process, then raise it
                    if self.inotify_exception:
                        raise LinupdateException(self.inotify_exception)

                    thread = threading.Thread(target=self.run_inotify_package_event)
                    thread.daemon = True
                    thread.start()
                except Exception as e:
                    raise LinupdateException('package event monitoring failed: ' + str(e)) from e

            # Sleep 5 seconds before next loop
            time.sleep(5)
