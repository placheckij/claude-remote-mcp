"""What the API does with agents on top of herdr: path and count limits, folder trust,
starting, renaming and stopping them.

Agents are addressed by their herdr pane id (e.g. `w1:p1`).
"""

import asyncio
import logging
import uuid
from pathlib import Path, PurePath

from agent_bridge.agents.policy.access import Access
from agent_bridge.agents.policy.accounts import Accounts, claude_env
from agent_bridge.agents.policy.claude_args import has_remote_control, picks_session
from agent_bridge.agents.policy.limit import check_agent_limit
from agent_bridge.agents.policy.projects import Projects
from agent_bridge.agents.policy.trust import Trust
from agent_bridge.agents.prompter import Prompter
from agent_bridge.agents.roster import Roster
from agent_bridge.errors import BridgeError
from agent_bridge.herdr import (
    REMOTE_CONTROL_BLOCKED_TEXT,
    Herdr,
    HerdrError,
    start_agent,
)
from agent_bridge.herdr.models import (
    HerdrAgent,
    HerdrErrorCode,
    Started,
)
from agent_bridge.names import herdr_name, is_project_name
from agent_bridge.saved.models import SavedAgent
from agent_bridge.saved.store import SavedAgentsStore
from agent_bridge.schemas import (
    AgentSummary,
    StartedAgent,
)
from agent_bridge.settings import Settings
from agent_bridge.state import StateError

log = logging.getLogger(__name__)


