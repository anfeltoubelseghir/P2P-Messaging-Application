"""Central configuration of the P2P messaging prototype (UDP multicast option)."""

# ------------------------------------------------------------------
# Discovery (UDP multicast, SIP-like REGISTER messages)
# ------------------------------------------------------------------
MULTICAST_GROUP = "239.1.1.1"     # administratively scoped group (RFC 2365)
MULTICAST_PORT = 50000
ANNOUNCE_INTERVAL = 3             # seconds between two REGISTER announcements
PEER_TIMEOUT = 10                 # seconds; sent as "Expires" in every REGISTER
MULTICAST_TTL = 1                 # stay on the local network

# ------------------------------------------------------------------
# Signalling (SIP-like, unicast UDP) and media (RTP, unicast UDP)
# ------------------------------------------------------------------
SIP_PORT = 50002
CHAT_PORT = 50001                 # local RTP port advertised in the SDP

RTP_PAYLOAD_TYPE = 98             # dynamic payload type bound to "t140" in the SDP
RTP_CLOCK_RATE = 1000             # t140 uses a 1000 Hz clock (RFC 4103)
MAX_TEXT_BYTES = 1000             # max UTF-8 bytes of one chat message (fits one datagram)

# ------------------------------------------------------------------
# SIP timers (RFC 3261 section 17 - simplified)
# ------------------------------------------------------------------
SIP_T1 = 0.5                      # initial retransmission interval
SIP_T2 = 4.0                      # maximum retransmission interval
NO_RESPONSE_TIMEOUT = 64 * SIP_T1 # give up if the peer never answers (32 s)
RING_TIMEOUT = 45                 # callee: time the user has to accept
INVITE_TIMEOUT = 60               # caller: must be > RING_TIMEOUT
BYE_TIMEOUT = 3.0
