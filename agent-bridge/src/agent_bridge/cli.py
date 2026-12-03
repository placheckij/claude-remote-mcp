"""`agent-bridge serve | enroll | rename | unenroll | save-agents | check | setup | upgrade | uninstall | start-herdr`:
what the platform setups run.

Exit codes are part of the deploy contract the setups are built against: `enroll` and
`rename` exit 3 when the name is taken (ask for another) and 4 when the gateway can't be
reached; both exit 5 when the gateway took it but the state file couldn't be saved (the
gateway has the new token and name, so keep them); `rename` exits 6 when the
gateway is too old to rename hosts (rename it there); `rename`, `check --token-format` and
`--name-format` exit 2 for a value that won't do.
"""

import argparse
import asyncio
import contextlib
import locale
import logging
import logging.handlers
import os
import stat
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

import httpx
import uvicorn

from agent_bridge.app import create_app
from agent_bridge.config import Settings, check_name_format, check_token_format
from agent_bridge.gateway import (
    ENROLL_AGAIN,
    GatewayError,
    GatewayUnreachable,
    enroll,
    parse_enrollment,
    rename_host,
    report_address,
    unenroll,
)
from agent_bridge.herdr import Herdr, HerdrError, spawn_server
from agent_bridge.host import API_VERSION, BRIDGE_VERSION
from agent_bridge.install.herdr_config import default_claude_config, has_claude_hook
from agent_bridge.saved_agents import (
    agents_file,
    load as load_agents,
    locked,
    merge,
    save as save_agents,
    snapshot,
)
from agent_bridge.state import (
    Gateway,
    State,
    StateError,
    env_file,
    load,
    load_or_create,
    rename,
    save,
    state_file,
)

OK, FAILED, INVALID, NAME_TAKEN, UNREACHABLE, SAVE_FAILED, OUTDATED = (
    0,
    1,
    2,
    3,
    4,
    5,
    6,
)
# A --log-file larger than this is set aside as <name>.1.
LOG_LIMIT = 1024 * 1024
# The gateway's codes for a host it has no record of with this token (enrollment.py).
NOT_KNOWN = ("not_enrolled", "unauthorized")
# How long start-herdr waits for the server it started to answer: 30 looks, 0.5 s apart.
HERDR_START_LOOKS, HERDR_START_POLL_S = 30, 0.5

log = logging.getLogger(__name__)


class _Refused(Exception):
    """What to print before exiting with 1."""


