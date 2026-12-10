"""The agents herdr lists, as the API shows them: each with its project, the question it
ended its turn with and the account it runs on, and their output: a finished agent's reply as
its Stop hook saved it, else its terminal's last lines.
"""

import asyncio
from time import monotonic

from agent_bridge.agents.approvals import approval_of
from agent_bridge.agents.models import (
    AgentSummary,
    ContextUse,
    HostInfo,
    Output,
    cap,
    summarize,
)
from agent_bridge.agents.policy.access import Access
from agent_bridge.agents.policy.accounts import Accounts
from agent_bridge.claude_process import claude_environ
from agent_bridge.context.reader import read_context
from agent_bridge.herdr import Herdr, HerdrError
from agent_bridge.herdr.models import FINISHED, HerdrAgent, ProcessInfo
from agent_bridge.host import API_VERSION, BRIDGE_VERSION, host_name, platform_name
from agent_bridge.names import project_of
from agent_bridge.screen import (
    SNAPSHOT_LINES,
    ApprovalPrompt,
    last_lines,
    last_question,
    last_turn,
    question_of,
)
from agent_bridge.settings import Settings
from agent_bridge.turns.reader import Turn, read_turn

# Enough for the last message and what follows it. Kept within a screen: herdr reads the
# screen at once but takes ~37 ms per line of history above it, for every listed agent.
QUESTION_LINES = 60

# herdr can see a turn end before Claude Code's Stop hook has saved its reply: how long a
# prompt's or a wait's result waits for that reply, and how often it looks.
TURN_WAIT_S = 2.0
TURN_POLL_S = 0.1


def _ended(turn: Turn, since: float | None) -> bool:
    """Whether `turn` ended at or after `since` (any time when None)."""
    return turn.state == "ended" and (since is None or turn.at >= since)


def _final_reply(turn: Turn | None, since: float | None) -> str | None:
    """The reply a turn ended with at or after `since` (any time when None); None while it
    runs, when it ended without one, or before `since`."""
    return turn.reply if turn is not None and _ended(turn, since) else None


