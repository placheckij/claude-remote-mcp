"""The agents herdr lists, as the API shows them: each with its project, the question it
ended its turn with and the account it runs on, and their terminal output.
"""

import asyncio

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
from agent_bridge.herdr.models import FINISHED, AgentStatus, HerdrAgent
from agent_bridge.host import API_VERSION, BRIDGE_VERSION, host_name, platform_name
from agent_bridge.names import project_of
from agent_bridge.screen import SNAPSHOT_LINES, last_lines, last_question, read_dialog
from agent_bridge.settings import Settings

# Enough for the last message and what follows it. Kept within a screen: herdr reads the
# screen at once but takes ~37 ms per line of history above it, for every listed agent.
QUESTION_LINES = 60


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
        agents = [self.summary(agent) for agent in await self.herdr.list_agents()]
        return list(await asyncio.gather(*(self.detailed(agent) for agent in agents)))

    async def get_agent(self, agent_id: str) -> AgentSummary:
        found = await self.herdr.get_agent(agent_id)
        agent = await self.detailed(self.summary(found))
        use = await asyncio.to_thread(
            read_context,
            found.session_id(kind_checked=True),
            self.accounts.configs(),
        )
        context = (
            ContextUse(percent=use[0], tokens=use[1], window=use[2]) if use else None
        )
        return agent.model_copy(update={"context": context})

    async def detailed(self, agent: AgentSummary) -> AgentSummary:
        finished, account = await asyncio.gather(
            self._finished(agent), self.account_of(agent)
        )
        return agent.model_copy(update={**finished, "account": account})

    async def _finished(self, agent: AgentSummary) -> dict[str, str | None]:
        """For a finished agent, the question its turn ended with; or "blocked" when a
        dialog Claude Code opened after the turn waits for an answer."""
        if agent.status not in FINISHED:
            return {"question": None}
        try:
            # Unwrapped, so a long question comes back whole.
            snapshot = await self.herdr.read(
                agent.id, QUESTION_LINES, "recent-unwrapped"
            )
        except HerdrError:
            # The status is still right; only the question is missing.
            return {"question": None}
        if read_dialog(snapshot):
            return {"status": AgentStatus.BLOCKED, "question": None}
        return {"question": last_question(snapshot)}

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
        # Off the event loop: reading another process's memory may block, on Windows above all.
        environ = await asyncio.to_thread(claude_environ, info)
        if environ is None:
            return None
        return self.accounts.of_environ(environ)

    async def read_output(self, agent_id: str, lines: int, source: str) -> Output:
        return cap(
            await self.tail(agent_id, lines, source), self.settings.max_output_chars
        )

    async def tail(self, agent_id: str, lines: int, source: str = "recent") -> str:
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

    async def controllable(self, agent_id: str) -> AgentSummary:
        # Not get_agent: the question isn't needed here, and reading it costs a herdr call.
        return self.check_controllable(agent_id, await self.herdr.get_agent(agent_id))

    def check_controllable(self, agent_id: str, found: HerdrAgent) -> AgentSummary:
        agent = summarize(found)
        self.access.check_controllable(agent_id, agent.cwd)
        return agent
