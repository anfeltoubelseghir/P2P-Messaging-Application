"""Peer discovery over UDP multicast using SIP-like REGISTER messages.

Every peer periodically multicasts a REGISTER request (soft state, "Expires"):

    REGISTER sip:239.1.1.1 SIP/2.0
    Via: SIP/2.0/UDP 192.168.1.10:50002;branch=z9hG4bK...
    Max-Forwards: 1
    From: <sip:alice@example.com>;tag=...
    To: <sip:alice@example.com>
    Call-ID: <peer id>
    CSeq: 7 REGISTER
    Contact: <sip:alice%40example.com@192.168.1.10:50002>
    Expires: 10

A peer that stops announcing disappears when its Expires time runs out.  On a
clean shutdown the peer sends "Expires: 0" so the others remove it at once.
"""

import socket
import threading
import time
import uuid

from config import (
    MULTICAST_GROUP,
    MULTICAST_PORT,
    ANNOUNCE_INTERVAL,
    PEER_TIMEOUT,
    MULTICAST_TTL,
    SIP_PORT,
)
from netutil import local_ip_for
from sip_messages import create_register, parse_message, parse_register



class PeerDiscovery:

    def __init__(self, email, callback=None, sip_port=SIP_PORT,
                 group=MULTICAST_GROUP, port=MULTICAST_PORT,
                 interface_ip=None):
        self.email = email.strip().lower()
        self.callback = callback
        self.sip_port = sip_port
        self.group = group
        self.port = port
        self.interface_ip = interface_ip

        self.peer_id = uuid.uuid4().hex
        self.peers = {}
        self.cseq = 0

        self.running = False
        self.stop_event = threading.Event()
        self.lock = threading.Lock()

        self.receiver_socket = None
        self.sender_socket = None
        self.threads = []
        self.local_ip = None

    # ------------------------------------------------------------------
    # life cycle
    # ------------------------------------------------------------------

    def start(self):
        if self.running:
            return

        self.stop_event.clear()

        # Choose the network interface explicitly.  With several adapters
        # (VirtualBox, VMware, hotspot ...) the OS may otherwise send and
        # receive multicast on the wrong one and peers never see each other.
        iface = self.interface_ip or local_ip_for(self.group)
        if iface.startswith("127."):
            iface = "0.0.0.0"                # no usable route: let the OS decide
        self.local_ip = iface if iface != "0.0.0.0" else local_ip_for("8.8.8.8")

        try:
            receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM,
                                     socket.IPPROTO_UDP)
            self.receiver_socket = receiver
            receiver.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):     # Linux/macOS: several instances
                receiver.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            receiver.bind(("", self.port))

            membership = socket.inet_aton(self.group) + socket.inet_aton(iface)
            receiver.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                membership)
            receiver.settimeout(0.5)

            sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM,
                                   socket.IPPROTO_UDP)
            self.sender_socket = sender
            sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL,
                              MULTICAST_TTL)
            sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
            if iface != "0.0.0.0":
                sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                                  socket.inet_aton(iface))
        except OSError as error:
            self.stop()
            raise RuntimeError(f"Could not start discovery: {error}")

        self.running = True

        self.threads = [
            threading.Thread(target=self._receive_loop, daemon=True),
            threading.Thread(target=self._announce_loop, daemon=True),
        ]
        for thread in self.threads:
            thread.start()

    def stop(self):
        was_running = self.running
        self.running = False
        self.stop_event.set()

        for thread in self.threads:
            if thread is not threading.current_thread():
                thread.join(timeout=1.5)
        self.threads = []

        # Say goodbye (Expires: 0) so that the others remove us immediately.
        if was_running and self.sender_socket:
            for _ in range(2):
                self._send_register(0)

        for sock in (self.receiver_socket, self.sender_socket):
            if sock:
                try:
                    sock.close()
                except OSError:
                    pass

        self.receiver_socket = None
        self.sender_socket = None

        with self.lock:
            self.peers.clear()

    # ------------------------------------------------------------------
    # sending
    # ------------------------------------------------------------------

    def _send_register(self, expires):
        sock = self.sender_socket
        if sock is None:
            return
        self.cseq += 1
        data = create_register(self.email, self.local_ip, self.sip_port,
                               self.peer_id, self.cseq, expires, self.group)
        try:
            sock.sendto(data, (self.group, self.port))
        except OSError as error:
            if not self.stop_event.is_set():
                print("Announcement error:", error)

    def _announce_loop(self):
        while not self.stop_event.is_set():
            self._send_register(PEER_TIMEOUT)
            self.stop_event.wait(ANNOUNCE_INTERVAL)

    # ------------------------------------------------------------------
    # receiving
    # ------------------------------------------------------------------

    def _receive_loop(self):
        while not self.stop_event.is_set():
            sock = self.receiver_socket
            if sock is None:
                break

            try:
                data, address = sock.recvfrom(4096)
                self._handle_datagram(data, address)
            except socket.timeout:
                pass
            except OSError as error:
                if not self.stop_event.is_set():
                    print("Receive error:", error)
                break

            self._remove_expired_peers()

    def _handle_datagram(self, data, address):
        try:
            message = parse_message(data)
            info = parse_register(message)
        except ValueError:
            return                          # not for us / malformed: ignore

        if info["call_id"] == self.peer_id:
            return                          # our own announcement (multicast loop)

        events = []

        with self.lock:
            if info["expires"] == 0:                       # goodbye
                peer = self.peers.pop(info["call_id"], None)
                if peer:
                    events.append(("offline", peer))
            else:
                # A restarted application has a new peer id: replace the old entry.
                for old_id, old in list(self.peers.items()):
                    if (old_id != info["call_id"]
                            and old["email"] == info["email"]
                            and old["ip"] == address[0]
                            and old["sip_port"] == info["sip_port"]):
                        events.append(("offline", self.peers.pop(old_id)))

                is_new = info["call_id"] not in self.peers
                peer = {
                    "peer_id": info["call_id"],
                    "email": info["email"],
                    "ip": address[0],               # observed source address
                    "sip_port": info["sip_port"],
                    "expires_at": time.monotonic() + info["expires"],
                }
                self.peers[info["call_id"]] = peer
                if is_new:
                    events.append(("online", peer.copy()))

        self._dispatch(events)

    def _remove_expired_peers(self):
        now = time.monotonic()
        events = []
        with self.lock:
            for peer_id in [p for p, v in self.peers.items()
                            if v["expires_at"] < now]:
                events.append(("offline", self.peers.pop(peer_id)))
        self._dispatch(events)

    def _dispatch(self, events):
        for name, peer in events:
            if self.callback:
                try:
                    self.callback(name, peer)
                except Exception as error:      # a GUI error must not kill the thread
                    print("Discovery callback error:", error)

    # ------------------------------------------------------------------

    def get_peers(self):
        with self.lock:
            return [peer.copy() for peer in self.peers.values()]
