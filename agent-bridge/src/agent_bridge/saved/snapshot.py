"""The saved agents herdr has now."""

import asyncio

from agent_bridge.agents.policy.claude_args import clean_args, session_id_in
from agent_bridge.agents.policy.claude_process import claude_environ, claude_process
from agent_bridge.herdr import Herdr, HerdrError
from agent_bridge.herdr.models import HerdrPane, ProcessInfo
from agent_bridge.saved.models import SavedAgent


async def snapshot(herdr: Herdr) -> list[SavedAgent]:
    """One entry per Claude agent herdr lists. A HerdrError from listing propagates (herdr
    is unreachable); a pane whose processes can't be read is left out, and so is one herdr
    gives no folder or terminal for: it couldn't be restored or told apart."""
    found = []
    for agent in await herdr.list_agents():
        if agent.agent != "claude" or not agent.cwd or not agent.terminal_id:
            continue
        try:
            info = await herdr.process_info(agent.pane_id)
        except HerdrError:
            continue
        saved = await read_agent(agent, info, name=agent.name)
        if saved is not None:
            found.append(saved)
    return found


async def read_agent(
    agent: HerdrPane, info: ProcessInfo, name: str | None = None
) -> SavedAgent | None:
    """The entry for herdr's Claude `agent`, named `name` and whose pane's processes are
    `info`; None when Claude Code isn't among them. Callers give a folder and terminal."""
    process = claude_process(info)
    if process is None or not agent.cwd or not agent.terminal_id:
        return None
    argv = process.argv or []
    # Off the event loop: reading another process's memory may block, on Windows above all.
    environ = await asyncio.to_thread(claude_environ, info)
    session_id = agent.session_id(kind_checked=True) or session_id_in(argv)
    return SavedAgent(
        name=name,
        cwd=agent.cwd,
        config_dir=(environ.get("CLAUDE_CONFIG_DIR") or None)
        if environ is not None
        else None,
        config_dir_unknown=environ is None,
        args=clean_args(argv[1:]),
        session_id=session_id,
        pane_id=agent.pane_id,
        terminal_id=agent.terminal_id,
    )
