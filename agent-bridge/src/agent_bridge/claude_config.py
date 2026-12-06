"""Where Claude Code keeps its config, and whether a folder is its default one."""

import os
from pathlib import Path

from agent_bridge.infra.paths import Paths

CONFIG_FILE = ".claude.json"


def is_default_config(config_dir: Path) -> bool:
    """True if `config_dir` is Claude Code's default config, however it is spelled.

    Folders are compared as files on disk, not as strings: on a case-insensitive disk (the
    macOS default) `/USERS/ME/.CLAUDE` is `~/.claude`, and a `.claude.json` linked to
    `~/.claude.json` would write the global config.
    """
    home = Path.home().resolve()
    default = Paths.from_environment().claude_config
    # Resolved up to its folder: a linked ~/.claude is _is_inside's to catch.
    default = default.parent.resolve() / default.name
    config_dir = config_dir.expanduser().resolve()
    return (
        config_dir == home
        or config_dir.is_relative_to(default)
        or _same_file(config_dir, home)
        or _is_inside(config_dir, default)
        or _same_file(config_dir / CONFIG_FILE, home / CONFIG_FILE)
    )


def _is_inside(path: Path, folder: Path) -> bool:
    return any(_same_file(candidate, folder) for candidate in (path, *path.parents))


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:  # either one missing
        return False
