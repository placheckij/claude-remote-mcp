"""Read the context use the relay saved (context/relay.py) for agent_details."""

import contextlib
import json
import math
from collections.abc import Iterable
from pathlib import Path

from agent_bridge.context.files import context_file


def context_use(saved: object) -> tuple[int, int, int] | None:
    """(percent used, tokens in the window, window size) from a saved context_window, or None
    when Claude Code couldn't measure it (early in a session, right after /compact)."""
    window = saved.get("context_window") if isinstance(saved, dict) else None
    if not isinstance(window, dict):
        return None
    size = _count(window.get("context_window_size"))
    usage = window.get("current_usage")
    tokens = None
    if isinstance(usage, dict):
        parts = [
            _count(usage.get(key))
            for key in (
                "input_tokens",
                "cache_creation_input_tokens",
                "cache_read_input_tokens",
            )
        ]
        counted = [part for part in parts if part is not None]
        if len(counted) == len(parts):
            tokens = sum(counted)
    if not tokens:
        tokens = _count(window.get("total_input_tokens"))
    if not size or not tokens:
        return None
    percent = _number(window.get("used_percentage"))
    if percent is None:
        percent = tokens * 100 / size
    return min(math.floor(percent), 100), tokens, size


def _count(value: object) -> int | None:
    """A token count, whole even when the JSON wrote it with a decimal point."""
    number = _number(value)
    return None if number is None else int(number)


def _number(value: object) -> int | float | None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or value < 0
        or not math.isfinite(value)
    ):
        return None
    return value


def read_context(
    session_id: str | None, configs: Iterable[Path]
) -> tuple[int, int, int] | None:
    """The context use saved for `session_id` in any of `configs`; the newest when several have it."""
    if not session_id:
        return None
    found: list[tuple[float, Path]] = []
    for config in configs:
        path = context_file(config, session_id)
        with contextlib.suppress(OSError):
            if path is not None:
                found.append((path.stat().st_mtime, path))
    for _, path in sorted(found, reverse=True):
        try:
            return context_use(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return None
