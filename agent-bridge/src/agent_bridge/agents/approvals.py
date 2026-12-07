"""A blocked agent's approval: the screen's, with the question the hook saved in its place
when the screen shows the same dialog (the hook's file may be from an earlier one).

The dialog shows the same one when its lines, whitespace aside, make up the hook's whole
command or question (wrapped over lines or not), the file tool's file name at the end of a
line, or the first string of another tool's input. A prefix or a part of it is another
dialog: the hook's text would name the wrong command or hide the rest of one."""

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


def _squeezed(text: str) -> str:
    return "".join(text.split())


def _lines(snapshot: str) -> list[str]:
    """The dialog's lines, whitespace removed, the empty ones dropped."""
    return [s for s in (_squeezed(line) for line in dialog(snapshot).splitlines()) if s]


def _run_end(text: str, lines: list[str]) -> int | None:
    """Where the first run of consecutive lines joining to the whole text ends (the index
    after it), None if there is none."""
    target = _squeezed(text)
    if not target:
        return None
    for start in range(len(lines)):
        run = ""
        for end in range(start, len(lines)):
            run += lines[end]
            if not target.startswith(run):
                break
            if run == target:
                return end + 1
    return None


def _file_shown(name: str, lines: list[str]) -> bool:
    name = _squeezed(name)
    return bool(name) and any(
        line == name or re.search(r"[/\\]" + re.escape(name) + "$", line)
        for line in lines
    )


def _blocked(turn: Turn, screen: ApprovalPrompt, snapshot: str) -> ApprovalPrompt:
    tool, tool_input = turn.tool, turn.input
    if not tool or tool_input is None or not screen.options:
        return screen
    lines = _lines(snapshot)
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
        detail = command
        shown = _run_end(command, lines) is not None
    elif path:
        # The dialog may show the path relative to the folder.
        detail = path
        shown = _file_shown(re.split(r"[/\\]", path)[-1], lines)
    else:
        detail = json.dumps(tool_input, separators=(",", ":"), ensure_ascii=False)
        first = next((v for v in tool_input.values() if isinstance(v, str)), "")
        shown = _run_end(first, lines) is not None
    if not shown:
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
    if not isinstance(question, str):
        return screen
    lines = _lines(snapshot)
    after = _run_end(question, lines)
    if after is None:
        return screen
    if screen.options:
        return ApprovalPrompt(question=question, options=screen.options)
    offered = asked.get("options")
    if not isinstance(offered, list) or not offered:
        return screen
    labels = [o.get("label") if isinstance(o, dict) else None for o in offered]
    if not all(isinstance(label, str) and _squeezed(label) for label in labels):
        return screen
    # The numbers are only the labels' if they are on screen under the question, in order.
    for label in labels:
        found = next(
            (
                i
                for i in range(after, len(lines))
                if lines[i].endswith(_squeezed(str(label)))
            ),
            None,
        )
        if found is None:
            return screen
        after = found + 1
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
