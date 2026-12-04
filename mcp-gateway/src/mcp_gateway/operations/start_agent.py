"""start_agent: a new agent in a project folder on an agent host."""

import posixpath
import re
from pathlib import PureWindowsPath
from time import monotonic
from typing import Annotated

from pydantic import Field

from mcp_gateway.bridge import (
    INFO_TIMEOUT_S,
    START_TIMEOUT_S,
    BridgeError,
    BridgeTimeout,
    Info,
)
from mcp_gateway.fleet import (
    Answered,
    Fleet,
    Host,
    HostOutdated,
    NoHosts,
    Refusal,
    version_problem,
)
from mcp_gateway.operations.operation import Effect, Outcome, Reply, Unconfirmed
from mcp_gateway.operations.params import AnySender
from mcp_gateway.operations.shared import _and, helpers
from mcp_gateway.state.registry import NAME_PATTERN


class StartAgent:
    name = "start_agent"
    effect = Effect.ACTION

    def __init__(self, fleet: Fleet):
        self.fleet = fleet
        self._call, self._shown, _ = helpers(fleet)

    async def run(
        self,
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
    ) -> Outcome:
        """Start a new Claude Code agent in a project folder on an agent host, with Remote
        Control on unless the user asks otherwise. Without host it starts on the one host that
        has the project, and asks which host when several do. Refused when too many agents are
        already running, the folder is not allowed or the account is unknown."""
        fleet = self.fleet
        # The start's time also covers these questions (bridge.START_TIMEOUT_S).
        asked = monotonic()
        everywhere = fleet.all()
        unasked: list[str] = []
        if host is not None:
            target = fleet.named(host)
        elif len(everywhere) == 1:
            target = everywhere[0]
        elif not everywhere:
            raise NoHosts()
        elif _is_absolute(project):
            raise Refusal(
                f"Say which host has {project}: hosts {_and(fleet.registry.names())}."
            )
        else:
            found = await self._host_with(everywhere, project)
            if isinstance(found, str):
                return Reply(found)
            target, unasked = found
        api_version = (await self._call(fleet.info(target))).api_version
        if problem := version_problem(target.name, api_version):
            raise HostOutdated(problem)
        # Names come from speech ("my agent"), so they go as a slug; agent-bridge names an
        # unnamed agent after its folder.
        agent_name = _safe_name(name) if name else None
        timeout = max(START_TIMEOUT_S - (monotonic() - asked), 1)
        try:
            agent = await target.bridge.start_agent(
                project=project,
                name=agent_name,
                account=account,
                remote_control=remote_control,
                timeout=timeout,
            )
        except BridgeTimeout as error:
            # Not a refusal: the agent may still come up, and starting it again would
            # make a second one.
            return Unconfirmed(
                f"{str(error).rstrip('.')}; the agent may still be starting. Check with "
                "list_agents before starting it again."
            )
        except BridgeError as error:
            raise Refusal(str(error)) from error
        started = (
            f"Started on the {agent.account} account:" if agent.account else "Started"
        )
        # Started on the one host found; one not asked may have the project too.
        unchecked = (
            f"\nCouldn't ask {_and(unasked)}, which may have {project} too."
            if unasked
            else ""
        )
        remote = _remote_control_note(remote_control, agent.remote_control)
        # The account is said up front, not again in the agent's line.
        without_account = agent.model_copy(update={"account": None})
        return Reply(
            f"{started} {self._shown(target, without_account)}{remote}{unchecked}"
        )

    async def _host_with(
        self, everywhere: list[Host], project: str
    ) -> tuple[Host, list[str]] | str:
        """The one host that has the project, and the hosts that couldn't be asked;
        otherwise what to tell the user."""

        async def has(host: Host, info: Info) -> bool:
            return await host.bridge.find_project(project) is not None

        answers = await self.fleet.ask_each(everywhere, has, INFO_TIMEOUT_S)
        matches = [
            answer.host
            for answer in answers
            if isinstance(answer, Answered) and answer.answer
        ]
        unasked = [
            answer.host.name for answer in answers if not isinstance(answer, Answered)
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
        raise Refusal(missing)


def _is_absolute(project: str) -> bool:
    """An absolute path on any host: /srv/app, C:\\work\\app or \\\\server\\share."""
    return posixpath.isabs(project) or PureWindowsPath(project).is_absolute()


def _remote_control_note(asked: bool, state: str) -> str:
    """What start_agent says about Remote Control, only when it isn't as asked: `state` is
    the agent-bridge's ("on", "off" or "blocked")."""
    if state == "blocked":
        return "\nRemote Control is off: the account's organization doesn't allow it."
    if state == "on" and not asked:
        return "\nRemote Control is still on: the host turns it on for every agent."
    return ""


def _safe_name(value: str) -> str:
    return (
        re.sub(r"[^\w.-]+", "-", value.strip()).strip("-.")[:64].strip("-.") or "agent"
    )
