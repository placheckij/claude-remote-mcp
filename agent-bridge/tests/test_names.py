from pathlib import PurePosixPath, PureWindowsPath

import pytest

from agent_bridge.names import display_name, is_project_name, project_of


@pytest.mark.parametrize(
    ("cwd", "roots", "project"),
    [
        ("/home/me/projects/webapp/api", ("/home/me/projects",), "webapp/api"),
        ("/home/me/projects/webapp", ("/home/me/projects",), "webapp"),
        ("/home/me/projects", ("/home/me/projects",), None),
        ("/home/me/projects-old/x", ("/home/me/projects",), None),
        (
            "/home/me/projects/work/billing",
            ("/home/me/projects", "/home/me/projects/work"),
            "billing",
        ),
        (
            "/home/me/projects/work",
            ("/home/me/projects", "/home/me/projects/work"),
            None,
        ),
        (None, ("/home/me/projects",), None),
    ],
)
def test_projects_of_posix_folders(
    cwd: str | None, roots: tuple[str, ...], project: str | None
) -> None:
    # The closest root counts, so a root inside another names its own projects.
    assert project_of(cwd, [PurePosixPath(root) for root in roots]) == project


@pytest.mark.parametrize(
    ("cwd", "project"),
    [
        # Joined with "/" on every platform: it is a name to read out, not a path.
        ("C:\\Users\\me\\projects\\webapp\\api", "webapp/api"),
        ("c:\\users\\ME\\Projects\\webapp", "webapp"),
        ("C:\\Users\\me\\projects", None),
        ("D:\\projects\\webapp", None),
        ("C:\\Users\\me\\projects-old\\webapp", None),
    ],
)
def test_projects_of_windows_folders(cwd: str, project: str | None) -> None:
    assert project_of(cwd, [PureWindowsPath("C:\\Users\\me\\projects")]) == project


@pytest.mark.parametrize(
    ("name", "valid"),
    [
        ("webapp", True),
        ("my-app.v2", True),
        ("łódź", True),
        ("..", False),
        (".", False),
        ("", False),
        (" ", False),
        ("a/b", False),
        ("a\\b", False),
        ("~", False),
        ("C:x", False),
        ("x..y", False),
        ("a\0b", False),
    ],
)
def test_project_names_are_one_folder_on_any_platform(name: str, valid: bool) -> None:
    # Separators and drive letters of both kinds are refused, whatever the bridge runs on.
    assert is_project_name(name) is valid


@pytest.mark.parametrize(
    ("spoken", "shown"),
    [
        ("N|Stick/with:me|w7r:p1", "N|Stick/with:me|w7r:p1"),
        ("  Webapp\n fix!\t", "Webapp fix!"),
        ("a\x1b[2Jb\x00c", "a [2Jb c"),
        ("--name x", "name x"),
        ("- -", ""),
        ("Łódź\u2028api", "Łódź api"),
    ],
)
def test_display_names_keep_case_and_punctuation_on_one_line(
    spoken: str, shown: str
) -> None:
    assert display_name(spoken) == shown
