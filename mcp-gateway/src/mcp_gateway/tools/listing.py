"""list_agents, agent_details and read_output: what runs where, and what it shows."""

from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from mcp_gateway.bridge import BridgeError
from mcp_gateway.hosts import NO_HOSTS, Host, Hosts, gather_hosts, version_problem
from mcp_gateway.registry import NAME_PATTERN
from mcp_gateway.replies import context_line, count, with_truncation_note
from mcp_gateway.tools.inputs import MAX_LINES, READ_ONLY, AgentId, AnySender
from mcp_gateway.tools.shared import (
    LIST_TIMEOUT_S,
    _and,
    _Outdated,
    _Wanted,
    helpers,
)


def register(mcp: MCPServer, hosts: Hosts, root: str | None) -> None:
    """Add list_agents, agent_details and read_output to `mcp`."""
    call, shown, _ = helpers(hosts, root)

    def agents_on(wanted: _Wanted):
        async def agents_on(host: Host) -> _Listed:
            """The host's wanted agents, one line each. Described here, inside gather_hosts,
            so one host's odd answer fails that host only, not the whole list."""
            info = await hosts.info(host)
            problem = version_problem(host.name, info["api_version"])
            if problem:
                raise _Outdated(problem)
            agents = await host.bridge.list_agents()
            if not isinstance(agents, list):
                raise BridgeError(
                    "The agent host answered /agents with something other than a list of agents."
                )
            note = None
            if wanted.account is not None:
                # A bridge before accounts leaves the key out; None is an agent on no account.
                if any("account" not in agent for agent in agents):
                    note = f"{host.name} can't tell agents' accounts: update its agent-bridge."
                elif wanted.account not in [
                    name.lower() for name in info.get("accounts", [])
                ]:
                    note = f"{host.name} has no {wanted.account} account."
                # None is an unnamed config or one that couldn't be read: such an agent may be
                # on this account, so it is counted rather than left out without a word.
                elif unknown := sum(
                    1
                    for a in agents
                    if a.get("account") is None and wanted.in_project(a, root)
                ):
                    note = f"{host.name} has {count(unknown, 'agent')} not known to be on any account."
            lines = [
                shown(host, agent) for agent in agents if wanted.matches(agent, root)
            ]
            return _Listed(lines, note)

        return agents_on

    @mcp.tool(annotations=READ_ONLY)
    async def list_agents(
        host: Annotated[
            str | None,
            Field(
                pattern=f"^{NAME_PATTERN}$",
                description="Only this agent host's agents, as list_agents names it.",
            ),
        ] = None,
        platform: Annotated[
            Literal["macos", "linux", "windows"] | None,
            Field(description="Only agents on hosts running this operating system."),
        ] = None,
        project: Annotated[
            str | None,
            # Not blank: a filter that strips to nothing would quietly list everything.
            Field(
                min_length=1,
                max_length=200,
                pattern=r"\S",
                description='Only agents in this project folder, e.g. "webapp".',
            ),
        ] = None,
        account: Annotated[
            str | None,
            Field(
                min_length=1,
                max_length=64,
                pattern=r"\S",
                description='Only agents on this Claude account, e.g. "work".',
            ),
        ] = None,
        sender: AnySender = None,
    ) -> str:
        """List the Claude Code agents on every agent host with id, name, status, folder and
        account. Give host, platform, project or account only when the user asks for those
        agents. A host that doesn't answer is named, and the others are still listed."""
        everywhere = hosts.all()
        if not everywhere:
            raise ToolError(NO_HOSTS)
        asked = everywhere if host is None else [hosts.named(host)]
        if platform is not None:
            runs_none = (
                f"No agent host runs {PLATFORM_NAMES[platform]}."
                if host is None
                else f"{host} doesn't run {PLATFORM_NAMES[platform]}."
            )
            # Hosts that never said are asked; after answering, only those that run it count.
            asked = [
                one for one in asked if _platform(one) in (None, PLATFORMS[platform])
            ]
            if not asked:
                return runs_none
        wanted = _Wanted(project, account)
        # One host waits as long as before there were several: there is nothing else to list.
        # Named, or the only host set up; one a platform filter left among several is not.
        only_one = host is not None or len(everywhere) == 1
        answers = await gather_hosts(
            asked, agents_on(wanted), None if only_one else LIST_TIMEOUT_S
        )
        unsure: list[str] = []
        if platform is not None:
            # Answered without saying (a bridge before /info): left out, and named.
            unsure = [
                f"{one.name} can't say which system it runs: update its agent-bridge."
                for one, answer in zip(asked, answers, strict=True)
                if _platform(one) is None and not isinstance(answer, BaseException)
            ]
            kept = [
                (one, answer)
                for one, answer in zip(asked, answers, strict=True)
                if _platform(one) == PLATFORMS[platform]
                or (_platform(one) is None and isinstance(answer, BaseException))
            ]
            if not kept:
                return "\n".join(unsure) if unsure else runs_none
            asked, answers = [one for one, _ in kept], [answer for _, answer in kept]
        # A host down fails the call only when it was the one asked; among several it is named.
        if len(asked) == 1 and (only_one or not isinstance(answers[0], BaseException)):
            (listed,) = answers
            if isinstance(listed, BaseException):
                raise ToolError(str(listed)) from listed
            # Picked by host or platform: say which, as other hosts may have agents.
            where = (
                f"{wanted} on {asked[0].name}"
                if host is not None or platform is not None
                else str(wanted)
            )
            if not listed.lines:
                head = f"No agents{where}." if where else "No agents are running."
            else:
                head = f"{count(len(listed.lines), 'agent')}{where}:"
            return "\n".join([head, *listed.lines, *_notes(answers), *unsure])
        return "\n".join([_by_host(asked, answers, wanted), *unsure])

    @mcp.tool(annotations=READ_ONLY)
    async def agent_details(agent_id: AgentId, sender: AnySender = None) -> str:
        """Show one agent's name, status, folder and how full its context window is."""
        host, bare = await hosts.route(agent_id)
        agent = await call(host.bridge.get_agent(bare))
        return f"{shown(host, agent)}\n{context_line(agent)}"

    @mcp.tool(annotations=READ_ONLY)
    async def read_output(
        agent_id: AgentId,
        lines: Annotated[
            int, Field(ge=1, le=MAX_LINES, description="How many recent lines.")
        ] = 20,
        sender: AnySender = None,
    ) -> str:
        """Read the latest lines of an agent's terminal (its recent answer or question)."""
        host, bare = await hosts.route(agent_id)
        output = await call(host.bridge.read_output(bare, lines))
        return with_truncation_note(output)


