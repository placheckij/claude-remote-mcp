"""Starting, restarting, renaming and stopping agents: the agent limit, folder trust and
free names under one start lock, and each stop marked in the StopLedger.

Agents are addressed by their herdr pane id (e.g. `w1:p1`).
"""

import asyncio
import logging
import uuid
from pathlib import Path, PurePath

from agent_bridge.agents.errors import AgentNotDetected, FolderNotTrusted
from agent_bridge.agents.ledger import StopLedger
from agent_bridge.agents.models import AgentSummary, RemoteControl, StartedAgent
from agent_bridge.agents.policy.accounts import Accounts, claude_env
from agent_bridge.agents.policy.limit import check_agent_limit
from agent_bridge.agents.policy.projects import Projects
from agent_bridge.agents.policy.trust import Trust
from agent_bridge.agents.roster import Roster
from agent_bridge.claude_args import (
    has_remote_control,
    names_session,
    picks_session,
    session_id_in,
)
from agent_bridge.claude_process import claude_process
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
from agent_bridge.names import display_name, herdr_name, is_project_name
from agent_bridge.saved.models import SavedAgent
from agent_bridge.saved.store import SavedAgentsStore
from agent_bridge.settings import Settings
from agent_bridge.state import StateError

log = logging.getLogger(__name__)


