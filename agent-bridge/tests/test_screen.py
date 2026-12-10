from pathlib import Path

import pytest

from agent_bridge.api.schemas import Approval
from agent_bridge.screen import (
    ApprovalPrompt,
    Option as ApprovalOption,
    dialog,
    last_lines,
    last_question,
    last_turn,
    question_of,
    read_approval,
)

RULE = "─" * 40
SNAPSHOT = "\n".join(
    [
        " ▐▛███▛█   Claude Code",
        "",
        "❯ Count to 3, then say PONG.",
        "",
        "⏺ 1",
        "  2   ",
        "  3",
        "  PONG",
        "",
        "✻ Sautéed for 2s",
        *[""] * 45,
        RULE,
        "❯",
        RULE,
        "  ⊙ personal │ scratchpad",
        "  ⏵⏵ auto mode on",
    ]
)


def test_drops_padding_input_box_and_status_lines() -> None:
    assert last_lines(SNAPSHOT, 3) == "  3\n  PONG\n✻ Sautéed for 2s"


def test_keeps_everything_when_count_exceeds_content() -> None:
    assert last_lines(SNAPSHOT, 100).splitlines()[0] == " ▐▛███▛█   Claude Code"


def test_leaves_non_claude_output_alone() -> None:
    assert last_lines("a\n\nb\n", 5) == "a\nb"


def test_drops_the_input_box_while_it_holds_draft_text() -> None:
    # Text typed into the box (by hand, or a prompt still being submitted) used to hide
    # the box, so small `lines` returned only the box and status lines.
    snapshot = SNAPSHOT.replace("\n❯\n", "\n❯ half-typed draft\n  that wraps\n")
    assert last_lines(snapshot, 3) == "  3\n  PONG\n✻ Sautéed for 2s"


def test_drops_the_input_box_of_a_named_session() -> None:
    # A session renamed with /rename shows its name in the box's top rule; the box and the
    # status lines used to come back as output.
    snapshot = SNAPSHOT.replace(f"{RULE}\n❯", f"{RULE} webapp-loop ─\n❯")
    assert last_lines(snapshot, 3) == "  3\n  PONG\n✻ Sautéed for 2s"


WIDE = "─" * 200


def turn(*message: str, after: tuple[str, ...] = ()) -> str:
    """A screen 200 columns wide whose latest turn ends with `message`."""
    return "\n".join(
        [
            "❯ Fix the login bug.",
            "  Read 2 files",
            *message,
            "✻ Baked for 12s · done 6:46 AM",
            *after,
            "",
            WIDE,
            "❯",
            WIDE,
            "  ⏵⏵ auto mode on",
        ]
    )


@pytest.mark.parametrize(
    ("message", "question"),
    [
        (
            ["⏺ The fix is ready.", "  Do you want me to commit it?"],
            "Do you want me to commit it?",
        ),
        (
            ["⏺ Should it go on main or on the fix branch?"],
            "Should it go on main or on the fix branch?",
        ),
        (["⏺ Two options:", "  - Is `main` right?"], "Is `main` right?"),
        # A question followed by context in the same paragraph still waits for an answer.
        (
            ["⏺ Shall I run the installer? Otherwise you set it up yourself."],
            "Shall I run the installer? Otherwise you set it up yourself.",
        ),
        (["⏺ Fixed and pushed.", "  Nothing is left to do."], None),
        (["⏺ It's at https://example.com/page?id=3 now."], None),
        (["⏺ Do you want this?", "  Done: it's committed."], None),
    ],
)
def test_finds_the_question_a_turn_ended_with(
    message: list[str], question: str | None
) -> None:
    assert last_question(turn(*message)) == question


def test_skips_recaps_and_notices_after_the_turn() -> None:
    snapshot = turn(
        "⏺ Shall I relaunch it?",
        after=(
            "※ recap: We're fixing login. Next, relaunch?",
            "  ⎿  Read PLAN.md (70 lines)",
            "⏺ Compacted while idle, before the prompt cache expired",
        ),
    )
    assert last_question(snapshot) == "Shall I relaunch it?"


def test_a_question_the_user_already_answered_is_not_reported() -> None:
    snapshot = turn(
        "⏺ Do you want me to commit it?", after=("❯ yes", "  Ran 1 shell command")
    )
    assert last_question(snapshot) is None


def test_a_question_in_tool_output_is_not_the_agents() -> None:
    snapshot = turn("⏺ Bash(grep -r 'why?' .)", "  ⎿  docs/faq.md: why?")
    assert last_question(snapshot) is None


def test_a_long_question_is_cut_to_its_last_sentence() -> None:
    context = "The suite passes. " * 30
    snapshot = turn(f"⏺ {context}Should I push it? I'll wait.")
    assert last_question(snapshot) == "Should I push it?"


