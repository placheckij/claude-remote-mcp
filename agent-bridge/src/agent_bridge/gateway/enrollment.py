"""What `sudo mcp-gateway enroll` prints, and the advice for a gateway that lost this host."""

import re

# What `sudo mcp-gateway enroll` prints: crm1@<address>:<port>#<secret>.
ENROLLMENT = re.compile(
    r"crm1@(\[[0-9A-Fa-f:.]+\]|[0-9.]+):([0-9]{1,5})#([0-9a-f]{24})"
)
# For a gateway that no longer has this host, e.g. after it was reinstalled.
ENROLL_AGAIN = (
    "To enroll again, run `sudo mcp-gateway enroll` on the gateway host, then "
    "`agent-bridge enroll <string>` here."
)


def parse_enrollment(text: str) -> tuple[str, str]:
    """The gateway's URL and the secret in an enrollment string."""
    match = ENROLLMENT.fullmatch(text.strip())
    if match is None:
        raise ValueError(
            "That isn't an enrollment string. Run `sudo mcp-gateway enroll` on the gateway host; "
            "it prints one like crm1@192.168.1.10:8766#…"
        )
    host, port, secret = match.groups()
    return f"http://{host}:{port}", secret
