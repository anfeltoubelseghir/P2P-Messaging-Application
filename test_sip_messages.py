import unittest

from sip_messages import (
    build_message, parse_message, parse_status, create_invite, create_ack,
    create_bye, create_cancel, create_response, create_register,
    parse_register, build_sdp, parse_sdp, uri_user, header_tag, parse_contact,
    cseq_method,
)


class MessageFormatTests(unittest.TestCase):

    def test_build_and_parse_roundtrip_with_utf8_body(self):
        body = "مرحبا ❤️ Bonjour"
        data = build_message("INVITE sip:a@b.c SIP/2.0", {"Call-ID": "1"}, body)
        message = parse_message(data)
        self.assertEqual(message["body"], body)
        self.assertEqual(message["headers"]["content-length"],
                         str(len(body.encode("utf-8"))))

    def test_wrong_content_length_is_rejected(self):
        data = b"BYE sip:a@b.c SIP/2.0\r\nContent-Length: 5\r\n\r\nabc"
        with self.assertRaises(ValueError):
            parse_message(data)

    def test_garbage_is_rejected(self):
        for bad in (b"\xff\xfe", b"hello", b"GET / HTTP/1.1\r\nContent-Length: 0\r\n\r\n"):
            with self.assertRaises(ValueError):
                parse_message(bad)

    def test_invite_headers_and_sdp(self):
        message = parse_message(create_invite(
            "alice@x.com", "bob@x.com", "10.0.0.1", 50002, 50001, call_id="abc"))
        h = message["headers"]
        self.assertEqual(message["start_line"], "INVITE sip:bob@x.com SIP/2.0")
        self.assertIn(";branch=z9hG4bK", h["via"])
        self.assertEqual(h["max-forwards"], "70")
        self.assertEqual(uri_user(h["from"]), "alice@x.com")
        self.assertIsNotNone(header_tag(h["from"]))
        self.assertIsNone(header_tag(h["to"]))            # no To tag in an initial INVITE
        self.assertEqual(h["cseq"], "1 INVITE")
        self.assertEqual(h["content-type"], "application/sdp")
        user, host, port = parse_contact(h["contact"])
        self.assertEqual((user, host, port), ("alice@x.com", "10.0.0.1", 50002))

    def test_sdp_declares_utf8_t140_text(self):
        sdp = build_sdp("alice@x.com", "10.0.0.1", 50001)
        self.assertIn("m=text 50001 RTP/AVP 98", sdp)
        self.assertIn("a=rtpmap:98 t140/1000", sdp)
        self.assertIn("a=charset:UTF-8", sdp)
        parsed = parse_sdp(sdp)
        self.assertEqual(parsed["ip"], "10.0.0.1")
        self.assertEqual(parsed["port"], 50001)
        self.assertEqual(parsed["payload_type"], 98)
        self.assertEqual(parsed["encoding"], "t140")

    def test_sdp_validation(self):
        bad = [
            "v=0\r\n",                                                    # no media
            "v=0\r\nc=IN IP4 1.2.3.4\r\nm=audio 5000 RTP/AVP 0\r\n",       # wrong media
            "v=0\r\nc=IN IP4 1.2.3.4\r\nm=text 5000 RTP/AVP 98\r\n",       # no rtpmap
            "v=0\r\nc=IN IP4 999.1.1.1\r\nm=text 5000 RTP/AVP 98\r\na=rtpmap:98 t140/1000\r\n",
            "v=0\r\nc=IN IP4 1.2.3.4\r\nm=text 99999 RTP/AVP 98\r\na=rtpmap:98 t140/1000\r\n",
            "v=0\r\nm=text 5000 RTP/AVP 98\r\na=rtpmap:98 t140/1000\r\n",    # no c=
        ]
        for sdp in bad:
            with self.subTest(sdp=sdp):
                with self.assertRaises(ValueError):
                    parse_sdp(sdp)

    def test_response_copies_dialog_headers_and_adds_to_tag(self):
        request = parse_message(create_invite(
            "alice@x.com", "bob@x.com", "10.0.0.1", 50002, 50001, call_id="abc"))
        response = parse_message(create_response(
            request, 200, "OK", to_tag="t123", sdp=build_sdp("bob@x.com", "10.0.0.2", 50001)))
        self.assertEqual(response["start_line"], "SIP/2.0 200 OK")
        self.assertEqual(parse_status(response["start_line"]), (200, "OK"))
        self.assertEqual(response["headers"]["call-id"], "abc")
        self.assertEqual(response["headers"]["via"], request["headers"]["via"])
        self.assertEqual(header_tag(response["headers"]["to"]), "t123")
        self.assertEqual(cseq_method(response), "INVITE")
        self.assertEqual(parse_sdp(response["body"])["ip"], "10.0.0.2")

    def test_ack_bye_cancel(self):
        ack = parse_message(create_ack("a@x.com", "b@x.com", "c1", "1.1.1.1", 50002,
                                       from_tag="f", to_tag="t"))
        self.assertEqual(ack["headers"]["cseq"], "1 ACK")
        self.assertEqual(header_tag(ack["headers"]["to"]), "t")

        bye = parse_message(create_bye("a@x.com", "b@x.com", "c1", "1.1.1.1", 50002,
                                       cseq=2, from_tag="f", to_tag="t"))
        self.assertEqual(bye["start_line"], "BYE sip:b@x.com SIP/2.0")
        self.assertEqual(bye["headers"]["cseq"], "2 BYE")

        cancel = parse_message(create_cancel("a@x.com", "b@x.com", "c1", "1.1.1.1", 50002,
                                             from_tag="f", branch="z9hG4bKabc"))
        self.assertIn("branch=z9hG4bKabc", cancel["headers"]["via"])
        self.assertEqual(cancel["headers"]["cseq"], "1 CANCEL")


class RegisterTests(unittest.TestCase):

    def test_register_roundtrip(self):
        data = create_register("Alice@Gmail.com", "192.168.1.10", 50002,
                               "p" * 32, 7, 10)
        message = parse_message(data)
        self.assertTrue(message["start_line"].startswith("REGISTER sip:"))
        self.assertEqual(message["headers"]["max-forwards"], "1")
        info = parse_register(message)
        self.assertEqual(info["email"], "Alice@Gmail.com")
        self.assertEqual(info["sip_port"], 50002)
        self.assertEqual(info["expires"], 10)
        self.assertEqual(info["call_id"], "p" * 32)

    def test_goodbye_has_expires_zero(self):
        info = parse_register(parse_message(
            create_register("a@x.com", "1.1.1.1", 50002, "id", 1, 0)))
        self.assertEqual(info["expires"], 0)

    def test_invalid_register_is_rejected(self):
        good = create_register("a@x.com", "1.1.1.1", 50002, "id", 1, 10)
        # Contact that does not match From (spoofing attempt)
        forged = good.replace(b"a%40x.com@1.1.1.1", b"evil%40x.com@1.1.1.1")
        with self.assertRaises(ValueError):
            parse_register(parse_message(forged))
        # not a REGISTER at all
        invite = create_invite("a@x.com", "b@x.com", "1.1.1.1", 50002, 50001)
        with self.assertRaises(ValueError):
            parse_register(parse_message(invite))


if __name__ == "__main__":
    unittest.main()