def test_no_question_without_claude_code_on_screen() -> None:
    assert last_question("$ ls\nwhy?\n") is None


def test_a_question_claude_code_wrapped_comes_back_whole() -> None:
    # Claude Code wraps long paragraphs itself, so they stay split even in herdr's
    # unwrapped text; a line reaching the screen's width (its rules') goes on below.
    wrapped = "  The service reads its key from the shared config, but the old one has its own App"
    rule = "─" * (len(wrapped) + 5)
    snapshot = "\n".join(
        [
            "❯ Design it.",
            "⏺ One decision is left.",
            wrapped,
            "  Configuration. Should the new client use the shared one?",
            "✻ Baked for 43s",
            rule,
            "❯",
            rule,
        ]
    )
    assert last_question(snapshot) == (
        "The service reads its key from the shared config, but the old one has its own App "
        "Configuration. Should the new client use the shared one?"
    )
    # A short line ends its paragraph.
    assert last_question(snapshot.replace(rule, "─" * 200)) == (
        "Configuration. Should the new client use the shared one?"
    )


# Claude Code under Windows' ConPTY: messages start with "●" instead of "⏺", tool output
# with "⎿" and a no-break space, and the screen here is 92 columns wide.
CONPTY_RULE = "─" * 92
CONPTY = "\n".join(
    [
        " ▐▛███▛█   Claude Code",
        "❯ Run this once and tell me its output in one line: Start-Sleep -Seconds 20; 'slept'",
        "● PowerShell(Start-Sleep -Seconds 20; 'slept')",
        "  ⎿  slept",
        "● The output was: slept. Should I continue with the next step of the plan, or stop",
        "  here?",
        "✻ Churned for 23s · done 14:46",
        *[""] * 20,
        CONPTY_RULE,
        "❯",
        CONPTY_RULE,
        "  ⏸ manual mode on · ? for shortcuts",
    ]
)


def test_finds_the_question_on_a_windows_screen() -> None:
    assert last_question(CONPTY) == (
        "The output was: slept. Should I continue with the next step of the plan, or stop here?"
    )


def test_a_question_in_windows_tool_output_is_not_the_agents() -> None:
    snapshot = "\n".join(
        [
            "❯ Look for it.",
            r"● PowerShell(Select-String 'why?' docs\faq.md)",
            "  ⎿ \u00a0docs\\faq.md:1:why?",
            "✻ Churned for 3s",
            CONPTY_RULE,
            "❯",
            CONPTY_RULE,
        ]
    )
    assert last_question(snapshot) is None


def test_trims_a_windows_screen_like_any_other() -> None:
    assert last_lines(CONPTY, 2) == "  here?\n✻ Churned for 23s · done 14:46"


# Approvals, from real screens: a permission prompt and the AskUserQuestion picker on each
# platform. macOS's are raw herdr reads; Linux's and Windows' were read through the API, so
# their blank lines are gone.
def screen(name: str) -> str:
    return (Path(__file__).parent / "screens" / f"{name}.txt").read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize("platform", ["macos", "linux", "windows"])
def test_reads_a_permission_prompt(platform: str) -> None:
    approval = read_approval(screen(f"{platform}-permission"))
    assert approval.options[0] == ApprovalOption(key="1", label="Yes")
    assert approval.options[1].label.startswith("Yes, and don’t ask again for: curl")
    assert approval.options[-1].label == "No"
    assert [option.key for option in approval.options] == [
        str(n) for n in range(1, len(approval.options) + 1)
    ]
    assert approval.question.endswith(
        "This command requires approval\nDo you want to proceed?"
    )
    assert "command\n" in approval.question
    # The command shown, as a line of its own.
    assert {"curl -sI https://example.com", "curl.exe -sI https://example.com"} & set(
        approval.question.splitlines()
    )
    assert "Tip:" not in approval.question and "╌" not in approval.question


@pytest.mark.parametrize("platform", ["macos", "linux", "windows"])
def test_reads_a_question_picker(platform: str) -> None:
    approval = read_approval(screen(f"{platform}-picker"))
    assert [(option.key, option.label) for option in approval.options] == [
        ("1", "Red"),
        ("2", "Green"),
        ("3", "Blue"),
        ("4", "Type something."),
        ("5", "Chat about this"),
    ]
    assert approval.question.endswith("Which colour should the test banner be?")


