"""What `agents.json` holds, and how a snapshot is merged into it."""

from pydantic import BaseModel

# An entry unseen in this many snapshots in a row is dropped.
MAX_MISSES = 2


class SavedAgent(BaseModel):
    name: str | None
    cwd: str
    # CLAUDE_CONFIG_DIR of the agent; None for the default config, or when unreadable.
    config_dir: str | None
    config_dir_unknown: bool = False
    # What Claude was started with after `claude`, without session flags or a prompt.
    args: list[str]
    session_id: str | None
    pane_id: str
    # Identifies the agent across snapshots: pane ids are reused after a restart.
    terminal_id: str
    # Snapshots in a row that didn't see it.
    misses: int = 0
    # The last restore couldn't start it: it stays, whatever the snapshots see, until the
    # next restart tries again.
    restore_failed: bool = False


class SavedAgents(BaseModel):
    version: int = 1
    agents: list[SavedAgent] = []


def merge(
    saved: list[SavedAgent], seen: list[SavedAgent], restarted: bool
) -> list[SavedAgent]:
    """`seen` replaces what it matches; an agent not seen counts a miss (not after a restart,
    when none of them could be seen) and goes at MAX_MISSES. One a restore failed to start
    is kept as it is: it isn't running by design, and the next restart retries it. A seen
    agent whose account couldn't be read keeps the one saved for it, rather than leave a
    restore to guess."""
    seen_ids = {agent.terminal_id for agent in seen}
    known = {
        agent.terminal_id: agent.config_dir
        for agent in saved
        if not agent.config_dir_unknown
    }
    merged = []
    for agent in seen:
        update: dict = {"misses": 0}
        if agent.config_dir_unknown and agent.terminal_id in known:
            update |= {
                "config_dir": known[agent.terminal_id],
                "config_dir_unknown": False,
            }
        merged.append(agent.model_copy(update=update))
    for agent in saved:
        if agent.terminal_id in seen_ids:
            continue
        if agent.restore_failed:
            merged.append(agent)
            continue
        misses = agent.misses if restarted else agent.misses + 1
        if misses < MAX_MISSES:
            merged.append(agent.model_copy(update={"misses": misses}))
    return merged
