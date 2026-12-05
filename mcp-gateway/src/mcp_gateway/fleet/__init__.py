"""The host fleet: live hosts in step with the registry, agent handles that speak agent
ids as the user gives them, the bridge version gate, asking hosts at once, and the
refusals it raises."""

from mcp_gateway.fleet.errors import (
    AmbiguousAgentId,
    HostFailed,
    HostOutdated,
    NoHosts,
    Refusal,
    UnknownHost,
)
from mcp_gateway.fleet.fleet import (
    Answered,
    Failed,
    Fleet,
    HostAnswer,
    Outdated,
)
from mcp_gateway.fleet.host import AgentHandle, Host
from mcp_gateway.fleet.versions import API_VERSION, OLDEST_API_VERSION, version_problem

__all__ = [
    "API_VERSION",
    "OLDEST_API_VERSION",
    "AgentHandle",
    "AmbiguousAgentId",
    "Answered",
    "Failed",
    "Fleet",
    "Host",
    "HostAnswer",
    "HostFailed",
    "HostOutdated",
    "NoHosts",
    "Outdated",
    "Refusal",
    "UnknownHost",
    "version_problem",
]
