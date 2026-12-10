"""Turn a raw terminal snapshot into the lines worth sending to a caller.

Claude Code renders into a fixed-height screen: the conversation sits at the top,
then blank padding, then the input box (rule, `❯`, rule) and status lines. Taking the
last N raw lines would return mostly padding and chrome, so drop those first.
"""

import re
from dataclasses import dataclass

# The most read at once: a full screen plus some scrollback; trimmed down afterwards.
SNAPSHOT_LINES = 500

# A named session (`/rename`) shows its name at the end of the box's top rule.
_RULE = re.compile(r"^\s*─{10,}(?: \S.* ─+)?\s*$")
# Claude Code starts each message with "⏺" on macOS, and with "●" elsewhere (Windows, Linux).
MESSAGE_MARKS = ("⏺", "●")
# Longer questions are cut to their last sentence; they are read aloud.
MAX_QUESTION_CHARS = 300
# Claude Code wraps a paragraph at a word, so a wrapped line can end this far short of
# the screen's width.
WRAP_SLACK = 25


def last_lines(snapshot: str, count: int) -> str:
    return "\n".join(_content(snapshot)[-count:])


# A notice set flush right above the input box ("Update available …"), not a message.
_FLUSH_RIGHT = re.compile(r"^\s{40,}\S")


def last_turn(snapshot: str, count: int) -> str | None:
    """The last `count` lines after the user's last prompt (`❯ …`), without notices set
    flush right: what the latest turn showed. None with no prompt on screen or nothing
    after it."""
    lines = _content(snapshot)
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith("❯"):
            turn = [line for line in lines[i + 1 :] if not _FLUSH_RIGHT.match(line)]
            # A wrapped or multi-line prompt goes on in indented lines; the turn's own
            # start at the left edge.
            while turn and turn[0][:1].isspace():
                turn.pop(0)
            return "\n".join(turn[-count:]) or None
    return None


def _content(snapshot: str) -> list[str]:
    lines = [line.rstrip() for line in snapshot.splitlines() if line.strip()]
    # The input box is a rule followed by the `❯` line, which may hold draft text.
    for i in range(len(lines) - 1, 0, -1):
        if lines[i].lstrip().startswith("❯") and _RULE.match(lines[i - 1]):
            return lines[: i - 1]
    return lines


def last_question(snapshot: str) -> str | None:
    """The question an idle agent ended its turn with, if its final message's last
    paragraph asks one. Herdr calls such an agent idle (or done), like any other that
    finished; this is what tells them apart. A guess from the screen, so a question put
    differently can be missed."""
    # The input box's rules span the screen; without them, nothing is taken as wrapped.
    rules = [len(line.strip()) for line in snapshot.splitlines() if _RULE.match(line)]
    width = max(rules, default=None)
    lines = _content(snapshot)
    # Only what came after the user's last prompt (`❯ …`) belongs to the latest turn.
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith("❯"):
            lines = lines[i + 1 :]
            break
    # The turn ends with "✻ <verb> for 12s"; recaps and notices like "⏺ Compacted while
    # idle" can follow it.
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith("✻"):
            lines = lines[:i]
            break
    starts = [i for i, line in enumerate(lines) if line.startswith(MESSAGE_MARKS)]
    if not starts:
        return None
    message = [lines[starts[-1]][1:].strip()]
    previous = lines[starts[-1]]
    for line in lines[starts[-1] + 1 :]:
        if line.lstrip().startswith(("⎿", "※")):
            # Right after the ⏺ (●) line, this is a tool call's output, not a message.
            if len(message) == 1:
                return None
            break
        # Claude Code wraps long paragraphs itself; a line that filled the screen's width
        # goes on in the next one.
        if width and len(previous) >= width - WRAP_SLACK:
            message[-1] += " " + line.strip()
        else:
            message.append(line.strip())
        previous = line
    return _asked(message[-1])


def question_of(reply: str) -> str | None:
    """The question an agent's final reply ends with, by the rule `last_question`
    applies to the last paragraph of a screen. The reply is the agent's own message,
    so its lines are not wrapped by the terminal, and its markdown is not rendered."""
    lines = [line.strip() for line in reply.splitlines() if line.strip()]
    return _asked(_plain(lines[-1])) if lines else None


# What starts a markdown heading, quote or list item.
_BLOCK_MARK = re.compile(r"^(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)+")
# Emphasis around words: **bold**, __bold__, *italic*, _italic_.
_EMPHASIS = re.compile(r"(?<![\w*_])(\*\*|__|\*|_)(?=\S)(.+?)(?<=\S)\1(?![\w*_])")


def _plain(line: str) -> str:
    """A markdown line as the screen would show it: no block mark, no emphasis marks."""
    line = _BLOCK_MARK.sub("", line)
    while (plain := _EMPHASIS.sub(r"\2", line)) != line:
        line = plain
    return line.strip()


def _asked(paragraph: str) -> str | None:
    """The question the paragraph asks, cut to its last sentence when long."""
    paragraph = paragraph.removeprefix("- ").strip()
    # "?" ending a sentence, not one inside a URL.
    if not re.search(r"\?[\"')*`]*(\s|$)", paragraph):
        return None
    if len(paragraph) > MAX_QUESTION_CHARS:
        sentences = re.split(r"(?<=[.!?])\s+", paragraph)
        asked = [sentence for sentence in sentences if "?" in sentence]
        paragraph = asked[-1][-MAX_QUESTION_CHARS:]
    return paragraph


