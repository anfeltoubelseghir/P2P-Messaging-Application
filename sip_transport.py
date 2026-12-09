"""UDP transport and transaction logic for the SIP-like signalling.

Caller (UAC)                               Callee (UAS)
   |------------- INVITE (SDP offer) ------------>|   retransmitted with T1, 2*T1 ... T2
   |<------------------ 180 Ringing --------------|
   |<-------------- 200 OK (SDP answer) ----------|   retransmitted until ACK
   |------------------- ACK --------------------->|
   |<=========== RTP (T.140 text, UTF-8) =========>|
   |------------------- BYE --------------------->|
   |<------------------ 200 OK -------------------|

Other outcomes: 486 Busy Here, 603 Decline, 480 (no answer), 404 (not this
user), 488 (bad SDP), CANCEL / 487 Request Terminated.

Every INVITE is handled in its own thread, so waiting for the user to accept
never blocks the receive loop (BYE, CANCEL, ACK and retransmissions keep
being processed).
"""

import queue
import socket
import threading
import time

from config import (
    SIP_PORT, CHAT_PORT, SIP_T1, SIP_T2, NO_RESPONSE_TIMEOUT,
    RING_TIMEOUT, INVITE_TIMEOUT, BYE_TIMEOUT,
)
from netutil import local_ip_for
from sip_messages import (
    build_sdp, parse_sdp, parse_message, parse_status, request_method,
    cseq_method, uri_user, header_tag, contact_uri, new_tag, new_branch,
    create_invite, create_ack, create_bye, create_cancel, create_response,
)