def main(
    argv: list[str] | None = None, *, run: Callable[..., None] = uvicorn.run
) -> int:
    """`run` serves the app; tests replace it."""
    args = _parser().parse_args(argv)
    try:
        if args.command == "serve":
            return _serve(run, args.log_file)
        if args.command == "enroll":
            return _enroll(args.string)
        if args.command == "rename":
            return _rename(args.name)
        if args.command == "unenroll":
            return _unenroll()
        if args.command == "setup":
            return _setup(args)
        if args.command == "upgrade":
            return _upgrade()
        if args.command == "uninstall":
            return _uninstall()
        if args.command == "save-agents":
            return _save_agents()
        if args.command == "start-herdr":
            return _start_herdr(args.herdr_bin, args.log_file)
        if args.token_format is not None:
            return _format(check_token_format, args.token_format, "The token")
        if args.name_format is not None:
            return _format(check_name_format, args.name_format, "The name")
        return _check()
    except (_Refused, StateError) as error:
        print(error, file=sys.stderr)
        return FAILED


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-bridge", description="Run agent-bridge and join it to a gateway."
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {BRIDGE_VERSION}"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser(
        "serve", help="run the service, from the env file and state file"
    )
    serve.add_argument(
        "--log-file",
        type=Path,
        metavar="PATH",
        help="append the log to PATH instead of stderr",
    )
    enroll_command = commands.add_parser(
        "enroll", help="join the gateway that printed the string"
    )
    enroll_command.add_argument(
        "string", help="what `sudo mcp-gateway enroll` printed, crm1@…"
    )
    rename_command = commands.add_parser(
        "rename", help="rename this host on the gateway"
    )
    rename_command.add_argument("name", help="the new name, like linux-box")
    commands.add_parser("unenroll", help="leave the gateway")
    check = commands.add_parser(
        "check", help="check the running service; or check a value's format"
    )
    formats = check.add_mutually_exclusive_group()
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
    setup = commands.add_parser(
        "setup",
        help="install or update the service on this host and enroll it; keeps what is installed, "
        "and asks for what is missing",
    )
    setup.add_argument(
        "--roots",
        metavar="DIRS",
        help=f"the {os.pathsep}-separated folders agents may start in",
    )
    setup.add_argument(
        "--name",
        help="this host's name in agent ids (default: the hostname); a new one on an "
        "enrolled host renames it on the gateway",
    )
    setup.add_argument(
        "--host",
        metavar="ADDRESS",
        help="the LAN address to listen on (default: found)",
    )
    setup.add_argument("--port", help="the port to listen on (default: 8765)")
    setup.add_argument("--herdr-bin", metavar="PATH", help="herdr (default: found)")
    setup.add_argument(
        "--claude-config-dir",
        metavar="DIR",
        help="a separate Claude config for agents; '' for none",
    )
    setup.add_argument(
        "--trust-root",
        metavar="DIR",
        help="trust agents' folders under DIR in that config; '' for none",
    )
    setup.add_argument(
        "--enrollment",
        metavar="STRING",
        help="what `sudo mcp-gateway enroll` printed; '' to enroll later",
    )
    setup.add_argument(
        "--accounts",
        metavar="JSON",
        help="AGENT_BRIDGE_ACCOUNTS, the named Claude logins; '' removes them",
    )
    setup.add_argument(
        "--rotate-token",
        action="store_true",
        help="a new token; needs --enrollment, so the gateway learns it",
    )
    setup.add_argument(
        "--herdr-service",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="start herdr's server at boot or login too (default: as installed, else yes)",
    )
    setup.add_argument(
        "--agent-restore",
        dest="restore_agents",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="bring the Claude agents back after a restart, instead of herdr, which setup turns off "
        "(default: as installed, else yes)",
    )
    commands.add_parser(
        "upgrade",
        help="upgrade the installed package to the latest release and run its setup again; on Windows, "
        "run it as uvx --from claude-remote-mcp-agent-bridge@latest agent-bridge upgrade",
    )
    commands.add_parser(
        "uninstall",
        help="leave the gateway, then remove the service, its settings, state and log",
    )
    commands.add_parser(
        "save-agents",
        help="save the Claude agents running in herdr now, to restore after a restart",
    )
    start_herdr = commands.add_parser(
        "start-herdr",
        help="start herdr's server in the background unless one runs (what the macOS launch "
        "agent and the Windows task agent-bridge-herdr run at login)",
    )
    start_herdr.add_argument(
        "--herdr-bin", metavar="PATH", help="herdr (default: AGENT_BRIDGE_HERDR_BIN)"
    )
    start_herdr.add_argument(
        "--log-file", type=Path, metavar="PATH", help="append to PATH instead of stderr"
    )
    return parser


def _settings(for_service: bool = True) -> Settings:
    try:
        settings = Settings.from_env()
    except RuntimeError as error:
        raise _Refused(str(error)) from None
    if for_service and (missing := settings.missing_for_service()):
        raise _Refused(f"Set {', '.join(missing)} in {env_file()}.")
    return settings


def _serve(run: Callable[..., None], log_file: Path | None) -> int:
    if log_file is None:
        logging.basicConfig(level=logging.INFO, format="%(levelname)-9s %(message)s")
        handler = None
    else:
        handler = _open_log(log_file)
    try:
        settings = _settings()
        path = state_file()
        app = create_app(settings, state=load_or_create(path), state_path=path)
        # uvicorn's loggers then reach the log file too, through the root logger.
        options = {"log_config": None} if handler else {}
        run(app, host=settings.host, port=settings.port, server_header=False, **options)
    except (_Refused, StateError) as error:
        # Printed too, where no one may see it (the Windows task has no console).
        if handler:
            log.error("Not starting: %s", error)
        raise
    except Exception as error:
        # Its type alone: the message or traceback may hold a setting.
        log.error("agent-bridge stopped: %s", type(error).__name__)
        raise
    finally:
        if handler:
            logging.getLogger().removeHandler(handler)
            handler.close()
    return OK


class _NoTraceback(logging.Formatter):
    """Writes a logged exception as its type alone: its message or traceback may hold a
    setting. Works on a copy, since another handler may have put the traceback in the
    record already."""

    def format(self, record: logging.LogRecord) -> str:
        copy = logging.makeLogRecord(record.__dict__)
        kind = record.exc_info[0] if record.exc_info else None
        copy.exc_text = f"{kind.__name__} (traceback left out)" if kind else None
        copy.exc_info = copy.stack_info = None
        if kind and isinstance(copy.msg, str):
            copy.msg = copy.msg.rstrip()
        return super().format(copy)


