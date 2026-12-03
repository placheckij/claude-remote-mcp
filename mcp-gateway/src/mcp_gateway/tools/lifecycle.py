"""start_agent, rename_agent and stop_agent: an agent's start, name and end."""

import posixpath
import re
from pathlib import PureWindowsPath
from time import monotonic
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from mcp_gateway.bridge import (
    INFO_TIMEOUT_S,
    START_TIMEOUT_S,
    BridgeError,
    BridgeTimeout,
)
from mcp_gateway.hosts import NO_HOSTS, Host, Hosts, gather_hosts, version_problem
from mcp_gateway.registry import NAME_PATTERN
from mcp_gateway.tools.inputs import ACTION, RENAME, STOP, AgentId, AnySender
from mcp_gateway.tools.shared import _and, _Outdated, helpers


def register(mcp: MCPServer, hosts: Hosts, root: str | None) -> None:
    """Add start_agent, rename_agent and stop_agent to `mcp`."""
    call, shown, _ = helpers(hosts, root)

    @mcp.tool(annotations=ACTION)
    async def start_agent(
        project: Annotated[
            str,
            Field(
                min_length=1,
                description="Project folder: one folder name in an agent host's project folders "
                '(e.g. "webapp") or an absolute path on the agent host.',
            ),
        ],
        host: Annotated[
            str | None,
            Field(
                pattern=f"^{NAME_PATTERN}$",
                description="Agent host to start on, as list_agents names it. Leave it out to start "
                "on the host that has the project; needed for an absolute path when there are several hosts.",
            ),
        ] = None,
        name: Annotated[
            str | None,
            Field(
                description='Short agent name, any words; turned into a slug like "my-agent". Defaults to the folder name.'
            ),
        ] = None,
        account: Annotated[
            str | None,
            Field(
                min_length=1,
                max_length=64,
                description='Claude account to start it with, e.g. "work" or "personal". Only when '
                "the user names one; by default the agent host picks the account set up for the folder.",
            ),
        ] = None,
        remote_control: Annotated[
            bool,
            Field(
                description="Turn on Claude Code's Remote Control, so the session shows up in the "
                "Claude app under the name the agent starts with. On by default; false only when the user asks "
                "for it off.",
            ),
        ] = True,
        sender: AnySender = None,
    ) -> str:
        """Start a new Claude Code agent in a project folder on an agent host, with Remote
        Control on unless the user asks otherwise. Without host it starts on the one host that
        has the project, and asks which host when several do. Refused when too many agents are
        already running, the folder is not allowed or the account is unknown."""
        # The start's time also covers these questions (bridge.START_TIMEOUT_S).
        asked = monotonic()
        everywhere = hosts.all()
        unasked: list[str] = []
        if host is not None:
            target = hosts.named(host)
        elif len(everywhere) == 1:
            target = everywhere[0]
        elif not everywhere:
            raise ToolError(NO_HOSTS)
        elif _is_absolute(project):
            raise ToolError(
                f"Say which host has {project}: hosts {_and(hosts.registry.names())}."
            )
        else:
            found = await host_with(everywhere, project)
            if isinstance(found, str):
                return found
            target, unasked = found
        api_version = (await call(hosts.info(target)))["api_version"]
        if problem := version_problem(target.name, api_version):
            raise ToolError(problem)
        # Names come from speech ("my agent"); agent-bridge before /info only takes [\w.-]
        # and needs one. A newer one names an unnamed agent after its folder.
        if api_version >= 2:
            where = {"project": project}
            agent_name = _safe_name(name) if name else None
        else:
            where = {"cwd": _project_folder(root, project)}
            agent_name = _safe_name(name or posixpath.basename(where["cwd"]))
        timeout = max(START_TIMEOUT_S - (monotonic() - asked), 1)
        try:
            agent = await target.bridge.start_agent(
                **where,
                name=agent_name,
                account=account,
                remote_control=remote_control,
                timeout=timeout,
            )
        except BridgeTimeout as error:
            # Not a tool error: the agent may still come up, and starting it again would
            # make a second one.
            return (
                f"{str(error).rstrip('.')}; the agent may still be starting. Check with "
                "list_agents before starting it again."
            )
        except BridgeError as error:
            raise ToolError(str(error)) from error
        started = (
            f"Started on the {agent['account']} account:"
            if agent.get("account")
            else "Started"
        )
        # Started on the one host found; one not asked may have the project too.
        unchecked = (
            f"\nCouldn't ask {_and(unasked)}, which may have {project} too."
            if unasked
            else ""
        )
        remote = _remote_control_note(
            target.name, remote_control, agent.get("remote_control")
        )
        # The account is said up front, not again in the agent's line.
        return (
            f"{started} {shown(target, {**agent, 'account': None})}{remote}{unchecked}"
        )

    async def host_with(
        everywhere: list[Host], project: str
    ) -> tuple[Host, list[str]] | str:
        """The one host that has the project, and the hosts that couldn't be asked;
        otherwise what to tell the user."""

        async def has(host: Host) -> bool:
            info = await hosts.info(host)
            problem = version_problem(host.name, info["api_version"])
            if problem:
                raise _Outdated(problem)
            if info["api_version"] < 2:
                raise _Outdated(f"{host.name} can't look up project names")
            return await host.bridge.find_project(project) is not None

        answers = await gather_hosts(everywhere, has, INFO_TIMEOUT_S)
        matches = [
            host
            for host, answer in zip(everywhere, answers, strict=True)
            if answer is True
        ]
        unasked = [
            host.name
            for host, answer in zip(everywhere, answers, strict=True)
            if isinstance(answer, BaseException)
        ]
        if len(matches) == 1:
            return matches[0], unasked
        if matches:
            return (
                f"{project} is on {_and([host.name for host in matches])}; which one? "
                "Start it again with that host."
            )
        missing = f"No host has a folder {project}."
        if unasked:
            missing += f" Couldn't ask {_and(unasked)}."
        raise ToolError(missing)

    @mcp.tool(annotations=RENAME)
    async def rename_agent(
        agent_id: AgentId,
        name: Annotated[
            str,
            Field(
                min_length=1,
                max_length=200,
                description="New name, any words, as the user said it.",
            ),
        ],
        sender: AnySender = None,
    ) -> str:
        """Rename an agent and its workspace. The name is turned into a slug like
        "my-agent" (with "-2" if another agent has it); the reply gives the name it got."""
        # agent-bridge makes the slug: it knows the other agents' names.
        host, bare = await hosts.route(agent_id)
        agent = await call(host.bridge.rename_agent(bare, name))
        return f"Renamed {agent_id} to {agent['name']}."

    @mcp.tool(annotations=STOP)
    async def stop_agent(agent_id: AgentId, sender: AnySender = None) -> str:
        """Stop an agent and close its terminal pane. Ask the user to confirm first."""
        host, bare = await hosts.route(agent_id)
        try:
            await host.bridge.stop_agent(bare)
        except BridgeTimeout as error:
            # Not a tool error: agent-bridge stops only after a start under way, which can
            # outlast the request, and the pane still closes then.
            return (
                f"{str(error).rstrip('.')}; {agent_id} may still stop. Check with list_agents "
                "before stopping it again."
            )
        except BridgeError as error:
            raise ToolError(str(error)) from error
        return f"Stopped {agent_id}."