# A numbered choice; the highlighted one starts with the cursor.
_OPTION = re.compile(r"^\s*(?:[❯>›]\s*)?(\d+)\.\s+(\S.*)$")
# A full-width line of any box-drawing dashes: the solid rule above a prompt, the dashed ones
# around its command.
_ANY_RULE = re.compile(r"^\s*[─╌━-]{10,}\s*$")
# Lines above the options that may explain them: tool, command, question.
APPROVAL_CONTEXT_LINES = 6
# The screen's tail returned when no options can be read.
APPROVAL_FALLBACK_LINES = 15


@dataclass(frozen=True)
class Option:
    # The digit that picks it, as answer_agent sends it.
    key: str
    label: str


@dataclass(frozen=True)
class ApprovalPrompt:
    """What a blocked agent shows. No options: `question` is the screen's last lines.
    `cut`: the question lost lines or characters the prompt shows."""

    question: str
    options: list[Option]
    cut: bool = False


def read_approval(snapshot: str) -> ApprovalPrompt:
    """What a blocked agent asks: a permission prompt or a question picker, read from its
    screen. The options are the last numbered block (1, 2, …); the lines above it, up to
    the prompt's rule, are its question. Without such a block, the screen's last lines."""
    lines, block = _read(snapshot)
    fallback = ApprovalPrompt(
        question="\n".join(line.strip() for line in lines[-APPROVAL_FALLBACK_LINES:]),
        options=[],
    )
    if block is None:
        return fallback
    start, options = block
    question: list[str] = []
    cut = False
    for line in reversed(lines[:start]):
        if _RULE.match(line):
            break
        if len(question) == APPROVAL_CONTEXT_LINES:
            # Kept lines are full: any line up to the rule is one more the prompt shows.
            cut = not (_ANY_RULE.match(line) or line.strip().startswith("Tip:"))
            if cut:
                break
            continue
        # A prompt sits under its own rule; a list inside a message is not one.
        if line.startswith(MESSAGE_MARKS):
            return fallback
        if _ANY_RULE.match(line) or line.strip().startswith("Tip:"):
            continue
        question.insert(0, line.strip())
    text = "\n".join(question)
    limit = MAX_QUESTION_CHARS * 2
    return ApprovalPrompt(
        question=text[-limit:],
        options=[Option(key=key, label=label) for key, label in options],
        cut=cut or len(text) > limit,
    )


def _read(
    snapshot: str,
) -> tuple[list[str], tuple[int, list[tuple[str, str]]] | None]:
    """The snapshot's non-blank lines and the option block among them."""
    rules = [len(line.strip()) for line in snapshot.splitlines() if _RULE.match(line)]
    lines = [line.rstrip() for line in snapshot.splitlines() if line.strip()]
    return lines, _option_block(lines, max(rules, default=None))


def is_rule(line: str) -> bool:
    """Whether a line is a rule of dashes, solid or dotted."""
    return bool(_ANY_RULE.match(line))


def dialog(snapshot: str) -> str:
    """The prompt on screen: the lines under the rule closest above the options. The whole
    snapshot when no options are read or no rule is above them."""
    lines, block = _read(snapshot)
    if block is None:
        return snapshot
    for i in range(block[0] - 1, -1, -1):
        if _RULE.match(lines[i]):
            return "\n".join(lines[i + 1 :])
    return snapshot


def _option_block(
    lines: list[str], width: int | None
) -> tuple[int, list[tuple[str, str]]] | None:
    """Where the last numbered block starts, and its options, if it counts 1, 2, … up."""
    last = next(
        (i for i in range(len(lines) - 1, -1, -1) if _OPTION.match(lines[i])), None
    )
    if last is None:
        return None
    # Walk up from the last option over options, the lines under them and rules.
    start = last
    for i in range(last - 1, -1, -1):
        if _OPTION.match(lines[i]):
            start = i
        elif not (_ANY_RULE.match(lines[i]) or lines[i].startswith((" ", "\t"))):
            break
        # Always a match: start is only ever moved onto an option.
        first = _OPTION.match(lines[start])
        if first and first.group(1) == "1":
            break
    options: list[tuple[str, str]] = []
    previous = None
    for line in lines[start : last + 1]:
        match = _OPTION.match(line)
        if match:
            options.append((match.group(1), match.group(2).strip()))
        elif (
            previous is not None
            and not _ANY_RULE.match(line)
            and width
            and _wraps(previous, line, width)
        ):
            # The label goes on here; otherwise this is a description.
            key, label = options[-1]
            options[-1] = (key, f"{label} {line.strip()}")
            previous = line
            continue
        previous = line if match else None
    if [key for key, _ in options] != [str(n) for n in range(1, len(options) + 1)]:
        return None
    return start, options


def _wraps(previous: str, line: str, width: int) -> bool:
    """Whether `line` goes on with `previous`: Claude Code wraps at a word, so the first word
    here didn't fit on the line before."""
    return len(previous) + 1 + len(line.split()[0]) > width
