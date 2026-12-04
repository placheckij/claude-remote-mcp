"""The herdr start-and-poll macOS and Windows setup share."""

import ast
from pathlib import Path

from agent_bridge.install.herdr_start import HERDR_LOOKS, start_and_wait

SRC = Path(__file__).parents[1] / "src" / "agent_bridge"


class Host:
    """Records each sleep and look; herdr's server answers from the `answers`-th look on."""

    def __init__(self, answers: int | None = None) -> None:
        self.answers = answers
        self.calls: list[tuple[str, object]] = []

    def sleep(self, seconds: float) -> None:
        self.calls.append(("sleep", seconds))

    def herdr_running(self, herdr: str) -> bool:
        self.calls.append(("look", herdr))
        looks = sum(1 for call in self.calls if call[0] == "look")
        return self.answers is not None and looks >= self.answers


def test_a_running_server_is_left_alone(tmp_path: Path, capsys) -> None:
    host = Host()

    note = start_and_wait(host, "herdr", True, tmp_path / "herdr.log")

    assert note is None
    assert host.calls == []
    assert capsys.readouterr().out == (
        "herdr's server already runs; it is left as it is.\n"
    )


def test_the_server_answering_on_a_later_look_is_ok(tmp_path: Path, capsys) -> None:
    host = Host(answers=3)

    note = start_and_wait(host, "herdr", False, tmp_path / "herdr.log")

    assert note is None
    assert host.calls == [("sleep", 0.5), ("look", "herdr")] * 3
    captured = capsys.readouterr()
    assert captured.out == "Starting herdr's server\nok\n"
    assert captured.err == ""


def test_a_server_that_never_answers_gives_the_warning_and_the_note(
    tmp_path: Path, capsys
) -> None:
    host = Host()
    log = tmp_path / "herdr.log"

    note = start_and_wait(host, "herdr", False, log)

    assert note == (
        "herdr's server didn't start (see above), so agents can't start until you open herdr."
    )
    assert host.calls == [("sleep", 0.5), ("look", "herdr")] * HERDR_LOOKS
    assert HERDR_LOOKS == 40
    captured = capsys.readouterr()
    assert captured.out == "Starting herdr's server\n"
    assert captured.err == f"warning: herdr's server didn't start; see {log}\n"


def test_herdr_looks_is_defined_once() -> None:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            targets = (
                node.targets
                if isinstance(node, ast.Assign)
                else [node.target]
                if isinstance(node, ast.AnnAssign)
                else []
            )
            found += [
                path.relative_to(SRC).as_posix()
                for target in targets
                if isinstance(target, ast.Name) and target.id == "HERDR_LOOKS"
            ]

    assert found == ["install/herdr_start.py"]
