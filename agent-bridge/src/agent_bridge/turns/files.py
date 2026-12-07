"""Where a session's saved turn lives. Standard library only."""

from pathlib import Path

from agent_bridge.context.files import SESSION_ID

TURNS_FOLDER = Path("agent-bridge") / "turns"


def turn_file(config: Path, session_id: str) -> Path | None:
    return (
        config / TURNS_FOLDER / f"{session_id}.json"
        if SESSION_ID.fullmatch(session_id)
        else None
    )