class AgentService:
    def __init__(
        self,
        settings: Settings,
        herdr: Herdr,
        bridge_id: str | None = None,
        saved_path: Path | None = None,
    ):
        self.settings = settings
        self.access = Access(settings.allowed_roots)
        self.projects = Projects(self.access)
        self.accounts = Accounts.from_settings(settings)
        self.trust = Trust(settings.trust_root)
        self.herdr = herdr
        self.roster = Roster(settings, herdr, self.access, self.accounts, bridge_id)
        self.prompter = Prompter(settings, herdr, self.roster)
        # agents.json, which a stopped agent is taken out of so a restore doesn't bring it back.
        self.saved = SavedAgentsStore(saved_path) if saved_path else None
        # Terminal ids of agents stopped here, which the saving of running agents leaves out.
        self.stopped: set[str] = set()
        # Conversations those agents ran: an entry a restore kept for one under an old
        # terminal would bring it back, so it goes too.
        self.stopped_sessions: set[str] = set()
        # Those of them whose stop couldn't take their entries out of agents.json: any entry
        # for one is stale. Otherwise one written since (save-agents) was written on purpose.
        self.unforgotten_sessions: set[str] = set()
        # Serializes count-then-start and picking a free name, so concurrent requests can
        # neither exceed the limit nor give two agents the same name.
        self._start_lock = asyncio.Lock()

    def find_project(self, name: str) -> Path | None:
        return self.projects.find(name)

    async def start_agent(
        self,
        name: str | None,
        account: str | None = None,
        *,
        project: str,
        remote_control: bool = False,
    ) -> StartedAgent:
        asked, folder = project, self.projects.folder(project)
        account, config_dir = self.accounts.choose(folder, account)
        # Named after the folder as given, not where a link to it leads.
        given = PurePath(asked).name
        default_name = given if is_project_name(given) else folder.name
        async with self._start_lock:
            running = await self._check_agent_limit()
            name = herdr_name(name or default_name, {agent.name for agent in running})
            await self.trust.ensure(folder, config_dir)
            args = list(self.settings.claude_args)
            # AGENT_BRIDGE_CLAUDE_ARGS may turn it on for every agent already.
            on = has_remote_control(args)
            if remote_control and not on:
                # Named like the agent, so the Claude app lists the session by that name.
                args += ["--remote-control", name]
                on = True
            # Its own conversation id, so a restore resumes exactly this conversation even
            # when other agents work in the same folder. Not when AGENT_BRIDGE_CLAUDE_ARGS
            # picks the conversation already: Claude Code refuses both together.
            if not picks_session(args):
                args += ["--session-id", str(uuid.uuid4())]
            notice = REMOTE_CONTROL_BLOCKED_TEXT if on else None
            agent, blocked = await self._start_with_one_retry(
                name, folder, config_dir, args, notice
            )
        state = "blocked" if blocked else "on" if on else "off"
        summary = self.roster.summary(agent).model_dump()
        return StartedAgent(**{**summary, "account": account, "remote_control": state})

    async def restart_agent(self, saved: SavedAgent, resume: list[str]) -> HerdrAgent:
        """Start a saved agent again as it was, with `resume` before its arguments (after
        them, a trailing flag with an optional value would take it): in its folder, on its
        account. None of start_agent's checks (agent limit, allowed roots, trust): it puts
        back an agent that was running, started remotely or by hand."""
        folder = Path(saved.cwd)
        notice = REMOTE_CONTROL_BLOCKED_TEXT if has_remote_control(saved.args) else None
        async with self._start_lock:
            running = await self.herdr.list_agents()
            name = herdr_name(
                saved.name or folder.name, {agent.name for agent in running}
            )
            agent, _ = await self._start_with_one_retry(
                name, folder, self.config_dir_of(saved), resume + saved.args, notice
            )
        return agent

    def config_dir_of(self, saved: SavedAgent) -> Path | None:
        return self.accounts.config_dir_of(saved)

    async def _start_with_one_retry(
        self,
        name: str,
        folder: Path,
        config_dir: Path | None,
        args: list[str],
        notice: str | None,
    ) -> Started:
        # herdr 0.8.0 once failed a start with "expected claude, detected " (no agent seen
        # in the pane yet); 20 later tries all worked. The failed attempt's workspace is
        # already closed, so one more try in a fresh workspace is safe.
        for attempt in (1, 2):
            try:
                return await start_agent(
                    self.herdr,
                    name,
                    str(folder),
                    claude_env(config_dir),
                    args,
                    notice=notice,
                )
            except HerdrError as error:
                if error.code == HerdrErrorCode.FOLDER_NOT_TRUSTED:
                    raise BridgeError(
                        409,
                        error.code,
                        self.trust.untrusted_message(folder, config_dir),
                    ) from error
                if not error.message.startswith("expected claude, detected"):
                    raise
                if attempt == 2:
                    raise BridgeError(
                        502,
                        "agent_not_detected",
                        "Claude Code didn't come up in the new workspace, twice, so the "
                        "workspaces were closed. Try starting the agent again in a moment.",
                    ) from error
        raise AssertionError("unreachable")

    async def rename_agent(self, agent_id: str, name: str) -> AgentSummary:
        """Give the agent and its workspace the same new name, as start_agent does."""
        agent = await self.roster.controllable(agent_id)
        async with self._start_lock:
            running = await self.herdr.list_agents()
            name = herdr_name(name, {a.name for a in running if a.pane_id != agent_id})
            renamed = await self.herdr.rename_agent(agent_id, name)
            await self.herdr.rename_workspace(agent.workspace_id, name)
        return await self.roster.detailed(self.roster.summary(renamed))

    async def stop_agent(self, agent_id: str) -> None:
        # After any start under way: a restore's start whose pane closed under it would keep
        # the saved agent for the next restart.
        async with self._start_lock:
            # Looking the agent up first also refuses panes that aren't agents (a shell, a dev
            # server): herdr answers agent_not_found, a 404.
            found = await self.herdr.get_agent(agent_id)
            self.roster.check_controllable(agent_id, found)
            terminal_id = found.terminal_id
            session_id = found.session_id(kind_checked=False)
            # The session this stop adds to stopped_sessions, if any.
            stopping_session = (
                session_id
                if session_id and session_id not in self.stopped_sessions
                else None
            )
            if terminal_id:
                # Before the pane closes and before forget: the watcher may be midway through a
                # snapshot that still lists this agent, and it checks this set under the file's
                # lock, which forget takes too, so the agent can't be written back.
                self.stopped.add(terminal_id)
            if stopping_session:
                # As early: a restore may be deciding to keep an entry for it right now.
                self.stopped_sessions.add(stopping_session)
            try:
                await self.herdr.close_pane(agent_id)
            except BaseException:
                # Still running, so it must stay saved.
                self.stopped.discard(terminal_id)
                if stopping_session:
                    self.stopped_sessions.discard(stopping_session)
                raise
        if self.saved is None or not terminal_id:
            return
        try:
            # In a thread: the file's lock may be waited for.
            await asyncio.to_thread(
                self.saved.forget, terminal_id, session_id, stopped=True
            )
        except (OSError, StateError) as error:
            # The agent is stopped all the same; the restore and the watcher's writes drop its
            # entries instead.
            if session_id:
                self.unforgotten_sessions.add(session_id)
            log.warning(
                "Stopped %s but couldn't take it out of %s: %s",
                agent_id,
                self.saved.path,
                error,
            )

    async def _check_agent_limit(self) -> list[HerdrAgent]:
        """The running agents, unless there are already as many as the limit allows."""
        running = await self.herdr.list_agents()
        check_agent_limit(len(running), self.settings.max_agents)
        return running
