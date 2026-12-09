"""SIP-like messages (RFC 3261 style) and SDP (RFC 4566) for the P2P prototype.

Everything is text encoded in UTF-8 and every message carries Content-Length,
exactly like SIP over UDP.  Implemented messages:

  * REGISTER   - presence announcement sent to the multicast group (discovery)
  * INVITE     - session request carrying an SDP offer
  * 100/180    - Trying / Ringing
  * 200 OK     - acceptance (carries the SDP answer for an INVITE)
  * 4xx/6xx    - 404, 408, 480, 486, 487, 488, 603 ...
  * ACK        - completes the INVITE three-way handshake
  * CANCEL     - abandons an INVITE that has not been answered yet
  * BYE        - terminates an established session

The media is real-time text: "m=text <port> RTP/AVP 98" with
"a=rtpmap:98 t140/1000" (RFC 4103).  T.140 text is UTF-8 by definition and the
SDP also declares "a=charset:UTF-8".
"""

import ipaddress
import re
import uuid
from urllib.parse import quote, unquote

from config import MULTICAST_GROUP, RTP_PAYLOAD_TYPE, RTP_CLOCK_RATE

SIP_VERSION = "SIP/2.0"
USER_AGENT = "P2P-Messaging/2.0"
ALLOW = "INVITE, ACK, CANCEL, BYE"
MAGIC_COOKIE = "z9hG4bK"          # every Via branch starts with it (RFC 3261)


# ==============================
# Identifiers
# ==============================

def new_branch():
    return MAGIC_COOKIE + uuid.uuid4().hex[:16]


def new_tag():
    return uuid.uuid4().hex[:10]


def new_call_id():
    return uuid.uuid4().hex


# ==============================
# Generic builder / parser
# ==============================

def build_message(start_line, headers, body=""):
    """Serialise a SIP-like message (UTF-8) and add Content-Length."""
    body_bytes = body.encode("utf-8")

    headers = dict(headers)
    headers["Content-Length"] = str(len(body_bytes))

    text = start_line + "\r\n"
    for name, value in headers.items():
        text += f"{name}: {value}\r\n"
    text += "\r\n"

    return text.encode("utf-8") + body_bytes


