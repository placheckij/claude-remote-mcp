"""The context relay in the agents' Claude configs' statusLine, as setup leaves it (context/relay.py).

Setup puts `agent-bridge-statusline --then <the command that was there>` in each agents'
config's settings.json, never in the default config, which is yours to change; uninstall puts
the old command back. The relay path is written so both shells Claude Code may run it with
(a POSIX shell; Git Bash or PowerShell on Windows) read it as one word.

`agent-bridge upgrade` on Windows takes the relay out for a moment (pause, resume), from the
default config too when it was put there by hand: a relay that runs holds the install's files.
"""

import json
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePath

from agent_bridge.claude_config import is_default_config
from agent_bridge.context.relay import RELAY, THEN, decode, encode
from agent_bridge.infra import platform
from agent_bridge.infra.atomic import CLAUDE_SETTINGS, write_atomic

SETTINGS = "settings.json"
# What the relay's command looks like: its path as one word, quoted by shlex or not.
_NAME = rf"{re.escape(RELAY)}(?:\.exe)?"
WRAPPED = re.compile(
    rf"(?P<relay>'(?:[^']*/)?{_NAME}'|(?:[^'\s]*/)?{_NAME})(?: {THEN} (?P<then>[A-Za-z0-9_=-]+))?"
)
# A Windows path both PowerShell and Git Bash take unquoted.
PLAIN = re.compile(r"[A-Za-z0-9_./:~-]+")

_short_path = platform.short_path


def relay_word(relay: PurePath) -> str:
    """`relay` as the first word of a statusLine command. Raises ValueError for a Windows path
    neither shell would read as one word even in its short (8.3) form."""
    if platform.current() is not platform.Os.WINDOWS:
        return shlex.quote(str(relay))
    path = relay.as_posix()
    if not PLAIN.fullmatch(path):
        path = Path(_short_path(str(relay))).as_posix()
    if not PLAIN.fullmatch(path):
        raise ValueError(
            f"{relay} has characters a status line command can't hold unquoted"
        )
    return path


def wrapped_command(word: str, current: str | None) -> str:
    return f"{word} {THEN} {encode(current)}" if current else word


def unwrapped(command: str) -> tuple[bool, str | None]:
    """(whether `command` is the relay's, the command it wraps)."""
    match = WRAPPED.fullmatch(command)
    if match is None:
        return False, None
    then = match.group("then")
    return True, decode(then) if then else None


def install(config_dir: Path, relay: PurePath) -> str:
    """Wrap `config_dir`'s statusLine with the relay. Returns "written" or "already". Raises
    OSError, or ValueError for a settings.json that isn't JSON or a statusLine it can't wrap."""
    if is_default_config(config_dir):
        raise ValueError(f"refusing to edit the default Claude config in {config_dir}")
    word = relay_word(relay)
    path, settings = load(config_dir)
    status = settings.get("statusLine")
    if status is None:
        status = {"type": "command"}
    if not isinstance(status, dict) or status.get("type", "command") != "command":
        raise ValueError(f"{path} has a statusLine that isn't a command")
    current = status.get("command")
    if current is not None and not isinstance(current, str):
        raise ValueError(f"{path} has a statusLine command that isn't text")
    ours, inner = unwrapped(current) if current else (False, None)
    command = wrapped_command(word, inner if ours else current)
    if command == current:
        return "already"
    settings["statusLine"] = {**status, "type": "command", "command": command}
    write(path, settings)
    return "written"


def remove(config_dir: Path) -> bool:
    """Put back the statusLine the relay wraps (none, if there wasn't one). Returns True if it
    wrote. Raises OSError, or ValueError for a settings.json that isn't JSON."""
    path, settings = load(config_dir)
    status = settings.get("statusLine")
    if not isinstance(status, dict):
        return False
    command = status.get("command")
    ours, inner = unwrapped(command) if isinstance(command, str) else (False, None)
    if not ours:
        return False
    if inner:
        settings["statusLine"] = {**status, "command": inner}
    else:
        del settings["statusLine"]
    write(path, settings)
    return True


@dataclass(frozen=True)
class Paused:
    """A statusLine `pause` took the relay out of: what it was, and what went in its place
    (None: no statusLine)."""

    path: Path
    status: dict
    instead: dict | None


def pause(config_dir: Path, ours: Callable[[str], bool]) -> Paused | None:
    """For an upgrade on Windows, where a running relay holds the install's files: run the
    command `config_dir`'s statusLine wraps without the relay, when `ours` says the relay is this
    install's (given its path as the command has it). The default config too, where the relay
    may have been put by hand: `resume` puts back exactly what was there. None when there is no
    such relay. Raises OSError, or ValueError for a settings.json that isn't JSON."""
    path, settings = load(config_dir)
    status = settings.get("statusLine")
    if not isinstance(status, dict) or not isinstance(
        command := status.get("command"), str
    ):
        return None
    match = WRAPPED.fullmatch(command)
    if match is None or not ours(_unquoted(match.group("relay"))):
        return None
    _, inner = unwrapped(command)
    instead = {**status, "command": inner} if inner else None
    if instead is None:
        del settings["statusLine"]
    else:
        settings["statusLine"] = instead
    write(path, settings)
    return Paused(path, status, instead)


def resume(paused: Paused) -> bool:
    """Put back the statusLine `pause` took the relay out of. False, leaving it, when it was
    changed since; True when it is back, also when something else put it back. Raises OSError,
    or ValueError for a settings.json that isn't JSON."""
    path, settings = load_file(paused.path)
    current = settings.get("statusLine")
    if current == paused.status:
        return True
    if current != paused.instead:
        return False
    settings["statusLine"] = paused.status
    write(path, settings)
    return True


def _unquoted(word: str) -> str:
    return shlex.split(word)[0] if word.startswith("'") else word


def load(config_dir: Path) -> tuple[Path, dict]:
    # Resolved, so a symlinked file is updated where it lives instead of being replaced by a copy.
    return load_file((config_dir / SETTINGS).resolve())


def load_file(path: Path) -> tuple[Path, dict]:
    """The settings in `path`, a file `load` resolved (its name may differ from SETTINGS)."""
    try:
        # UTF-8 as Claude Code writes it, whatever the system's code page.
        settings = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return path, {}
    except ValueError:
        raise ValueError(f"{path} is not valid JSON") from None
    if not isinstance(settings, dict):
        raise ValueError(f"{path} is not a JSON object")
    return path, settings


def write(path: Path, settings: dict) -> None:
    # Running Claude sessions read this file; write a sibling and rename so a reader never sees
    # a half-written one.
    write_atomic(
        path, (json.dumps(settings, indent=2) + "\n").encode("utf-8"), CLAUDE_SETTINGS
    )
