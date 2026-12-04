"""Where a session's saved context window lives. Standard library only."""

import re
from pathlib import Path

CONTEXT_FOLDER = Path("agent-bridge") / "context"
# Claude Code's session ids are UUIDs; anything else never becomes a file name.
SESSION_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


def context_file(config: Path, session_id: str) -> Path | None:
    return (
        config / CONTEXT_FOLDER / f"{session_id}.json"
        if SESSION_ID.fullmatch(session_id)
        else None
    )
