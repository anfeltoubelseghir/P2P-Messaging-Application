import unittest

from session import SessionManager


class SessionTests(unittest.TestCase):

    def test_outgoing_lifecycle(self):
        s = SessionManager()
        self.assertEqual(s.get_state(), "IDLE")
        self.assertFalse(s.is_connected_with("a@x.com"))
        self.assertTrue(s.start_call("a@x.com", "c1"))
        self.assertEqual(s.get_state(), "CALLING")
        self.assertTrue(s.confirm_connection())
        self.assertTrue(s.is_connected_with("A@X.com"))
        self.assertFalse(s.is_connected_with("other@x.com"))
        self.assertTrue(s.end_call())
        self.assertEqual(s.get_state(), "IDLE")
        self.assertFalse(s.is_connected_with("a@x.com"))

    def test_only_one_peer_at_a_time(self):
        s = SessionManager()
        self.assertTrue(s.receive_call("a@x.com", "c1"))
        self.assertFalse(s.receive_call("b@x.com", "c2"))      # busy (ringing)
        self.assertFalse(s.start_call("b@x.com", "c3"))
        self.assertTrue(s.accept_call())
        self.assertFalse(s.receive_call("b@x.com", "c4"))      # busy (connected)

    def test_reject_resets(self):
        s = SessionManager()
        s.receive_call("a@x.com", "c1")
        self.assertTrue(s.reject_call())
        self.assertEqual(s.get_state(), "IDLE")
        self.assertFalse(s.accept_call())

    def test_sip_uri_with_tag_is_normalised(self):
        s = SessionManager()
        s.receive_call("<sip:Alice@x.com>;tag=abc123", "c1")
        s.accept_call()
        self.assertTrue(s.is_connected_with("alice@x.com"))


if __name__ == "__main__":
    unittest.main()
