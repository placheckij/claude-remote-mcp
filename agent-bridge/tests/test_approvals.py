from pathlib import Path

import pytest

from agent_bridge.agents.approvals import approval_of
from agent_bridge.screen import Option, read_approval
from agent_bridge.turns.reader import Turn

BASH = (Path(__file__).parent / "screens" / "macos-bash-permission.txt").read_text(
    encoding="utf-8"
)
PICKER = (Path(__file__).parent / "screens" / "macos-picker-colour.txt").read_text(
    encoding="utf-8"
)
QUESTION = "Which colour should the button be?"
RULE = "─" * 60


def dialog(*body: str) -> str:
    return "\n".join([RULE, *body, " Do you want to proceed?", " ❯ 1. Yes", "   2. No"])


def command_dialog(*command: str) -> str:
    """A dialog showing a command between its two dotted rules, as Claude Code does."""
    dots = "╌" * 60
    return dialog(" Bash command", dots, *command, dots)


def bash(command: str) -> Turn:
    return Turn("blocked", 1.0, tool="Bash", input={"command": command})


def asking(*questions: object) -> Turn:
    return Turn("asking", 1.0, questions=list(questions))


def colour(options: object = None) -> dict[str, object]:
    return {
        "question": QUESTION,
        "header": "Colour",
        "options": options
        or [
            {"label": "Red", "description": "Warm and loud"},
            {"label": "Blue", "description": "Calm and plain"},
        ],
        "multiSelect": False,
    }


def test_a_bash_approval_names_the_tool_and_command_with_the_screens_options() -> None:
    approval = approval_of(bash("date"), BASH)
    assert approval.question == "Bash\ndate"
    assert approval.options == [Option("1", "Yes"), Option("2", "No")]


def test_a_file_approval_names_the_path_when_the_screen_shows_the_files_name() -> None:
    turn = Turn(
        "blocked",
        1.0,
        tool="Edit",
        input={"file_path": "/home/me/projects/webapp/src/app.py", "old_string": "a"},
    )
    approval = approval_of(turn, dialog(" Edit file", " src/app.py"))
    assert approval.question == "Edit\n/home/me/projects/webapp/src/app.py"


def test_another_tools_approval_is_its_input_as_compact_json() -> None:
    turn = Turn(
        "blocked",
        1.0,
        tool="WebFetch",
        input={"url": "https://example.com/a", "prompt": "x"},
    )
    approval = approval_of(turn, dialog(" Fetch", " https://example.com/a"))
    assert approval.question == 'WebFetch\n{"url":"https://example.com/a","prompt":"x"}'


def test_an_input_without_a_string_is_left_to_the_screen() -> None:
    turn = Turn("blocked", 1.0, tool="Wait", input={"n": 1})
    assert approval_of(turn, BASH) == read_approval(BASH)


def test_a_command_from_an_earlier_dialog_is_left_to_the_screen() -> None:
    assert approval_of(bash("ls -la"), BASH) == read_approval(BASH)


def test_a_long_command_wrapped_on_screen_is_still_the_one_shown() -> None:
    command = "echo " + "abcdefghi " * 499 + "abcde"  # 5000 characters
    wrapped = [command[i : i + 80] for i in range(0, len(command), 80)]
    approval = approval_of(bash(command), command_dialog(*wrapped))
    assert approval.question.startswith("Bash\n")
    assert approval.question == f"Bash\n{command[:600]}… (4400 more characters)"


def test_a_blocked_turn_without_options_on_screen_is_left_to_the_screen() -> None:
    screen = "\n".join([RULE, " Bash command", " date"])
    assert approval_of(bash("date"), screen) == read_approval(screen)


def test_a_picker_asks_its_question_with_the_screens_options() -> None:
    approval = approval_of(asking(colour()), PICKER)
    assert approval.question == QUESTION
    assert [option.key for option in approval.options] == ["1", "2", "3", "4"]
    assert approval.options == read_approval(PICKER).options


