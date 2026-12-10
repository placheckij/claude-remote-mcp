import asyncio
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from fake_bridge import Hosts, hosts_in
from hang_limit import pytest_runtest_call  # noqa: F401 - the hook bounds async tests
from mcp_gateway.fleet import Fleet


@pytest.fixture(autouse=True)
def no_settings_from_the_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    # Settings reads MCP_GATEWAY_* even when built directly; keep the caller's own out.
    for name in list(os.environ):
        if name.startswith("MCP_GATEWAY_"):
            monkeypatch.delenv(name)


@pytest.fixture
def hosts(tmp_path: Path) -> Hosts:
    """Fake agent-bridges over a registry in tmp_path, with no host listed yet."""
    return hosts_in(tmp_path)


@pytest.fixture
def fleet(hosts: Hosts) -> Iterator[Fleet]:
    """A real Fleet over `hosts`, with "mac" listed; add others with hosts.add."""
    hosts.add("mac")
    fleet = hosts.fleet()
    yield fleet
    asyncio.run(fleet.aclose())