class SIPAgent:

    def __init__(self, email, session_manager, on_incoming, on_ended=None,
                 on_established=None, on_incoming_closed=None, on_ringing=None,
                 sip_port=SIP_PORT, rtp_port=CHAT_PORT,
                 ring_timeout=RING_TIMEOUT, invite_timeout=INVITE_TIMEOUT):
        self.email = email.strip().lower()
        self.session = session_manager

        # callbacks (called from background threads, never while holding a lock)
        self.on_incoming = on_incoming              # (request, address, result, decision)
        self.on_ended = on_ended                    # () remote peer sent BYE
        self.on_established = on_established        # (peer) callee side: call is up
        self.on_incoming_closed = on_incoming_closed  # () cancelled / timed out
        self.on_ringing = on_ringing                # () caller side: 180 received

        self.sip_port = sip_port
        self.rtp_port = rtp_port
        self.ring_timeout = ring_timeout
        self.invite_timeout = invite_timeout

        self.sock = None
        self.running = False
        self.thread = None

        self.lock = threading.RLock()
        self.dialog = None              # the one active dialog
        self.outgoing = None            # state of the INVITE we sent
        self.server_txns = {}           # call_id -> INVITE server transaction
        self.pending = {}               # call_id -> Queue of responses (client side)
        self.pending_lock = threading.Lock()

    # ------------------------------------------------------------------
    # life cycle
    # ------------------------------------------------------------------

    def start(self):
        if self.running:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # No SO_REUSEADDR: a second instance on the same port must fail loudly
        # (on Windows SO_REUSEADDR would let two programs share the port).
        sock.bind(("0.0.0.0", self.sip_port))
        sock.settimeout(0.1)
        self.sock = sock
        self.running = True
        self.thread = threading.Thread(target=self._listen, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        thread, self.thread = self.thread, None
        if thread and thread is not threading.current_thread():
            thread.join(timeout=1)      # release the port before closing
        sock, self.sock = self.sock, None
        if sock:
            try:
                sock.close()
            except OSError:
                pass

    def _send(self, data, address):
        sock = self.sock
        if sock is None:
            return
        try:
            sock.sendto(data, address)
        except OSError as error:
            print("SIP send error:", error)

    # ------------------------------------------------------------------
    # receive loop
    # ------------------------------------------------------------------

    def _listen(self):
        while self.running:
            sock = self.sock
            if sock is None:
                break
            try:
                data, address = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break

            try:
                message = parse_message(data)
                self._dispatch(message, address)
            except ValueError:
                continue                      # malformed datagram: ignore
            except Exception as error:        # never let the loop die
                print("SIP receive error:", error)

    def _dispatch(self, message, address):
        start = message["start_line"]

        if start.startswith("SIP/2.0 "):
            self._handle_response(message)
            return

        method = request_method(start)
        if method == "INVITE":
            threading.Thread(target=self._handle_invite,
                             args=(message, address), daemon=True).start()
        elif method == "ACK":
            self._handle_ack(message)
        elif method == "BYE":
            self._handle_bye(message, address)
        elif method == "CANCEL":
            self._handle_cancel(message, address)
        else:
            self._send(create_response(message, 405, "Method Not Allowed"), address)

    # ------------------------------------------------------------------
    # UAS: incoming INVITE
    # ------------------------------------------------------------------

    def _purge_txns(self):
        limit = time.monotonic() - 2 * NO_RESPONSE_TIMEOUT
        for call_id in [c for c, t in self.server_txns.items()
                        if t["created"] < limit and t["finished"]]:
            del self.server_txns[call_id]

    def _handle_invite(self, request, address):
        headers = request["headers"]
        call_id = headers.get("call-id", "")

        if not call_id:
            self._send(create_response(request, 400, "Bad Request"), address)
            return

        with self.lock:
            self._purge_txns()
            txn = self.server_txns.get(call_id)
            if txn is not None:                 # retransmitted INVITE
                if txn["last_response"]:
                    self._send(txn["last_response"], address)
                return
            txn = {"created": time.monotonic(), "last_response": None,
                   "ack": threading.Event(), "cancelled": threading.Event(),
                   "accepted": False, "finished": False}
            self.server_txns[call_id] = txn

        to_tag = new_tag()
        local_ip = local_ip_for(address[0])
        contact = contact_uri(self.email, local_ip, self.sip_port)

        def reply(code, reason, sdp=None, final=True):
            data = create_response(request, code, reason, to_tag=to_tag,
                                   contact=contact if code >= 180 else None,
                                   sdp=sdp)
            txn["last_response"] = data
            if final:
                txn["finished"] = True
            self._send(data, address)

        # --- validation ---------------------------------------------------
        destination = uri_user(headers.get("to", ""))
        sender = uri_user(headers.get("from", ""))

        if not sender:
            reply(400, "Bad Request")
            return
        if destination is None or destination.lower() != self.email:
            reply(404, "Not Found")
            return

        try:
            if "application/sdp" not in headers.get("content-type", ""):
                raise ValueError("INVITE without SDP.")
            offer = parse_sdp(request["body"])
        except ValueError:
            reply(488, "Not Acceptable Here")
            return

        # --- one session at a time ---------------------------------------
        if not self.session.receive_call(sender, call_id):
            reply(486, "Busy Here")
            return

        reply(180, "Ringing", final=False)

        # --- let the user decide (without blocking the receive loop) -----
        request["sdp"] = offer
        decision = threading.Event()
        result = {"accept": False}
        try:
            self.on_incoming(request, address, result, decision)
        except Exception as error:
            print("Incoming-call handler error:", error)
            decision.set()

        deadline = time.monotonic() + self.ring_timeout
        while (not decision.is_set() and not txn["cancelled"].is_set()
               and time.monotonic() < deadline and self.running):
            decision.wait(0.1)

        if txn["cancelled"].is_set():
            self.session.reject_call()
            reply(487, "Request Terminated")
            self._notify_closed()
            return

        if not decision.is_set():
            self.session.reject_call()
            reply(480, "Temporarily Unavailable")      # nobody answered
            self._notify_closed()
            return

        if not result["accept"]:
            self.session.reject_call()
            reply(603, "Decline")
            return

        if not self.session.accept_call():
            reply(487, "Request Terminated")
            return

        # --- accept: 200 OK with the SDP answer ---------------------------
        answer = build_sdp(self.email, local_ip, self.rtp_port)
        dialog = {
            "role": "callee", "call_id": call_id,
            "local_email": self.email, "remote_email": sender,
            "local_tag": to_tag, "remote_tag": header_tag(headers.get("from", "")),
            "remote_addr": address, "local_ip": local_ip,
            "cseq": 0, "remote_rtp": offer,
        }
        with self.lock:
            self.dialog = dialog
            txn["accepted"] = True
        reply(200, "OK", sdp=answer)
        ok_response = txn["last_response"]

        if self.on_established:
            try:
                self.on_established({
                    "email": sender, "ip": offer["ip"],
                    "chat_port": offer["port"],
                    "payload_type": offer["payload_type"],
                    "sip_port": address[1],
                })
            except Exception as error:
                print("on_established error:", error)

        # --- wait for the ACK, retransmitting the 200 OK ------------------
        interval = SIP_T1
        end = time.monotonic() + NO_RESPONSE_TIMEOUT
        while not txn["ack"].wait(interval):
            with self.lock:
                if self.dialog is not dialog:      # BYE already ended it
                    return
            if time.monotonic() >= end or not self.running:
                self._abort_dialog(dialog)         # no ACK: the call failed
                return
            self._send(ok_response, address)
            interval = min(interval * 2, SIP_T2)

    def _notify_closed(self):
        if self.on_incoming_closed:
            try:
                self.on_incoming_closed()
            except Exception as error:
                print("on_incoming_closed error:", error)

    def _abort_dialog(self, dialog):
        with self.lock:
            if self.dialog is not dialog:
                return
            self.dialog = None
        self.session.end_call()
        if self.on_ended:
            self.on_ended()

    def _handle_ack(self, message):
        txn = self.server_txns.get(message["headers"].get("call-id", ""))
        if txn:
            txn["ack"].set()

    def _handle_cancel(self, message, address):
        call_id = message["headers"].get("call-id", "")
        txn = self.server_txns.get(call_id)
        if txn is None:
            self._send(create_response(message, 481,
                       "Call/Transaction Does Not Exist"), address)
            return
        if not txn["accepted"]:
            txn["cancelled"].set()
        self._send(create_response(message, 200, "OK"), address)

    def _handle_bye(self, message, address):
        call_id = message["headers"].get("call-id", "")
        with self.lock:
            dialog = self.dialog
            matches = dialog is not None and dialog["call_id"] == call_id
            if matches:
                self.dialog = None

        if matches and self.session.get_state() == "CONNECTED":
            self._send(create_response(message, 200, "OK"), address)
            self.session.end_call()
            if self.on_ended:
                self.on_ended()
        else:
            self._send(create_response(message, 481,
                       "Call/Transaction Does Not Exist"), address)

    # ------------------------------------------------------------------
    # UAC: responses and outgoing INVITE
    # ------------------------------------------------------------------

    def _handle_response(self, message):
        call_id = message["headers"].get("call-id", "")
        with self.pending_lock:
            waiter = self.pending.get(call_id)
        if waiter is not None:
            waiter.put(message)
            return

        # Retransmitted 200 OK for an INVITE that is already established: re-ACK.
        try:
            code, _ = parse_status(message["start_line"])
        except ValueError:
            return
        with self.lock:
            dialog = self.dialog
        if (200 <= code < 300 and cseq_method(message) == "INVITE"
                and dialog and dialog["role"] == "caller"
                and dialog["call_id"] == call_id):
            self._send_ack(dialog)

    def _send_ack(self, dialog, branch=None, to_tag=None):
        ack = create_ack(dialog["local_email"], dialog["remote_email"],
                         dialog["call_id"], dialog["local_ip"], self.sip_port,
                         from_tag=dialog["local_tag"],
                         to_tag=to_tag or dialog["remote_tag"], branch=branch)
        self._send(ack, dialog["remote_addr"])

    def call(self, peer, local_ip):
        """Send an INVITE and wait for the final response.

        Returns the final response (dict, with 'sdp' for 2xx) or None if the
        peer never answered.  The caller must already have used
        session.start_call(), which provides the Call-ID.
        """
        call_id = self.session.call_id
        if not call_id:
            return None

        address = (peer["ip"], int(peer.get("sip_port", SIP_PORT)))
        from_tag = new_tag()
        branch = new_branch()
        invite = create_invite(self.email, peer["email"], local_ip,
                               self.sip_port, self.rtp_port, call_id=call_id,
                               from_tag=from_tag, branch=branch)

        responses = queue.Queue()
        with self.pending_lock:
            self.pending[call_id] = responses

        outgoing = {"call_id": call_id, "branch": branch, "from_tag": from_tag,
                    "address": address, "peer_email": peer["email"],
                    "local_ip": local_ip, "cancelled_at": None, "final": False}
        with self.lock:
            self.outgoing = outgoing

        try:
            return self._invite_transaction(invite, outgoing, responses)
        finally:
            outgoing["final"] = True
            with self.pending_lock:
                self.pending.pop(call_id, None)
            with self.lock:
                if self.outgoing is outgoing:
                    self.outgoing = None

    def _synthetic(self, code, reason):
        return {"start_line": f"SIP/2.0 {code} {reason}", "headers": {}, "body": ""}

    def _invite_transaction(self, invite, outgoing, responses):
        address = outgoing["address"]
        start = time.monotonic()
        no_response_end = start + NO_RESPONSE_TIMEOUT
        final_end = start + self.invite_timeout
        interval = SIP_T1
        next_send = start + interval
        provisional = False

        self._send(invite, address)

        while True:
            now = time.monotonic()
            cancelled_at = outgoing["cancelled_at"]
            if cancelled_at is not None and now > cancelled_at + 4.0:
                return self._synthetic(487, "Request Terminated")

            limit = final_end if provisional else min(next_send, no_response_end)
            if cancelled_at is not None:
                limit = min(limit, cancelled_at + 4.0)

            try:
                message = responses.get(timeout=max(0.0, limit - now))
            except queue.Empty:
                now = time.monotonic()
                if provisional:
                    if now >= final_end:
                        return None
                elif now >= no_response_end:
                    return None
                elif now >= next_send:
                    self._send(invite, address)         # retransmit the INVITE
                    interval = min(interval * 2, SIP_T2)
                    next_send = now + interval
                continue

            if cseq_method(message) != "INVITE":
                continue                               # e.g. 200 OK to a CANCEL
            try:
                code, _ = parse_status(message["start_line"])
            except ValueError:
                continue

            if code < 200:                             # 100 Trying / 180 Ringing
                provisional = True
                if code == 180 and self.on_ringing:
                    try:
                        self.on_ringing()
                    except Exception as error:
                        print("on_ringing error:", error)
                continue

            to_tag = header_tag(message["headers"].get("to", ""))
            dialog = {
                "role": "caller", "call_id": outgoing["call_id"],
                "local_email": self.email, "remote_email": outgoing["peer_email"],
                "local_tag": outgoing["from_tag"], "remote_tag": to_tag,
                "remote_addr": address, "local_ip": outgoing["local_ip"],
                "cseq": 1, "remote_rtp": None,
            }

            if code >= 300:                            # failure: ACK and report
                self._send_ack(dialog, branch=outgoing["branch"], to_tag=to_tag)
                return message

            # 2xx: the session exists -> parse the SDP answer, send ACK
            try:
                message["sdp"] = parse_sdp(message["body"])
            except ValueError:
                message["sdp"] = None
            dialog["remote_rtp"] = message["sdp"]
            with self.lock:
                self.dialog = dialog
            self._send_ack(dialog)

            if message["sdp"] is None:                 # unusable answer: hang up
                self.end_call()
                return self._synthetic(488, "Not Acceptable Here")
            if outgoing["cancelled_at"] is not None:   # CANCEL lost the race with 200
                self.end_call()
                return self._synthetic(487, "Request Terminated")
            return message

    def cancel_call(self):
        """CANCEL the INVITE that has not been answered yet."""
        with self.lock:
            outgoing = self.outgoing
        if not outgoing or outgoing["final"] or outgoing["cancelled_at"] is not None:
            return False
        outgoing["cancelled_at"] = time.monotonic()
        cancel = create_cancel(self.email, outgoing["peer_email"],
                               outgoing["call_id"], outgoing["local_ip"],
                               self.sip_port, from_tag=outgoing["from_tag"],
                               branch=outgoing["branch"])
        self._send(cancel, outgoing["address"])
        return True

    # ------------------------------------------------------------------
    # hang up
    # ------------------------------------------------------------------

    def end_call(self, peer=None, local_ip=None):
        """Send BYE for the active dialog (either side) and reset the session."""
        with self.lock:
            dialog = self.dialog
            self.dialog = None

        if dialog is None:
            self.session.end_call()
            return False

        dialog["cseq"] += 1
        bye = create_bye(dialog["local_email"], dialog["remote_email"],
                         dialog["call_id"], dialog["local_ip"], self.sip_port,
                         cseq=dialog["cseq"], from_tag=dialog["local_tag"],
                         to_tag=dialog["remote_tag"])

        responses = queue.Queue()
        with self.pending_lock:
            self.pending[dialog["call_id"]] = responses
        try:
            self._send(bye, dialog["remote_addr"])
            end = time.monotonic() + BYE_TIMEOUT
            interval = SIP_T1
            next_send = time.monotonic() + interval
            while time.monotonic() < end:
                try:
                    message = responses.get(
                        timeout=max(0.0, min(next_send, end) - time.monotonic()))
                except queue.Empty:
                    if time.monotonic() >= next_send:
                        self._send(bye, dialog["remote_addr"])
                        interval = min(interval * 2, SIP_T2)
                        next_send = time.monotonic() + interval
                    continue
                if cseq_method(message) == "BYE":
                    break                              # 200 OK (or 481): done
        finally:
            with self.pending_lock:
                self.pending.pop(dialog["call_id"], None)

        self.session.end_call()
        return True