def _is_absolute(project: str) -> bool:
    """An absolute path on any host: /srv/app, C:\\work\\app or \\\\server\\share."""
    return posixpath.isabs(project) or PureWindowsPath(project).is_absolute()


def _remote_control_note(host: str, asked: bool, state: str | None) -> str:
    """What start_agent says about Remote Control, only when it isn't as asked: `state` is
    the agent-bridge's, None from one before Remote Control."""
    if state == "blocked":
        return "\nRemote Control is off: the account's organization doesn't allow it."
    if state == "on" and not asked:
        return "\nRemote Control is still on: the host turns it on for every agent."
    if asked and state is None:
        return f"\nRemote Control is off: update {host}'s agent-bridge to turn it on."
    return ""


def _project_folder(projects_root: str | None, project: str) -> str:
    """The folder to start in on an agent-bridge before /info, which can't resolve project
    names: an absolute path as given (agent-bridge checks it against its allowlist), or
    one folder name directly under the projects root."""
    if posixpath.isabs(project):
        return posixpath.normpath(project)
    # ".." would climb out of the root, "." would be the root itself (an agent over every
    # project), and "~" is not expanded on the agent host.
    if any(part in project for part in ("..", "/", "~")) or project.strip() == ".":
        raise ToolError(
            'Give the project as one folder name, like "webapp", or as an absolute path.'
        )
    if projects_root is None:
        raise ToolError(
            "This agent host can't look up project names; give the project as an absolute path."
        )
    return posixpath.join(projects_root, project)


def _safe_name(value: str) -> str:
    return (
        re.sub(r"[^\w.-]+", "-", value.strip()).strip("-.")[:64].strip("-.") or "agent"
    )
