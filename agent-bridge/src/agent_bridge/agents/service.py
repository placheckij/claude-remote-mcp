"""What the API does with agents on top of herdr: path and count limits, folder trust,
waiting for a turn to settle, and trimming terminal output.

Agents are addressed by their herdr pane id (e.g. `w1:p1`).
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable
from pathlib import Path, PurePath

from agent_bridge.agents.policy.access import Access
from agent_bridge.agents.policy.accounts import Accounts, claude_env
from agent_bridge.agents.policy.claude_args import has_remote_control, picks_session
from agent_bridge.agents.policy.claude_process import claude_environ
from agent_bridge.agents.policy.limit import check_agent_limit
from agent_bridge.agents.policy.projects import Projects
from agent_bridge.agents.policy.trust import Trust
from agent_bridge.context.reader import read_context
from agent_bridge.errors import BridgeError
from agent_bridge.herdr import (
    REMOTE_CONTROL_BLOCKED_TEXT,
    Herdr,
    HerdrError,
    start_agent,
)
from agent_bridge.herdr.models import (
    FINISHED,
    AgentStatus,
    HerdrAgent,
    HerdrErrorCode,
    Started,
)
from agent_bridge.host import API_VERSION, BRIDGE_VERSION, host_name, platform_name
from agent_bridge.names import herdr_name, is_project_name, project_of
from agent_bridge.saved.models import SavedAgent
from agent_bridge.saved.store import SavedAgentsStore
from agent_bridge.schemas import (
    AgentSummary,
    Approval,
    ContextUse,
    HostInfo,
    MessageType,
    Output,
    PromptResult,
    StartedAgent,
    cap,
    summarize,
)
from agent_bridge.screen import SNAPSHOT_LINES, last_lines, last_question, read_approval
from agent_bridge.settings import Settings
from agent_bridge.state import StateError

log = logging.getLogger(__name__)

BUSY_MESSAGE = (
    "The agent is still working on an earlier request, so the prompt was not sent. Wait for "
    "it with wait_for_agent, then send the prompt again."
)
BLOCKED_MESSAGE = (
    "The agent is waiting for an answer to a question, so the prompt was not sent. Read the "
    "question with read_output and answer it with answer_agent first."
)

# Who a broadcast without a sender comes from: the person using the gateway.
OWNER = "owner"

# How long a wait with expect_change gives the agent to leave its old state; herdr's own
# `agent prompt --wait` uses the same window.
STATE_CHANGE_WINDOW_MS = 5000
# Enough for the last message and what follows it. Kept within a screen: herdr reads the
# screen at once but takes ~37 ms per line of history above it, for every listed agent.
QUESTION_LINES = 60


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
        self.bridge_id = bridge_id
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
        # One prompt at a time per agent; a second one is refused rather than typed in.
        self._prompt_locks: dict[str, asyncio.Lock] = {}
        # Agents' prompts to an agent are typed one at a time, so two senders' text can't
        # interleave; they wait for each other rather than fail.
        self._send_locks: dict[str, asyncio.Lock] = {}

    async def info(self) -> HostInfo:
        try:
            herdr_version = await self.herdr.version()
        except HerdrError:
            herdr_version = None
        roots = [str(root) for root in self.settings.allowed_roots]
        return HostInfo(
            api_version=API_VERSION,
            bridge_id=self.bridge_id,
            name=self.settings.name or host_name(),
            platform=platform_name(),
            bridge_version=BRIDGE_VERSION,
            herdr_version=herdr_version,
            roots=roots,
            accounts=self.accounts.names(),
            max_agents=self.settings.max_agents,
        )

    def find_project(self, name: str) -> Path | None:
        return self.projects.find(name)

    def _summarize(self, agent: HerdrAgent) -> AgentSummary:
        summary = summarize(agent)
        return summary.model_copy(
            update={"project": project_of(summary.cwd, self.settings.allowed_roots)}
        )

    async def list_agents(self) -> list[AgentSummary]:
        agents = [self._summarize(agent) for agent in await self.herdr.list_agents()]
        return list(await asyncio.gather(*(self._detailed(agent) for agent in agents)))

    async def get_agent(self, agent_id: str) -> AgentSummary:
        found = await self.herdr.get_agent(agent_id)
        agent = await self._detailed(self._summarize(found))
        use = await asyncio.to_thread(
            read_context,
            found.session_id(kind_checked=True),
            self.accounts.configs(),
        )
        context = (
            ContextUse(percent=use[0], tokens=use[1], window=use[2]) if use else None
        )
        return agent.model_copy(update={"context": context})

    async def _detailed(self, agent: AgentSummary) -> AgentSummary:
        question, account = await asyncio.gather(
            self._question(agent), self._account_of(agent)
        )
        return agent.model_copy(update={"question": question, "account": account})

    async def _question(self, agent: AgentSummary) -> str | None:
        if agent.status not in FINISHED:
            return None
        try:
            # Unwrapped, so a long question comes back whole.
            snapshot = await self.herdr.read(
                agent.id, QUESTION_LINES, "recent-unwrapped"
            )
        except HerdrError:
            # The status is still right; only the question is missing.
            return None
        return last_question(snapshot)

    async def _account_of(self, agent: AgentSummary) -> str | None:
        """The account whose config the agent's Claude Code runs on, from its
        CLAUDE_CONFIG_DIR: also right for an agent started by hand, or with another account
        than its folder's. None when no account has that config or it can't be read."""
        if not self.accounts.names():
            return None
        try:
            info = await self.herdr.process_info(agent.id)
        except HerdrError:
            return None
        # Off the event loop: reading another process's memory may block, on Windows above all.
        environ = await asyncio.to_thread(claude_environ, info)
        if environ is None:
            return None
        return self.accounts.of_environ(environ)

    async def read_output(self, agent_id: str, lines: int, source: str) -> Output:
        return cap(
            await self._tail(agent_id, lines, source), self.settings.max_output_chars
        )

    async def _tail(self, agent_id: str, lines: int, source: str = "recent") -> str:
        """The last `lines` meaningful lines. herdr reads the visible screen at once, but
        each line of history above it costs ~37 ms (16 s for 500 lines), which claude.ai
        doesn't wait for: so the screen comes first, and history only for what's missing."""
        screen = await self.herdr.read(agent_id, SNAPSHOT_LINES, "visible")
        tail = last_lines(screen, lines)
        if source == "visible" or (
            source == "recent" and len(tail.splitlines()) >= lines
        ):
            return tail
        # The screen's rows plus the lines still wanted (some are padding and chrome).
        rows = len(screen.splitlines()) + lines
        return last_lines(
            await self.herdr.read(agent_id, min(rows, SNAPSHOT_LINES), source), lines
        )

    async def prompt(
        self,
        agent_id: str,
        text: str,
        timeout_s: int | None,
        lines: int,
        sender: str | None = None,
        message_type: MessageType = MessageType.MESSAGE,
    ) -> PromptResult:
        if message_type == MessageType.EMERGENCY_BROADCAST:
            return await self._send(
                agent_id, text, f"[broadcast from {sender or OWNER}]"
            )
        if sender is not None:
            return await self._send(agent_id, text, f"[from {sender}]")
        lock = self._prompt_locks.setdefault(agent_id, asyncio.Lock())
        # An agent's prompt being typed, or just typed and not yet seen working (_send).
        if lock.locked() or self._locked(self._send_locks, agent_id):
            raise BridgeError(409, "agent_busy", BUSY_MESSAGE)
        async with lock:
            status = (await self._controllable(agent_id)).status
            # herdr types the text and presses Enter; on a pending question that Enter picks
            # the highlighted answer (often "Yes") and the text is lost. The agent could still
            # change state between this check and the prompt; that window is accepted.
            if status == AgentStatus.BLOCKED:
                raise await self._blocked(agent_id)
            # herdr's --wait can't tell turns apart, so it would report the turn already
            # running as this prompt's result.
            if status == AgentStatus.WORKING:
                raise BridgeError(409, "agent_busy", BUSY_MESSAGE)
            waiting = self.herdr.prompt(agent_id, text, self._timeout_ms(timeout_s))
            try:
                return await self._settle(agent_id, waiting, lines)
            except HerdrError as error:
                # herdr checks again before typing; blocked since the check above.
                if error.code == HerdrErrorCode.AGENT_BLOCKED:
                    raise await self._blocked(agent_id) from error
                raise

    async def _send(self, agent_id: str, text: str, prefix: str) -> PromptResult:
        """Hand an agent's prompt or a broadcast over without waiting: typed into a busy agent,
        Claude Code queues it and takes it in at its next step. `prefix` names the sender, so
        the agent knows who wrote and where to reply."""
        async with self._send_locks.setdefault(agent_id, asyncio.Lock()):
            agent = await self._controllable(agent_id)
            if agent.status == AgentStatus.BLOCKED:
                raise await self._blocked(agent_id)
            busy = agent.status == AgentStatus.WORKING
            if not busy and self._locked(self._prompt_locks, agent_id):
                # The owner's prompt may still be being typed: typing now would interleave
                # the two texts. Once the agent works on it, this one is queued behind it. If
                # it never starts (the owner's turn is over, its output still being read),
                # this one starts a turn of its own.
                started = await self._until_started(agent_id)
                # Straight to an approval: the Enter would answer it.
                if started == AgentStatus.BLOCKED:
                    raise await self._blocked(agent_id)
                busy = started is not None
            try:
                await self.herdr.prompt(agent_id, f"{prefix} {text}", None)
            except HerdrError as error:
                # herdr checks again before typing; blocked since the check above.
                if error.code == HerdrErrorCode.AGENT_BLOCKED:
                    raise await self._blocked(agent_id) from error
                raise
            # Held until the agent shows it works: an owner's prompt sent before that would
            # pass its busy check and wait on this turn as its own, and the next sender would
            # be told "sent" too. At once if it still works; needed too if it finished just
            # before the text came, which then starts a turn of its own.
            try:
                started = await self._until_started(agent_id)
            except HerdrError:
                # Typed all the same: reported as failed, it would be sent again.
                log.warning(
                    "Sent a prompt to %s but couldn't see it start",
                    agent_id,
                    exc_info=True,
                )
                started = None
        # Shown as every reply shows an agent; looked up after typing, so the send isn't held up.
        update = {
            "project": project_of(agent.cwd, self.settings.allowed_roots),
            "account": await self._account_of(agent),
        }
        approval = None
        if started == AgentStatus.BLOCKED:
            update["status"] = AgentStatus.BLOCKED
            approval = (await self._blocked(agent_id)).approval
        return PromptResult(
            agent=agent.model_copy(update=update),
            output=Output(text="", truncated=False),
            # Not seen to start, as on the owner's path: it must not be sent again.
            unconfirmed=started is None,
            delivery="queued" if busy else "sent",
            approval=approval,
        )

    async def _blocked(self, agent_id: str) -> BridgeError:
        """The refusal for a blocked agent, with what it asks when its screen can be read."""
        try:
            # Only the visible screen can be read while blocked; it holds the prompt.
            approval = Approval.from_prompt(
                read_approval(
                    await self.herdr.read(agent_id, QUESTION_LINES, "visible")
                )
            )
        except HerdrError:
            log.warning(
                "Couldn't read what blocked agent %s asks", agent_id, exc_info=True
            )
            approval = None
        return BridgeError(409, "agent_blocked", BLOCKED_MESSAGE, approval)

    async def _until_started(self, agent_id: str) -> AgentStatus | None:
        """Wait up to herdr's own 5 s window for the agent to start on a prompt: "working",
        "blocked" (on an approval right away), or None if it didn't."""
        try:
            agent = await self.herdr.wait(
                agent_id, STATE_CHANGE_WINDOW_MS, until=("working", "blocked")
            )
        except HerdrError as error:
            if error.code != HerdrErrorCode.TIMEOUT:
                raise
            return None
        return (
            AgentStatus.BLOCKED
            if agent.agent_status == AgentStatus.BLOCKED
            else AgentStatus.WORKING
        )

    @staticmethod
    def _locked(locks: dict[str, asyncio.Lock], agent_id: str) -> bool:
        lock = locks.get(agent_id)
        return lock is not None and lock.locked()

    async def wait(
        self, agent_id: str, timeout_s: int | None, lines: int, expect_change: bool
    ) -> PromptResult:
        waiting = self._wait(agent_id, self._timeout_ms(timeout_s), expect_change)
        return await self._settle(agent_id, waiting, lines)

    async def send_keys(self, agent_id: str, keys: list[str]) -> None:
        await self._controllable(agent_id)
        await self.herdr.send_keys(agent_id, keys)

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
        summary = self._summarize(agent).model_dump()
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
        agent = await self._controllable(agent_id)
        async with self._start_lock:
            running = await self.herdr.list_agents()
            name = herdr_name(name, {a.name for a in running if a.pane_id != agent_id})
            renamed = await self.herdr.rename_agent(agent_id, name)
            await self.herdr.rename_workspace(agent.workspace_id, name)
        return await self._detailed(self._summarize(renamed))

    async def stop_agent(self, agent_id: str) -> None:
        # After any start under way: a restore's start whose pane closed under it would keep
        # the saved agent for the next restart.
        async with self._start_lock:
            # Looking the agent up first also refuses panes that aren't agents (a shell, a dev
            # server): herdr answers agent_not_found, a 404.
            found = await self.herdr.get_agent(agent_id)
            self._check_controllable(agent_id, found)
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

    async def _controllable(self, agent_id: str) -> AgentSummary:
        # Not get_agent: the question isn't needed here, and reading it costs a herdr call.
        return self._check_controllable(agent_id, await self.herdr.get_agent(agent_id))

    def _check_controllable(self, agent_id: str, found: HerdrAgent) -> AgentSummary:
        agent = summarize(found)
        self.access.check_controllable(agent_id, agent.cwd)
        return agent

    def _timeout_ms(self, timeout_s: int | None) -> int:
        return timeout_s * 1000 if timeout_s else self.settings.prompt_timeout_ms

    async def _wait(
        self, agent_id: str, timeout_ms: int, expect_change: bool
    ) -> HerdrAgent:
        remaining = timeout_ms
        if expect_change:
            window = min(STATE_CHANGE_WINDOW_MS, timeout_ms)
            try:
                await self.herdr.wait(agent_id, window, until=("working",))
            except HerdrError as error:
                # No change seen: the turn may already be over, or the answer did not
                # take; either way the settled wait below reports the current state.
                if error.code != HerdrErrorCode.TIMEOUT:
                    raise
            remaining -= window
            if remaining < 1000:
                # The window used up the budget (herdr waits at least 1 s): report the
                # state now rather than overrun the caller's timeout.
                return await self.herdr.get_agent(agent_id)
        return await self.herdr.wait(agent_id, max(remaining, 1000))

    async def _settle(
        self,
        agent_id: str,
        waiting: Awaitable[HerdrAgent | None],
        lines: int,
    ) -> PromptResult:
        """Await `waiting` (a herdr wait), then report status and the latest output."""
        timed_out = unconfirmed = False
        try:
            agent = await waiting
        except HerdrError as error:
            if error.code not in (
                HerdrErrorCode.TIMEOUT,
                HerdrErrorCode.AGENT_PROMPT_STALLED,
            ):
                raise
            timed_out = error.code == HerdrErrorCode.TIMEOUT
            unconfirmed = error.code == HerdrErrorCode.AGENT_PROMPT_STALLED
            agent = await self.herdr.get_agent(agent_id)
        output = await self._tail(agent_id, lines)
        if agent is None:
            # herdr's answer to the waited prompt named no agent: fails as it always did,
            # after the output was read.
            raise KeyError("pane_id")
        return PromptResult(
            agent=await self._detailed(self._summarize(agent)),
            output=cap(output, self.settings.max_output_chars),
            timed_out=timed_out,
            unconfirmed=unconfirmed,
        )

    async def _check_agent_limit(self) -> list[HerdrAgent]:
        """The running agents, unless there are already as many as the limit allows."""
        running = await self.herdr.list_agents()
        check_agent_limit(len(running), self.settings.max_agents)
        return running
