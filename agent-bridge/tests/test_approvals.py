from dataclasses import replace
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
HEADER = " ☐ Colour"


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
        cwd="/home/me/projects/webapp",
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
    screen = dialog(" WebFetch request", " https://example.com/a", " x")
    approval = approval_of(turn, screen)
    assert approval.question == 'WebFetch\n{"url":"https://example.com/a","prompt":"x"}'


def test_json_with_a_string_the_dialog_doesnt_show_is_left_to_the_screen() -> None:
    turn = Turn(
        "blocked",
        1.0,
        tool="Deploy",
        input={"name": "api", "target": "staging"},
    )
    screen = dialog(" Deploy", " api", " production")
    assert approval_of(turn, screen) == read_approval(screen)


def test_an_input_without_a_string_is_left_to_the_screen() -> None:
    turn = Turn("blocked", 1.0, tool="Wait", input={"n": 1})
    assert approval_of(turn, BASH) == read_approval(BASH)


def test_a_command_from_an_earlier_dialog_is_left_to_the_screen() -> None:
    assert approval_of(bash("ls -la"), BASH) == read_approval(BASH)


def wrapped(text: str) -> list[str]:
    return [text[i : i + 80] for i in range(0, len(text), 80)]


def test_a_long_command_arrives_whole() -> None:
    command = "echo " + "x" * 880 + " && rm -rf ~/work"
    approval = approval_of(bash(command), command_dialog(*wrapped(command)))
    assert approval.question == f"Bash\n{command}"
    assert approval.cut is False


def test_a_command_of_the_limit_arrives_whole() -> None:
    command = "echo " + "abcdefghi " * 399 + "abcde"  # 4000 characters
    approval = approval_of(bash(command), command_dialog(*wrapped(command)))
    assert approval.question == f"Bash\n{command}"
    assert approval.cut is False


def test_a_command_over_the_limit_is_the_screens_approval_marked_cut() -> None:
    command = "echo " + "abcdefghi " * 499 + "abcde"  # 5000 characters
    screen = command_dialog(*wrapped(command))
    assert approval_of(bash(command), screen) == replace(
        read_approval(screen), cut=True
    )


def test_json_over_the_limit_is_the_screens_approval_marked_cut() -> None:
    value = "abcdefghi " * 410  # 4100 characters
    turn = Turn("blocked", 1.0, tool="Deploy", input={"note": value})
    screen = dialog(" Deploy", *(f" {line}" for line in wrapped(value)))
    assert approval_of(turn, screen) == replace(read_approval(screen), cut=True)


def test_a_blocked_turn_without_options_on_screen_is_left_to_the_screen() -> None:
    screen = "\n".join([RULE, " Bash command", " date"])
    assert approval_of(bash("date"), screen) == read_approval(screen)


def test_a_picker_asks_its_question_with_the_screens_options() -> None:
    approval = approval_of(asking(colour()), PICKER)
    assert approval.question == QUESTION
    assert [option.key for option in approval.options] == ["1", "2", "3", "4"]
    assert approval.options == read_approval(PICKER).options


def test_a_picker_whose_options_cant_be_read_numbers_the_files_labels() -> None:
    approval = approval_of(asking(colour()), f"{HEADER}\n{QUESTION}\nRed\nBlue")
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
    screen = f"{HEADER}\n{QUESTION}"
    turn = asking(colour([{"description": "x"}]))
    assert approval_of(turn, screen) == read_approval(screen)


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
        cwd="/home/me/projects/webapp",
    )
    approval = approval_of(turn, dialog(" Edit notebook", f" {path}"))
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


def edit(path: str, cwd: str | None = "/r") -> Turn:
    return Turn("blocked", 1.0, tool="Edit", input={"file_path": path}, cwd=cwd)


def test_a_path_over_the_limit_is_the_screens_approval_marked_cut() -> None:
    path = "/r/" + "a" * 4000 + ".py"
    screen = dialog(" Edit file", f" {path}")
    assert approval_of(edit(path), screen) == replace(read_approval(screen), cut=True)


def test_a_path_is_shown_whole_or_relative_to_the_agents_folder() -> None:
    for shown in (" /r/src/app.py", " src/app.py"):
        approval = approval_of(edit("/r/src/app.py"), dialog(" Edit file", shown))
        assert approval.question == "Edit\n/r/src/app.py"
    windows = edit("C:\\r\\src\\app.py", cwd="C:\\r\\")
    approval = approval_of(windows, dialog(" Edit file", " src\\app.py"))
    assert approval.question == "Edit\nC:\\r\\src\\app.py"