class Lifecycle:
    def __init__(
        self,
        settings: Settings,
        herdr: Herdr,
        roster: Roster,
        projects: Projects,
        accounts: Accounts,
        trust: Trust,
        saved: SavedAgentsStore | None = None,
    ):
        self.settings = settings
        self.herdr = herdr
        self.roster = roster
        self.projects = projects
        self.accounts = accounts
        self.trust = trust
        # agents.json, which a stopped agent is taken out of so a restore doesn't bring it back.
        self.saved = saved
        # What stops leave for the restore and the watcher's writes.
        self.ledger = StopLedger()
        # Serializes count-then-start and picking a free name, so concurrent requests can
        # neither exceed the limit nor give two agents the same name.
        self._start_lock = asyncio.Lock()

    async def start_agent(
        self,
        name: str | None,
        account: str | None = None,
        *,
        project: str,
        remote_control: bool = False,
    ) -> StartedAgent:
        # In a thread: resolving folders on a slow or network mount would block every request.
        folder, (account, config_dir) = await asyncio.to_thread(
            self._folder_and_account, project, account
        )
        asked = project
        # Named after the folder as given, not where a link to it leads.
        given = PurePath(asked).name
        default_name = given if is_project_name(given) else folder.name
        async with self._start_lock:
            running = await self._check_agent_limit()
            slug = herdr_name(name or default_name, {agent.name for agent in running})
            # The name as given, for the workspace and the session; herdr's is a slug.
            label = display_name(name or default_name) or slug
            await self.trust.ensure(folder, config_dir)
            args = list(self.settings.claude_args)
            # A name given names the session too, unless AGENT_BRIDGE_CLAUDE_ARGS does
            # already: Claude Code takes one. Unnamed, Claude Code names it after the work.
            if name is not None and not names_session(args):
                args += ["--name", label]
            # AGENT_BRIDGE_CLAUDE_ARGS may turn it on for every agent already.
            on = has_remote_control(args)
            if remote_control and not on:
                # Named like the session, so the Claude app lists it by that name.
                args += ["--remote-control", label]
                on = True
            # Its own conversation id, so a restore resumes exactly this conversation even
            # when other agents work in the same folder. Not when AGENT_BRIDGE_CLAUDE_ARGS
            # picks the conversation already: Claude Code refuses both together.
            if not picks_session(args):
                args += ["--session-id", str(uuid.uuid4())]
            notice = REMOTE_CONTROL_BLOCKED_TEXT if on else None
            agent, blocked = await self._start_with_one_retry(
                slug, folder, config_dir, args, notice, label
            )
        state = RemoteControl.ON if on else RemoteControl.OFF
        if blocked:
            state = RemoteControl.BLOCKED
        summary = self.roster.summary(agent).model_dump()
        return StartedAgent(**{**summary, "account": account, "remote_control": state})

    def _folder_and_account(
        self, project: str, account: str | None
    ) -> tuple[Path, tuple[str | None, Path | None]]:
        folder = self.projects.folder(project)
        return folder, self.accounts.choose(folder, account)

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
                name,
                folder,
                self.accounts.config_dir_of(saved),
                resume + saved.args,
                notice,
            )
        return agent

    async def _start_with_one_retry(
        self,
        name: str,
        folder: Path,
        config_dir: Path | None,
        args: list[str],
        notice: str | None,
        label: str | None = None,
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
                    label=label,
                )
            except HerdrError as error:
                if error.code == HerdrErrorCode.FOLDER_NOT_TRUSTED:
                    raise FolderNotTrusted(
                        await asyncio.to_thread(
                            self.trust.untrusted_message, folder, config_dir
                        )
                    ) from error
                if not error.message.startswith("expected claude, detected"):
                    raise
                if attempt == 2:
                    raise AgentNotDetected(
                        "Claude Code didn't come up in the new workspace, twice, so the "
                        "workspaces were closed. Try starting the agent again in a moment.",
                    ) from error
        raise AssertionError("unreachable")

    async def rename_agent(self, agent_id: str, name: str) -> tuple[AgentSummary, str]:
        """Name the agent and its workspace as start_agent does: herdr's name a slug, the
        workspace's the name as given (names.display_name), which comes back with it."""
        agent = await self.roster.controllable(agent_id)
        async with self._start_lock:
            running = await self.herdr.list_agents()
            slug = herdr_name(name, {a.name for a in running if a.pane_id != agent_id})
            label = display_name(name) or slug
            renamed = await self.herdr.rename_agent(agent_id, slug)
            await self.herdr.rename_workspace(agent.workspace_id, label)
        return await self.roster.detailed(self.roster.summary(renamed)), label

    async def stop_agent(self, agent_id: str) -> None:
        # After any start under way: a restore's start whose pane closed under it would keep
        # the saved agent for the next restart.
        async with self._start_lock:
            # Looking the agent up first also refuses panes that aren't agents (a shell, a dev
            # server): herdr answers agent_not_found, a 404.
            found = await self.herdr.get_agent(agent_id)
            await self.roster.check_controllable(agent_id, found)
            terminal_id = found.terminal_id
            session_id = found.session_id() or await self._session_on_command_line(
                agent_id
            )
            # Before the pane closes and before forget: the watcher may be midway through a
            # snapshot that still lists this agent, and it checks the ledger under the file's
            # lock, which forget takes too, so the agent can't be written back; and a restore
            # may be deciding to keep an entry for its conversation right now. The lock
            # ordering is StopLedger's.
            mark = self.ledger.begin_stop(terminal_id, session_id)
            try:
                await self.herdr.close_pane(agent_id)
            except BaseException:
                # Still running, so it must stay saved.
                self.ledger.undo_stop(mark)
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
            self.ledger.forget_failed(session_id)
            log.warning(
                "Stopped %s but couldn't take it out of %s: %s",
                agent_id,
                self.saved.path,
                error,
            )

    async def _session_on_command_line(self, pane_id: str) -> str | None:
        """The conversation the pane's Claude Code names on its command line, as snapshots
        take it when herdr's hook gives none; None if the process can't be read."""
        try:
            info = await self.herdr.process_info(pane_id)
        except HerdrError:
            return None
        process = claude_process(info)
        return session_id_in(process.argv or []) if process is not None else None

    async def _check_agent_limit(self) -> list[HerdrAgent]:
        """The running agents, unless there are already as many as the limit allows."""
        running = await self.herdr.list_agents()
        check_agent_limit(len(running), self.settings.max_agents)
        return running
