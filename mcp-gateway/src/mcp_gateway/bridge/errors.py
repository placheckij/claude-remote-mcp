"""What a call to agent-bridge raises."""

from mcp_gateway.bridge.models import Approval


class BridgeError(Exception):
    """A refusal or failure reported by agent-bridge, with its human-readable message and,
    if it answered, the HTTP status."""

    def __init__(
        self,
        message: str,
        status: int | None = None,
        code: str | None = None,
        approval: Approval | None = None,
    ):
        super().__init__(message)
        self.status = status
        # agent-bridge's error code (e.g. "agent_busy"), when it gave one.
        self.code = code
        # agent_blocked: what the agent asks, when agent-bridge could read it.
        self.approval = approval


class BridgeTimeout(BridgeError):
    """agent-bridge took the request but didn't answer in time; it may have acted on it."""