class _RotatingLog(logging.handlers.RotatingFileHandler):
    """Moved to `<name>.1` once past `maxBytes`. On Windows that fails while another process
    has it open, e.g. `Get-Content -Wait`: it is then appended to and tried again at the next
    line, where RotatingFileHandler would drop each line until it can."""

    def doRollover(self) -> None:
        # Not RotatingFileHandler's: it deletes the old `.1` before it tries the move.
        if self.stream:
            self.stream.close()
            self.stream = None
        with contextlib.suppress(OSError):
            os.replace(self.baseFilename, f"{self.baseFilename}.1")
        self.stream = self._open()


def _open_log(path: Path, starting: str = "agent-bridge") -> logging.Handler:
    """Sends logging, and only logging, to `path`, after a line for this start (of `starting`). What is
    printed stays out of it, as do tracebacks: they may hold settings. The log is moved to
    `<name>.1` once it passes 1 MB, also while agent-bridge runs."""
    with contextlib.suppress(OSError):  # not there yet, or held open by another bridge
        if path.stat().st_size > LOG_LIMIT:
            os.replace(path, path.with_name(f"{path.name}.1"))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = _RotatingLog(
            path, maxBytes=LOG_LIMIT, backupCount=1, encoding="utf-8"
        )
    except OSError as error:
        raise _Refused(f"Can't write {path} ({error.strerror}).") from None
    # Open already: the handler isn't delayed.
    assert handler.stream is not None
    handler.stream.write(
        f"==== {datetime.now():%Y-%m-%d %H:%M:%S} starting {starting}\n"
    )
    handler.setFormatter(
        _NoTraceback("%(asctime)s %(levelname)-9s %(message)s", "%Y-%m-%d %H:%M:%S")
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    return handler


def _start_herdr(herdr_bin: str | None, log_file: Path | None) -> int:
    """Starts herdr's server in the background, in your home folder, unless one runs, and waits
    until it answers. What the macOS launch agent and the Windows task run at login: herdr starts
    its server only when you open it, and on Windows its own CLI would open a console window."""
    handler = _open_log(log_file, "herdr's server") if log_file else None
    if handler is None:
        logging.basicConfig(level=logging.INFO, format="%(levelname)-9s %(message)s")
    try:
        binary = herdr_bin or _settings(for_service=False).herdr_bin
        herdr = Herdr(binary=binary)

        def running() -> bool:
            return bool(asyncio.run(herdr.server_status()).get("running"))

        if running():
            log.info("herdr's server already runs")
            return OK
        try:
            spawn_server(binary, str(Path.home()))
        except OSError as error:
            raise _Refused(
                f"Couldn't start herdr's server ({binary} server): {error.strerror or error}"
            ) from None
        for _ in range(HERDR_START_LOOKS):
            time.sleep(HERDR_START_POLL_S)
            if running():
                log.info("started herdr's server (%s server)", binary)
                return OK
        raise _Refused(
            f"herdr's server ({binary} server) didn't answer within "
            f"{HERDR_START_LOOKS * HERDR_START_POLL_S:g} s; see herdr's own server log"
        )
    except (_Refused, HerdrError) as error:
        if handler:
            log.error("%s", error)
        print(error, file=sys.stderr)
        return FAILED
    finally:
        if handler:
            logging.getLogger().removeHandler(handler)
            handler.close()


def _save_agents() -> int:
    """Writes the running Claude agents to agents.json at once, e.g. before a shutdown, rather
    than waiting for the service's next snapshot."""
    settings = _settings(for_service=False)
    if not settings.restore_agents:
        # A file saved now would bring back agents long gone once restore is on again.
        print(
            "Agent restore is off (AGENT_BRIDGE_RESTORE_AGENTS=false), so no agents were saved."
        )
        return OK
    herdr = Herdr(binary=settings.herdr_bin)
    path = agents_file()
    try:
        seen = asyncio.run(snapshot(herdr))
        with locked(path):
            # An agent the service stopped during the snapshot was forgotten already, and the
            # service's own record of stops isn't here. stop_agent closes the pane before it
            # forgets, so keeping only terminals herdr still has, checked under the lock that
            # forget takes too, never writes a stopped agent back.
            live = {pane.get("terminal_id") for pane in asyncio.run(herdr.list_panes())}
            seen = [agent for agent in seen if agent.terminal_id in live]
            saved = load_agents(path, for_writing=True)
            # Counts no misses: herdr may have just restarted, and a miss would get an agent
            # forgotten at the restore. Ageing entries is left to the service's saves.
            kept = merge(saved.agents, seen, restarted=True)
            save_agents(path, saved.model_copy(update={"agents": kept}))
    except (HerdrError, OSError, StateError) as error:
        raise _Refused(f"Couldn't save the agents: {error}") from None
    print(f"Saved {len(kept)} agents to {path}.")
    return OK


def _enroll(string: str) -> int:
    try:
        gateway_url, secret = parse_enrollment(string)
    except ValueError as error:
        raise _Refused(str(error)) from None
    settings = _settings()
    path = state_file()
    state = load_or_create(path)
    try:
        reply = asyncio.run(enroll(gateway_url, secret, state, settings))
    except GatewayUnreachable as error:
        print(f"Couldn't enroll: {error}. Once it is up, run again:", file=sys.stderr)
        print(f"  agent-bridge enroll '{string.strip()}'", file=sys.stderr)
        return UNREACHABLE
    except GatewayError as error:
        print(f"Couldn't enroll: {error}", file=sys.stderr)
        return NAME_TAKEN if error.code == "name_taken" else FAILED
    gateway = Gateway(
        url=gateway_url, gateway_id=reply["gateway_id"], name=reply["name"]
    )
    try:
        save(path, state.model_copy(update={"gateway": gateway}))
    except StateError as error:
        # The gateway has it already; enrolling again replaces that record.
        print(
            f"The gateway enrolled this host as {reply['name']}, but {error} Fix that, then run again "
            "(with a new string from `sudo mcp-gateway enroll` once this one expires):",
            file=sys.stderr,
        )
        print(f"  agent-bridge enroll '{string.strip()}'", file=sys.stderr)
        return SAVE_FAILED
    print(f"Enrolled as {reply['name']} with the gateway at {gateway_url}.")
    if reply.get("api_version", API_VERSION) < API_VERSION:
        print(
            "The gateway is older than this agent-bridge and may not call it: update the gateway.",
            file=sys.stderr,
        )
    return OK


def _rename(name: str) -> int:
    """Renames this host on the gateway and saves the name to the state file; the env
    file's AGENT_BRIDGE_NAME is the setups' to write."""
    if _format(check_name_format, name, "The name") != OK:
        return INVALID
    path = state_file()
    state = load(path)
    gateway = state.gateway if state else None
    if state is None or gateway is None:
        print(
            "Not enrolled with a gateway, so there is nothing to rename: enroll with the new name.",
            file=sys.stderr,
        )
        return FAILED
    settings = _settings()
    by_hand = f"Rename it on the gateway host with: sudo mcp-gateway bridges rename {gateway.name} {name}"
    try:
        reply = asyncio.run(rename_host(gateway.url, state, settings.token, name))
    except GatewayUnreachable as error:
        print(f"Couldn't rename: {error}.\n{by_hand}", file=sys.stderr)
        return UNREACHABLE
    except GatewayError as error:
        if error.code == "name_taken":
            print(f"Couldn't rename: {error}", file=sys.stderr)
            return NAME_TAKEN
        refusal = error.code
        if error.status == 404 and refusal is None:
            # No such route, or the gateway refusing a caller off the LAN: the address report,
            # which every gateway has, tells them apart.
            now, refusal = _address_report(gateway.url, state, settings)
            # A refused address (e.g. one it can't reach while agent-bridge is stopped) still
            # took the token, which it checks first.
            if now is not None or (refusal is not None and refusal not in NOT_KNOWN):
                by_hand = (
                    "Rename it on the gateway host with: "
                    f"sudo mcp-gateway bridges rename {now or gateway.name} {name}"
                )
                print(
                    f"The gateway at {gateway.url} is too old to rename hosts: update the gateway.\n{by_hand}",
                    file=sys.stderr,
                )
                return OUTDATED
        if refusal in NOT_KNOWN:
            # It has no host by the old name to rename by hand.
            print(
                f"The gateway refused: {error} Enroll again under the new name: run `sudo mcp-gateway enroll` "
                "on the gateway host for a string.",
                file=sys.stderr,
            )
            return FAILED
        print(f"The gateway refused: {error}\n{by_hand}", file=sys.stderr)
        return FAILED
    try:
        rename(path, gateway, reply["name"])
    except StateError as error:
        # The gateway has the new name already, so its command for the old one would fail.
        print(
            f"The gateway at {gateway.url} has this host as {reply['name']} now, but {error} Fix that, then run "
            "`agent-bridge check`, which saves the gateway's name.",
            file=sys.stderr,
        )
        return SAVE_FAILED
    print(f"The gateway at {gateway.url} has this host as {reply['name']}.")
    return OK


def _address_report(
    gateway_url: str, state: State, settings: Settings
) -> tuple[str | None, str | None]:
    """The gateway's name for this host from its answer to the address report, or the code
    it refused it with (None for no answer, or not the gateway's own)."""
    try:
        return asyncio.run(report_address(gateway_url, state, settings))["name"], None
    except GatewayError as error:
        return None, error.code


def _unenroll() -> int:
    path = state_file()
    state = load(path)
    gateway = state.gateway if state else None
    if state is None or gateway is None:
        print("Not enrolled with a gateway.")
        return OK
    by_hand = f"Remove it on the gateway host with: sudo mcp-gateway bridges remove {gateway.name}"
    try:
        token = _settings(for_service=False).token
        asyncio.run(unenroll(gateway.url, state, token))
    except _Refused as error:
        print(f"{error}\n{by_hand}", file=sys.stderr)
        return OK
    except GatewayUnreachable as error:
        print(f"Couldn't leave the gateway: {error}.\n{by_hand}", file=sys.stderr)
        return OK
    except GatewayError as error:
        # Already removed there, or it has another token for this host (401). Only the
        # gateway's own code says removed: its other 404s, or another server's, don't.
        if error.code != "not_enrolled":
            print(f"The gateway refused: {error}\n{by_hand}", file=sys.stderr)
            return OK
    save(path, state.model_copy(update={"gateway": None}))
    print(
        f"Left the gateway at {gateway.url}; {gateway.name} is no longer one of its hosts."
    )
    return OK


def _setup(args: argparse.Namespace) -> int:
    platform = _platform("setup")
    if platform is None:
        return FAILED
    options = platform.Options.from_args(args)
    return platform.setup(
        options, platform.system(), lambda: read_line(sys.stdin.buffer)
    )


def _upgrade() -> int:
    from agent_bridge.install import upgrade

    return upgrade.run(upgrade.system())


def read_line(stream: BinaryIO) -> str | None:
    """The next line of setup's answers, None at the end. UTF-8 without the byte order mark
    Windows PowerShell 5.1 puts first when it pipes, which Python would decode in the ANSI
    code page; anything else in the locale's encoding."""
    line = stream.readline()
    if not line:
        return None
    try:
        return line.decode("utf-8-sig")
    except UnicodeDecodeError:
        return line.decode(locale.getpreferredencoding(False), "replace")


def _uninstall() -> int:
    platform = _platform("uninstall")
    if platform is None:
        return FAILED
    return platform.uninstall(platform.system())


def _platform(command: str):  # noqa: ANN202 - the platform's install module
    if sys.platform == "darwin":
        from agent_bridge.install import macos

        return macos
    if sys.platform.startswith("linux"):
        from agent_bridge.install import linux

        return linux
    if sys.platform == "win32":
        from agent_bridge.install import windows

        return windows
    print(f"agent-bridge {command} is for macOS, Linux and Windows.", file=sys.stderr)
    return None


def _format(check: Callable[[str], str], value: str, what: str) -> int:
    try:
        check(value)
    except ValueError as error:
        print(f"{what} {error}.", file=sys.stderr)
        return INVALID
    return OK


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
    state = load(state_file())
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
            name = asyncio.run(report_address(state.gateway.url, state, settings))[
                "name"
            ]
            report(True, f"the gateway at {state.gateway.url} has this host as {name}")
            rename(state_file(), state.gateway, name)
        except GatewayError as error:
            hint = f" {ENROLL_AGAIN}" if error.code in NOT_KNOWN else ""
            report(
                False,
                f"the gateway at {state.gateway.url} has this host",
                f"{error}{hint}",
            )
    return FAILED if failed else OK


def _herdr_server(server: dict, version: str) -> tuple[bool, str, str]:
    """check's line for herdr's server. A server started before `herdr update` keeps its
    version until it restarts; herdr leaves one it still works with running, so that one is
    only noted, and fails when herdr says it must restart."""
    if not server.get("running"):
        return False, "herdr's server runs", "start herdr"
    running = server.get("version")
    if server.get("restart_needed"):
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
