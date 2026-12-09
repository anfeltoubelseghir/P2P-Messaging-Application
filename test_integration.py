"""End-to-end tests: two or three complete peers talking over loopback UDP.

Every peer is a P2PController (SIP agent + session + RTP chat) with its own
SIP and RTP port, so several peers can run on the same machine.
"""
import itertools
import socket
import threading
import time
import unittest

from config import MAX_TEXT_BYTES
from controller import P2PController
from rtp import RTPPacket
from sip_messages import create_invite, parse_message, parse_status, build_sdp

_ports = itertools.count(51200, 10)


def wait_for(condition, timeout=6):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


class Events:
    """Collects controller events; 'answer' decides what to do with a call."""

    def __init__(self, answer=True):
        self.answer = answer            # True / False / None (leave it ringing)
        self.incoming, self.messages, self.failures = [], [], []
        self.started, self.ended, self.closed, self.ringing_count = [], [], [], []

    def incoming_call(self, info, respond):
        self.incoming.append(info)
        if self.answer is not None:
            respond(self.answer)

    def incoming_closed(self): self.closed.append(1)
    def ringing(self): self.ringing_count.append(1)
    def call_failed(self, message): self.failures.append(message)
    def chat_started(self, peer): self.started.append(peer)
    def chat_message(self, sender, text): self.messages.append(text)
    def chat_ended(self, reason): self.ended.append(reason)


class PeerTestCase(unittest.TestCase):

    def setUp(self):
        self.peers = []

    def tearDown(self):
        for peer in self.peers:
            peer.stop()

    def make_peer(self, email, answer=True, **agent_options):
        base = next(_ports)
        events = Events(answer)
        controller = P2PController(email, events, sip_port=base, rtp_port=base + 1,
                                   agent_options=agent_options)
        controller.start(with_discovery=False)
        self.peers.append(controller)
        return controller, events

    @staticmethod
    def address_of(controller, email=None):
        return {"email": email or controller.email, "ip": "127.0.0.1",
                "sip_port": controller.sip_port}