def test_a_wrapped_option_label_comes_back_whole() -> None:
    rule = "─" * 60
    label = "Yes, and don't ask again for this command in any folder of"
    snapshot = "\n".join(
        [
            rule,
            " Bash command",
            " rm -rf build",
            " Do you want to proceed?",
            " ❯ 1. Yes",
            f"   2. {label}",
            "   this project",
            "   3. No",
            " Esc to cancel",
        ]
    )
    assert len(f"   2. {label}") >= 60 - 25
    assert read_approval(snapshot).options[1].label == f"{label} this project"


def test_a_description_under_a_short_label_is_not_part_of_it() -> None:
    snapshot = "\n".join(
        ["─" * 200, "Which one?", "❯ 1. Red", "     A warm colour", "  2. Blue"]
    )
    assert [option.label for option in read_approval(snapshot).options] == [
        "Red",
        "Blue",
    ]


def test_a_numbered_list_above_the_prompt_is_not_an_option() -> None:
    snapshot = "\n".join(
        [
            "⏺ Plan:",
            "  1. Build",
            "  2. Test",
            "─" * 60,
            " Bash command",
            " make",
            " Do you want to proceed?",
            " ❯ 1. Yes",
            "   2. No",
            " Esc to cancel",
        ]
    )
    approval = read_approval(snapshot)
    assert [option.label for option in approval.options] == ["Yes", "No"]
    assert approval.question == "Bash command\nmake\nDo you want to proceed?"


def test_falls_back_to_the_screen_without_options() -> None:
    lines = [f"line {n}" for n in range(30)]
    approval = read_approval("\n\n".join(lines))
    assert approval.options == []
    assert approval.question == "\n".join(lines[-15:])


def test_options_that_dont_count_from_one_fall_back() -> None:
    snapshot = "\n".join(["Notes:", "  3. Third", "  4. Fourth"])
    assert read_approval(snapshot).options == []


def test_a_description_under_a_wrapped_label_is_not_part_of_it() -> None:
    rule = "─" * 60
    snapshot = "\n".join(
        [
            rule,
            "Which database?",
            "❯ 1. Use the PostgreSQL database with the pgvector extension for",
            "     embeddings",
            "     Keeps everything in one place",
            "  2. SQLite",
        ]
    )
    labels = [option.label for option in read_approval(snapshot).options]
    assert labels == [
        "Use the PostgreSQL database with the pgvector extension for embeddings",
        "SQLite",
    ]


def test_a_description_under_a_long_label_that_fit_is_not_part_of_it() -> None:
    rule = "─" * 60
    snapshot = "\n".join(
        [
            rule,
            "Which database?",
            "❯ 1. Use the PostgreSQL database with pgvector",
            "     Description text for one",
            "  2. SQLite",
        ]
    )
    labels = [option.label for option in read_approval(snapshot).options]
    assert labels == ["Use the PostgreSQL database with pgvector", "SQLite"]


def test_a_numbered_list_in_a_message_is_not_a_prompt() -> None:
    # Blocked on a dialog without numbers: the list is the agent's, not something to pick.
    snapshot = "\n".join(
        [
            "● Here are the steps:",
            "  1. Build",
            "  2. Test",
            " Trust this folder? (y/n)",
        ]
    )
    approval = read_approval(snapshot)
    assert approval.options == []
    assert approval.question.endswith("Trust this folder? (y/n)")


def test_a_windows_cursor_and_message_mark_read_the_same() -> None:
    snapshot = "\n".join(
        [
            "● Running it now.",
            "─" * 60,
            " PowerShell command",
            " Get-Date",
            " Do you want to proceed?",
            " > 1. Yes",
            "   2. No",
        ]
    )
    approval = read_approval(snapshot)
    assert [option.label for option in approval.options] == ["Yes", "No"]
    assert approval.question == "PowerShell command\nGet-Date\nDo you want to proceed?"


def test_approval_from_prompt() -> None:
    prompt = ApprovalPrompt(
        question="Do you want to proceed?",
        options=[
            ApprovalOption(key="1", label="Yes"),
            ApprovalOption(key="2", label="No"),
        ],
    )

    approval = Approval.from_prompt(prompt)

    assert approval.model_dump() == {
        "question": "Do you want to proceed?",
        "options": [{"key": "1", "label": "Yes"}, {"key": "2", "label": "No"}],
        "cut": False,
    }


def test_a_cut_prompt_is_sent_as_cut() -> None:
    prompt = ApprovalPrompt(question="Bash", options=[], cut=True)
    assert Approval.from_prompt(prompt).cut is True


def approval_dialog(*body: str) -> str:
    return "\n".join(["─" * 60, *body, " ❯ 1. Yes", "   2. No"])


def test_an_approval_with_more_lines_than_it_keeps_is_cut() -> None:
    lines = [f" line {n}" for n in range(8)]
    approval = read_approval(approval_dialog(*lines))
    assert approval.cut is True
    assert approval.question == "\n".join(line.strip() for line in lines[-6:])


