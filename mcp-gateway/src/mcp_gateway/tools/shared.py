"""What several tools use: the bridge-call and reply steps over the hosts, the project
and account filter, and how lists are read aloud."""

from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from mcp_gateway.bridge import BridgeError
from mcp_gateway.hosts import Host, Hosts
from mcp_gateway.replies import describe, folder, report

# Asking every host for its agents (and about itself first) takes at most this long in all;
# a slower host is named as not answering.
LIST_TIMEOUT_S = 8


def helpers(
    hosts: Hosts, root: str | None
) -> tuple[
    Callable[[Any], Awaitable[Any]],
    Callable[[Host, dict], str],
    Callable[[Host, dict, int], str],
]:
    """The tools' shared steps over `hosts` and the projects root: a bridge call whose
    BridgeError becomes a ToolError, an agent's line, and a prompt's or wait's report."""

    async def call(coro):
        try:
            return await coro
        except BridgeError as error:
            raise ToolError(str(error)) from error

    def shown(host: Host, agent: dict) -> str:
        """describe() with the agent's id as the user gives it back."""
        return describe({**agent, "id": hosts.show(host, agent["id"])}, root)

    def reported(host: Host, result: dict, wait_seconds: int) -> str:
        agent = {**result["agent"], "id": hosts.show(host, result["agent"]["id"])}
        return report({**result, "agent": agent}, wait_seconds, root)

    return call, shown, reported


class _Outdated(BridgeError):
    """A host the gateway doesn't call, with why."""


class _Wanted:
    """list_agents' project and account filters; reads as their words, e.g. " in webapp"."""

    def __init__(self, project: str | None, account: str | None):
        project, account = (project or "").strip(), (account or "").strip()
        # "webapp/" is webapp; "/" stays, as an absolute path outside every project starts with
        # it. Windows paths are compared with "/" too.
        slashed = project.replace("\\", "/")
        self.project = (slashed.rstrip("/") or slashed).lower() or None
        self.account = account.lower() or None
        words = [f"in {project}"] if project else []
        words += [f"on the {account} account"] if account else []
        self.words = " ".join(words)

    def matches(self, agent: dict, projects_root: str | None) -> bool:
        if not self.in_project(agent, projects_root):
            return False
        return (
            self.account is None or (agent.get("account") or "").lower() == self.account
        )

    def in_project(self, agent: dict, projects_root: str | None) -> bool:
        if self.project is None:
            return True
        # As listed (the project, e.g. "webapp") or as its full path.
        below = self.project if self.project.endswith("/") else f"{self.project}/"
        places = [folder(agent, projects_root), agent.get("cwd") or ""]
        places = [place.replace("\\", "/").lower() for place in places]
        return any(place == self.project or place.startswith(below) for place in places)

    def __bool__(self) -> bool:
        return bool(self.words)

    def __str__(self) -> str:
        return f" {self.words}" if self.words else ""


def _and(names: list[str]) -> str:
    """ "mac", "mac and linux", "mac, linux and pc": read aloud."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
