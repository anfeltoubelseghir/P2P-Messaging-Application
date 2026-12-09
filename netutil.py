"""Small network helpers."""
import socket


def local_ip_for(target_ip="8.8.8.8", port=9):
    """Return the local IPv4 address the OS would use to reach target_ip.

    A UDP connect() sends no packet; it only makes the kernel choose the
    outgoing interface. Falls back to 127.0.0.1 when there is no route.
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect((target_ip, port))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()
