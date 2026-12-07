"""check: whether the service answers, is enrolled, and herdr's server runs; or whether a
value has the format of a setting."""

import argparse
import asyncio
import os
import stat
from collections.abc import Iterable, Iterator
from pathlib import Path

import httpx

from agent_bridge.check_lines import (
    GATEWAY_AT,
    HAS_THIS_HOST,
    SERVICE_ANSWERS,
    CheckLine,
    Mark,
)
from agent_bridge.cli.common import Context, format_check, load_settings
from agent_bridge.gateway import (
    ENROLL_AGAIN,
    NOT_KNOWN,
    GatewayClient,
    GatewayError,
)
from agent_bridge.herdr import Herdr, HerdrError
from agent_bridge.herdr.models import ServerStatus
from agent_bridge.infra.exit_codes import ExitCode, Refused
from agent_bridge.infra.paths import Paths
from agent_bridge.install.herdr_config import has_claude_hook
from agent_bridge.settings import check_name_format, check_token_format
from agent_bridge.state import HostStateStore, StateError


def register(commands: argparse._SubParsersAction) -> None:
    check_command = commands.add_parser(
        "check", help="check the running service; or check a value's format"
    )
    formats = check_command.add_mutually_exclusive_group()
    formats.add_argument(
        "--token-format",
        metavar="TOKEN",
        help="exit 0 if TOKEN can be AGENT_BRIDGE_TOKEN, else 2",
    )
    formats.add_argument(
        "--name-format",
        metavar="NAME",
        help="exit 0 if NAME can be AGENT_BRIDGE_NAME, else 2",
    )
    check_command.set_defaults(handler=check)


def check(args: argparse.Namespace, context: Context) -> int:
    if args.token_format is not None:
        return format_check(check_token_format, args.token_format, "The token")
    if args.name_format is not None:
        return format_check(check_name_format, args.name_format, "The name")
    return print_report(probe(context.paths))


def print_report(lines: Iterable[CheckLine]) -> ExitCode:
    """Prints each line as it is found: FAILED if any failed."""
    failed = False
    for line in lines:
        failed |= line.mark is Mark.FAIL
        print(line.text)
    return ExitCode.FAILED if failed else ExitCode.OK


def probe(paths: Paths) -> Iterator[CheckLine]:
    """One line per check of the installed service, as each is found."""
    try:
        settings = load_settings(paths)
    except Refused as error:
        yield CheckLine(Mark.FAIL, "settings", str(error).replace("\n", " "))
        return
    yield CheckLine(Mark.OK, f"settings in {paths.env_file}")
    for path in (paths.env_file, paths.state_file):
        if (problem := _exposed(path)) is not None:
            yield CheckLine(Mark.FAIL, f"only you can read {path}", problem)
    herdr = Herdr(binary=settings.herdr_bin)
    try:
        version = asyncio.run(herdr.version())
        yield CheckLine(Mark.OK, f"herdr {version} runs")
    except HerdrError as error:
        yield CheckLine(Mark.FAIL, f"herdr runs ({settings.herdr_bin})", str(error))
    else:
        try:
            server = asyncio.run(herdr.server_status())
        except HerdrError as error:
            yield CheckLine(Mark.FAIL, "herdr's server runs", str(error))
        else:
            yield _herdr_server(server, version)
    if settings.restore_agents and not has_claude_hook(paths.claude_config):
        # Only a note: agents started there by hand still come back, as their folder's latest
        # conversation, and setup leaves your own config to you.
        yield CheckLine(
            Mark.NOTE, "herdr's Claude hook isn't in the default Claude config"
        )
    state = HostStateStore(paths.state_file).load()
    try:
        info = httpx.get(
            f"{settings.url}/info",
            headers={"Authorization": f"Bearer {settings.token}"},
            timeout=5,
        )
        info.raise_for_status()
        same = state is not None and info.json().get("bridge_id") == state.bridge_id
        answers = CheckLine(
            Mark.OK if same else Mark.FAIL,
            f"{SERVICE_ANSWERS} at {settings.url}",
            "" if same else "with another state file",
        )
    except (httpx.HTTPError, ValueError) as error:
        answers = CheckLine(
            Mark.FAIL, f"{SERVICE_ANSWERS} at {settings.url}", type(error).__name__
        )
    yield answers
    if state is None or state.gateway is None:
        yield CheckLine(Mark.NOTE, "not enrolled with a gateway")
        return
    try:
        name = asyncio.run(
            GatewayClient(state.gateway.url, settings.token).report_address(
                state.bridge_id, settings.url
            )
        ).name
    except GatewayError as error:
        hint = f" {ENROLL_AGAIN}" if error.code in NOT_KNOWN else ""
        yield CheckLine(
            Mark.FAIL,
            f"{GATEWAY_AT} {state.gateway.url} {HAS_THIS_HOST}",
            f"{error}{hint}",
        )
        return
    yield CheckLine(
        Mark.OK, f"{GATEWAY_AT} {state.gateway.url} {HAS_THIS_HOST} as {name}"
    )
    try:
        HostStateStore(paths.state_file).rename(state.gateway, name)
    except StateError as error:
        yield CheckLine(Mark.NOTE, f"the new name {name} isn't saved", str(error))


def _herdr_server(server: ServerStatus, version: str) -> CheckLine:
    """check's line for herdr's server. A server started before `herdr update` keeps its
    version until it restarts; herdr leaves one it still works with running, so that one is
    only noted, and fails when herdr says it must restart."""
    if not server.running:
        return CheckLine(Mark.FAIL, "herdr's server runs", "start herdr")
    running = server.version
    if server.restart_needed:
        return CheckLine(
            Mark.FAIL,
            f"herdr's server works with herdr {version}",
            f"it's {running}; herdr says to restart it, which stops its agents",
        )
    if running != version:
        return CheckLine(
            Mark.OK,
            f"herdr's server {running} runs",
            f"herdr is {version}; restart the server when its agents can stop, to update it",
        )
    return CheckLine(Mark.OK, f"herdr's server {running} runs")


def _exposed(path: Path) -> str | None:
    """Why others may read `path`, if they may; Windows' per-user folders are left alone."""
    if os.name != "posix" or not path.exists():
        return None
    mode = stat.S_IMODE(path.stat().st_mode)
    return f"mode {mode:o}; chmod 600 it" if mode & 0o077 else None
