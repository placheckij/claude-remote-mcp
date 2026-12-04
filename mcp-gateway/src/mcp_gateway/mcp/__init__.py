"""The MCP surface claude.ai sees: the tools over the operations, their instructions, and
the pipeline each call runs through."""

from mcp_gateway.mcp.instructions import instructions
from mcp_gateway.mcp.server import build_server

__all__ = ["build_server", "instructions"]
