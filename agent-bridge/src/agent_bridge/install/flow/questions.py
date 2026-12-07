"""Setup's questions: each setting passed in, else installed, else asked for (or found),
with what it says on the way; and what is installed and enrolled already."""

import ipaddress
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from dotenv import dotenv_values

from agent_bridge.check_lines import GATEWAY_AT, HAS_THIS_HOST, Mark, start
from agent_bridge.install.common import (
    Read,
    Refused,
    absolute,
    ask,
    ask_optional,
    default_name,
)
from agent_bridge.install.flow.model import (
    Answers,
    Installed,
    Options,
    Service,
    System,
)
from agent_bridge.settings import check_host, check_name_format
from agent_bridge.state import Gateway, HostStateStore, StateError

T = TypeVar("T")
A = TypeVar("A")

DEFAULT_PORT = 8765


# How the settings spell false, as the bridge reads a bool (pydantic).
FALSE = ("0", "off", "f", "false", "n", "no")


TRUST_EXPLAINED = """
Folder trust (optional). The first time Claude opens in a folder it asks "Is this a
project you created or one you trust?", and an agent started remotely would quit there. agent-bridge can mark
folders under a trust root as trusted beforehand, but only in a separate Claude config
for the agents, never in your own. Answer - to skip this if you have already trusted your
project folders by opening claude in each one.
"""


def pick(
    passed: T | None, installed: Callable[[], T | None], ask: Callable[[], A]
) -> T | A:
    """Where a setting comes from: `passed` when it was, else `installed()` when that has one,
    else `ask()`. Neither is called once an earlier one answered. `ask` may answer None too,
    as folder trust's does: asked later, with both of its settings."""
    if passed is not None:
        return passed
    kept = installed()
    if kept is not None:
        return kept
    return ask()


def ask_all(
    options: Options,
    installed: Installed,
    enrolled: Gateway | None,
    system: System,
    service: Service,
    read: Read,
) -> Answers:
    """Every setting, in the order setup asks for them, and whether the gateway lost this host."""
    roots = _roots(
        pick(
            options.roots,
            lambda: installed.get("ALLOWED_ROOTS") or None,
            lambda: ask(
                read,
                f"Folders agents may start in, {os.pathsep}-separated",
                str(Path.home() / "Projects"),
            ),
        )
    )
    gone = False
    if installed.source == "env_file" and enrolled is not None:
        gone = _gateway_lost(system, enrolled)
        # `check` saves a name the gateway has given the host since (`bridges rename`).
        enrolled = read_enrolled(service)
    name = _name(
        options.name,
        (enrolled.name if enrolled else "") or installed.get("NAME"),
        system,
        service,
        read,
    )
    host = _host(options.host, installed.get("HOST"), system, service)
    port = _port(options.port, installed.get("PORT"), system, read)
    herdr = _herdr(options.herdr_bin, installed.get("HERDR_BIN"), system)
    config_dir, trust_root = _folder_trust(
        _kept(options.claude_config_dir, installed, "CLAUDE_CONFIG_DIR"),
        _kept(options.trust_root, installed, "TRUST_ROOT"),
        roots[0],
        read,
    )
    login_hint = ""
    if config_dir and not (Path(config_dir) / ".claude.json").is_file():
        login_hint = (
            "Log in to Claude once in the agents' config, or new agents can't start:\n"
            f"  CLAUDE_CONFIG_DIR={config_dir} claude"
        )
        print(
            f"warning: {config_dir} has no Claude login yet (see the end)",
            file=sys.stderr,
        )
    # Never asked for (it's JSON); passed in, or kept.
    accounts = pick(options.accounts, lambda: installed.get("ACCOUNTS"), lambda: "")
    restore = pick(
        options.restore_agents,
        lambda: installed.get("RESTORE_AGENTS").strip().lower() not in FALSE,
        lambda: True,
    )
    return Answers(
        roots=tuple(roots),
        name=name,
        host=host,
        port=port,
        herdr_bin=herdr,
        claude_config_dir=config_dir,
        trust_root=trust_root,
        login_hint=login_hint,
        accounts=accounts,
        restore_agents=restore,
        gone=gone,
        enrolled=enrolled,
    )


def read_installed(service: Service) -> Installed:
    if service.env_file.exists():
        try:
            values = dotenv_values(service.env_file)
        except OSError as error:
            raise Refused(f"can't read {service.env_file} ({error.strerror})") from None
        return Installed(
            "env_file", {key.upper(): value for key, value in values.items()}
        )
    return Installed("", {})


def read_enrolled(service: Service) -> Gateway | None:
    try:
        state = HostStateStore(service.state_file).load()
    except StateError as error:
        raise Refused(str(error)) from None
    return state.gateway if state is not None else None


def _kept(passed: str | None, installed: Installed, key: str) -> str | None:
    """Passed in, else the installed answer (even none), else None to ask."""
    return pick(
        passed,
        lambda: installed.get(key) if installed.answered(key) else None,
        lambda: None,
    )


def _gateway_lost(system: System, enrolled: Gateway) -> bool:
    """Whether the gateway said it has no record of this host, asked before the state file is
    trusted."""
    _, result = system.bridge("check", capture=True)
    line = next((line for line in result.splitlines() if GATEWAY_AT in line), "")
    # Only these two say so (lan/enrollment.py's not_enrolled and unauthorized).
    if (
        "isn't enrolled with the gateway" in line
        or "isn't this agent host's token" in line
    ):
        print(
            f"warning: the gateway at {enrolled.url} didn't confirm it has this host as {enrolled.name}; "
            "enrolling again fixes that",
            file=sys.stderr,
        )
        return True
    # Anything else (no answer, or a new address it couldn't reach before the service
    # restarts) leaves the record as it is; the next start reports the address by itself.
    if line.startswith(start(Mark.FAIL, GATEWAY_AT)):
        reason = line.split(f"{HAS_THIS_HOST} (", 1)[-1].removesuffix(")")
        print(
            f"warning: couldn't check with the gateway at {enrolled.url} right now ({reason}); keeping the "
            f"enrollment as {enrolled.name}",
            file=sys.stderr,
        )
    return False


