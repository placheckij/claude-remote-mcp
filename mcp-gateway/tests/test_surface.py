"""What claude.ai sees of the gateway: its instructions and its tools (names, schemas,
descriptions, annotations). Compared with tests/snapshots/surface.json, so a change to it is
always a deliberate one.

To accept a change: MCP_GATEWAY_UPDATE_SNAPSHOT=1, run this test, commit the file.
"""

import inspect
import json
import os
from pathlib import Path

import pytest

from fake_bridge import Hosts
from gateway_client import gateway, rpc

# Read at import: the autouse fixture in conftest.py removes MCP_GATEWAY_* before each test.
UPDATE = os.environ.get("MCP_GATEWAY_UPDATE_SNAPSHOT") == "1"
SNAPSHOT = Path(__file__).parent / "snapshots" / "surface.json"

INITIALIZE = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "t", "version": "1"},
}


@pytest.fixture
def surface(hosts: Hosts) -> dict:
    hosts.add("mac")
    with gateway(hosts) as client:

        def result(method: str, params: dict) -> dict:
            response = rpc(client, method, params)
            assert response.status_code == 200, response.text
            return response.json()["result"]

        tools = result("tools/list", {})["tools"]
        # Python 3.13 strips docstrings' indentation and 3.11 keeps it; the words are what count.
        for tool in tools:
            tool["description"] = inspect.cleandoc(tool["description"])
        return {
            "instructions": result("initialize", INITIALIZE)["instructions"],
            "tools": tools,
        }


def test_what_claude_ai_sees_is_unchanged(surface: dict) -> None:
    if UPDATE:
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(json.dumps(surface, indent=2, sort_keys=True) + "\n")
    expected = json.loads(SNAPSHOT.read_text())
    assert surface == expected, (
        "The tools or instructions claude.ai sees changed. If that is intended, rerun with "
        "MCP_GATEWAY_UPDATE_SNAPSHOT=1 and commit tests/snapshots/surface.json."
    )
