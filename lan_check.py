"""Check multicast discovery between two computers (run it on both).

    python lan_check.py [email]

It prints the network interface that is used and every peer that is heard.
If the other computer never appears: same Wi-Fi/LAN? router "client/AP
isolation" off? firewall allows Python on private networks (UDP 50000-50002)?
"""
import sys
import time

from config import MULTICAST_GROUP, MULTICAST_PORT
from discovery import PeerDiscovery

email = sys.argv[1] if len(sys.argv) > 1 else "check@example.com"


def on_event(event, peer):
    print(f"[{time.strftime('%H:%M:%S')}] {event.upper():7} {peer['email']} "
          f"at {peer['ip']}:{peer['sip_port']}")


discovery = PeerDiscovery(email, on_event)
try:
    discovery.start()
except RuntimeError as error:
    sys.exit(f"Discovery could not start: {error}")

print(f"Group {MULTICAST_GROUP}:{MULTICAST_PORT}, local address {discovery.local_ip}")
print("Listening for 30 seconds (Ctrl+C to stop) ...")
try:
    time.sleep(30)
except KeyboardInterrupt:
    pass
finally:
    print("Peers heard:", [p["email"] for p in discovery.get_peers()] or "none")
    discovery.stop()
