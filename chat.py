"""Chat over RTP/UDP between two peers (one session at a time)."""

import socket
import threading

from config import RTP_PAYLOAD_TYPE
from rtp import RTPPacket, parse_packet


class P2PChat:

    def __init__(self, local_port, remote_ip, remote_port, session_manager,
                 peer_email, on_message=None, payload_type=RTP_PAYLOAD_TYPE):
        self.local_port = local_port
        self.remote_ip = remote_ip
        self.remote_port = remote_port

        self.session_manager = session_manager
        self.peer_email = peer_email
        self.on_message = on_message
        self.payload_type = payload_type

        self.socket = None
        self.thread = None
        self.running = False
        self.rtp_sender = RTPPacket(payload_type)

        # Receive-side RTP bookkeeping
        self.remote_ssrc = None
        self.last_sequence = None
        self.stats = {"received": 0, "lost": 0, "duplicates_or_late": 0,
                      "ignored": 0}

    def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind(("0.0.0.0", self.local_port))
        except OSError:
            sock.close()                    # do not leak the socket
            raise
        sock.settimeout(0.1)
        self.socket = sock
        self.running = True

        self.thread = threading.Thread(target=self._receive_messages, daemon=True)
        self.thread.start()

    def send_message(self, message):
        """Send one text message. Returns (ok, reason)."""
        if not self.session_manager.is_connected_with(self.peer_email):
            return False, "No active session with this peer."
        if not self.running or self.socket is None:
            return False, "Chat is not running."

        try:
            packet = self.rtp_sender.create_packet(message)
        except ValueError as error:
            return False, str(error)

        try:
            self.socket.sendto(packet, (self.remote_ip, self.remote_port))
        except OSError as error:
            return False, f"Send error: {error}"
        return True, ""

    # ------------------------------------------------------------------

    def _accept_sequence(self, sequence):
        """Track sequence numbers: count losses, drop duplicates/late packets."""
        if self.last_sequence is None:
            self.last_sequence = sequence
            return True

        expected = (self.last_sequence + 1) & 0xFFFF
        gap = (sequence - expected) & 0xFFFF

        if gap == 0:
            self.last_sequence = sequence
            return True
        if gap < 0x8000:                    # packets in between were lost
            self.stats["lost"] += gap
            self.last_sequence = sequence
            return True

        self.stats["duplicates_or_late"] += 1
        return False

    def _receive_messages(self):
        while self.running:
            sock = self.socket
            if sock is None:
                break

            try:
                data, address = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break

            # Only the negotiated peer may talk to us (symmetric RTP).
            if address[0] != self.remote_ip or address[1] != self.remote_port:
                self.stats["ignored"] += 1
                continue

            if not self.session_manager.is_connected_with(self.peer_email):
                self.stats["ignored"] += 1
                continue

            try:
                received = parse_packet(data, self.payload_type)
            except ValueError:
                self.stats["ignored"] += 1
                continue

            # One SSRC per session; a different SSRC is a different source.
            if self.remote_ssrc is None:
                self.remote_ssrc = received["ssrc"]
            elif received["ssrc"] != self.remote_ssrc:
                self.stats["ignored"] += 1
                continue

            if not self._accept_sequence(received["sequence_number"]):
                continue

            self.stats["received"] += 1
            if self.on_message:
                try:
                    self.on_message(received["message"])
                except Exception as error:
                    print("Message handler error:", error)

    def stop(self):
        self.running = False
        # Wait for the receive thread first: closing a socket while another
        # thread is blocked in recvfrom() keeps the port bound until that call
        # returns, which made an immediate new call fail with "address in use".
        thread, self.thread = self.thread, None
        if thread and thread is not threading.current_thread():
            thread.join(timeout=1)
        sock, self.socket = self.socket, None
        if sock:
            try:
                sock.close()
            except OSError:
                pass