def _roots(answer: str) -> list[str]:
    roots = []
    for root in answer.split(os.pathsep):
        if root:
            root = absolute(root, "--roots")
            if not Path(root).is_dir():
                print(f"warning: {root} does not exist yet", file=sys.stderr)
            roots.append(root)
    if not roots:
        raise Refused("--roots needs at least one folder")
    return roots


def _name(
    passed: str | None, installed: str, system: System, service: Service, read: Read
) -> str:
    """Passed in, else the gateway's or the installed one, else asked."""
    if passed is not None:
        try:
            passed = check_name_format(passed)
        except ValueError as error:
            raise Refused(f"--name {error}") from None

    def kept() -> str | None:
        if not installed:
            return None
        try:
            return check_name_format(installed)
        except ValueError as error:
            print(f"The installed name {error}.", file=sys.stderr)
            return None

    def asked() -> str:
        default = default_name(system.hostname(), service.name_fallback)
        while True:
            name = ask(
                read, f"This host's name in agent ids, like {default}/w1:p1", default
            )
            try:
                return check_name_format(name)
            except ValueError as error:
                print(f"The name {error}.", file=sys.stderr)

    return pick(passed, kept, asked)


def canonical(address: str) -> str:
    """An IP address as ifconfig and ip write it, lower case and compressed for IPv6; anything
    else as it is."""
    try:
        return str(ipaddress.ip_address(address))
    except ValueError:
        return address


def _host(passed: str | None, installed: str, system: System, service: Service) -> str:
    """Passed in, else the installed address while this host still has it, else its current one."""
    installed = canonical(installed)

    def current() -> str:
        found = system.lan_address() or ""
        if not found:
            return installed  # offline: kept, with the warning below
        if installed:
            print(f"The LAN address is now {found} (was {installed}).", file=sys.stderr)
        return found

    host = pick(
        passed,
        lambda: installed if installed and system.has_address(installed) else None,
        current,
    )
    if not host:
        raise Refused(
            f"couldn't find this {service.machine}'s LAN address; pass it, e.g. --host 192.168.1.20"
        )
    try:
        host = canonical(check_host(host))
    except ValueError as error:
        raise Refused(f"--host {error}, not {host}") from None
    if not system.has_address(host):
        print(
            f"warning: no interface has {host} right now; agent-bridge retries {service.retries} until one does",
            file=sys.stderr,
        )
    return host


def _port_number(value: str) -> int:
    if not re.fullmatch(r"[0-9]+", value) or not 1 <= int(value) <= 65535:
        raise ValueError(f"must be a number from 1 to 65535, not {value}")
    return int(value)


def _passed_port(passed: str, system: System) -> int:
    try:
        port = _port_number(passed)
    except ValueError as error:
        raise Refused(f"--port {error}") from None
    if (holder := system.port_holder(port)) and not system.serves(port):
        raise Refused(f"Port {port} is in use by {holder}; pass another --port")
    return port


def _installed_port(installed: str) -> int | None:
    if not installed:
        return None
    try:
        return _port_number(installed)
    except ValueError as error:
        raise Refused(f"the installed port {error}; pass another --port") from None


def _port(passed: str | None, installed: str, system: System, read: Read) -> int:
    # A port in use is fine only when this service holds it, e.g. the version being replaced.
    port = pick(
        None if passed is None else _passed_port(passed, system),
        lambda: _installed_port(installed),
        lambda: DEFAULT_PORT,
    )
    if passed is not None:
        return port
    while (holder := system.port_holder(port)) and not system.serves(port):
        print(f"Port {port} is in use by {holder}.", file=sys.stderr)
        free = port + 1
        while system.port_holder(free):
            free += 1
        while True:
            try:
                port = _port_number(ask(read, "Port", str(free)))
                break
            except ValueError as error:
                print(f"The port {error}.", file=sys.stderr)
    return port


def executable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _herdr(passed: str | None, installed: str, system: System) -> str:
    """Passed in, else the installed one, else the one found."""
    herdr = pick(
        passed,
        lambda: installed if installed and executable(installed) else None,
        system.find_herdr,
    )
    if not herdr:
        raise Refused(
            "herdr not found; install it, or pass --herdr-bin /full/path/to/herdr"
        )
    herdr = absolute(herdr, "--herdr-bin")
    if not executable(herdr):
        raise Refused(f"{herdr} is not an executable")
    return herdr


def _folder_trust(
    config_dir: str | None, trust_root: str | None, first_root: str, read: Read
) -> tuple[str, str]:
    """None asks for it; folder trust is asked once, and later runs keep the answer, even none."""
    if config_dir is None or trust_root is None:
        print(TRUST_EXPLAINED, file=sys.stderr)
    if config_dir is None:
        config_dir = ask_optional(
            read,
            "Separate Claude config folder for agents",
            str(Path.home() / ".claude-agents"),
        )
    config_dir = absolute(config_dir, "--claude-config-dir")
    if trust_root is None:
        trust_root = (
            ask_optional(read, "Trust agents' folders under", first_root)
            if config_dir
            else ""
        )
    return config_dir, absolute(trust_root, "--trust-root")
