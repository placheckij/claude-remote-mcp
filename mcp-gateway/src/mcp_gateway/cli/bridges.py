"""`mcp-gateway bridges …`: adds, lists, renames and removes agent hosts in bridges.json
(state/registry.py)."""

import asyncio
import os
import re
import sys
from collections.abc import Callable
from urllib.parse import urlsplit

from mcp_gateway.bridge import AgentBridge, BridgeError, Info, ask_info
from mcp_gateway.cli.common import Refused
from mcp_gateway.fleet import Fleet, Host, version_problem
from mcp_gateway.fleet.ids import HOST_NAME
from mcp_gateway.state.registry import Registry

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
    info = asyncio.run(_info(connect, url, token))
    if name is None:
        name = info.name
        # The bridge names itself after its hostname, which may not fit a host name here.
        if not re.fullmatch(HOST_NAME, name):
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


async def _info(
    connect: Callable[[str, str], AgentBridge], url: str, token: str
) -> Info:
    try:
        return await ask_info(connect, url, token)
    except BridgeError as error:
        if error.status == 404:
            raise Refused(
                f"{url} didn't answer /info (HTTP 404): is it an agent-bridge?"
            ) from None
        raise Refused(f"Couldn't add it: {error}") from None


def list_hosts(registry: Registry, connect: Callable[[str, str], AgentBridge]) -> None:
    if not registry.bridges:
        print("No agent hosts. Add one with: mcp-gateway bridges add <url>")
        return
    # Asked first, so it shows each host as it is now, e.g. right after an upgrade.
    answers = asyncio.run(_ask_all(Fleet(registry, connect)))
    names = max(len(host.name) for host, _ in answers)
    urls = max(len(host.url) for host, _ in answers)
    for host, answer in answers:
        about = []
        # What it said last: just now, or before for one that doesn't answer.
        if host.api_version is not None:
            platform = f"{host.platform}, " if host.platform else ""
            about.append(f"{platform}API {host.api_version}")
            if host.bridge_version:
                about[0] += f", agent-bridge {host.bridge_version}"
        if isinstance(answer, BridgeError):
            about.append(f"not answering: {answer}")
        print(f"{host.name:<{names}}  {host.url:<{urls}}  {'; '.join(about)}")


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
