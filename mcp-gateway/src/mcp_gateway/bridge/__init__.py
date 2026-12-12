"""The agent-bridge client, its typed answers and its errors."""

from mcp_gateway.bridge.client import (
    CONNECT_TIMEOUT_S,
    DEFAULT_TIMEOUT_S,
    INFO_TIMEOUT_S,
    UNUSABLE,
    AgentBridge,
    ask_info,
)
from mcp_gateway.bridge.errors import BridgeError, BridgeTimeout
from mcp_gateway.bridge.models import (
    Agent,
    AgentDetails,
    Approval,
    ApprovalOption,
    Context,
    Info,
    Output,
    PromptResult,
    RenamedAgent,
    StartedAgent,
)

__all__ = [
    "CONNECT_TIMEOUT_S",
    "DEFAULT_TIMEOUT_S",
    "INFO_TIMEOUT_S",
    "UNUSABLE",
    "Agent",
    "AgentBridge",
    "AgentDetails",
    "Approval",
    "ApprovalOption",
    "BridgeError",
    "BridgeTimeout",
    "Context",
    "Info",
    "Output",
    "PromptResult",
    "RenamedAgent",
    "StartedAgent",
    "ask_info",
]