def test_a_picker_whose_options_cant_be_read_numbers_the_files_labels() -> None:
    approval = approval_of(asking(colour()), f"{RULE}\n{QUESTION}\nRed\nBlue")
    assert approval.question == QUESTION
    assert approval.options == [Option("1", "Red"), Option("2", "Blue")]


def test_a_picker_with_two_questions_is_left_to_the_screen() -> None:
    assert approval_of(asking(colour(), colour()), PICKER) == read_approval(PICKER)


@pytest.mark.parametrize(
    "turn",
    [
        None,
        Turn("working", 1.0),
        Turn("ended", 1.0, reply="Bash date"),
        Turn("blocked", 1.0),
        Turn("blocked", 1.0, tool="Bash", input={"command": ""}),
        Turn("blocked", 1.0, tool="Bash", input={"command": 3}),
        Turn("asking", 1.0),
        Turn("asking", 1.0, questions=["x"]),
        Turn("asking", 1.0, questions=[{"question": 1}]),
    ],
)
def test_a_turn_that_says_nothing_usable_is_left_to_the_screen(
    turn: Turn | None,
) -> None:
    assert approval_of(turn, BASH) == read_approval(BASH)


def test_an_option_without_a_label_leaves_the_picker_to_the_screen() -> None:
    screen = f"{RULE}\n{QUESTION}"
    turn = asking(colour([{"description": "x"}]))
    assert approval_of(turn, screen) == read_approval(screen)


def test_a_command_of_the_limit_is_not_marked_as_cut() -> None:
    command = "echo " + "a" * 595
    approval = approval_of(bash(command), command_dialog(command))
    assert approval.question == f"Bash\n{command}"


def test_a_command_shown_only_above_the_dialog_is_left_to_the_screen() -> None:
    screen = "\n".join(["⏺ I ran: ls -la", BASH])
    assert approval_of(bash("ls -la"), screen) == read_approval(screen)


def test_a_notebook_path_is_used_when_the_file_path_is_not_a_string() -> None:
    path = "/home/me/projects/webapp/nb.ipynb"
    turn = Turn(
        "blocked",
        1.0,
        tool="NotebookEdit",
        input={"file_path": 5, "notebook_path": path},
    )
    approval = approval_of(turn, dialog(" Edit notebook", " nb.ipynb"))
    assert approval.question == f"NotebookEdit\n{path}"


def test_a_path_whose_file_name_is_not_in_the_dialog_is_left_to_the_screen() -> None:
    turn = Turn("blocked", 1.0, tool="Edit", input={"file_path": "/home/me/old.py"})
    screen = dialog(" Edit file", " src/app.py")
    assert approval_of(turn, screen) == read_approval(screen)


def test_json_whose_first_string_is_not_in_the_dialog_is_left_to_the_screen() -> None:
    turn = Turn("blocked", 1.0, tool="WebFetch", input={"url": "https://old.example"})
    screen = dialog(" Fetch", " https://example.com/a")
    assert approval_of(turn, screen) == read_approval(screen)


def test_a_picker_question_that_is_not_on_screen_is_left_to_the_screen() -> None:
    screen = dialog(" Another question?")
    assert approval_of(asking(colour()), screen) == read_approval(screen)


def test_a_command_inside_a_longer_word_on_screen_is_left_to_the_screen() -> None:
    screen = command_dialog(" rm -rf tools")
    assert approval_of(bash("ls"), screen) == read_approval(screen)


def test_a_command_that_is_part_of_a_longer_one_is_left_to_the_screen() -> None:
    screen = command_dialog(" npm run update")
    assert approval_of(bash("date"), screen) == read_approval(screen)


def test_a_command_the_dialog_shows_with_more_is_left_to_the_screen() -> None:
    screen = command_dialog(" git push origin main --force")
    assert approval_of(bash("git push origin main"), screen) == read_approval(screen)


def test_two_commands_with_one_long_start_are_told_apart() -> None:
    start = "cd /home/me/projects/acme/webapp-backend && "
    screen = command_dialog(f" {start}rm -rf .git")
    assert approval_of(bash(f"{start}git log -5"), screen) == read_approval(screen)


