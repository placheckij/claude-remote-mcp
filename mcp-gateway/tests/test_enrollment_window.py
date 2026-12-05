"""The enrollment window (enrollment/window.py): its secret, its throttle, the gateway's id
and the string `mcp-gateway enroll` prints, without the LAN routes."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mcp_gateway.enrollment.window import (
    MAX_FAILURES,
    MAX_FAILURES_PER_ADDRESS,
    WINDOW_S,
    Enrollment,
    TooManyAttempts,
    WindowClosed,
    WrongSecret,
    enrollment_string,
)

ADDRESS = "192.168.1.20"


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def window(tmp_path: Path, clock: Clock) -> Enrollment:
    return Enrollment(tmp_path / "enrollment.json", clock=clock)


def test_takes_the_open_windows_secret_until_it_ends(
    window: Enrollment, clock: Clock
) -> None:
    secret, expires_at = window.open()

    window.check(secret, ADDRESS)
    window.check(secret, ADDRESS)
    assert expires_at == clock.now + WINDOW_S
    clock.now += WINDOW_S
    with pytest.raises(WindowClosed, match="sudo mcp-gateway enroll"):
        window.check(secret, ADDRESS)


def test_refuses_without_a_window(window: Enrollment) -> None:
    with pytest.raises(WindowClosed):
        window.check("0" * 24, ADDRESS)


def test_refuses_a_wrong_secret(window: Enrollment) -> None:
    window.open()

    with pytest.raises(WrongSecret):
        window.check("0" * 24, ADDRESS)


def test_limits_wrong_secrets_per_address(window: Enrollment) -> None:
    secret, _ = window.open()
    for _ in range(MAX_FAILURES_PER_ADDRESS):
        with pytest.raises(WrongSecret):
            window.check("0" * 24, ADDRESS)

    # Even the right one, from that address.
    with pytest.raises(TooManyAttempts):
        window.check(secret, ADDRESS)
    window.check(secret, "192.168.1.21")
    # A new window starts over.
    window.check(window.open()[0], ADDRESS)


def test_closes_after_too_many_wrong_secrets(window: Enrollment) -> None:
    secret, _ = window.open()
    for attempt in range(MAX_FAILURES):
        with pytest.raises(WrongSecret):
            window.check("0" * 24, f"192.168.1.{100 + attempt}")

    with pytest.raises(WindowClosed):
        window.check(secret, ADDRESS)


def test_keeps_the_gateway_id(tmp_path: Path) -> None:
    enrollment = Enrollment(tmp_path / "enrollment.json")
    gateway_id = enrollment.gateway_id()
    enrollment.open()
    enrollment.open()

    assert Enrollment(tmp_path / "enrollment.json").gateway_id() == gateway_id
    if os.name == "posix":
        assert oct((tmp_path / "enrollment.json").stat().st_mode & 0o777) == "0o600"


def test_an_unreadable_file_starts_over_once(tmp_path: Path) -> None:
    (tmp_path / "enrollment.json").write_text("{broken")
    enrollment = Enrollment(tmp_path / "enrollment.json")

    gateway_id = enrollment.gateway_id()

    assert enrollment.gateway_id() == gateway_id
    assert (
        json.loads((tmp_path / "enrollment.json").read_text())["secret_sha256"] is None
    )


@pytest.mark.parametrize(
    ("address", "string"),
    [
        ("192.168.1.10", "crm1@192.168.1.10:8766#s3cret"),
        ("fd00::5", "crm1@[fd00::5]:8766#s3cret"),
    ],
)
def test_the_enrollment_string(address: str, string: str) -> None:
    assert enrollment_string(address, 8766, "s3cret") == string


def test_the_cli_opens_a_window_without_the_web_stack() -> None:
    # `mcp-gateway enroll` and `bridges` run on every setup; they need no ASGI app.
    code = (
        "import sys, mcp_gateway.cli.commands; "
        "print([m for m in sys.modules if m.startswith(('starlette', 'mcp_gateway.lan'))])"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert loaded.stdout.strip() == "[]"
