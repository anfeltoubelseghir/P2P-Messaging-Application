# P2P Messaging Platform — UDP multicast discovery (option 3)

Advanced Networks 1 — peer-to-peer real-time messaging over **UDP/RTP**.
Peers are found with **UDP multicast**; sessions are set up with a **SIP-like**
protocol (INVITE / 180 / 200 / ACK / BYE / CANCEL + SDP); chat text travels in
**RTP packets as UTF-8** (RFC 4103 / T.140 payload).

## Run
```
pip install -r requirements.txt
python main.py
```
Python 3.9+ with Tkinter. Create an account on each computer, log in, wait for
the other peer to appear in the list, select it and press **Connect**.

Two peers on one computer (demo / tests):
```
python main.py --sip-port 50002 --rtp-port 50001
python main.py --sip-port 50012 --rtp-port 50011
```
Two computers: same LAN/Wi-Fi, allow Python through the firewall for UDP
50000–50002, and check discovery first with `python lan_check.py`.

## Tests
```
python -m unittest -v
```
(unit tests + end-to-end tests with 2–3 complete peers on loopback; the
discovery tests are skipped automatically if the machine has no multicast.)

## Files
| File | Role |
|---|---|
| `config.py` | ports, multicast group, timers, RTP payload type |
| `sip_messages.py` | SIP-like messages, SDP, REGISTER (discovery) builders/parsers |
| `discovery.py` | multicast REGISTER announcements, peer table, expiry |
| `sip_transport.py` | UDP SIP agent: transactions, retransmission, dialog |
| `session.py` | state machine: one peer at a time |
| `rtp.py`, `chat.py` | RTP packets (UTF-8 payload) and the chat socket |
| `controller.py` | application logic without GUI (also used by the tests) |
| `main.py` | Tkinter GUI |
| `database.py` | local registration / login (SQLite + bcrypt) |
| `lan_check.py` | two-computer multicast check |

## Known limits
Local accounts (no central server), no authentication of remote peers, no
encryption, IPv4 only, one text stream per session, no NAT traversal.