def test_a_file_tools_dialog_for_a_bash_command_is_left_to_the_screen() -> None:
    turn = Turn("blocked", 1.0, tool="Edit", input={"file_path": "/r/src/app.py"})
    screen = command_dialog(" python myapp.py --reset-db")
    assert approval_of(turn, screen) == read_approval(screen)


def test_a_stale_picker_over_a_screen_without_options_is_left_to_the_screen() -> None:
    screen = "\n".join(
        [
            f"⎿ · {QUESTION} → Red",
            RULE,
            " Bash command",
            " date",
            " Do you want to proceed?",
        ]
    )
    assert approval_of(asking(colour()), screen) == read_approval(screen)


def test_a_multi_line_command_shown_over_two_lines_is_the_one_shown() -> None:
    screen = command_dialog(" echo a", " echo b")
    approval = approval_of(bash("echo a\necho b"), screen)
    assert approval.question == "Bash\necho a\necho b"


def test_a_path_is_shown_by_its_relative_path_or_its_bare_name() -> None:
    turn = Turn("blocked", 1.0, tool="Edit", input={"file_path": "/r/src/app.py"})
    for shown in (" /r/src/app.py", " r/src/app.py", " src/app.py", " app.py"):
        approval = approval_of(turn, dialog(" Edit file", shown))
        assert approval.question == "Edit\n/r/src/app.py"
    windows = Turn(
        "blocked", 1.0, tool="Edit", input={"file_path": "C:\\r\\src\\app.py"}
    )
    approval = approval_of(windows, dialog(" Edit file", " src\\app.py"))
    assert approval.question == "Edit\nC:\\r\\src\\app.py"


def test_a_file_name_that_only_ends_another_name_is_left_to_the_screen() -> None:
    turn = Turn("blocked", 1.0, tool="Edit", input={"file_path": "/r/src/app.py"})
    screen = dialog(" Edit file", " myapp.py")
    assert approval_of(turn, screen) == read_approval(screen)


def test_a_picker_whose_labels_are_not_on_screen_is_left_to_the_screen() -> None:
    screen = f"{RULE}\n{QUESTION}\nRed"
    assert approval_of(asking(colour()), screen) == read_approval(screen)


def test_a_picker_whose_labels_are_only_above_the_question_is_left_to_the_screen() -> (
    None
):
    screen = f"Red\nBlue\n{RULE}\n{QUESTION}"
    assert approval_of(asking(colour()), screen) == read_approval(screen)


def test_a_picker_with_an_empty_label_is_left_to_the_screen() -> None:
    screen = f"{RULE}\n{QUESTION}\nRed\nBlue"
    turn = asking(colour([{"label": ""}, {"label": "Blue"}]))
    assert approval_of(turn, screen) == read_approval(screen)


def test_a_command_line_ending_in_the_files_path_is_left_to_the_screen() -> None:
    turn = Turn("blocked", 1.0, tool="Edit", input={"file_path": "/r/src/app.py"})
    screen = command_dialog(" rm src/app.py")
    assert approval_of(turn, screen) == read_approval(screen)


def test_another_folders_file_of_the_same_name_is_left_to_the_screen() -> None:
    turn = Turn("blocked", 1.0, tool="Edit", input={"file_path": "/r/src/app.py"})
    screen = dialog(" Edit file", " other/app.py")
    assert approval_of(turn, screen) == read_approval(screen)


def test_a_command_block_with_more_lines_is_another_command() -> None:
    screen = command_dialog(" git status", " rm -rf x")
    assert approval_of(bash("git status"), screen) == read_approval(screen)


def test_a_command_with_no_rule_below_or_above_it_is_left_to_the_screen() -> None:
    dots = "╌" * 60
    for screen in (
        dialog(" Bash command", dots, " date"),
        dialog(" Bash command", " date", dots),
        dialog(" Bash command", " date"),
    ):
        assert approval_of(bash("date"), screen) == read_approval(screen)
