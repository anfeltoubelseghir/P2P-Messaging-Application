"""Session state machine: a peer can talk to only one other peer at a time."""

import re
import threading
from enum import Enum


class SessionState(Enum):
    IDLE = "IDLE"
    CALLING = "CALLING"
    RINGING = "RINGING"
    CONNECTED = "CONNECTED"


class SessionManager:

    def __init__(self):
        self.state = SessionState.IDLE
        self.current_peer = None
        self.call_id = None
        self.lock = threading.Lock()

    def start_call(self, peer_email, call_id):
        with self.lock:
            if self.state != SessionState.IDLE:
                return False
            self.state = SessionState.CALLING
            self.current_peer = peer_email
            self.call_id = call_id
            return True

    def receive_call(self, peer_email, call_id):
        with self.lock:
            if self.state != SessionState.IDLE:
                return False
            self.state = SessionState.RINGING
            self.current_peer = peer_email
            self.call_id = call_id
            return True

    def accept_call(self):
        with self.lock:
            if self.state != SessionState.RINGING:
                return False
            self.state = SessionState.CONNECTED
            return True

    def reject_call(self):
        with self.lock:
            if self.state != SessionState.RINGING:
                return False
            self._reset()
            return True

    def confirm_connection(self):
        with self.lock:
            if self.state != SessionState.CALLING:
                return False
            self.state = SessionState.CONNECTED
            return True

    def end_call(self):
        with self.lock:
            if self.state == SessionState.IDLE:
                return False
            self._reset()
            return True

    def _reset(self):
        self.state = SessionState.IDLE
        self.current_peer = None
        self.call_id = None

    def get_state(self):
        with self.lock:
            return self.state.value

    def is_busy(self):
        with self.lock:
            return self.state != SessionState.IDLE

    def is_connected_with(self, peer_email):
        with self.lock:
            if self.state != SessionState.CONNECTED or not self.current_peer:
                return False
            return (self._clean_email(self.current_peer)
                    == self._clean_email(peer_email))

    @staticmethod
    def _clean_email(value):
        """'<sip:Bob@x.com>;tag=1' / 'sip:bob@x.com' / 'Bob@x.com' -> 'bob@x.com'."""
        value = str(value).strip()
        match = re.search(r"sip:([^>;\s]+)", value)
        if match:
            value = match.group(1)
        return value.lower()
