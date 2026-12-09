"""Read the turn state the hook saved (turns/hook.py)."""

import json
import math
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from agent_bridge.turns.files import turn_file

# How often, and how far apart, a refused read is tried (_tried).
READ_TRIES = 3
READ_RETRY_S = 0.02

T = TypeVar("T")


@dataclass(frozen=True)
class Turn:
    state: str
    at: float
    reply: str | None = None
    tool: str | None = None
    input: dict[str, object] | None = None
    questions: list[object] | None = None
    # The agent's folder when it asked, the hook input's `cwd`.
    cwd: str | None = None


def _turn(saved: object) -> Turn | None:
    if not isinstance(saved, dict):
        return None
    state, at, reply = saved.get("state"), saved.get("at"), saved.get("reply")
    cwd = saved.get("cwd")
    tool, tool_input, questions = (
        saved.get("tool"),
        saved.get("input"),
        saved.get("questions"),
    )
    if (
        not isinstance(state, str)
        or isinstance(at, bool)
        or not isinstance(at, int | float)
        or not math.isfinite(at)
    ):
        return None
    return Turn(
        state,
        at,
        reply if isinstance(reply, str) and reply else None,
        tool if isinstance(tool, str) else None,
        tool_input if isinstance(tool_input, dict) else None,
        questions if isinstance(questions, list) else None,
        cwd if isinstance(cwd, str) and cwd else None,
    )


def read_turn(session_id: str | None, configs: Iterable[Path]) -> Turn | None:
    """The turn saved for `session_id` in any of `configs`; the newest when several have it."""
    if not session_id:
        return None
    found: list[tuple[float, Path]] = []
    for config in configs:
        path = turn_file(config, session_id)
        modified = None if path is None else _tried(_modified, path)
        if path is not None and modified is not None:
            found.append((modified, path))
    for _, path in sorted(found, reverse=True):
        turn = _turn(_tried(_saved, path))
        if turn is not None:
            return turn
    return None


def _modified(path: Path) -> float:
    return path.stat().st_mtime


def _saved(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _tried(read: Callable[[Path], T], path: Path) -> T | None:
    """What `read` gives for `path`, None when it can't. On Windows a read is refused while
    the hook renames a new file over the one read: that is tried again, so a saved turn
    isn't taken for a missing one."""
    for left in range(READ_TRIES - 1, -1, -1):
        try:
            return read(path)
        except PermissionError:
            if left:
                time.sleep(READ_RETRY_S)
        except (OSError, ValueError):
            return None
    return None
