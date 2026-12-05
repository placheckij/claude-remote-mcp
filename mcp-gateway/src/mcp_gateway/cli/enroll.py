"""`mcp-gateway enroll`: opens a window for agent-bridges to add themselves
(enrollment/window.py) and prints the string they need."""

import socket
from collections.abc import Callable
from datetime import datetime

from mcp_gateway.cli.common import Refused
from mcp_gateway.enrollment.window import Enrollment, enrollment_string
from mcp_gateway.infra.network import is_lan

# Where the gateway listens (setup.sh's PORT).
DEFAULT_PORT = 8766


def enroll(
    enrollment: Enrollment,
    address: str | None,
    port: int,
    reachable: Callable[[str, int], bool],
) -> None:
    if address is None:
        raise Refused("Couldn't tell this host's LAN address; give it with --address.")
    if not is_lan(address):
        raise Refused(
            f"{address} isn't a private, loopback or link-local IP address; give one with --address."
        )
    if "%" in address:
        raise Refused(
            f"{address} has a zone, which the enrollment string can't carry; give another with --address."
        )
    host = f"[{address}]" if ":" in address else address
    # E.g. an IPv6 address while the gateway listens on 0.0.0.0, or one listening on 127.0.0.1.
    if not reachable(address, port):
        raise Refused(
            f"Nothing answers at {host}:{port}, so agent hosts couldn't enroll there. Is mcp-gateway running, "
            "listening on that address? Give another with --address and --port."
        )
    secret, expires_at = enrollment.open()
    until = datetime.fromtimestamp(expires_at).strftime("%H:%M")
    print(
        f"Agent hosts can enroll until {until}, as many as you like. On each one, run:"
    )
    print(f"  agent-bridge enroll '{enrollment_string(address, port, secret)}'")


def reachable(address: str, port: int) -> bool:
    try:
        socket.create_connection((address, port), timeout=3).close()
    except OSError:
        return False
    return True


def lan_address() -> str | None:
    """The address of the interface the default route goes through."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            # Picks the route only: a UDP socket sends nothing until written to.
            probe.connect(("192.0.2.1", 9))
        except OSError:
            return None
        return probe.getsockname()[0]
