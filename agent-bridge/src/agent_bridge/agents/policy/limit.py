"""How many agents may run at once."""

from agent_bridge.agents.errors import AgentLimitReached


def check_agent_limit(running: int, limit: int) -> None:
    """Raises AgentLimitReached if `running` agents are already as many as `limit`."""
    if running >= limit:
        raise AgentLimitReached(
            f"Refusing to start a new agent: {running} agents are already running and "
            f"the limit is {limit}. Stop an agent first.",
        )
