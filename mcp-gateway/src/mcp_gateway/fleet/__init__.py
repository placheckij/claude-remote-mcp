"""The host fleet: live hosts in step with the registry, agent-id addressing, the bridge
version gate, asking hosts at once, and the refusals it raises."""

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
    Host,
    HostAnswer,
    Outdated,
)
from mcp_gateway.fleet.versions import API_VERSION, OLDEST_API_VERSION, version_problem

__all__ = [
    "API_VERSION",
    "OLDEST_API_VERSION",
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
