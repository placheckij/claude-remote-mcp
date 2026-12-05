"""The agent-bridge client, its typed answers and its errors."""

from mcp_gateway.bridge.client import (
    CONNECT_TIMEOUT_S,
    DEFAULT_TIMEOUT_S,
    INFO_TIMEOUT_S,
    START_TIMEOUT_S,
    UNUSABLE,
    WAIT_MARGIN_S,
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
    StartedAgent,
)

__all__ = [
    "CONNECT_TIMEOUT_S",
    "DEFAULT_TIMEOUT_S",
    "INFO_TIMEOUT_S",
    "START_TIMEOUT_S",
    "UNUSABLE",
    "WAIT_MARGIN_S",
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
    "StartedAgent",
    "ask_info",
]