@pytest.mark.parametrize(
    "screen",
    [
        # Only the file's name, or the end of its path, may be another folder's file.
        dialog(" Edit file", " app.py"),
        dialog(" Edit file", " r/src/app.py"),
        # The dialog on screen edits /r/tests/app.py; its diff has a line `app.py`.
        dialog(" Edit file", " tests/app.py", " 1 - app.py", " app.py"),
    ],
)
def test_another_folders_file_of_the_same_name_is_not_named(screen: str) -> None:
    assert approval_of(edit("/r/src/app.py"), screen) == read_approval(screen)


def test_a_relative_path_without_the_agents_folder_is_left_to_the_screen() -> None:
    # A turn saved by an earlier hook has no folder: only the whole path names the file.
    screen = dialog(" Edit file", " src/app.py")
    assert approval_of(edit("/r/src/app.py", cwd=None), screen) == read_approval(screen)
    approval = approval_of(
        edit("/r/src/app.py", cwd=None), dialog(" Edit file", " /r/src/app.py")
    )
    assert approval.question == "Edit\n/r/src/app.py"


def test_a_path_outside_the_agents_folder_is_matched_only_whole() -> None:
    # /rx/app.py is not inside /r, though its text starts with it.
    screen = dialog(" Edit file", " x/app.py")
    assert approval_of(edit("/rx/app.py"), screen) == read_approval(screen)


def test_a_file_name_that_only_ends_another_name_is_left_to_the_screen() -> None:
    turn = Turn("blocked", 1.0, tool="Edit", input={"file_path": "/r/src/app.py"})
    screen = dialog(" Edit file", " myapp.py")
    assert approval_of(turn, screen) == read_approval(screen)


def test_a_picker_whose_labels_are_not_on_screen_is_left_to_the_screen() -> None:
    screen = f"{HEADER}\n{QUESTION}\nRed"
    assert approval_of(asking(colour()), screen) == read_approval(screen)


def test_a_picker_whose_labels_are_only_above_the_question_is_left_to_the_screen() -> (
    None
):
    screen = f"{HEADER}\nRed\nBlue\n{QUESTION}"
    assert approval_of(asking(colour()), screen) == read_approval(screen)


def test_a_picker_with_an_empty_label_is_left_to_the_screen() -> None:
    screen = f"{HEADER}\n{QUESTION}\nRed\nBlue"
    turn = asking(colour([{"label": ""}, {"label": "Blue"}]))
    assert approval_of(turn, screen) == read_approval(screen)


def test_a_command_line_ending_in_the_files_path_is_left_to_the_screen() -> None:
    turn = Turn("blocked", 1.0, tool="Edit", input={"file_path": "/r/src/app.py"})
    screen = command_dialog(" rm src/app.py")
    assert approval_of(turn, screen) == read_approval(screen)


def described(header: str, *command: str) -> str:
    dots = "╌" * 60
    return dialog(f" {header}", " some description", dots, *command, dots)


def test_a_file_path_on_a_bash_dialogs_line_is_left_to_the_screen() -> None:
    turn = Turn("blocked", 1.0, tool="Edit", input={"file_path": "/r/src/app.py"})
    screen = described("Bash command", " rm -rf \\", "   src/app.py")
    assert approval_of(turn, screen) == read_approval(screen)


def test_a_url_on_a_bash_dialogs_line_is_left_to_the_screen() -> None:
    turn = Turn("blocked", 1.0, tool="WebFetch", input={"url": "https://example.com/a"})
    screen = described("Bash command", " curl -X DELETE \\", "   https://example.com/a")
    assert approval_of(turn, screen) == read_approval(screen)


def test_a_powershell_command_with_more_lines_in_its_block_is_left_to_the_screen() -> (
    None
):
    turn = Turn("blocked", 1.0, tool="PowerShell", input={"command": "git status"})
    screen = described(
        "PowerShell command", " git status", " Remove-Item -Recurse -Force C:\\work"
    )
    assert approval_of(turn, screen) == read_approval(screen)


