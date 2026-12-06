"""How full each agent's context window is, as Claude Code itself reports it.

Claude Code hands its statusLine command the context window it works from (the numbers /context
shows). Setup wraps the statusLine of each agents' config with `agent-bridge-statusline`
(install/statusline.py): the relay saves those numbers per conversation in
<config>/agent-bridge/context/<session id>.json, then runs the status line that was there, with
the same input, so it shows as before. The bridge reads that file for agent_details
(context/reader.py).

Standard library only: the relay runs on every status line render.
"""

import base64
import binascii
import contextlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from agent_bridge.context.files import context_file
from agent_bridge.infra import atomic
from agent_bridge.infra.paths import Paths
from agent_bridge.infra.platform import Os, current

RELAY = "agent-bridge-statusline"
# The relay's option that carries the status line it wraps, base64 so no shell quoting applies.
THEN = "--then"


def encode(command: str) -> str:
    return base64.urlsafe_b64encode(command.encode()).decode()


def decode(value: str) -> str | None:
    try:
        return base64.urlsafe_b64decode(value.encode()).decode()
    except (binascii.Error, UnicodeError, ValueError):
        return None


def config_dir() -> Path:
    """The Claude config the status line runs for: Claude Code passes its environment on."""
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    if configured:
        return Path(configured).expanduser()
    return Paths.from_environment().claude_config


def save(data: bytes, config: Path) -> None:
    """Keep the session's context_window from one status line input. Every render writes, so a
    window Claude Code can't measure yet (after /compact) replaces numbers that no longer hold."""
    status = json.loads(data)
    session_id = status.get("session_id") if isinstance(status, dict) else None
    path = context_file(config, session_id) if isinstance(session_id, str) else None
    if path is None:
        return
    saved = {
        "context_window": status.get("context_window"),
        "model": (status.get("model") or {}).get("id"),
    }
    atomic.write_atomic(path, json.dumps(saved).encode("utf-8"), atomic.RELAY)


def shell(command: str) -> list[str]:
    """How Claude Code would run `command`: Git Bash on Windows when it is installed, else
    PowerShell; a POSIX shell elsewhere."""
    if current() is not Os.WINDOWS:
        return [shutil.which("bash") or "/bin/sh", "-c", command]
    bash = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH")
    if not bash and (git := shutil.which("git")):
        # <Git>\cmd\git.exe; not System32's bash.exe, which is WSL's.
        bash = str(Path(git).resolve().parent.parent / "bin" / "bash.exe")
    if bash and Path(bash).is_file():
        return [bash, "-c", command]
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]


def main(argv: Sequence[str] | None = None) -> int:
    """agent-bridge-statusline [--then <base64 command>]: save the context window, then run the
    wrapped status line with the same input. Saving never fails the status line."""
    args = list(sys.argv[1:] if argv is None else argv)
    data = sys.stdin.buffer.read()
    with contextlib.suppress(Exception):
        save(data, config_dir())
    command = decode(args[1]) if len(args) == 2 and args[0] == THEN else None
    if not command:
        return 0
    sys.stdout.flush()
    try:
        return subprocess.run(shell(command), input=data).returncode
    except OSError:
        return 1
