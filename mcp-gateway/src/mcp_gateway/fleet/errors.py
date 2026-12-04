"""Why a call can't go to an agent host, as one speakable sentence. The fleet raises these;
the tools turn a Refusal into the tool error the caller hears."""


class Refusal(Exception):
    """A refused call; its text is what the caller hears."""


class NoHosts(Refusal):
    def __init__(self) -> None:
        super().__init__(
            "No agent hosts are set up. Add one on the gateway host with `sudo mcp-gateway bridges add <url>`."
        )


class UnknownHost(Refusal):
    def __init__(self, name: str, names: list[str]) -> None:
        super().__init__(f"No host named {name}; hosts: {', '.join(names)}.")


class AmbiguousAgentId(Refusal):
    """A bare agent id while several hosts are set up."""

    def __init__(self, bare: str, names: list[str]) -> None:
        super().__init__(
            f'Several hosts are set up; give the agent id with its host, like "{names[0]}/{bare}". '
            f"Hosts: {', '.join(names)}."
        )


class HostOutdated(Refusal):
    """A host whose bridge API version the gateway doesn't call; the text is
    version_problem's."""


class HostFailed(Refusal):
    """A host that failed when asked whether it can be called; the text is the
    BridgeError's."""
