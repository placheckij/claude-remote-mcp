"""`mcp-gateway bridges …`: adds, lists, renames and removes agent hosts in bridges.json
(state/registry.py)."""

import asyncio
import os
import re
import sys
from collections.abc import Callable
from urllib.parse import urlsplit

from mcp_gateway.bridge import AgentBridge, BridgeError, Info
from mcp_gateway.cli.common import Refused
from mcp_gateway.fleet import Fleet, Host, version_problem
from mcp_gateway.state.registry import NAME_PATTERN, Registry

EXAMPLE_URL = "http://192.168.1.20:8765"


def add(
    registry: Registry,
    url: str,
    name: str | None,
    ask_token: Callable[[str], str],
    connect: Callable[[str, str], AgentBridge],
) -> None:
    url = url.rstrip("/")
    try:
        parts = urlsplit(url)
        _ = parts.port  # parsed only when read; raises on e.g. ":87a5"
    except ValueError:
        parts = None
    if (
        not parts
        or parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.path
        or parts.query
    ):
        raise Refused(f"Give the agent-bridge's address, like {EXAMPLE_URL}.")
    # From the environment for a run without a terminal, e.g. setup.sh with
    # sudo --preserve-env=AGENT_BRIDGE_TOKEN; never from the command line, where others see it.
    token = os.environ.get("AGENT_BRIDGE_TOKEN", "").strip()
    if not token:
        try:
            token = ask_token(
                "agent-bridge token (AGENT_BRIDGE_TOKEN on the agent host): "
            ).strip()
        except (EOFError, KeyboardInterrupt):
            # No terminal to ask on (stdin closed), Ctrl-D or Ctrl-C.
            token = ""
    if not token:
        raise Refused(
            "The token is needed: AGENT_BRIDGE_TOKEN in the agent host's settings."
        )
    # It goes in an HTTP header, which takes printable ASCII only; a typo shouldn't end in a traceback.
    if not (token.isascii() and token.isprintable()):
        raise Refused(
            "That isn't an agent-bridge token: it has characters other than printable ASCII."
        )
    info = asyncio.run(_info(url, connect(url, token)))
    if name is None:
        name = info.name
        # The bridge names itself after its hostname, which may not fit a host name here.
        if not re.fullmatch(NAME_PATTERN, name):
            raise Refused(
                f"The agent-bridge calls itself {name!r}, which can't name a host here. "
                "Give it one with --name, like --name mac."
            )
    registry.add(name, url, token, info.answer)
    print(
        f"Added {name} ({info.platform}, agent-bridge {info.bridge_version}) at {url}."
    )
    if problem := version_problem(name, info.api_version):
        print(
            f"{problem} Until then it shows in list_agents, but isn't called.",
            file=sys.stderr,
        )


async def _info(url: str, bridge: AgentBridge) -> Info:
    try:
        return await bridge.info()
    except BridgeError as error:
        if error.status == 404:
            raise Refused(
                f"{url} didn't answer /info (HTTP 404): is it an agent-bridge?"
            ) from None
        raise Refused(f"Couldn't add it: {error}") from None
    finally:
        await bridge.aclose()


def list_hosts(registry: Registry, connect: Callable[[str, str], AgentBridge]) -> None:
    if not registry.bridges:
        print("No agent hosts. Add one with: mcp-gateway bridges add <url>")
        return
    # Asked first, so it shows each host as it is now, e.g. right after an upgrade.
    answers = {
        host.record.bridge_id: answer
        for host, answer in asyncio.run(_ask_all(Fleet(registry, connect)))
    }
    names = max(len(bridge.name) for bridge in registry.bridges)
    urls = max(len(bridge.url) for bridge in registry.bridges)
    for bridge in registry.bridges:
        about = []
        # What it said last: just now, or before for one that doesn't answer.
        if (info := bridge.info) is not None:
            platform = f"{info['platform']}, " if "platform" in info else ""
            about.append(f"{platform}API {info['api_version']}")
            if "bridge_version" in info:
                about[0] += f", agent-bridge {info['bridge_version']}"
        if isinstance(answer := answers.get(bridge.bridge_id), BridgeError):
            about.append(f"not answering: {answer}")
        print(f"{bridge.name:<{names}}  {bridge.url:<{urls}}  {'; '.join(about)}")


async def _ask_all(fleet: Fleet) -> list[tuple[Host, Info | BridgeError]]:
    try:
        return await fleet.ask_all()
    finally:
        await fleet.aclose()


def rename(registry: Registry, name: str, new_name: str) -> None:
    registry.rename(name, new_name)
    print(f"Renamed {name} to {new_name}.")


def remove(registry: Registry, name: str) -> None:
    registry.remove(name)
    print(f"Removed {name}.")
