import time
import unittest

from discovery import PeerDiscovery

# Use a different port than the application so tests never disturb a running app.
TEST_PORT = 50900
WAIT = 8


def wait_for(condition, timeout=WAIT):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.1)
    return False


class DiscoveryTests(unittest.TestCase):

    def make(self, email, events, sip_port):
        return PeerDiscovery(email, lambda e, p: events.append((e, p["email"])),
                             sip_port=sip_port, port=TEST_PORT)

    def test_peers_see_each_other_and_goodbye_is_immediate(self):
        events_a, events_b = [], []
        a = self.make("a@x.com", events_a, 51101)
        b = self.make("b@x.com", events_b, 51102)
        try:
            try:
                a.start()
                b.start()
            except RuntimeError as error:
                self.skipTest(f"multicast not available here: {error}")

            self.assertTrue(wait_for(lambda: a.get_peers() and b.get_peers()),
                            "peers did not discover each other")

            peer_b = a.get_peers()[0]
            self.assertEqual(peer_b["email"], "b@x.com")
            self.assertEqual(peer_b["sip_port"], 51102)       # from the Contact header
            self.assertEqual(len(a.get_peers()), 1)           # never lists itself
            self.assertIn(("online", "b@x.com"), events_a)

            b.stop()                                          # sends REGISTER Expires: 0
            self.assertTrue(wait_for(lambda: not a.get_peers(), 3),
                            "goodbye was not processed immediately")
            self.assertIn(("offline", "b@x.com"), events_a)
        finally:
            a.stop()
            b.stop()

    def test_silent_peer_expires(self):
        import discovery
        events = []
        a = self.make("a@x.com", events, 51103)
        try:
            try:
                a.start()
            except RuntimeError as error:
                self.skipTest(f"multicast not available here: {error}")
            # inject a registration that expires in one second
            from sip_messages import create_register, parse_message
            data = create_register("ghost@x.com", "10.9.9.9", 50002, "g" * 32, 1, 1)
            a._handle_datagram(data, ("10.9.9.9", 50000))
            self.assertEqual([p["email"] for p in a.get_peers()], ["ghost@x.com"])
            self.assertTrue(wait_for(lambda: not a.get_peers(), 4))
            self.assertIn(("offline", "ghost@x.com"), events)
        finally:
            a.stop()

    def test_malformed_and_foreign_datagrams_are_ignored(self):
        a = self.make("a@x.com", [], 51104)
        a._handle_datagram(b"garbage", ("1.2.3.4", 1))
        a._handle_datagram(b'{"type": "DISCOVER", "email": "old@x.com"}', ("1.2.3.4", 1))
        self.assertEqual(a.get_peers(), [])


if __name__ == "__main__":
    unittest.main()
