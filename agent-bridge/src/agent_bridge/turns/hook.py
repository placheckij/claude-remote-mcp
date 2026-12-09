"""What each agent's last turn did, as Claude Code's own hooks report it.

Setup registers `agent-bridge-hook` for the UserPromptSubmit, Stop and PermissionRequest hooks
of each agents' config: it saves the turn's state per conversation in
<config>/agent-bridge/turns/<session id>.json, and the bridge reads that file
(turns/reader.py). A prompt sets "working"; a Stop sets "ended" with the reply Claude Code
hands over; a PermissionRequest sets "blocked" with the tool and its input (the command or the path
alone when it has one) and the agent's folder, or "asking" with
the questions when the tool is AskUserQuestion.

Standard library only; it always exits 0 and prints nothing, so it never disturbs a turn. It
writes only inside a herdr pane, the agents the bridge controls.
"""

import contextlib
import json
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from agent_bridge.context.relay import config_dir
from agent_bridge.infra import atomic
from agent_bridge.turns.files import turn_file

HOOK = "agent-bridge-hook"
EVENTS = ("UserPromptSubmit", "Stop", "PermissionRequest")

# How often, and how far apart, a refused write is tried (_save).
WRITE_TRIES = 10
WRITE_RETRY_S = 0.02


def record(data: bytes, config: Path, pane: str, now: float) -> None:
    """Save the turn state one hook input stands for; any other input writes nothing."""
    hook = json.loads(data)
    if not isinstance(hook, dict):
        return
    session_id = hook.get("session_id")
    event = hook.get("hook_event_name")
    path = turn_file(config, session_id) if isinstance(session_id, str) else None
    if path is None:
        return
    if event == "UserPromptSubmit":
        saved: dict[str, object] = {"state": "working", "at": now, "pane": pane}
    elif event == "Stop":
        reply = hook.get("last_assistant_message")
        saved = {
            "state": "ended",
            "reply": reply if isinstance(reply, str) else None,
            "at": now,
            "pane": pane,
        }
    elif event == "PermissionRequest":
        tool, tool_input = hook.get("tool_name"), hook.get("tool_input")
        if tool == "AskUserQuestion":
            questions = (
                tool_input.get("questions") if isinstance(tool_input, dict) else None
            )
            saved = {
                "state": "asking",
                "questions": questions if isinstance(questions, list) else None,
                "at": now,
                "pane": pane,
            }
        else:
            cwd = hook.get("cwd")
            saved = {
                "state": "blocked",
                "tool": tool if isinstance(tool, str) else None,
                "input": _kept(tool_input) if isinstance(tool_input, dict) else None,
                # A file tool's dialog shows its path relative to this folder.
                "cwd": cwd if isinstance(cwd, str) else None,
                "at": now,
                "pane": pane,
            }
    else:
        return
    _save(path, json.dumps(saved).encode("utf-8"))


def _kept(tool_input: dict[str, object]) -> dict[str, object]:
    """The command or the path alone when the input has one, as agents/approvals.py picks
    it: a file tool's content stays out of the file."""
    for key in ("command", "file_path", "notebook_path"):
        if isinstance(tool_input.get(key), str):
            return {key: tool_input[key]}
    return tool_input


def _save(path: Path, data: bytes) -> None:
    # On Windows the rename over the file is refused while the bridge has it open to read,
    # which it does every 0.1 s while it waits for this very reply: so it is tried again.
    for _ in range(WRITE_TRIES - 1):
        try:
            atomic.write_atomic(path, data, atomic.RELAY)
            return
        except PermissionError:
            time.sleep(WRITE_RETRY_S)
    atomic.write_atomic(path, data, atomic.RELAY)


def main(argv: Sequence[str] | None = None) -> int:
    """agent-bridge-hook: save the turn state from the hook input on stdin."""
    pane = os.environ.get("HERDR_PANE_ID")
    if not pane:
        return 0
    with contextlib.suppress(Exception):
        record(sys.stdin.buffer.read(), config_dir(), pane, time.time())
    return 0
