"""`mcp-gateway webhook key`: makes the key a webhook service registers with
(lan/webhook.py)."""

import sys
from pathlib import Path

from mcp_gateway.events import WebhookState


def new_key(state_dir: Path) -> None:
    print(WebhookState(state_dir / "webhook.json").new_key())
    print(
        "This is the webhook key; it replaces any previous one.",
        file=sys.stderr,
    )