def parse_message(data):
    """Parse bytes into {'start_line', 'headers' (lower-case names), 'body'}."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Message is not valid UTF-8.")

    if "\r\n\r\n" not in text:
        raise ValueError("Invalid message: missing header separator.")

    header_part, body = text.split("\r\n\r\n", 1)
    lines = header_part.split("\r\n")

    if not lines or not lines[0]:
        raise ValueError("Missing start line.")

    start_line = lines[0]
    if not (start_line.endswith(SIP_VERSION) or start_line.startswith(SIP_VERSION + " ")):
        raise ValueError("Not a SIP/2.0 message.")

    headers = {}
    for line in lines[1:]:
        if ":" not in line:
            raise ValueError(f"Invalid header: {line}")
        name, value = line.split(":", 1)
        headers[name.strip().lower()] = value.strip()

    content_length = headers.get("content-length")
    if content_length is None:
        raise ValueError("Missing Content-Length header.")

    try:
        expected_length = int(content_length)
    except ValueError:
        raise ValueError("Invalid Content-Length.")

    if len(body.encode("utf-8")) != expected_length:
        raise ValueError("Content-Length does not match the body.")

    return {"start_line": start_line, "headers": headers, "body": body}


def parse_status(start_line):
    """'SIP/2.0 486 Busy Here' -> (486, 'Busy Here'). Raises ValueError."""
    match = re.match(r"^SIP/2\.0 (\d{3})(?: (.*))?$", start_line)
    if not match:
        raise ValueError("Not a SIP status line.")
    return int(match.group(1)), match.group(2) or ""


def request_method(start_line):
    return start_line.split(" ", 1)[0]


def cseq_method(message):
    """Method name of the CSeq header ('1 INVITE' -> 'INVITE')."""
    parts = message["headers"].get("cseq", "").split()
    return parts[1] if len(parts) == 2 else ""


# ==============================
# Header value helpers
# ==============================

def uri_user(header_value):
    """'<sip:alice@x.com>;tag=1' -> 'alice@x.com' (None if no SIP URI)."""
    match = re.search(r"sip:([^>;\s]+)", header_value or "")
    return unquote(match.group(1)) if match else None


def header_tag(header_value):
    match = re.search(r";\s*tag=([^;>\s]+)", header_value or "")
    return match.group(1) if match else None


def contact_uri(email, ip, port):
    """Contact URI; the '@' of the e-mail is escaped as %40 (RFC 3261)."""
    return f"<sip:{quote(email, safe='')}@{ip}:{port}>"


def parse_contact(value):
    """'<sip:alice%40x.com@1.2.3.4:50002>' -> ('alice@x.com', '1.2.3.4', 50002)."""
    match = re.search(r"sip:([^@>;\s]+)@([^:>;\s]+)(?::(\d+))?", value or "")
    if not match:
        raise ValueError("Invalid Contact header.")
    user = unquote(match.group(1))
    host = match.group(2)
    port = int(match.group(3)) if match.group(3) else 5060
    if not 1 <= port <= 65535:
        raise ValueError("Invalid Contact port.")
    return user, host, port


# ==============================
# SDP (session description)
# ==============================

def build_sdp(user, ip, rtp_port, payload_type=RTP_PAYLOAD_TYPE):
    """SDP offer/answer for one real-time text (T.140 over RTP) stream."""
    user = re.sub(r"\s+", "_", user) or "-"
    session_id = uuid.uuid4().int % 10 ** 10
    return (
        "v=0\r\n"
        f"o={user} {session_id} {session_id} IN IP4 {ip}\r\n"
        "s=P2P Messaging Session\r\n"
        f"c=IN IP4 {ip}\r\n"
        "t=0 0\r\n"
        "a=charset:UTF-8\r\n"                              # session text is UTF-8
        f"m=text {rtp_port} RTP/AVP {payload_type}\r\n"
        f"a=rtpmap:{payload_type} t140/{RTP_CLOCK_RATE}\r\n"  # T.140 = UTF-8 text
        "a=sendrecv\r\n"
    )


def parse_sdp(body):
    """Extract the text media description. Raises ValueError if unusable."""
    session_ip = None
    media_ip = None
    media = None
    rtpmaps = {}

    for line in body.splitlines():
        if len(line) < 2 or line[1] != "=":
            continue
        key, value = line[0], line[2:].strip()

        if key == "c":
            fields = value.split()
            if len(fields) != 3 or fields[0] != "IN" or fields[1] != "IP4":
                raise ValueError("Unsupported connection line (IPv4 only).")
            if media is None:
                session_ip = fields[2]
            else:
                media_ip = fields[2]
        elif key == "m":
            if media is not None:
                break                      # only the first media is used
            fields = value.split()
            if len(fields) < 4:
                raise ValueError("Invalid media line.")
            media = {"type": fields[0], "port": fields[1],
                     "proto": fields[2], "formats": fields[3:]}
        elif key == "a" and media is not None and value.startswith("rtpmap:"):
            number, _, mapping = value[len("rtpmap:"):].partition(" ")
            rtpmaps[number] = mapping.strip()

    if media is None:
        raise ValueError("SDP has no media line.")
    if media["type"] != "text" or media["proto"] != "RTP/AVP":
        raise ValueError("Only 'm=text ... RTP/AVP' is supported.")

    ip = media_ip or session_ip
    if not ip:
        raise ValueError("SDP has no connection address.")
    try:
        ipaddress.IPv4Address(ip)
    except ValueError:
        raise ValueError("Invalid SDP IPv4 address.")

    try:
        port = int(media["port"])
    except ValueError:
        raise ValueError("Invalid media port.")
    if not 1 <= port <= 65535:
        raise ValueError("Invalid media port.")

    for payload in media["formats"]:
        mapping = rtpmaps.get(payload, "")
        encoding, _, rate = mapping.partition("/")
        if encoding.lower() == "t140":
            return {
                "ip": ip,
                "port": port,
                "payload_type": int(payload),
                "encoding": "t140",
                "clock_rate": int(rate.split("/")[0]) if rate else RTP_CLOCK_RATE,
            }

    raise ValueError("No t140 (UTF-8 text) payload offered.")


# ==============================
# Requests
# ==============================

def _request_headers(from_email, to_email, call_id, ip, sip_port, cseq,
                     method, from_tag=None, to_tag=None, branch=None):
    from_header = f"<sip:{from_email}>" + (f";tag={from_tag}" if from_tag else "")
    to_header = f"<sip:{to_email}>" + (f";tag={to_tag}" if to_tag else "")
    return {
        "Via": f"SIP/2.0/UDP {ip}:{sip_port};branch={branch or new_branch()}",
        "Max-Forwards": "70",
        "From": from_header,
        "To": to_header,
        "Call-ID": call_id,
        "CSeq": f"{cseq} {method}",
        "User-Agent": USER_AGENT,
    }


def create_invite(from_email, to_email, ip, sip_port, rtp_port,
                  call_id=None, from_tag=None, branch=None):
    """INVITE with an SDP offer (media = T.140 text over RTP)."""
    call_id = call_id or new_call_id()
    from_tag = from_tag or new_tag()

    headers = _request_headers(from_email, to_email, call_id, ip, sip_port,
                               1, "INVITE", from_tag=from_tag, branch=branch)
    headers["Contact"] = contact_uri(from_email, ip, sip_port)
    headers["Allow"] = ALLOW
    headers["Content-Type"] = "application/sdp"

    body = build_sdp(from_email, ip, rtp_port)
    return build_message(f"INVITE sip:{to_email} SIP/2.0", headers, body)


def create_ack(from_email, to_email, call_id, ip, sip_port,
               from_tag=None, to_tag=None, branch=None, cseq=1):
    headers = _request_headers(from_email, to_email, call_id, ip, sip_port,
                               cseq, "ACK", from_tag, to_tag, branch)
    return build_message(f"ACK sip:{to_email} SIP/2.0", headers)


def create_cancel(from_email, to_email, call_id, ip, sip_port,
                  from_tag=None, branch=None, cseq=1):
    """CANCEL reuses the Via branch, Call-ID and CSeq number of the INVITE."""
    headers = _request_headers(from_email, to_email, call_id, ip, sip_port,
                               cseq, "CANCEL", from_tag, None, branch)
    return build_message(f"CANCEL sip:{to_email} SIP/2.0", headers)


def create_bye(from_email, to_email, call_id, ip, sip_port,
               cseq=2, from_tag=None, to_tag=None):
    headers = _request_headers(from_email, to_email, call_id, ip, sip_port,
                               cseq, "BYE", from_tag, to_tag)
    return build_message(f"BYE sip:{to_email} SIP/2.0", headers)


# ==============================
# Responses
# ==============================

def create_response(request, status_code, reason, to_tag=None,
                    contact=None, sdp=None):
    """Build a response copying Via/From/To/Call-ID/CSeq from a parsed request."""
    request_headers = request["headers"]

    to_header = request_headers.get("to", "")
    if to_tag and header_tag(to_header) is None:
        to_header += f";tag={to_tag}"

    headers = {
        "Via": request_headers.get("via", ""),
        "From": request_headers.get("from", ""),
        "To": to_header,
        "Call-ID": request_headers.get("call-id", ""),
        "CSeq": request_headers.get("cseq", ""),
        "User-Agent": USER_AGENT,
    }
    if contact:
        headers["Contact"] = contact
    if sdp:
        headers["Content-Type"] = "application/sdp"

    return build_message(f"{SIP_VERSION} {status_code} {reason}", headers, sdp or "")


# ==============================
# Discovery: REGISTER over multicast
# ==============================

def create_register(email, ip, sip_port, peer_id, cseq, expires,
                    group=MULTICAST_GROUP):
    """Presence announcement. Expires: 0 means 'I am leaving'."""
    headers = {
        "Via": f"SIP/2.0/UDP {ip}:{sip_port};branch={new_branch()}",
        "Max-Forwards": "1",                       # never leaves the LAN
        "From": f"<sip:{email}>;tag={peer_id[:10]}",
        "To": f"<sip:{email}>",
        "Call-ID": peer_id,
        "CSeq": f"{cseq} REGISTER",
        "Contact": contact_uri(email, ip, sip_port),
        "Expires": str(expires),
        "Allow": ALLOW,
        "User-Agent": USER_AGENT,
    }
    return build_message(f"REGISTER sip:{group} SIP/2.0", headers)


def parse_register(message):
    """Validate a parsed REGISTER; return {email, host, sip_port, expires, call_id}."""
    if request_method(message["start_line"]) != "REGISTER":
        raise ValueError("Not a REGISTER request.")

    headers = message["headers"]
    call_id = headers.get("call-id", "")
    if not call_id:
        raise ValueError("REGISTER without Call-ID.")

    email = uri_user(headers.get("from", ""))
    if not email or "@" not in email:
        raise ValueError("REGISTER without a valid From address.")

    user, host, port = parse_contact(headers.get("contact", ""))
    if user.lower() != email.lower():
        raise ValueError("Contact does not match From.")

    try:
        expires = int(headers.get("expires", ""))
    except ValueError:
        raise ValueError("REGISTER without a valid Expires header.")
    if not 0 <= expires <= 3600:
        raise ValueError("Expires out of range.")

    return {"email": email, "host": host, "sip_port": port,
            "expires": expires, "call_id": call_id}
