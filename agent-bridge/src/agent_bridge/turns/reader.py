"""Read the turn state the hook saved (turns/hook.py)."""

import contextlib
import json
import math
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from agent_bridge.turns.files import turn_file


@dataclass(frozen=True)
class Turn:
    state: str
    at: float
    reply: str | None = None


def _turn(saved: object) -> Turn | None:
    if not isinstance(saved, dict):
        return None
    state, at, reply = saved.get("state"), saved.get("at"), saved.get("reply")
    if (
        not isinstance(state, str)
        or isinstance(at, bool)
        or not isinstance(at, int | float)
        or not math.isfinite(at)
    ):
        return None
    return Turn(state, at, reply if isinstance(reply, str) and reply else None)


def read_turn(session_id: str | None, configs: Iterable[Path]) -> Turn | None:
    """The turn saved for `session_id` in any of `configs`; the newest when several have it."""
    if not session_id:
        return None
    found: list[tuple[float, Path]] = []
    for config in configs:
        path = turn_file(config, session_id)
        with contextlib.suppress(OSError):
            if path is not None:
                found.append((path.stat().st_mtime, path))
    for _, path in sorted(found, reverse=True):
        try:
            return _turn(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return None
