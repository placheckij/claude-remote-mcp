"""enroll, rename and unenroll: this host's record at the gateway."""

import argparse
import asyncio
import sys
import uuid

from agent_bridge.cli.common import Context, format_check, load_settings
from agent_bridge.gateway import (
    NOT_KNOWN,
    GatewayClient,
    GatewayError,
    GatewayErrorCode,
    GatewayUnreachable,
    parse_enrollment,
)
from agent_bridge.host import API_VERSION
from agent_bridge.infra.exit_codes import ExitCode, Refused
from agent_bridge.settings import check_name_format
from agent_bridge.state import (
    BridgeIdChanged,
    Gateway,
    HostStateStore,
    StateError,
)


def register(commands: argparse._SubParsersAction) -> None:
    enroll_command = commands.add_parser(
        "enroll", help="join the gateway that printed the string"
    )
    enroll_command.add_argument(
        "string", help="what `sudo mcp-gateway enroll` printed, crm1@…"
    )
    enroll_command.set_defaults(handler=enroll)
    rename_command = commands.add_parser(
        "rename", help="rename this host on the gateway"
    )
    rename_command.add_argument("name", help="the new name, like linux-box")
    rename_command.set_defaults(handler=rename)
    unenroll_command = commands.add_parser("unenroll", help="leave the gateway")
    unenroll_command.set_defaults(handler=unenroll)


def enroll(args: argparse.Namespace, context: Context) -> int:
    string = args.string
    try:
        gateway_url, secret = parse_enrollment(string)
    except ValueError as error:
        raise Refused(str(error)) from None
    settings = load_settings(context.paths)
    store = HostStateStore(context.paths.state_file)
    state = store.load_or_create()
    try:
        reply = asyncio.run(
            GatewayClient(gateway_url, settings.token).enroll(
                secret, state.bridge_id, settings.url, settings.name
            )
        )
    except GatewayUnreachable as error:
        print(f"Couldn't enroll: {error}. Once it is up, run again:", file=sys.stderr)
        print(f"  agent-bridge enroll '{string.strip()}'", file=sys.stderr)
        return ExitCode.UNREACHABLE
    except GatewayError as error:
        print(f"Couldn't enroll: {error}", file=sys.stderr)
        return (
            ExitCode.NAME_TAKEN
            if error.code == GatewayErrorCode.NAME_TAKEN
            else ExitCode.FAILED
        )
    gateway = Gateway(
        url=gateway_url,
        gateway_id=reply.gateway_id,
        name=reply.name,
        enrollment=uuid.uuid4().hex,
    )
    try:
        store.join(state, gateway)
    except BridgeIdChanged as error:
        # The gateway holds the name under the old bridge_id, so a retry would be NAME_TAKEN.
        print(
            f"The gateway enrolled this host as {reply.name}, but {error} Remove that record "
            f"on the gateway host with `sudo mcp-gateway bridges remove {reply.name}`, then run "
            "again (with a new string from `sudo mcp-gateway enroll` once this one expires):",
            file=sys.stderr,
        )
        print(f"  agent-bridge enroll '{string.strip()}'", file=sys.stderr)
        return ExitCode.SAVE_FAILED
    except StateError as error:
        # The gateway has it already; enrolling again replaces that record.
        print(
            f"The gateway enrolled this host as {reply.name}, but {error} Fix that, then run again "
            "(with a new string from `sudo mcp-gateway enroll` once this one expires):",
            file=sys.stderr,
        )
        print(f"  agent-bridge enroll '{string.strip()}'", file=sys.stderr)
        return ExitCode.SAVE_FAILED
    print(f"Enrolled as {reply.name} with the gateway at {gateway_url}.")
    if (API_VERSION if reply.api_version is None else reply.api_version) < API_VERSION:
        print(
            "The gateway is older than this agent-bridge and may not call it: update the gateway.",
            file=sys.stderr,
        )
    return ExitCode.OK


def rename(args: argparse.Namespace, context: Context) -> int:
    """Renames this host on the gateway and saves the name to the state file; the env
    file's AGENT_BRIDGE_NAME is the setups' to write."""
    name = args.name
    if format_check(check_name_format, name, "The name") != ExitCode.OK:
        return ExitCode.INVALID
    store = HostStateStore(context.paths.state_file)
    state = store.load()
    gateway = state.gateway if state else None
    if state is None or gateway is None:
        print(
            "Not enrolled with a gateway, so there is nothing to rename: enroll with the new name.",
            file=sys.stderr,
        )
        return ExitCode.FAILED
    settings = load_settings(context.paths)
    by_hand = f"Rename it on the gateway host with: sudo mcp-gateway bridges rename {gateway.name} {name}"
    try:
        reply = asyncio.run(
            GatewayClient(gateway.url, settings.token).rename(state.bridge_id, name)
        )
    except GatewayUnreachable as error:
        print(f"Couldn't rename: {error}.\n{by_hand}", file=sys.stderr)
        return ExitCode.UNREACHABLE
    except GatewayError as error:
        if error.code == GatewayErrorCode.NAME_TAKEN:
            print(f"Couldn't rename: {error}", file=sys.stderr)
            return ExitCode.NAME_TAKEN
        refusal = error.code
        if refusal in NOT_KNOWN:
            # It has no host by the old name to rename by hand.
            print(
                f"The gateway refused: {error} Enroll again under the new name: run `sudo mcp-gateway enroll` "
                "on the gateway host for a string.",
                file=sys.stderr,
            )
            return ExitCode.FAILED
        print(f"The gateway refused: {error}\n{by_hand}", file=sys.stderr)
        return ExitCode.FAILED
    try:
        store.rename(gateway, reply.name)
    except StateError as error:
        # The gateway has the new name already, so its command for the old one would fail.
        print(
            f"The gateway at {gateway.url} has this host as {reply.name} now, but {error} Fix that, then run "
            "`agent-bridge check`, which saves the gateway's name.",
            file=sys.stderr,
        )
        return ExitCode.SAVE_FAILED
    print(f"The gateway at {gateway.url} has this host as {reply.name}.")
    return ExitCode.OK


def unenroll(args: argparse.Namespace, context: Context) -> int:
    store = HostStateStore(context.paths.state_file)
    state = store.load()
    gateway = state.gateway if state else None
    if state is None or gateway is None:
        print("Not enrolled with a gateway.")
        return ExitCode.OK
    by_hand = f"Remove it on the gateway host with: sudo mcp-gateway bridges remove {gateway.name}"
    try:
        token = load_settings(context.paths, for_service=False).token
        asyncio.run(GatewayClient(gateway.url, token).unenroll(state.bridge_id))
    except Refused as error:
        print(f"{error}\n{by_hand}", file=sys.stderr)
        return ExitCode.OK
    except GatewayUnreachable as error:
        print(f"Couldn't leave the gateway: {error}.\n{by_hand}", file=sys.stderr)
        return ExitCode.OK
    except GatewayError as error:
        # Already removed there, or it has another token for this host (401). Only the
        # gateway's own code says removed: its other 404s, or another server's, don't.
        if error.code != GatewayErrorCode.NOT_ENROLLED:
            print(f"The gateway refused: {error}\n{by_hand}", file=sys.stderr)
            return ExitCode.OK
    try:
        store.leave(gateway)
    except StateError as error:
        print(
            f"The gateway at {gateway.url} no longer has this host, but {error} Fix that, then run "
            "`agent-bridge unenroll` again.",
            file=sys.stderr,
        )
        return ExitCode.SAVE_FAILED
    print(
        f"Left the gateway at {gateway.url}; {gateway.name} is no longer one of its hosts."
    )
    return ExitCode.OK
