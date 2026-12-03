from pathlib import PurePosixPath, PureWindowsPath

import pytest

from agent_bridge.names import is_project_name, project_of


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
