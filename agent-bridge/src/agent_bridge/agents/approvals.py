"""A blocked agent's approval: the screen's, with the question the hook saved in its place
when the screen shows the same dialog (the hook's file may be from an earlier one)."""

import json
import re

from agent_bridge.screen import (
    MAX_QUESTION_CHARS,
    ApprovalPrompt,
    Option,
    dialog,
    read_approval,
)
from agent_bridge.turns.reader import Turn

# How much of the hook's text must be on screen, whitespace aside.
SHOWN_CHARS = 40


def _squeezed(text: str) -> str:
    return "".join(text.split())


def _shown(text: str, snapshot: str) -> bool:
    start = _squeezed(text)[:SHOWN_CHARS]
    return bool(start) and start in _squeezed(dialog(snapshot))


def _blocked(turn: Turn, screen: ApprovalPrompt, snapshot: str) -> ApprovalPrompt:
    tool, tool_input = turn.tool, turn.input
    if not tool or tool_input is None or not screen.options:
        return screen
    command = tool_input.get("command")
    path = next(
        (
            p
            for p in (tool_input.get("file_path"), tool_input.get("notebook_path"))
            if isinstance(p, str)
        ),
        None,
    )
    if tool == "Bash" and isinstance(command, str):
        detail, on_screen = command, command
    elif path:
        # The dialog may show the path relative to the folder.
        detail, on_screen = path, re.split(r"[/\\]", path)[-1]
    else:
        detail = json.dumps(tool_input, separators=(",", ":"), ensure_ascii=False)
        on_screen = next((v for v in tool_input.values() if isinstance(v, str)), "")
    if not _shown(on_screen, snapshot):
        return screen
    limit = MAX_QUESTION_CHARS * 2
    if len(detail) > limit:
        detail = f"{detail[:limit]}… ({len(detail) - limit} more characters)"
    return ApprovalPrompt(question=f"{tool}\n{detail}", options=screen.options)


def _asking(turn: Turn, screen: ApprovalPrompt, snapshot: str) -> ApprovalPrompt:
    if turn.questions is None or len(turn.questions) != 1:
        return screen
    asked = turn.questions[0]
    if not isinstance(asked, dict):
        return screen
    question = asked.get("question")
    if not isinstance(question, str) or not _shown(question, snapshot):
        return screen
    if screen.options:
        return ApprovalPrompt(question=question, options=screen.options)
    offered = asked.get("options")
    if not isinstance(offered, list) or not offered:
        return screen
    labels = [o.get("label") if isinstance(o, dict) else None for o in offered]
    if not all(isinstance(label, str) for label in labels):
        return screen
    return ApprovalPrompt(
        question=question,
        options=[Option(str(n), str(label)) for n, label in enumerate(labels, 1)],
    )


def approval_of(turn: Turn | None, snapshot: str) -> ApprovalPrompt:
    """The approval a blocked agent asks: its screen's, with the question the hook saved
    when the screen shows the same dialog. The options are the screen's whenever it has them."""
    screen = read_approval(snapshot)
    if turn is None:
        return screen
    if turn.state == "blocked":
        return _blocked(turn, screen, snapshot)
    if turn.state == "asking":
        return _asking(turn, screen, snapshot)
    return screen