class CallFlowTests(PeerTestCase):

    def connect(self, alice, bob):
        self.assertIsNone(alice.connect(self.address_of(bob)))

    def test_full_session_with_utf8_chat_and_bye(self):
        alice, ev_a = self.make_peer("alice@x.com")
        bob, ev_b = self.make_peer("bob@x.com")

        self.connect(alice, bob)
        self.assertTrue(wait_for(lambda: ev_a.started and ev_b.started))
        self.assertEqual(alice.session.get_state(), "CONNECTED")
        self.assertEqual(bob.session.get_state(), "CONNECTED")
        self.assertEqual(ev_b.incoming[0]["email"], "alice@x.com")
        self.assertTrue(ev_a.ringing_count)                      # 180 Ringing seen
        # the ports came from the SDP exchange, not from constants
        self.assertEqual(ev_a.started[0]["chat_port"], bob.rtp_port)
        self.assertEqual(ev_b.started[0]["chat_port"], alice.rtp_port)

        texts = ["مرحبا يا بوب ❤️", "Salut ça va ?", "日本語"]
        for text in texts:
            self.assertEqual(alice.send_message(text), (True, ""))
        self.assertEqual(bob.send_message("رد من بوب")[0], True)
        self.assertTrue(wait_for(lambda: len(ev_b.messages) == 3 and ev_a.messages))
        self.assertEqual(ev_b.messages, texts)
        self.assertEqual(ev_a.messages, ["رد من بوب"])
        self.assertEqual(bob.chat.stats["lost"], 0)

        alice.end_call()
        self.assertTrue(wait_for(lambda: ev_b.ended))
        self.assertTrue(wait_for(lambda: alice.session.get_state() == "IDLE"
                                 and bob.session.get_state() == "IDLE"))
        self.assertEqual(alice.send_message("x")[0], False)      # no session any more

    def test_callee_can_hang_up_too(self):
        alice, ev_a = self.make_peer("alice@x.com")
        bob, ev_b = self.make_peer("bob@x.com")
        self.connect(alice, bob)
        self.assertTrue(wait_for(lambda: ev_a.started and ev_b.started))
        bob.end_call()
        self.assertTrue(wait_for(lambda: ev_a.ended))
        self.assertTrue(wait_for(lambda: alice.session.get_state() == "IDLE"
                                 and bob.session.get_state() == "IDLE"))

    def test_new_call_possible_after_hangup(self):
        alice, ev_a = self.make_peer("alice@x.com")
        bob, ev_b = self.make_peer("bob@x.com")
        for round_number in range(2):
            self.connect(alice, bob)
            self.assertTrue(wait_for(lambda: len(ev_a.started) == round_number + 1
                                     and len(ev_b.started) == round_number + 1))
            alice.end_call()
            self.assertTrue(wait_for(lambda: bob.session.get_state() == "IDLE"
                                     and alice.session.get_state() == "IDLE"))

    def test_busy_peer_answers_486(self):
        alice, ev_a = self.make_peer("alice@x.com")
        bob, ev_b = self.make_peer("bob@x.com")
        carol, ev_c = self.make_peer("carol@x.com")
        self.connect(alice, bob)
        self.assertTrue(wait_for(lambda: ev_a.started and ev_b.started))

        self.connect(carol, bob)
        self.assertTrue(wait_for(lambda: ev_c.failures))
        self.assertIn("another session", ev_c.failures[0])
        self.assertEqual(carol.session.get_state(), "IDLE")
        self.assertEqual(len(ev_b.incoming), 1)                  # bob was not disturbed
        self.assertEqual(bob.session.get_state(), "CONNECTED")

    def test_caller_can_only_have_one_call(self):
        alice, _ = self.make_peer("alice@x.com")
        bob, _ = self.make_peer("bob@x.com", answer=None)
        self.connect(alice, bob)
        self.assertIsNotNone(alice.connect(self.address_of(bob)))   # error string

    def test_declined_call_603(self):
        alice, ev_a = self.make_peer("alice@x.com")
        bob, ev_b = self.make_peer("bob@x.com", answer=False)
        self.connect(alice, bob)
        self.assertTrue(wait_for(lambda: ev_a.failures))
        self.assertIn("declined", ev_a.failures[0])
        self.assertTrue(wait_for(lambda: alice.session.get_state() == "IDLE"
                                 and bob.session.get_state() == "IDLE"))

    def test_unanswered_call_times_out_480(self):
        alice, ev_a = self.make_peer("alice@x.com")
        bob, ev_b = self.make_peer("bob@x.com", answer=None, ring_timeout=1)
        self.connect(alice, bob)
        self.assertTrue(wait_for(lambda: ev_a.failures, 5))
        self.assertIn("did not answer", ev_a.failures[0])
        self.assertTrue(ev_b.closed)                             # callee dialog closed
        self.assertTrue(wait_for(lambda: bob.session.get_state() == "IDLE"))

    def test_cancel_while_ringing_487(self):
        alice, ev_a = self.make_peer("alice@x.com")
        bob, ev_b = self.make_peer("bob@x.com", answer=None)
        self.connect(alice, bob)
        self.assertTrue(wait_for(lambda: ev_b.incoming and ev_a.ringing_count))
        self.assertTrue(alice.cancel_call())
        self.assertTrue(wait_for(lambda: ev_b.closed))
        self.assertTrue(wait_for(lambda: alice.session.get_state() == "IDLE"
                                 and bob.session.get_state() == "IDLE"))
        self.assertEqual(ev_a.failures, [])                      # a cancel is not an error

    def test_wrong_user_gets_404(self):
        alice, ev_a = self.make_peer("alice@x.com")
        bob, ev_b = self.make_peer("bob@x.com")
        self.assertIsNone(alice.connect(self.address_of(bob, "nobody@x.com")))
        self.assertTrue(wait_for(lambda: ev_a.failures))
        self.assertIn("not reachable", ev_a.failures[0])
        self.assertEqual(ev_b.incoming, [])
        # a user whose address merely CONTAINS bob's address must not match either
        self.assertEqual(bob.session.get_state(), "IDLE")

    def test_nobody_listening_times_out_with_message(self):
        alice, ev_a = self.make_peer("alice@x.com")
        dead = {"email": "ghost@x.com", "ip": "127.0.0.1", "sip_port": 51999}
        import config, sip_transport
        original = sip_transport.NO_RESPONSE_TIMEOUT
        sip_transport.NO_RESPONSE_TIMEOUT = 2          # keep the test short
        try:
            self.assertIsNone(alice.connect(dead))
            self.assertTrue(wait_for(lambda: ev_a.failures, 5))
        finally:
            sip_transport.NO_RESPONSE_TIMEOUT = original
        self.assertIn("No SIP response", ev_a.failures[0])
        self.assertEqual(alice.session.get_state(), "IDLE")


