"""Versions as `agent-bridge --version` prints them."""

import re

VERSION = re.compile(r"agent-bridge (\S+)")


def release(version: str) -> tuple[int, ...]:
    """A version's release numbers, e.g. (0, 4, 0) for 0.4.0.dev0."""
    match = re.match(r"\d+(?:\.\d+)*", version)
    return tuple(int(part) for part in match.group().split(".")) if match else ()
