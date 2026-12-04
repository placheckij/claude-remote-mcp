"""Call events: the outbound webhook, a service on the LAN that is told about the tools
Claude calls.

WebhookState (state.py) is webhook.json: the gateway key's hash and the one registration.
Deliverer (delivery.py) posts the signed events, each in its own task so that no tool call
waits for one. The MCP surface's CallEvents middleware tells it about each call.
"""

from mcp_gateway.events.delivery import SEQ_MAX, Deliverer, signature
from mcp_gateway.events.state import Registration, WebhookState

__all__ = ["SEQ_MAX", "Deliverer", "Registration", "WebhookState", "signature"]