class ProtocolRobustnessTests(PeerTestCase):

    def raw_socket(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(3)
        self.addCleanup(sock.close)
        return sock

    def invite_for(self, bob, sock, call_id="raw-1", sdp=None):
        data = create_invite("raw@x.com", bob.email, "127.0.0.1",
                             sock.getsockname()[1], 59000, call_id=call_id)
        if sdp is not None:
            message = parse_message(data)
            head = data.split(b"\r\n\r\n")[0].decode()
            head = head.replace(f"Content-Length: {len(message['body'].encode())}",
                                f"Content-Length: {len(sdp.encode())}")
            data = head.encode() + b"\r\n\r\n" + sdp.encode()
        return data

    def test_retransmitted_invite_rings_only_once(self):
        bob, ev_b = self.make_peer("bob@x.com", answer=None)
        sock = self.raw_socket()
        data = self.invite_for(bob, sock)
        for _ in range(3):
            sock.sendto(data, ("127.0.0.1", bob.sip_port))
            time.sleep(0.1)
        self.assertTrue(wait_for(lambda: ev_b.incoming))
        time.sleep(0.3)
        self.assertEqual(len(ev_b.incoming), 1)
        # every retransmission was answered with the stored 180 Ringing
        codes = []
        try:
            while True:
                codes.append(parse_status(parse_message(sock.recvfrom(65535)[0])["start_line"])[0])
                sock.settimeout(0.3)
        except socket.timeout:
            pass
        self.assertGreaterEqual(codes.count(180), 2)

    def test_invite_with_unusable_sdp_gets_488(self):
        bob, ev_b = self.make_peer("bob@x.com")
        sock = self.raw_socket()
        bad_sdp = "v=0\r\nc=IN IP4 127.0.0.1\r\nm=audio 5000 RTP/AVP 0\r\n"
        sock.sendto(self.invite_for(bob, sock, sdp=bad_sdp), ("127.0.0.1", bob.sip_port))
        status = parse_status(parse_message(sock.recvfrom(65535)[0])["start_line"])[0]
        self.assertEqual(status, 488)
        self.assertEqual(ev_b.incoming, [])
        self.assertEqual(bob.session.get_state(), "IDLE")

    def test_garbage_datagrams_do_not_break_the_agent(self):
        bob, ev_b = self.make_peer("bob@x.com")
        sock = self.raw_socket()
        for junk in (b"", b"\xff\xfe\xfd", b"INVITE", b"hello\r\n\r\n",
                     b"SIP/2.0 200 OK\r\n\r\n"):
            sock.sendto(junk, ("127.0.0.1", bob.sip_port))
        alice, ev_a = self.make_peer("alice@x.com")
        self.assertIsNone(alice.connect(self.address_of(bob)))
        self.assertTrue(wait_for(lambda: ev_a.started and ev_b.started))

    def test_bye_for_unknown_call_gets_481(self):
        from sip_messages import create_bye
        bob, _ = self.make_peer("bob@x.com")
        sock = self.raw_socket()
        sock.sendto(create_bye("raw@x.com", "bob@x.com", "nope", "127.0.0.1", 1),
                    ("127.0.0.1", bob.sip_port))
        self.assertEqual(parse_status(parse_message(sock.recvfrom(65535)[0])["start_line"])[0], 481)

    def test_rtp_from_a_stranger_is_ignored(self):
        alice, ev_a = self.make_peer("alice@x.com")
        bob, ev_b = self.make_peer("bob@x.com")
        self.assertIsNone(alice.connect(self.address_of(bob)))
        self.assertTrue(wait_for(lambda: ev_a.started and ev_b.started))

        rogue = self.raw_socket()
        rogue.sendto(RTPPacket().create_packet("INJECTED"), ("127.0.0.1", bob.rtp_port))
        alice.send_message("real")
        self.assertTrue(wait_for(lambda: ev_b.messages == ["real"]))
        self.assertNotIn("INJECTED", ev_b.messages)
        self.assertEqual(bob.chat.stats["ignored"], 1)

    def test_duplicate_and_foreign_ssrc_packets_are_dropped(self):
        alice, ev_a = self.make_peer("alice@x.com")
        bob, ev_b = self.make_peer("bob@x.com")
        self.assertIsNone(alice.connect(self.address_of(bob)))
        self.assertTrue(wait_for(lambda: ev_a.started and ev_b.started))

        chat_b = bob.chat
        sender = alice.chat.rtp_sender
        sock = alice.chat.socket                       # same source ip:port as Alice
        p1 = sender.create_packet("one")
        sock.sendto(p1, ("127.0.0.1", bob.rtp_port))
        sock.sendto(p1, ("127.0.0.1", bob.rtp_port))   # duplicate (network repeat)
        sender.create_packet("lost")                   # sequence number skipped = lost
        sock.sendto(sender.create_packet("three"), ("127.0.0.1", bob.rtp_port))
        other = RTPPacket()                            # different SSRC, valid address
        sock.sendto(other.create_packet("foreign"), ("127.0.0.1", bob.rtp_port))

        self.assertTrue(wait_for(lambda: len(ev_b.messages) == 2))
        time.sleep(0.3)
        self.assertEqual(ev_b.messages, ["one", "three"])
        self.assertEqual(chat_b.stats["duplicates_or_late"], 1)
        self.assertEqual(chat_b.stats["lost"], 1)

    def test_message_too_long_is_refused(self):
        alice, ev_a = self.make_peer("alice@x.com")
        bob, ev_b = self.make_peer("bob@x.com")
        self.assertIsNone(alice.connect(self.address_of(bob)))
        self.assertTrue(wait_for(lambda: ev_a.started and ev_b.started))
        ok, reason = alice.send_message("x" * (MAX_TEXT_BYTES + 1))
        self.assertFalse(ok)
        self.assertIn("too long", reason)


if __name__ == "__main__":
    unittest.main()
