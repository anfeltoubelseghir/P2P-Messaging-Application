import struct
import unittest

from rtp import RTPPacket, parse_packet, RTP_HEADER_SIZE
from config import MAX_TEXT_BYTES


class RTPTests(unittest.TestCase):

    def test_utf8_roundtrip(self):
        sender = RTPPacket()
        for text in ("Hello", "مرحبا أنفال ❤️", "Bonjour ça va ?", "日本語"):
            packet = sender.create_packet(text)
            self.assertEqual(parse_packet(packet)["message"], text)
            self.assertEqual(len(packet), RTP_HEADER_SIZE + len(text.encode("utf-8")))

    def test_header_fields(self):
        sender = RTPPacket()
        first = parse_packet(sender.create_packet("a"))
        second = parse_packet(sender.create_packet("b"))
        self.assertEqual(first["version"], 2)
        self.assertEqual(first["payload_type"], 98)
        self.assertEqual(first["marker"], 1)               # start of transmission
        self.assertEqual(second["marker"], 0)
        self.assertEqual(second["sequence_number"], (first["sequence_number"] + 1) & 0xFFFF)
        self.assertEqual(first["ssrc"], second["ssrc"])
        self.assertNotEqual(first["ssrc"], 0)

    def test_sequence_number_wraps(self):
        sender = RTPPacket()
        sender.next_sequence = 0xFFFF
        self.assertEqual(parse_packet(sender.create_packet("a"))["sequence_number"], 0xFFFF)
        self.assertEqual(parse_packet(sender.create_packet("b"))["sequence_number"], 0)

    def test_invalid_packets(self):
        good = RTPPacket().create_packet("hi")
        with self.assertRaises(ValueError):
            parse_packet(good[:5])                                  # too short
        with self.assertRaises(ValueError):
            parse_packet(bytes([0x40]) + good[1:])                  # version 1
        with self.assertRaises(ValueError):
            parse_packet(good[:12] + b"\xff\xfe")                   # invalid UTF-8
        with self.assertRaises(ValueError):
            parse_packet(RTPPacket(payload_type=0).create_packet("x"))  # wrong PT

    def test_message_size_limit(self):
        sender = RTPPacket()
        sender.create_packet("x" * MAX_TEXT_BYTES)                  # exactly the limit: ok
        with self.assertRaises(ValueError):
            sender.create_packet("x" * (MAX_TEXT_BYTES + 1))
        # the limit is in bytes, not characters
        with self.assertRaises(ValueError):
            sender.create_packet("ب" * (MAX_TEXT_BYTES // 2 + 1))


if __name__ == "__main__":
    unittest.main()
