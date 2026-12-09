"""A blocked agent's approval: the screen's, with the question the hook saved in its place
when the screen shows the same dialog (the hook's file may be from an earlier one).

The hook's text is used only when the dialog is the tool's own (its first line is the
tool's name, or starts with it and a space; a file tool's, its heading, such as "Create
file" for Write; a picker's, its header, after the tick box)
and, whitespace runs aside:
- a command is the whole block between the dialog's two rules (it has no more), wrapped
  in the middle of a word or at a space;
- a file tool's path, whole or relative to the agent's folder, is on a line of its own;
- a question, or each string of another tool's input, is a run of whole lines;
- the labels of a picker whose options can't be read are each on a line of their own
  after the question, bare or numbered as the file's order numbers them.
A prefix or a part of a text is another dialog: the hook's text would name the wrong
command or hide the rest of one. Text over APPROVAL_DETAIL_CHARS is left to the screen's
approval, marked cut."""

import json
import re
from dataclasses import replace

from agent_bridge.screen import (
    ApprovalPrompt,
    Option,
    dialog,
    is_rule,
    read_approval,
)
from agent_bridge.turns.reader import Turn

# The hook's text is sent whole up to this; the app summarizes it for the user. Longer text
# is left to the screen's approval, marked cut.
APPROVAL_DETAIL_CHARS = 4000


def _squeezed(text: str) -> str:
    return "".join(text.split())


def _collapsed(text: str) -> str:
    return " ".join(text.split())


def _collapsed_lines(snapshot: str) -> list[str]:
    """The dialog's lines, whitespace runs made one space, the empty ones dropped."""
    return [
        c for c in (_collapsed(line) for line in dialog(snapshot).splitlines()) if c
    ]


def _run_end(text: str, snapshot: str) -> int | None:
    """Where the first run of whole lines (whitespace removed) joining to the whole text
    ends (the index after it, in the collapsed lines), None if there is none."""
    target = _squeezed(text)
    if not target:
        return None
    lines = [_squeezed(line) for line in _collapsed_lines(snapshot)]
    for start in range(len(lines)):
        run = ""
        for end in range(start, len(lines)):
            run += lines[end]
            if not target.startswith(run):
                break
            if run == target:
                return end + 1
    return None


def _command_shown(command: str, snapshot: str) -> bool:
    """The command is the whole block between the dialog's two rules, rebuilt from its
    lines joined by nothing or one space. Another number of rules is another dialog."""
    lines = dialog(snapshot).splitlines()
    rules = [i for i, line in enumerate(lines) if is_rule(line)]
    if len(rules) != 2:
        return False
    block = [
        c for c in (_collapsed(line) for line in lines[rules[0] + 1 : rules[1]]) if c
    ]
    command = _collapsed(command)
    if not block or not command:
        return False
    pattern = " ?".join(re.escape(line) for line in block)
    return re.fullmatch(pattern, command) is not None


def _relative(path: str, cwd: str) -> str | None:
    """`path` relative to the folder `cwd`, None when it is not inside it."""
    folder = cwd.rstrip("/\\")
    for sep in ("/", "\\"):
        if path.startswith(folder + sep) and len(path) > len(folder) + 1:
            return path[len(folder) + 1 :]
    return None


def _file_shown(path: str, cwd: str | None, snapshot: str) -> bool:
    """Some line is the whole path, or the path relative to the agent's folder. A bare
    file name or another end of the path may be another folder's file of that name."""
    relative = _relative(path, cwd) if cwd else None
    wanted = {_squeezed(p) for p in (path, relative) if p} - {""}
    return any(_squeezed(c) in wanted for c in _collapsed_lines(snapshot))


# Claude Code heads a file tool's dialog with what it does, not the tool's name.
_FILE_HEADERS = {
    "Write": ("Create file", "Overwrite file"),
    "Edit": ("Edit file",),
    "NotebookEdit": ("Edit notebook",),
}


def _is_tools_dialog(tool: str, snapshot: str) -> bool:
    lines = _collapsed_lines(snapshot)
    if not lines:
        return False
    if tool in _FILE_HEADERS:
        return lines[0] in _FILE_HEADERS[tool]
    return lines[0] == tool or lines[0].startswith(f"{tool} ")


def _is_pickers_dialog(asked: dict[str, object], snapshot: str) -> bool:
    """The picker's first line is its header, after the tick box."""
    header = asked.get("header")
    lines = _collapsed_lines(snapshot)
    if not isinstance(header, str) or not lines:
        return False
    header = _collapsed(header)
    return bool(header) and (lines[0] == header or lines[0].endswith(f" {header}"))


def _blocked(turn: Turn, screen: ApprovalPrompt, snapshot: str) -> ApprovalPrompt:
    tool, tool_input = turn.tool, turn.input
    if not tool or tool_input is None or not screen.options:
        return screen
    if not _is_tools_dialog(tool, snapshot):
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
    if isinstance(command, str):
        detail = command
        shown = _command_shown(command, snapshot)
    elif path:
        # The dialog may show the path relative to the folder.
        detail = path
        shown = _file_shown(path, turn.cwd, snapshot)
    else:
        detail = json.dumps(tool_input, separators=(",", ":"), ensure_ascii=False)
        # The JSON shows every value, so every string in it has to be on screen.
        strings = [v for v in tool_input.values() if isinstance(v, str) and v.strip()]
        shown = bool(strings) and all(
            _run_end(v, snapshot) is not None for v in strings
        )
    if not shown:
        return screen
    if len(detail) > APPROVAL_DETAIL_CHARS:
        return replace(screen, cut=True)
    return ApprovalPrompt(question=f"{tool}\n{detail}", options=screen.options)


def _asking(turn: Turn, screen: ApprovalPrompt, snapshot: str) -> ApprovalPrompt:
    if turn.questions is None or len(turn.questions) != 1:
        return screen
    asked = turn.questions[0]
    if not isinstance(asked, dict):
        return screen
    question = asked.get("question")
    if not isinstance(question, str) or not _is_pickers_dialog(asked, snapshot):
        return screen
    after = _run_end(question, snapshot)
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
    # The numbers are only the labels' if each is on a line of its own under the question,
    # in order.
    lines = _collapsed_lines(snapshot)
    for n, label in enumerate(labels, 1):
        wanted = {_collapsed(str(label)), f"{n}. {_collapsed(str(label))}"}
        found = next((i for i in range(after, len(lines)) if lines[i] in wanted), None)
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
