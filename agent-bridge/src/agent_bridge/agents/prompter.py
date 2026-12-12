"""Prompting an agent: the owner's prompt waited for, other agents' prompts and broadcasts
handed over without waiting, waits for a turn to settle, and key presses."""

import asyncio
import logging
import time
from collections.abc import Awaitable

from agent_bridge.agents.errors import AgentBlocked, AgentBusy
from agent_bridge.agents.models import Delivery, MessageType, Output, Prompted
from agent_bridge.agents.roster import Roster
from agent_bridge.herdr import Herdr, HerdrError
from agent_bridge.herdr.models import FINISHED, AgentStatus, HerdrAgent, HerdrErrorCode
from agent_bridge.names import project_of
from agent_bridge.settings import Settings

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

# A `since` before every saved turn: any turn's reply counts, and one not saved yet is
# waited for as a prompt's is.
ANY_TURN = 0.0


class Prompter:
    def __init__(self, settings: Settings, herdr: Herdr, roster: Roster):
        self.settings = settings
        self.herdr = herdr
        self.roster = roster
        # One prompt at a time per agent; a second one is refused rather than typed in.
        self._prompt_locks: dict[str, asyncio.Lock] = {}
        # Agents' prompts to an agent are typed one at a time, so two senders' text can't
        # interleave; they wait for each other rather than fail.
        self._send_locks: dict[str, asyncio.Lock] = {}

    async def prompt(
        self,
        agent_id: str,
        text: str,
        timeout_s: int | None,
        lines: int,
        sender: str | None = None,
        message_type: MessageType = MessageType.MESSAGE,
    ) -> Prompted:
        if message_type == MessageType.EMERGENCY_BROADCAST:
            return await self._send(
                agent_id, text, f"[broadcast from {sender or OWNER}]"
            )
        if sender is not None:
            return await self._send(agent_id, text, f"[from {sender}]")
        lock = self._prompt_locks.setdefault(agent_id, asyncio.Lock())
        # An agent's prompt being typed, or just typed and not yet seen working (_send).
        if lock.locked() or self._locked(self._send_locks, agent_id):
            raise AgentBusy(BUSY_MESSAGE)
        async with lock:
            status = (await self.roster.controllable(agent_id)).status
            # herdr types the text and presses Enter; on a pending question that Enter picks
            # the highlighted answer (often "Yes") and the text is lost. The agent could still
            # change state between this check and the prompt; that window is accepted.
            if status == AgentStatus.BLOCKED:
                raise await self._blocked(agent_id)
            # herdr's --wait can't tell turns apart, so it would report the turn already
            # running as this prompt's result.
            if status == AgentStatus.WORKING:
                raise AgentBusy(BUSY_MESSAGE)
            # Only a reply saved from now on is this prompt's.
            since = time.time()
            waiting = self.herdr.prompt(agent_id, text, self._timeout_ms(timeout_s))
            try:
                return await self._settle(agent_id, waiting, lines, since)
            except HerdrError as error:
                # herdr checks again before typing; blocked since the check above.
                if error.code == HerdrErrorCode.AGENT_BLOCKED:
                    raise await self._blocked(agent_id) from error
                raise

    async def _send(self, agent_id: str, text: str, prefix: str) -> Prompted:
        """Hand an agent's prompt or a broadcast over without waiting: typed into a busy agent,
        Claude Code queues it and takes it in at its next step. `prefix` names the sender, so
        the agent knows who wrote and where to reply."""
        async with self._send_locks.setdefault(agent_id, asyncio.Lock()):
            agent = await self.roster.controllable(agent_id)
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
            "account": await self.roster.account_of(agent),
        }
        approval = None
        if started == AgentStatus.BLOCKED:
            update["status"] = AgentStatus.BLOCKED
            approval = (await self._blocked(agent_id)).approval
        return Prompted(
            agent=agent.model_copy(update=update),
            output=Output(text="", truncated=False),
            # Not seen to start, as on the owner's path: it must not be sent again.
            unconfirmed=started is None,
            delivery=Delivery.QUEUED if busy else Delivery.SENT,
            approval=approval,
        )

    async def rename_session(self, agent_id: str, name: str) -> bool:
        """Type `/rename <name>` into an idle agent's Claude Code, so the Claude app shows the
        session by `name` (one line, names.display_name). False, and nothing typed, while it
        works or a prompt is being typed (the text would be queued as a message) or it waits
        for an approval (the Enter would answer it)."""
        if self._locked(self._prompt_locks, agent_id):
            return False
        async with self._send_locks.setdefault(agent_id, asyncio.Lock()):
            status = (await self.roster.controllable(agent_id)).status
            if status in (AgentStatus.WORKING, AgentStatus.BLOCKED):
                return False
            try:
                await self.herdr.prompt(agent_id, f"/rename {name}", None)
            except HerdrError as error:
                # herdr checks again before typing; blocked since the check above.
                if error.code == HerdrErrorCode.AGENT_BLOCKED:
                    return False
                raise
        return True

    async def _blocked(self, agent_id: str) -> AgentBlocked:
        """The refusal for a blocked agent, with what it asks when its screen can be read."""
        try:
            session_id = (await self.herdr.get_agent(agent_id)).session_id()
        except HerdrError:
            # The screen's approval doesn't need it.
            session_id = None
        try:
            approval = await self.roster.approval(agent_id, session_id)
        except HerdrError:
            log.warning(
                "Couldn't read what blocked agent %s asks", agent_id, exc_info=True
            )
            approval = None
        return AgentBlocked(BLOCKED_MESSAGE, approval)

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
    ) -> Prompted:
        # A turn under way ends from now on, so only a reply saved from now on is its own:
        # the saved turn may still be an earlier one's end, when this one began without a
        # UserPromptSubmit (woken by a background task, or with the hooks paused). With no
        # turn under way, any turn's reply, as the wait follows one this didn't start.
        now = time.time()
        running = (await self.herdr.get_agent(agent_id)).agent_status not in FINISHED
        waiting = self._wait(agent_id, self._timeout_ms(timeout_s), expect_change)
        return await self._settle(
            agent_id, waiting, lines, now if running else ANY_TURN
        )

    async def send_keys(self, agent_id: str, keys: list[str]) -> None:
        await self.roster.controllable(agent_id)
        await self.herdr.send_keys(agent_id, keys)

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
        since: float,
    ) -> Prompted:
        """Await `waiting` (a herdr wait), then report status and the latest output: the
        agent's saved reply when it ended a turn at or after `since`, else its screen."""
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
        if agent is None:
            # herdr's answer to the waited prompt named no agent: fails as it always did,
            # after the output was read.
            await self.roster.tail(agent_id, lines)
            raise KeyError("pane_id")
        # The output first: its wait for the reply lets the question come from it too.
        output = await self.roster.output(agent, lines, since=since)
        approval = None
        if agent.agent_status == AgentStatus.BLOCKED:
            try:
                approval = await self.roster.approval(agent.pane_id, agent.session_id())
            except HerdrError:
                log.warning(
                    "Couldn't read what blocked agent %s asks",
                    agent.pane_id,
                    exc_info=True,
                )
        return Prompted(
            # The same `since`: an earlier turn's question isn't this prompt's.
            agent=await self.roster.detailed(
                self.roster.summary(agent), agent.session_id(), since
            ),
            output=output,
            timed_out=timed_out,
            unconfirmed=unconfirmed,
            approval=approval,
        )
