"""enroll, rename and unenroll: this host's record at the gateway."""

import asyncio
import sys

from agent_bridge.cli.common import (
    FAILED,
    INVALID,
    NAME_TAKEN,
    OK,
    SAVE_FAILED,
    UNREACHABLE,
    _format,
    _Refused,
    _settings,
)
from agent_bridge.gateway import (
    NOT_KNOWN,
    GatewayClient,
    GatewayError,
    GatewayErrorCode,
    GatewayUnreachable,
    parse_enrollment,
)
from agent_bridge.host import API_VERSION
from agent_bridge.settings import check_name_format
from agent_bridge.state import (
    Gateway,
    HostStateStore,
    StateError,
    state_file,
)


def _enroll(string: str) -> int:
    try:
        gateway_url, secret = parse_enrollment(string)
    except ValueError as error:
        raise _Refused(str(error)) from None
    settings = _settings()
    store = HostStateStore(state_file())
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
        return UNREACHABLE
    except GatewayError as error:
        print(f"Couldn't enroll: {error}", file=sys.stderr)
        return NAME_TAKEN if error.code == GatewayErrorCode.NAME_TAKEN else FAILED
    gateway = Gateway(url=gateway_url, gateway_id=reply.gateway_id, name=reply.name)
    try:
        store.save(state.model_copy(update={"gateway": gateway}))
    except StateError as error:
        # The gateway has it already; enrolling again replaces that record.
        print(
            f"The gateway enrolled this host as {reply.name}, but {error} Fix that, then run again "
            "(with a new string from `sudo mcp-gateway enroll` once this one expires):",
            file=sys.stderr,
        )
        print(f"  agent-bridge enroll '{string.strip()}'", file=sys.stderr)
        return SAVE_FAILED
    print(f"Enrolled as {reply.name} with the gateway at {gateway_url}.")
    if (API_VERSION if reply.api_version is None else reply.api_version) < API_VERSION:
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
    store = HostStateStore(state_file())
    state = store.load()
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
        reply = asyncio.run(
            GatewayClient(gateway.url, settings.token).rename(state.bridge_id, name)
        )
    except GatewayUnreachable as error:
        print(f"Couldn't rename: {error}.\n{by_hand}", file=sys.stderr)
        return UNREACHABLE
    except GatewayError as error:
        if error.code == GatewayErrorCode.NAME_TAKEN:
            print(f"Couldn't rename: {error}", file=sys.stderr)
            return NAME_TAKEN
        refusal = error.code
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
        store.rename(gateway, reply.name)
    except StateError as error:
        # The gateway has the new name already, so its command for the old one would fail.
        print(
            f"The gateway at {gateway.url} has this host as {reply.name} now, but {error} Fix that, then run "
            "`agent-bridge check`, which saves the gateway's name.",
            file=sys.stderr,
        )
        return SAVE_FAILED
    print(f"The gateway at {gateway.url} has this host as {reply.name}.")
    return OK


def _unenroll() -> int:
    store = HostStateStore(state_file())
    state = store.load()
    gateway = state.gateway if state else None
    if state is None or gateway is None:
        print("Not enrolled with a gateway.")
        return OK
    by_hand = f"Remove it on the gateway host with: sudo mcp-gateway bridges remove {gateway.name}"
    try:
        token = _settings(for_service=False).token
        asyncio.run(GatewayClient(gateway.url, token).unenroll(state.bridge_id))
    except _Refused as error:
        print(f"{error}\n{by_hand}", file=sys.stderr)
        return OK
    except GatewayUnreachable as error:
        print(f"Couldn't leave the gateway: {error}.\n{by_hand}", file=sys.stderr)
        return OK
    except GatewayError as error:
        # Already removed there, or it has another token for this host (401). Only the
        # gateway's own code says removed: its other 404s, or another server's, don't.
        if error.code != GatewayErrorCode.NOT_ENROLLED:
            print(f"The gateway refused: {error}\n{by_hand}", file=sys.stderr)
            return OK
    store.save(state.model_copy(update={"gateway": None}))
    print(
        f"Left the gateway at {gateway.url}; {gateway.name} is no longer one of its hosts."
    )
    return OK
