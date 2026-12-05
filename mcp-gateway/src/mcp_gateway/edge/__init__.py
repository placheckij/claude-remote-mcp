"""What stands in front of the gateway's routes: who is calling (caller.py), which callers
may reach them (zones.py), the token check (bearer.py) and what /mcp needs before the
transport (mcp_guard.py)."""

from mcp_gateway.edge.bearer import BearerAuth
from mcp_gateway.edge.mcp_guard import ALLOWED_ORIGINS, McpGuard
from mcp_gateway.edge.zones import ZoneGate

__all__ = ["ALLOWED_ORIGINS", "BearerAuth", "McpGuard", "ZoneGate"]
