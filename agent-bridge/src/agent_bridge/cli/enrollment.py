"""enroll, rename and unenroll: this host's record at the gateway."""

import asyncio
import sys

from agent_bridge.cli.common import (
    FAILED,
    INVALID,
    NAME_TAKEN,
    NOT_KNOWN,
    OK,
    OUTDATED,
    SAVE_FAILED,
    UNREACHABLE,
    _format,
    _Refused,
    _settings,
)
from agent_bridge.config import Settings, check_name_format
from agent_bridge.gateway import (
    GatewayError,
    GatewayUnreachable,
    enroll,
    parse_enrollment,
    rename_host,
    report_address,
    unenroll,
)
from agent_bridge.host import API_VERSION
from agent_bridge.state import (
    Gateway,
    State,
    StateError,
    load,
    load_or_create,
    rename,
    save,
    state_file,
)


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