def test_a_powershell_command_is_shown_as_the_command_not_json() -> None:
    screen = (Path(__file__).parent / "screens" / "windows-permission.txt").read_text(
        encoding="utf-8"
    )
    command = "curl.exe -sI https://example.com"
    turn = Turn("blocked", 1.0, tool="PowerShell", input={"command": command})
    assert approval_of(turn, screen).question == f"PowerShell\n{command}"


def test_a_command_block_split_by_a_dashed_line_is_left_to_the_screen() -> None:
    screen = described(
        "Bash command", " git status", " ----------", " git push --force origin main"
    )
    assert approval_of(bash("git status"), screen) == read_approval(screen)


def test_a_command_the_dialog_shows_with_a_space_inside_a_word_is_left_to_the_screen() -> (
    None
):
    screen = described("Bash command", " rm -rf / tmp/build")
    assert approval_of(bash("rm -rf /tmp/build"), screen) == read_approval(screen)


def test_a_command_wrapped_mid_word_or_at_a_space_is_the_one_shown() -> None:
    command = "git commit -m 'a long message' --amend"
    for lines in (
        (" git commit -m 'a long mes", " sage' --amend"),
        (" git commit -m 'a long", " message' --amend"),
        (" git commit -m 'a long ", " message' --amend"),
    ):
        approval = approval_of(bash(command), described("Bash command", *lines))
        assert approval.question == f"Bash\n{command}", lines


def test_a_dialog_with_a_third_rule_is_left_to_the_screen() -> None:
    dots = "╌" * 60
    screen = dialog(" Bash command", dots, " date", dots, " note", dots)
    assert approval_of(bash("date"), screen) == read_approval(screen)


def test_labels_under_other_numbers_leave_the_picker_to_the_screen() -> None:
    screen = f"{HEADER}\n{QUESTION}\n  2. Red\n  3. Green\n  4. Blue"
    assert approval_of(asking(colour()), screen) == read_approval(screen)


def test_labels_that_only_end_other_lines_leave_the_picker_to_the_screen() -> None:
    turn = asking(colour([{"label": "Ok"}, {"label": "No"}]))
    screen = f"{HEADER}\n{QUESTION}\n 7. Not Ok\n 8. Say No"
    assert approval_of(turn, screen) == read_approval(screen)


def test_a_picker_question_inside_a_bash_dialog_is_left_to_the_screen() -> None:
    screen = described("Bash command", " cat <<EOF > q.txt", f" {QUESTION}", " EOF")
    assert approval_of(asking(colour()), screen) == read_approval(screen)


def test_a_question_without_a_header_is_left_to_the_screen() -> None:
    question = colour()
    del question["header"]
    assert approval_of(asking(question), PICKER) == read_approval(PICKER)


def test_a_header_that_is_not_the_dialogs_first_line_is_left_to_the_screen() -> None:
    question = colour()
    question["header"] = "Size"
    assert approval_of(asking(question), PICKER) == read_approval(PICKER)


def test_labels_in_a_transcript_list_leave_the_picker_to_the_screen() -> None:
    screen = "\n".join(
        [
            HEADER,
            f"  {QUESTION}",
            "  - Red",
            "  - Blue",
            RULE,
            " Some dialog",
            " Press Enter",
        ]
    )
    assert approval_of(asking(colour()), screen) == read_approval(screen)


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


@pytest.mark.parametrize("header", [" Create file", " Overwrite file"])
def test_a_write_approval_names_the_path_under_claude_codes_headers(
    header: str,
) -> None:
    turn = Turn(
        "blocked", 1.0, tool="Write", input={"file_path": "/r/sub/notes.txt"}, cwd="/r"
    )
    approval = approval_of(turn, dialog(header, " sub/notes.txt", " 1 hello"))
    assert approval.question == "Write\n/r/sub/notes.txt"


@pytest.mark.parametrize(
    ("tool", "header"),
    [
        ("Write", " Edit file"),
        ("Edit", " Create file"),
        ("Edit", " Edit notebook"),
        ("NotebookEdit", " Edit file"),
        ("Write", " Write"),
    ],
)
def test_a_file_tools_saved_turn_under_another_tools_header_is_left_to_the_screen(
    tool: str, header: str
) -> None:
    turn = Turn(
        "blocked", 1.0, tool=tool, input={"file_path": "/r/src/app.py"}, cwd="/r"
    )
    screen = dialog(header, " src/app.py")
    assert approval_of(turn, screen) == read_approval(screen)
