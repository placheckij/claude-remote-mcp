"""How many agents may run at once."""

from agent_bridge.api.errors import BridgeError


def check_agent_limit(running: int, limit: int) -> None:
    """Raises 409 agent_limit_reached if `running` agents are already as many as `limit`."""
    if running >= limit:
        raise BridgeError(
            409,
            "agent_limit_reached",
            f"Refusing to start a new agent: {running} agents are already running and "
            f"the limit is {limit}. Stop an agent first.",
        )
