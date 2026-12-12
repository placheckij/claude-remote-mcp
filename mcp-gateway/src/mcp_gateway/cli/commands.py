"""The command line: parses it, finds the state folder and runs the command's group."""

import argparse
import getpass
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path

from mcp_gateway.bridge import AgentBridge
from mcp_gateway.cli import bridges, enroll, setup, upgrade, webhook
from mcp_gateway.cli.common import Refused
from mcp_gateway.enrollment.window import WINDOW_S, Enrollment
from mcp_gateway.infra.settings import state_dir_from_env
from mcp_gateway.state.registry import Registry, RegistryError


def main(
    argv: list[str] | None = None,
    *,
    ask_token: Callable[[str], str] = getpass.getpass,
    connect: Callable[[str, str], AgentBridge] = AgentBridge.connect,
    lan_address: Callable[[], str | None] = enroll.lan_address,
    reachable: Callable[[str, int], bool] = enroll.reachable,
    run: Callable[[list[str]], int] = subprocess.call,
    site_packages: Callable[[], list[str]] = setup.site_packages,
    capture: Callable[[list[str]], str | None] = upgrade.capture,
    which: Callable[[str], str | None] = shutil.which,
) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.group == "setup":
            return setup.setup(run, site_packages())
        if args.group == "upgrade":
            return upgrade.upgrade(run, capture, which("uv"))
        state_dir = _state_dir(args.state_dir)
        _become_owner_of(state_dir)
        if args.group == "enroll":
            enroll.enroll(
                Enrollment(state_dir / "enrollment.json"),
                args.address or lan_address(),
                args.port,
                reachable,
            )
            return 0
        if args.group == "webhook":
            webhook.new_key(state_dir)
            return 0
        registry = Registry(state_dir / "bridges.json")
        if args.command == "add":
            bridges.add(registry, args.url, args.name, ask_token, connect)
        elif args.command == "list":
            bridges.list_hosts(registry, connect)
        elif args.command == "rename":
            bridges.rename(registry, args.name, args.new_name)
        else:
            bridges.remove(registry, args.name)
    except (Refused, RegistryError) as error:
        print(error, file=sys.stderr)
        return 1
    except OSError as error:
        print(
            f"Can't use {error.filename or 'the agent hosts'} ({error.strerror}).",
            file=sys.stderr,
        )
        return 1
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcp-gateway", description="Set up the gateway and manage its agent hosts."
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {version(setup.PACKAGE)}"
    )
    parser.add_argument(
        "--state-dir", type=Path, help="default: MCP_GATEWAY_STATE_DIR, also from .env"
    )
    groups = parser.add_subparsers(dest="group", required=True)
    groups.add_parser(
        "setup",
        help="install or update the service, the tunnel and the settings on this Debian-based host, "
        "with sudo; keeps what is installed",
    )
    groups.add_parser(
        "upgrade",
        help="upgrade the mcp-gateway uv tool installed to the latest release, also one from git or a "
        "checkout, then run its setup",
    )
    enroll_ = groups.add_parser(
        "enroll",
        help=f"let agent-bridges add themselves for {WINDOW_S // 60} minutes; prints the string they need",
    )
    enroll_.add_argument(
        "--address",
        help="this host's address on the LAN; default: the one the default route uses",
    )
    # setup.sh's wrapper sets MCP_GATEWAY_PORT to the port it serves on.
    port = int(os.environ.get("MCP_GATEWAY_PORT") or enroll.DEFAULT_PORT)
    enroll_.add_argument(
        "--port", type=int, default=port, help=f"the gateway's port (default {port})"
    )
    webhook_ = groups.add_parser("webhook", help="the outbound webhook").add_subparsers(
        dest="command", required=True
    )
    webhook_.add_parser(
        "key", help="make the key a service registers with; replaces any previous one"
    )
    bridges_ = groups.add_parser(
        "bridges", help="the agent-bridges this gateway calls"
    ).add_subparsers(dest="command", required=True)
    add = bridges_.add_parser("add", help="add an agent-bridge; its token is asked for")
    add.add_argument("url", help=f"its address on the LAN, e.g. {bridges.EXAMPLE_URL}")
    add.add_argument(
        "--name", help="host name in agent ids; default: the name the bridge gives"
    )
    bridges_.add_parser("list", help="list the agent hosts")
    rename = bridges_.add_parser("rename", help="rename an agent host")
    rename.add_argument("name")
    rename.add_argument("new_name")
    remove = bridges_.add_parser("remove", help="remove an agent host")
    remove.add_argument("name")
    return parser


def _state_dir(given: Path | None) -> Path:
    if given is not None:
        return given
    found = state_dir_from_env()
    if found is None:
        raise Refused("Set MCP_GATEWAY_STATE_DIR or pass --state-dir.")
    return found


def _become_owner_of(state_dir: Path) -> None:
    """Run as root (`sudo mcp-gateway bridges …` without the wrapper), drops to the user
    who owns the state folder before touching anything in it: files root made there would
    be unreadable for the gateway, and that user could plant links for root to follow."""
    if os.name != "posix" or os.geteuid() != 0:
        return
    try:
        owner = state_dir.stat()
    except FileNotFoundError:
        raise Refused(
            f"{state_dir} doesn't exist; start mcp-gateway once to create it."
        ) from None
    if owner.st_uid == 0:
        return
    os.setgroups([])
    os.setgid(owner.st_gid)
    os.setuid(owner.st_uid)