def test_an_approval_whose_rule_scrolled_off_is_cut() -> None:
    # A dialog taller than the screen: its rule is gone and more lines than it keeps show.
    lines = [f" line {n}" for n in range(8)]
    approval = read_approval("\n".join([*lines, " ❯ 1. Yes", "   2. No"]))
    assert [option.label for option in approval.options] == ["Yes", "No"]
    assert approval.cut is True


def test_an_approval_of_six_lines_up_to_its_rule_is_not_cut() -> None:
    lines = [f" line {n}" for n in range(6)]
    assert read_approval(approval_dialog(*lines)).cut is False


def test_an_approval_over_its_characters_is_cut() -> None:
    approval = read_approval(approval_dialog(*[" " + "x" * 300] * 3))
    assert approval.cut is True
    assert len(approval.question) == 600


def test_a_screen_without_options_is_not_marked_cut() -> None:
    lines = [f"line {n}" for n in range(30)]
    assert read_approval("\n\n".join(lines)).cut is False


def test_a_short_approval_is_not_cut() -> None:
    approval = read_approval(approval_dialog(" Bash command", " make"))
    assert approval.cut is False


def test_a_reply_ending_in_a_question_asks_it():
    assert (
        question_of("Done with the first part.\n\nWhich one do you want?")
        == "Which one do you want?"
    )


def test_a_reply_ending_in_a_statement_asks_nothing():
    assert question_of("Which one?\n\nI picked the first.") is None


def test_a_question_mark_inside_a_url_is_no_question():
    assert question_of("See https://example.com/?q=1 for more") is None


def test_a_long_closing_paragraph_is_cut_to_its_last_question():
    reply = (
        "Intro.\n\n"
        + "It builds fine and the tests pass. " * 12
        + "Which one first? Or shall I stop?"
    )
    assert question_of(reply) == "Or shall I stop?"


def test_a_list_item_question_loses_its_dash():
    assert question_of("Options:\n\n- Shall I go on?") == "Shall I go on?"


@pytest.mark.parametrize(
    ("line", "asked"),
    [
        ("**Deploy now?**", "Deploy now?"),
        ("__Should I deploy now?__", "Should I deploy now?"),
        ("_Proceed?_", "Proceed?"),
        ("* Shall I go on?", "Shall I go on?"),
        ("2. Shall I **really** go on?", "Shall I really go on?"),
        ("> Shall I go on?", "Shall I go on?"),
        ("## Next: shall I go on?", "Next: shall I go on?"),
        ("Rename snake_case_name to `a_b`?", "Rename snake_case_name to `a_b`?"),
        ("Is 2 * 3 * 4 right?", "Is 2 * 3 * 4 right?"),
    ],
)
def test_a_replys_question_loses_its_markdown(line: str, asked: str):
    assert question_of(f"Done.\n\n{line}") == asked


def test_an_empty_reply_asks_nothing():
    assert question_of("") is None


def test_the_dialog_starts_under_the_rule_above_the_options() -> None:
    text = dialog("⏺ earlier message\n" + screen("macos-bash-permission"))
    assert text.startswith(" Bash command")
    assert "earlier message" not in text
    assert text.splitlines()[-1].strip().startswith("Esc to cancel")


def test_the_dialog_of_a_screen_without_options_is_the_whole_screen() -> None:
    assert dialog("just text\nmore") == "just text\nmore"


# A turn's lines, for a finished agent that saved no reply (a denied approval ends it).


def test_the_last_turn_is_what_came_after_the_last_prompt() -> None:
    assert last_turn(screen("macos-denied"), 20) == (
        "⏺ Write(/tmp/noise346b.txt)\n"
        "  ⎿ \u00a0Rejected write to /tmp/noise346b.txt\n"
        "      1 hi"
    )


def test_the_last_turn_keeps_its_last_lines() -> None:
    assert last_turn(SNAPSHOT, 2) == "  PONG\n✻ Sautéed for 2s"


def test_no_last_turn_without_a_prompt_on_screen() -> None:
    assert last_turn("⏺ 1\n  2", 20) is None


def test_no_last_turn_when_nothing_follows_the_prompt() -> None:
    assert (
        last_turn("⏺ done\n❯ next one\n" + " " * 120 + "Update available", 20) is None
    )


def test_the_last_turn_leaves_out_a_wrapped_prompts_lines() -> None:
    snapshot = (
        "❯ Write a file with a long\n  prompt that wraps\n⏺ Write(x)\n  ⎿  Rejected"
    )
    assert last_turn(snapshot, 20) == "⏺ Write(x)\n  ⎿  Rejected"