# list_agents' platforms, as agent-bridge's /info names them and as they are read aloud.
PLATFORMS = {"macos": "darwin", "linux": "linux", "windows": "windows"}
PLATFORM_NAMES = {"macos": "macOS", "linux": "Linux", "windows": "Windows"}


def _platform(host: Host) -> str | None:
    """What the host last said it runs; None before it said (or a bridge before /info)."""
    return (host.record.info or {}).get("platform")


class _Listed:
    """One host's agent lines for list_agents."""

    def __init__(self, lines: list[str], note: str | None):
        self.lines = lines
        # Why an account filter can't find agents there, e.g. the host has no such account.
        self.note = note


def _notes(answers: list) -> list[str]:
    return [
        answer.note for answer in answers if isinstance(answer, _Listed) and answer.note
    ]


def _by_host(everywhere: list[Host], answers: list, wanted: _Wanted) -> str:
    """list_agents with several hosts: each host's agent lines under it, then the hosts
    with none, then those that didn't answer or need an update."""
    agents = sum(len(answer.lines) for answer in answers if isinstance(answer, _Listed))
    lines = [f"{count(agents, 'agent')}{wanted} on {count(len(everywhere), 'host')}."]
    empty, failed = [], []
    for host, answer in zip(everywhere, answers, strict=True):
        if isinstance(answer, _Outdated):
            failed.append(str(answer))
        elif isinstance(answer, BaseException):
            failed.append(f"{host.name} didn't answer: {answer}")
        elif not answer.lines:
            empty.append(host.name)
        else:
            lines.append(f"{host.name}, {count(len(answer.lines), 'agent')}:")
            lines += answer.lines
    if empty:
        lines.append(f"No agents{wanted} on {_and(empty)}.")
    return "\n".join(lines + failed + _notes(answers))
