"""Application logic without any GUI.

The GUI (main.py) and the automated tests both drive this class.  It owns the
discovery service, the SIP agent, the session state machine and the RTP chat,
and reports what happens through an "events" object (every method optional):

    peers_changed(peers)            list of online peers (sorted by e-mail)
    discovery_status(running)       bool
    incoming_call(info, respond)    respond(True/False) accepts / declines
    incoming_closed()               the caller cancelled or nobody answered
    ringing()                       the callee's phone is ringing
    call_failed(message)            outgoing call did not succeed
    chat_started(peer)              session established, chat socket open
    chat_message(sender, text)
    chat_ended(reason)              the remote side hung up / ACK was lost
    error(message)

All events are raised from background threads; the GUI marshals them to the
Tk thread.
"""

import threading
import uuid

from config import SIP_PORT, CHAT_PORT, RTP_PAYLOAD_TYPE
from chat import P2PChat
from discovery import PeerDiscovery
from netutil import local_ip_for
from session import SessionManager
from sip_messages import parse_status, uri_user
from sip_transport import SIPAgent


class P2PController:

    def __init__(self, email, events, sip_port=SIP_PORT, rtp_port=CHAT_PORT,
                 discovery_options=None, agent_options=None):
        self.email = email.strip().lower()
        self.events = events
        self.sip_port = sip_port
        self.rtp_port = rtp_port
        self.discovery_options = discovery_options or {}
        self.agent_options = agent_options or {}

        self.session = SessionManager()
        self.agent = None
        self.discovery = None
        self.chat = None
        self.active_peer = None

        self.online_peers = {}
        self.lock = threading.RLock()

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _emit(self, name, *args):
        handler = getattr(self.events, name, None)
        if handler:
            try:
                handler(*args)
            except Exception as error:
                print(f"Event handler '{name}' failed:", error)

    # ------------------------------------------------------------------
    # life cycle
    # ------------------------------------------------------------------

    def start(self, with_discovery=True):
        """Start the SIP agent (raises OSError) and, optionally, discovery."""
        self.agent = SIPAgent(
            self.email, self.session,
            on_incoming=self._on_incoming,
            on_ended=self._on_remote_ended,
            on_established=self._on_established,
            on_incoming_closed=lambda: self._emit("incoming_closed"),
            on_ringing=lambda: self._emit("ringing"),
            sip_port=self.sip_port, rtp_port=self.rtp_port,
            **self.agent_options)
        self.agent.start()

        if with_discovery:
            self.start_discovery()

    def start_discovery(self):
        if self.discovery and self.discovery.running:
            return
        self.online_peers.clear()
        discovery = PeerDiscovery(self.email, self._on_discovery_event,
                                  sip_port=self.sip_port,
                                  **self.discovery_options)
        discovery.start()                      # may raise RuntimeError
        self.discovery = discovery
        self._emit("discovery_status", True)

    def stop_discovery(self):
        if self.discovery:
            self.discovery.stop()
            self.discovery = None
        self.online_peers.clear()
        self._emit("peers_changed", [])
        self._emit("discovery_status", False)

    def stop(self):
        """Hang up (waiting for the BYE answer), then stop every service."""
        if self.session.get_state() == "CONNECTED" and self.agent:
            self._stop_chat()
            self.agent.end_call()
        elif self.session.get_state() == "CALLING" and self.agent:
            self.agent.cancel_call()
        self._stop_chat()
        if self.discovery:
            self.discovery.stop()
            self.discovery = None
        if self.agent:
            self.agent.stop()
            self.agent = None
        self.session.end_call()

    # ------------------------------------------------------------------
    # discovery
    # ------------------------------------------------------------------

    def _on_discovery_event(self, event, peer):
        with self.lock:
            if event == "online":
                self.online_peers[peer["peer_id"]] = peer.copy()
            else:
                self.online_peers.pop(peer["peer_id"], None)
        self._emit("peers_changed", self.peers())

    def peers(self):
        with self.lock:
            return sorted((p.copy() for p in self.online_peers.values()),
                          key=lambda p: p["email"].lower())

    # ------------------------------------------------------------------
    # outgoing call
    # ------------------------------------------------------------------

    def connect(self, peer):
        """Start a call to a peer dict. Returns an error string or None."""
        if not self.agent:
            return "SIP agent is not running."
        if peer["email"].lower() == self.email:
            return "You cannot call yourself."
        if not self.session.start_call(peer["email"], uuid.uuid4().hex):
            return "You can communicate with only one peer at a time."

        threading.Thread(target=self._outgoing_call, args=(peer,),
                         daemon=True).start()
        return None

    def cancel_call(self):
        return bool(self.agent and self.agent.cancel_call())

    def _outgoing_call(self, peer):
        try:
            response = self.agent.call(peer, local_ip_for(peer["ip"]))
        except Exception as error:
            self.session.end_call()
            self._emit("call_failed", f"SIP error: {error}")
            return

        if response is None:
            self.session.end_call()
            self._emit("call_failed",
                       "No SIP response was received (peer offline or blocked by a firewall).")
            return

        code, _reason = parse_status(response["start_line"])

        if 200 <= code < 300:
            if not self.session.confirm_connection():
                self.agent.end_call()
                return
            sdp = response["sdp"]
            self._start_chat({
                "email": peer["email"], "ip": sdp["ip"],
                "chat_port": sdp["port"], "payload_type": sdp["payload_type"],
            })
            return

        self.session.end_call()
        messages = {
            486: "The selected user is already in another session.",
            603: "The user declined the call.",
            480: "The user did not answer.",
            408: "The user did not answer.",
            404: "The user is not reachable at this address.",
            488: "The peer does not support real-time text over RTP.",
        }
        if code == 487:
            return                                  # we cancelled: nothing to show
        self._emit("call_failed", messages.get(code, f"Call failed: {response['start_line']}"))

    # ------------------------------------------------------------------
    # incoming call
    # ------------------------------------------------------------------

    def _on_incoming(self, request, address, result, decision):
        info = {"email": uri_user(request["headers"].get("from", "")) or "unknown",
                "ip": address[0]}

        def respond(accept):
            result["accept"] = bool(accept)
            decision.set()

        self._emit("incoming_call", info, respond)

    def _on_established(self, peer):
        self._start_chat(peer)

    def _on_remote_ended(self):
        self._stop_chat()
        self._emit("chat_ended", "The other peer ended the session.")

    # ------------------------------------------------------------------
    # chat
    # ------------------------------------------------------------------

    def _start_chat(self, peer):
        self._stop_chat()
        chat = P2PChat(
            local_port=self.rtp_port,
            remote_ip=peer["ip"], remote_port=peer["chat_port"],
            session_manager=self.session, peer_email=peer["email"],
            on_message=lambda text: self._emit("chat_message", "Peer", text),
            payload_type=peer.get("payload_type", RTP_PAYLOAD_TYPE))
        try:
            chat.start()
        except OSError as error:
            self._emit("error", f"Could not start the RTP chat on UDP {self.rtp_port}: {error}")
            self.end_call()
            return
        with self.lock:
            self.chat = chat
            self.active_peer = peer
        self._emit("chat_started", peer)

    def _stop_chat(self):
        with self.lock:
            chat, self.chat = self.chat, None
            self.active_peer = None
        if chat:
            chat.stop()

    def send_message(self, text):
        """Returns (ok, reason)."""
        with self.lock:
            chat = self.chat
        if chat is None:
            return False, "No active chat session."
        return chat.send_message(text)

    def end_call(self):
        """Hang up / cancel, whatever state we are in (non-blocking)."""
        state = self.session.get_state()
        self._stop_chat()
        if state == "CONNECTED" and self.agent:
            threading.Thread(target=self.agent.end_call, daemon=True).start()
        elif state == "CALLING" and self.agent:
            self.agent.cancel_call()
        elif state != "RINGING":
            self.session.end_call()