class Roster:
    def __init__(
        self,
        settings: Settings,
        herdr: Herdr,
        access: Access,
        accounts: Accounts,
        bridge_id: str | None = None,
    ):
        self.settings = settings
        self.herdr = herdr
        self.access = access
        self.accounts = accounts
        self.bridge_id = bridge_id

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

    def summary(self, agent: HerdrAgent) -> AgentSummary:
        summary = summarize(agent)
        return summary.model_copy(
            update={"project": project_of(summary.cwd, self.settings.allowed_roots)}
        )

    async def list_agents(self) -> list[AgentSummary]:
        found = await self.herdr.list_agents()
        return list(
            await asyncio.gather(
                *(self.detailed(self.summary(one), one.session_id()) for one in found)
            )
        )

    async def get_agent(self, agent_id: str) -> AgentSummary:
        found = await self.herdr.get_agent(agent_id)
        agent = await self.detailed(self.summary(found), found.session_id())
        use = await asyncio.to_thread(
            read_context,
            found.session_id(),
            self.accounts.configs(),
        )
        context = (
            ContextUse(percent=use[0], tokens=use[1], window=use[2]) if use else None
        )
        return agent.model_copy(update={"context": context})

    async def detailed(
        self,
        agent: AgentSummary,
        session_id: str | None = None,
        since: float | None = None,
    ) -> AgentSummary:
        """`agent` with its question and account. A finished agent's question comes from the
        reply saved for its conversation (`session_id`) when there is one (ended at or after
        `since`, when given), else its screen."""
        question, account = await asyncio.gather(
            self._question(agent, session_id, since), self.account_of(agent)
        )
        return agent.model_copy(update={"question": question, "account": account})

    async def _question(
        self, agent: AgentSummary, session_id: str | None, since: float | None
    ) -> str | None:
        if agent.status not in FINISHED:
            return None
        turn = await self._turn(session_id) if session_id else None
        reply = _final_reply(turn, since)
        if reply is not None:
            return question_of(reply)
        try:
            # Unwrapped, so a long question comes back whole.
            snapshot = await self.herdr.read(
                agent.id, QUESTION_LINES, "recent-unwrapped"
            )
        except HerdrError:
            # The status is still right; only the question is missing.
            return None
        return last_question(snapshot)

    async def approval(self, agent_id: str, session_id: str | None) -> ApprovalPrompt:
        """What a blocked agent asks: its screen's approval, worded by the turn its hook saved
        (when it has a conversation) if the screen shows that dialog. Raises HerdrError when
        the screen can't be read."""
        # Only the visible screen can be read while blocked; it holds the prompt.
        snapshot = await self.herdr.read(agent_id, QUESTION_LINES, "visible")
        turn = await self._turn(session_id) if session_id else None
        return approval_of(turn, snapshot)

    async def account_of(self, agent: AgentSummary) -> str | None:
        """The account whose config the agent's Claude Code runs on, from its
        CLAUDE_CONFIG_DIR: also right for an agent started by hand, or with another account
        than its folder's. None when no account has that config or it can't be read."""
        if not self.accounts.accounts:
            return None
        try:
            info = await self.herdr.process_info(agent.id)
        except HerdrError:
            return None
        # Off the event loop: reading another process's memory may block, on Windows above
        # all, and so may resolving its config dir.
        return await asyncio.to_thread(self._account_from, info)

    def _account_from(self, info: ProcessInfo) -> str | None:
        environ = claude_environ(info)
        return None if environ is None else self.accounts.of_environ(environ)

    async def read_output(
        self, agent_id: str, lines: int, source: str | None
    ) -> Output:
        """With no `source`, the agent's output as `output` gives it; with one, that part
        of its screen, read as it always was (without asking herdr for the agent)."""
        if source is not None:
            return cap(
                await self.tail(agent_id, lines, source),
                self.settings.max_output_chars,
            )
        return await self.output(await self.herdr.get_agent(agent_id), lines)

    async def output(
        self,
        found: HerdrAgent,
        lines: int,
        source: str | None = None,
        since: float | None = None,
    ) -> Output:
        """A finished agent's reply, as its Stop hook saved it, when no `source` is named
        and its conversation has one (ended at or after `since`, when given); otherwise its
        last `lines` lines from the screen (`tail`). A turn awaited (`since`) that ended
        with no reply, as a denied approval ends it, gives only its own lines on screen."""
        session_id = found.session_id()
        finished = source is None and found.agent_status in FINISHED
        if finished and session_id:
            reply = await self._reply(session_id, since)
            if reply is not None:
                return cap(reply, self.settings.max_output_chars).model_copy(
                    update={"source": "reply"}
                )
        screen = None
        if finished and since is not None:
            screen = await self.herdr.read(found.pane_id, SNAPSHOT_LINES, "visible")
            turn = last_turn(screen, lines)
            if turn is not None:
                return cap(turn, self.settings.max_output_chars)
        return cap(
            await self.tail(found.pane_id, lines, source or "recent", screen),
            self.settings.max_output_chars,
        )

    async def _reply(self, session_id: str, since: float | None) -> str | None:
        """The reply the conversation's last turn ended with, if it ended at or after
        `since`. With `since`, a turn not ended yet, or ended before it, is looked at again
        for up to TURN_WAIT_S, as the hook may save it after herdr saw the turn end. With no
        turn saved at all (an agent without the hooks), or one that ended without a reply,
        there is nothing to wait for."""
        deadline = monotonic() + TURN_WAIT_S
        while True:
            turn = await self._turn(session_id)
            if turn is None:
                return None
            if _ended(turn, since):
                return turn.reply
            left = deadline - monotonic()
            if since is None or left <= 0:
                return None
            await asyncio.sleep(min(TURN_POLL_S, left))

    async def _turn(self, session_id: str) -> Turn | None:
        # In a thread: a config on a slow or network mount would block every request.
        return await asyncio.to_thread(read_turn, session_id, self.accounts.configs())

    async def tail(
        self,
        agent_id: str,
        lines: int,
        source: str = "recent",
        screen: str | None = None,
    ) -> str:
        """The last `lines` meaningful lines. herdr reads the visible screen at once, but
        each line of history above it costs ~37 ms (16 s for 500 lines), which claude.ai
        doesn't wait for: so the screen comes first, and history only for what's missing.
        `screen`: the visible screen, when already read."""
        if screen is None:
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

    async def controllable(self, agent_id: str) -> AgentSummary:
        # Not get_agent: the question isn't needed here, and reading it costs a herdr call.
        return await self.check_controllable(
            agent_id, await self.herdr.get_agent(agent_id)
        )

    async def check_controllable(
        self, agent_id: str, found: HerdrAgent
    ) -> AgentSummary:
        agent = summarize(found)
        # In a thread: resolving its folder on a slow or network mount would block every
        # request.
        await asyncio.to_thread(self.access.check_controllable, agent_id, agent.cwd)
        return agent
