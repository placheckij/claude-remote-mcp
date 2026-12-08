"""agent-bridge-hook in the agents' Claude configs' hooks, as setup leaves it (turns/hook.py).

Setup gives each agents' config's settings.json one UserPromptSubmit, one Stop and one
PermissionRequest entry that runs the hook program, never in the default config, which is
yours to change; uninstall takes them out. Other hooks, herdr's included, stay as they
are. The program path is written as one word, the way the status line relay's is.

`agent-bridge upgrade` on Windows takes the hook program out for a moment (pause, resume),
from the default config too when it was put there by hand: a hook that runs holds the
install's files.
"""

import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePath

from agent_bridge.claude_config import is_default_config
from agent_bridge.install.statusline import load, load_file, relay_word, write
from agent_bridge.turns.hook import EVENTS, HOOK

TIMEOUT_S = 10
_NAME = re.compile(rf"{re.escape(HOOK)}(?:\.exe)?")


def install(config_dir: Path, program: PurePath) -> str:
    """Register `program` for each of the hook events in `config_dir`'s settings.json. Returns
    "written" or "already". Raises OSError, or ValueError for a settings.json that isn't a JSON
    object, hooks it can't read, or the default config."""
    if is_default_config(config_dir):
        raise ValueError(f"refusing to edit the default Claude config in {config_dir}")
    word = relay_word(program)
    path, settings = load(config_dir)
    hooks = _hooks(path, settings)
    entry = {"hooks": [{"type": "command", "command": word, "timeout": TIMEOUT_S}]}
    changed = False
    for event in EVENTS:
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise ValueError(f"{path} has hooks for {event} that aren't a list")
        rewritten, first = _without_ours(entries, _anywhere)
        # Ours goes where it was, else last.
        rewritten.insert(len(rewritten) if first is None else first, entry)
        if rewritten != entries:
            hooks[event] = rewritten
            changed = True
    if not changed:
        return "already"
    write(path, settings)
    return "written"


def remove(config_dir: Path) -> bool:
    """Take the hook program's entries out, leaving other hooks. Returns True if it wrote.
    Raises OSError, or ValueError for a settings.json that isn't JSON."""
    return _take_out(config_dir, _anywhere) is not None


@dataclass(frozen=True)
class Paused:
    """Hooks `pause` took the hook program out of: what they were, and what went in their place
    (None: no hooks)."""

    path: Path
    hooks: object
    instead: object | None


def pause(config_dir: Path, ours: Callable[[str], bool]) -> Paused | None:
    """For an upgrade on Windows, where a running hook program holds the install's files: take
    the entries that run it out of `config_dir`'s hooks, when `ours` says the program is this
    install's (given its path as the command has it). The default config too, where the hooks
    may have been put by hand: `resume` puts back exactly what was there. None when no hook runs
    it. Raises OSError, or ValueError for a settings.json that isn't JSON."""
    return _take_out(config_dir, ours)


def resume(paused: Paused) -> bool:
    """Put back the hooks `pause` took the hook program out of. False, leaving them, when they
    were changed since; True when they are back, also when something else put them back. Raises
    OSError, or ValueError for a settings.json that isn't JSON."""
    path, settings = load_file(paused.path)
    current = settings.get("hooks")
    if current == paused.hooks:
        return True
    if current != paused.instead:
        return False
    settings["hooks"] = paused.hooks
    write(path, settings)
    return True


def _take_out(config_dir: Path, ours: Callable[[str], bool]) -> Paused | None:
    """Take out the entries that run a hook program `ours` accepts, leaving other hooks (an
    event, or the hooks, left with none go too). None when there are none, or hooks it can't
    read, which Claude Code can't run either."""
    path, settings = load(config_dir)
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return None
    rest: dict = {}
    changed = False
    for event, entries in hooks.items():
        if isinstance(entries, list):
            rewritten, first = _without_ours(entries, ours)
            if first is not None:
                changed = True
                if rewritten:
                    rest[event] = rewritten
                continue
        rest[event] = entries
    if not changed:
        return None
    if rest:
        settings["hooks"] = rest
    else:
        del settings["hooks"]
    write(path, settings)
    return Paused(path, hooks, rest or None)


def _hooks(path: Path, settings: dict) -> dict:
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"{path} has hooks that aren't an object")
    return hooks


def _without_ours(
    entries: list, ours: Callable[[str], bool]
) -> tuple[list, int | None]:
    """`entries` less the commands that run a hook program `ours` accepts (an entry left with
    none goes too), and where the first entry that had one was (None: none had)."""
    kept: list = []
    first = None
    for entry in entries:
        commands = entry.get("hooks") if isinstance(entry, dict) else None
        if not isinstance(commands, list):
            kept.append(entry)
            continue
        others = [command for command in commands if not _is_ours(command, ours)]
        if len(others) == len(commands):
            kept.append(entry)
            continue
        if first is None:
            first = len(kept)
        if others:
            kept.append({**entry, "hooks": others})
    return kept, first


def _is_ours(command: object, ours: Callable[[str], bool]) -> bool:
    if not isinstance(command, dict):
        return False
    text = command.get("command")
    program = _program(text) if isinstance(text, str) else None
    return program is not None and ours(program)


def _program(command: str) -> str | None:
    """The hook program's path when `command` runs it and nothing else: one word, as setup
    writes it or as written by hand (quoted either way, or a Windows path with backslashes)."""
    if re.search(r"""['"\s]""", command):
        try:
            words = shlex.split(command)
        except ValueError:
            return None
        if len(words) != 1:
            return None
        command = words[0]
    return command if _NAME.fullmatch(re.split(r"[/\\]", command)[-1]) else None


def _anywhere(word: str) -> bool:
    # Setup and uninstall: the hook program from any install is agent-bridge's own.
    return True
