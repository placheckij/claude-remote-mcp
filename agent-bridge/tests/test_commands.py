"""The command line's parts: which module runs each command, the exit codes, check's lines
as setup reads them back, and where the files are looked up."""

import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_bridge import cli
from agent_bridge.check_lines import (
    GATEWAY_AT,
    HAS_THIS_HOST,
    SERVICE_ANSWERS,
    CheckLine,
    Mark,
    start,
)
from agent_bridge.cli import check, enrollment, platforms, serve, services
from agent_bridge.cli.commands import build_parser
from agent_bridge.infra.exit_codes import ExitCode
from agent_bridge.infra.paths import Paths
from agent_bridge.state import StateError


def no_home() -> Path:
    raise RuntimeError("Could not determine home directory.")


@pytest.mark.parametrize(
    ("argv", "handler"),
    [
        (["serve"], serve.serve),
        (["enroll", "crm1@host:1#secret"], enrollment.enroll),
        (["rename", "linux-box"], enrollment.rename),
        (["unenroll"], enrollment.unenroll),
        (["check"], check.check),
        (["setup"], platforms.setup),
        (["upgrade"], platforms.upgrade),
        (["uninstall"], platforms.uninstall),
        (["save-agents"], services.save_agents),
        (["start-herdr"], services.start_herdr),
    ],
)
def test_each_command_runs_its_registered_handler(argv: list[str], handler) -> None:
    assert build_parser().parse_args(argv).handler is handler


def test_exit_codes_keep_their_numbers() -> None:
    assert [(code.name, code.value) for code in ExitCode] == [
        ("OK", 0),
        ("FAILED", 1),
        ("INVALID", 2),
        ("NAME_TAKEN", 3),
        ("UNREACHABLE", 4),
        ("SAVE_FAILED", 5),
    ]
    assert f"{ExitCode.FAILED}" == "1"


def test_install_imports_no_cli() -> None:
    code = (
        "import sys\n"
        "import agent_bridge.install.flow, agent_bridge.install.macos\n"
        "import agent_bridge.install.linux, agent_bridge.install.windows\n"
        "import agent_bridge.install.upgrade\n"
        "found = [m for m in sys.modules if m.startswith('agent_bridge.cli')]\n"
        "assert not found, found\n"
    )

    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_setup_and_the_commands_share_one_refused() -> None:
    from agent_bridge.infra import exit_codes
    from agent_bridge.install import common

    assert common.Refused is exit_codes.Refused


def test_check_lines_read_as_before() -> None:
    assert CheckLine(Mark.OK, "herdr 0.5 runs").text == "ok    herdr 0.5 runs"
    assert (
        CheckLine(Mark.OK, "herdr's server 0.4 runs", "herdr is 0.5").text
        == "ok    herdr's server 0.4 runs (herdr is 0.5)"
    )
    assert (
        CheckLine(Mark.FAIL, "herdr's server runs", "start herdr").text
        == "FAIL  herdr's server runs (start herdr)"
    )
    assert (
        CheckLine(Mark.NOTE, "not enrolled with a gateway").text
        == "--    not enrolled with a gateway"
    )


def test_setup_finds_what_check_prints() -> None:
    answers = CheckLine(
        Mark.FAIL, f"{SERVICE_ANSWERS} at http://192.168.1.20:8765", "ConnectError"
    )
    lost = CheckLine(
        Mark.FAIL,
        f"{GATEWAY_AT} http://192.168.1.10:8766 {HAS_THIS_HOST}",
        "no answer",
    )
    kept = CheckLine(
        Mark.OK, f"{GATEWAY_AT} http://192.168.1.10:8766 {HAS_THIS_HOST} as mac"
    )

    assert answers.text.startswith(start(Mark.FAIL, SERVICE_ANSWERS))
    assert lost.text.startswith(start(Mark.FAIL, GATEWAY_AT))
    assert kept.text.startswith(start(Mark.OK, GATEWAY_AT))
    assert lost.text.split(f"{HAS_THIS_HOST} (", 1)[-1] == "no answer)"


def test_a_report_keeps_the_lines_printed_before_an_error(capsys) -> None:
    def lines() -> Iterator[CheckLine]:
        yield CheckLine(Mark.OK, "settings in /o/env")
        raise StateError("Can't write /o/state.json.")

    with pytest.raises(StateError, match="Can't write"):
        check.print_report(lines())

    assert capsys.readouterr().out == "ok    settings in /o/env\n"


def test_paths_look_up_home_only_when_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", staticmethod(no_home))

    paths = Paths.from_environment({"AGENT_BRIDGE_ENV_FILE": "/o/env"})

    assert paths.env_file == Path("/o/env")
    with pytest.raises(RuntimeError, match="home directory"):
        _ = paths.state_file


def test_paths_show_no_setting() -> None:
    paths = Paths.from_environment(
        {"AGENT_BRIDGE_TOKEN": "s3cret-value", "AGENT_BRIDGE_ENV_FILE": "/o/env"}
    )

    assert "s3cret-value" not in repr(paths)
    assert hash(paths) == hash(Paths.from_environment({}))


def test_a_format_check_reads_no_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", staticmethod(no_home))
    for name in (
        "AGENT_BRIDGE_ENV_FILE",
        "AGENT_BRIDGE_STATE_FILE",
        "HERDR_CONFIG_PATH",
    ):
        monkeypatch.delenv(name, raising=False)

    assert cli.main(["check", "--token-format", "a" * 64]) == 0
