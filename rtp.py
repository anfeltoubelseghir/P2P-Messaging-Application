"""Minimal RTP (RFC 3550) implementation for UTF-8 real-time text (RFC 4103 / T.140).

Packet layout (12-byte fixed header, network byte order):

     0                   1                   2                   3
     0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1
    +-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
    |V=2|P|X|  CC   |M|     PT      |       sequence number         |
    |                           timestamp                           |
    |           synchronization source (SSRC) identifier            |
    |                    payload = UTF-8 encoded text               |

The payload is the chat message encoded in UTF-8 (T.140 text is UTF-8 by
definition), which is what the SDP announces with "a=rtpmap:98 t140/1000".
"""

import random
import struct
import time

from config import RTP_PAYLOAD_TYPE, RTP_CLOCK_RATE, MAX_TEXT_BYTES

RTP_VERSION = 2
RTP_HEADER_SIZE = 12


class RTPPacket:
    """Packet builder for one RTP stream (one SSRC)."""

    def __init__(self, payload_type=RTP_PAYLOAD_TYPE, clock_rate=RTP_CLOCK_RATE):
        self.version = RTP_VERSION
        self.payload_type = payload_type
        self.clock_rate = clock_rate

        # RFC 3550: the initial sequence number and timestamp are random.
        self.next_sequence = random.randint(0, 0xFFFF)
        self._timestamp_offset = random.randint(0, 0xFFFFFFFF)
        self._start = time.monotonic()
        self.ssrc = random.randint(1, 0xFFFFFFFF)
        self.packets_sent = 0

        self.sequence_number = None
        self.timestamp = None

    def create_packet(self, message):
        payload = message.encode("utf-8")          # UTF-8 payload

        if len(payload) > MAX_TEXT_BYTES:
            raise ValueError(
                f"Message too long ({len(payload)} bytes, max {MAX_TEXT_BYTES}).")

        self.sequence_number = self.next_sequence
        self.next_sequence = (self.next_sequence + 1) % 0x10000
        self.timestamp = (
            self._timestamp_offset
            + int((time.monotonic() - self._start) * self.clock_rate)
        ) % 0x100000000

        # Marker bit: first packet of the stream (start of a text transmission).
        marker = 1 if self.packets_sent == 0 else 0
        self.packets_sent += 1

        first_byte = self.version << 6              # P=0, X=0, CC=0
        second_byte = (marker << 7) | (self.payload_type & 0x7F)

        header = struct.pack("!BBHII", first_byte, second_byte,
                             self.sequence_number, self.timestamp, self.ssrc)
        return header + payload


def parse_packet(packet, expected_payload_type=RTP_PAYLOAD_TYPE):
    """Parse an RTP packet. Raises ValueError for anything invalid."""
    if len(packet) < RTP_HEADER_SIZE:
        raise ValueError("Invalid RTP packet: header too short.")

    first_byte, second_byte, sequence, timestamp, ssrc = struct.unpack(
        "!BBHII", packet[:RTP_HEADER_SIZE])

    if first_byte >> 6 != RTP_VERSION:
        raise ValueError("Unsupported RTP version.")

    padding = (first_byte >> 5) & 1
    extension = (first_byte >> 4) & 1
    csrc_count = first_byte & 0x0F

    if extension or csrc_count:
        raise ValueError("RTP extensions and CSRC are not supported.")

    marker = second_byte >> 7
    payload_type = second_byte & 0x7F

    if expected_payload_type is not None and payload_type != expected_payload_type:
        raise ValueError("Unexpected RTP payload type.")

    payload = packet[RTP_HEADER_SIZE:]

    if padding:
        if not payload:
            raise ValueError("Invalid RTP padding.")
        padding_size = payload[-1]
        if padding_size == 0 or padding_size > len(payload):
            raise ValueError("Invalid RTP padding size.")
        payload = payload[:-padding_size]

    if len(payload) > MAX_TEXT_BYTES:
        raise ValueError("RTP payload too large.")

    try:
        message = payload.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Payload is not valid UTF-8.")

    return {
        "version": RTP_VERSION,
        "marker": marker,
        "payload_type": payload_type,
        "sequence_number": sequence,
        "timestamp": timestamp,
        "ssrc": ssrc,
        "message": message,
    }
