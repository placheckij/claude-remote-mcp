"""Names as they are spoken and shown: a project folder's name, the project an agent's
folder is in, and the name herdr accepts for an agent."""

import re
import unicodedata
from collections.abc import Sequence
from pathlib import PurePath


def is_project_name(name: str) -> bool:
    """True for one folder name: ".." would climb out of a root, "." would be the root
    itself (an agent over every project), "~" is never expanded, and separators or a
    drive ("C:") of either platform would reach another folder; no path holds a NUL."""
    if name.strip() in ("", "."):
        return False
    return not any(part in name for part in ("..", "/", "\\", "~", ":", "\0"))


def project_of(cwd: str | None, roots: Sequence[PurePath]) -> str | None:
    """`cwd` under the closest root, joined with "/" on every platform since it is read
    out rather than used as a path, e.g. "webapp/api" for <root>/webapp/api; None at a
    root itself or outside every root. `cwd` is read as the roots' kind of path, so
    Windows paths compare as Windows does (ignoring case)."""
    if not cwd:
        return None
    path = type(roots[0])(cwd)
    if path in roots:  # also a root inside another: it is the closest
        return None
    inside = [
        path.relative_to(root).parts for root in roots if path.is_relative_to(root)
    ]
    if not inside:
        return None
    closest = min(inside, key=len)
    return "/".join(closest)


def display_name(spoken: str) -> str:
    """`spoken` as the workspace label and the Claude Code session name show it, case,
    "|", "/" and ":" kept: on one line (a newline would end a typed `/rename` early), runs
    of whitespace and control characters made one space, and without leading "-" (herdr
    and Claude Code would read it as an option). Empty when nothing is left."""
    spaced = "".join(" " if unicodedata.category(c) == "Cc" else c for c in spoken)
    one_line = " ".join(spaced.split())
    return one_line.lstrip("- ")


# herdr's rule for agent names: lower-case ASCII, starting with a letter, at most 32 long.
HERDR_NAME_MAX = 32


def herdr_name(spoken: str, taken: set[str | None]) -> str:
    """A name herdr accepts for `spoken` (e.g. "Webapp fix!" → "webapp-fix"), made unique
    among the `taken` names of live agents by a "-2", "-3", … suffix."""
    # NFKD splits accents off most letters; ł has no decomposition, so map it by hand.
    ascii_name = (
        unicodedata.normalize("NFKD", spoken.replace("ł", "l").replace("Ł", "L"))
        .encode("ascii", "ignore")
        .decode()
        .lower()
    )
    base = re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9_-]+", "-", ascii_name)).strip("-_")
    if not base[:1].isalpha():
        base = f"agent-{base}".rstrip("-")
    base = base[:HERDR_NAME_MAX].rstrip("-_")
    name, number = base, 1
    while name in taken:
        number += 1
        suffix = f"-{number}"
        name = base[: HERDR_NAME_MAX - len(suffix)].rstrip("-_") + suffix
    return name
