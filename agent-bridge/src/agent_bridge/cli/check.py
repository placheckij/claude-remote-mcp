"""check: whether the service answers, is enrolled, and herdr's server runs."""

import asyncio
import os
import stat
from pathlib import Path

import httpx

from agent_bridge.cli.common import FAILED, OK, _Refused, _settings
from agent_bridge.gateway import (
    ENROLL_AGAIN,
    NOT_KNOWN,
    GatewayClient,
    GatewayError,
)
from agent_bridge.herdr import Herdr, HerdrError
from agent_bridge.herdr.models import ServerStatus
from agent_bridge.install.herdr_config import default_claude_config, has_claude_hook
from agent_bridge.state import HostStateStore, env_file, state_file


def _check() -> int:
    """One line per check of the installed service."""
    failed = False

    def report(ok: bool, label: str, reason: str = "") -> None:
        nonlocal failed
        failed |= not ok
        print(f"{'ok  ' if ok else 'FAIL'}  {label}{f' ({reason})' if reason else ''}")

    try:
        settings = _settings()
    except _Refused as error:
        report(False, "settings", str(error).replace("\n", " "))
        return FAILED
    report(True, f"settings in {env_file()}")
    for path in (env_file(), state_file()):
        if (problem := _exposed(path)) is not None:
            report(False, f"only you can read {path}", problem)
    herdr = Herdr(binary=settings.herdr_bin)
    try:
        version = asyncio.run(herdr.version())
        report(True, f"herdr {version} runs")
    except HerdrError as error:
        report(False, f"herdr runs ({settings.herdr_bin})", str(error))
    else:
        try:
            report(*_herdr_server(asyncio.run(herdr.server_status()), version))
        except HerdrError as error:
            report(False, "herdr's server runs", str(error))
    if settings.restore_agents and not has_claude_hook(default_claude_config()):
        # Only a note: agents started there by hand still come back, as their folder's latest
        # conversation, and setup leaves your own config to you.
        print("--    herdr's Claude hook isn't in the default Claude config")
    state = HostStateStore(state_file()).load()
    try:
        info = httpx.get(
            f"{settings.url}/info",
            headers={"Authorization": f"Bearer {settings.token}"},
            timeout=5,
        )
        info.raise_for_status()
        same = state is not None and info.json().get("bridge_id") == state.bridge_id
        report(
            same,
            f"agent-bridge answers at {settings.url}",
            "" if same else "with another state file",
        )
    except (httpx.HTTPError, ValueError) as error:
        report(False, f"agent-bridge answers at {settings.url}", type(error).__name__)
    if state is None or state.gateway is None:
        print("--    not enrolled with a gateway")
    else:
        try:
            name = asyncio.run(
                GatewayClient(state.gateway.url, settings.token).report_address(
                    state.bridge_id, settings.url
                )
            ).name
            report(True, f"the gateway at {state.gateway.url} has this host as {name}")
            HostStateStore(state_file()).rename(state.gateway, name)
        except GatewayError as error:
            hint = f" {ENROLL_AGAIN}" if error.code in NOT_KNOWN else ""
            report(
                False,
                f"the gateway at {state.gateway.url} has this host",
                f"{error}{hint}",
            )
    return FAILED if failed else OK


def _herdr_server(server: ServerStatus, version: str) -> tuple[bool, str, str]:
    """check's line for herdr's server. A server started before `herdr update` keeps its
    version until it restarts; herdr leaves one it still works with running, so that one is
    only noted, and fails when herdr says it must restart."""
    if not server.running:
        return False, "herdr's server runs", "start herdr"
    running = server.version
    if server.restart_needed:
        return (
            False,
            f"herdr's server works with herdr {version}",
            f"it's {running}; herdr says to restart it, which stops its agents",
        )
    if running != version:
        return (
            True,
            f"herdr's server {running} runs",
            f"herdr is {version}; restart the server when its agents can stop, to update it",
        )
    return True, f"herdr's server {running} runs", ""


def _exposed(path: Path) -> str | None:
    """Why others may read `path`, if they may; Windows' per-user folders are left alone."""
    if os.name != "posix" or not path.exists():
        return None
    mode = stat.S_IMODE(path.stat().st_mode)
    return f"mode {mode:o}; chmod 600 it" if mode & 0o077 else None
