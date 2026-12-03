#!/usr/bin/env python3
"""Checks that mcp-gateway and agent-bridge from different checkouts work together.

Runs each pairing (gateway / bridge: new / new, new / old, old / new), each with
MCP_GATEWAY_PROJECTS_ROOT set and unset. The bridge runs against a stand-in herdr
(fake_herdr.py); the gateway takes a static token. Each run calls the MCP tools over
JSON-RPC and checks the replies and the herdr commands they led to. What a reply should
say follows from the bridge under test: one without /info can't look up project names.
With this branch's bridge, it then enrolls and renames itself (`agent-bridge rename`): an
older gateway may lack that route, and the bridge must then say how to rename it there.

    python3 .github/compat/check.py --new . --old-gateway ../old-gateway --old-bridge ../old-bridge

Each checkout needs its .venv (`uv sync --all-packages --frozen`). Standard library only.
"""

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
BRIDGE_TOKEN = "b" * 32
GATEWAY_TOKEN = "g" * 32
START_TIMEOUT_S = 30
# Agents herdr already runs: one in a project, one outside every root.
OUTSIDE = "/elsewhere/tool"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--new", type=Path, required=True, help="checkout of this branch"
    )
    parser.add_argument(
        "--old-gateway", type=Path, required=True, help="checkout of the old gateway"
    )
    parser.add_argument(
        "--old-bridge", type=Path, required=True, help="checkout of the old bridge"
    )
    args = parser.parse_args()
    gateways = {"new": args.new.resolve(), "old": args.old_gateway.resolve()}
    bridges = {"new": args.new.resolve(), "old": args.old_bridge.resolve()}
    failed = []
    for gateway, bridge in (("new", "new"), ("new", "old"), ("old", "new")):
        for root_set in (True, False):
            name = f"gateway {gateway} / bridge {bridge}, projects root {'set' if root_set else 'unset'}"
            print(f"\n== {name}", flush=True)
            run = Run(
                gateways[gateway],
                bridges[bridge],
                root_set,
                old_gateway=gateway == "old",
                new_bridge=bridge == "new",
            )
            if not run.check():
                failed.append(name)
    print()
    for name in failed:
        print(f"FAILED: {name}")
    print("All pairings passed." if not failed else f"{len(failed)} run(s) failed.")
    return 1 if failed else 0


class Skip(Exception):
    """The old gateway can't run in this setup, e.g. one that needs a projects root."""


class Run:
    def __init__(
        self,
        gateway: Path,
        bridge: Path,
        root_set: bool,
        old_gateway: bool,
        new_bridge: bool,
    ):
        self.gateway_dir = gateway
        self.bridge_dir = bridge
        self.root_set = root_set
        # Only the old gateway may skip: this branch's must run in every setup.
        self.old_gateway = old_gateway
        self.new_bridge = new_bridge
        self.failures = 0

    def check(self) -> bool:
        with tempfile.TemporaryDirectory() as tmp:
            # Resolved: the bridge reports resolved paths (/var is /private/var on macOS).
            self.tmp = Path(tmp).resolve()
            self.root = self.tmp / "projects"
            for folder in ("alpha/api", "beta"):
                (self.root / folder).mkdir(parents=True)
            self.herdr_log = self.tmp / "herdr.log"
            self.herdr_log.touch()
            self.write_herdr_state()
            self.processes: list[subprocess.Popen] = []
            try:
                self.start_bridge()
                self.start_gateway()
                self.run_checks()
            except Skip as reason:
                print(f"skipped: {reason}")
            except Exception as error:  # noqa: BLE001 - any error fails this check
                self.fail(f"{type(error).__name__}: {error}")
            finally:
                for process in self.processes:
                    process.terminate()
                for process in self.processes:
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        # Stuck finishing a request: kill it, so the logs still print.
                        process.kill()
                        process.wait()
                if self.failures:
                    for log in sorted(self.tmp.glob("*.out")):
                        print(f"--- {log.name}\n{log.read_text()}")
        return self.failures == 0

    # --- Processes ---------------------------------------------------------------------

    def write_herdr_state(self) -> None:
        agents = [
            agent("w1:p1", "alpha-api", "working", str(self.root / "alpha/api")),
            agent("w2:p1", "tool", "idle", OUTSIDE),
        ]
        state = {"agents": agents, "workspaces": [], "next_workspace": 3}
        (self.tmp / "herdr.json").write_text(json.dumps(state))

    def start_bridge(self) -> None:
        herdr = self.tmp / "herdr"
        shutil.copy(HERE / "fake_herdr.py", herdr)
        herdr.chmod(0o755)
        self.bridge_url = f"http://127.0.0.1:{free_port()}"
        env = {
            "AGENT_BRIDGE_TOKEN": BRIDGE_TOKEN,
            "AGENT_BRIDGE_ALLOWED_ROOTS": str(self.root),
            "AGENT_BRIDGE_HERDR_BIN": str(herdr),
            "FAKE_HERDR_STATE": str(self.tmp / "herdr.json"),
            "FAKE_HERDR_LOG": str(self.herdr_log),
            # Not the user's own files at the platform's default paths (older bridges ignore these).
            "AGENT_BRIDGE_ENV_FILE": str(self.tmp / "bridge-env"),
            "AGENT_BRIDGE_STATE_FILE": str(self.tmp / "bridge-state.json"),
        }
        self.bridge_env = env
        process = self.serve(
            "bridge", self.bridge_dir, "agent_bridge.app:main", self.bridge_url, env
        )
        self.wait_until_up("bridge", process, f"{self.bridge_url}/info", BRIDGE_TOKEN)

    def start_gateway(self) -> None:
        self.gateway_url = f"http://127.0.0.1:{free_port()}"
        env = {
            "MCP_GATEWAY_OAUTH_PASSPHRASE": "compat-check-passphrase",
            "MCP_GATEWAY_STATE_DIR": str(self.tmp / "gateway-state"),
            "MCP_GATEWAY_TOKEN": GATEWAY_TOKEN,
            "MCP_GATEWAY_BRIDGE_URL": self.bridge_url,
            "MCP_GATEWAY_BRIDGE_TOKEN": BRIDGE_TOKEN,
            "MCP_GATEWAY_PUBLIC_HOST": "compat.invalid",
        }
        self.gateway_env = env
        if self.root_set:
            env["MCP_GATEWAY_PROJECTS_ROOT"] = str(self.root)
        process = self.serve(
            "gateway",
            self.gateway_dir,
            "mcp_gateway.server:main",
            self.gateway_url,
            env,
        )
        try:
            self.wait_until_up("gateway", process, f"{self.gateway_url}/healthz", None)
        except RuntimeError:
            output = (self.tmp / "gateway.out").read_text()
            if (
                self.old_gateway
                and not self.root_set
                and "MCP_GATEWAY_PROJECTS_ROOT" in output
            ):
                raise Skip("this gateway needs MCP_GATEWAY_PROJECTS_ROOT") from None
            raise

    def serve(
        self, name: str, checkout: Path, factory: str, url: str, env: dict
    ) -> subprocess.Popen:
        uvicorn = checkout / ".venv" / "bin" / "uvicorn"
        port = url.rsplit(":", 1)[1]
        with open(self.tmp / f"{name}.out", "w") as output:
            process = subprocess.Popen(
                [
                    str(uvicorn),
                    factory,
                    "--factory",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    port,
                ],
                cwd=self.tmp,
                env=self.environment(env),
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        # Stopped at the end of the run, even if it never came up.
        self.processes.append(process)
        return process

    def environment(self, env: dict) -> dict:
        """Run from the temporary folder, so neither side reads a .env from its checkout,
        and with no AGENT_BRIDGE_* or MCP_GATEWAY_* from the caller's environment."""
        inherited = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("AGENT_BRIDGE_", "MCP_GATEWAY_"))
        }
        return {**inherited, **env}

    def command(
        self, checkout: Path, program: str, args: list[str], env: dict
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(checkout / ".venv" / "bin" / program), *args],
            cwd=self.tmp,
            env=self.environment(env),
            capture_output=True,
            text=True,
            timeout=60,
        )

    def wait_until_up(
        self, name: str, process: subprocess.Popen, url: str, token: str | None
    ) -> None:
        deadline = time.monotonic() + START_TIMEOUT_S
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"the {name} exited with code {process.returncode}")
            try:
                http("GET", url, token)
                return
            except OSError:
                time.sleep(0.2)
        raise RuntimeError(f"the {name} didn't answer within {START_TIMEOUT_S} s")

    # --- Checks ------------------------------------------------------------------------

    def run_checks(self) -> None:
        status, _ = http("GET", f"{self.bridge_url}/info", BRIDGE_TOKEN)
        has_info = status == 200
        # A bridge without /info can't look up names; the gateway's projects root does.
        names_resolve = has_info or self.root_set
        print(f"bridge has /info: {has_info}")

        error, text = self.call("list_agents")
        alpha_api = "alpha/api" if names_resolve else str(self.root / "alpha/api")
        self.expect("list_agents answers", not error, text)
        self.expect("list_agents counts both agents", text.startswith("2 agents"), text)
        self.expect(
            "list_agents shows the project agent's folder",
            f"w1:p1 · alpha-api · working · {alpha_api}" in text,
            text,
        )
        self.expect(
            "list_agents shows the outside agent's path",
            f"w2:p1 · tool · idle · {OUTSIDE}" in text,
            text,
        )

        alpha = self.root / "alpha"
        (error, text), commands = self.call_logged("start_agent", project="alpha")
        if names_resolve:
            self.expect(
                "start_agent by name starts",
                not error and text.startswith("Started"),
                text,
            )
            self.expect(
                "start_agent by name reports the project",
                "· idle · alpha" in text,
                text,
            )
            self.expect(
                "start_agent by name starts in its folder",
                started_in(commands) == [str(alpha)],
                commands,
            )
            self.expect(
                "start_agent by name is named after it",
                started_as(commands) == ["alpha"],
                commands,
            )
        else:
            self.expect(
                "start_agent by name is refused",
                error and "absolute path" in text,
                text,
            )
            self.expect(
                "start_agent by name starts nothing",
                started_in(commands) == [],
                commands,
            )

        beta = self.root / "beta"
        (error, text), commands = self.call_logged(
            "start_agent", project=str(beta), name="Beta test"
        )
        self.expect(
            "start_agent by path starts", not error and text.startswith("Started"), text
        )
        self.expect(
            "start_agent by path starts in it",
            started_in(commands) == [str(beta)],
            commands,
        )
        self.expect(
            "start_agent by path takes the name",
            started_as(commands) == ["beta-test"],
            commands,
        )
        # The released versions know Remote Control too, so every pairing turns it on. A bridge from before
        # Remote Control and the gateway's "update" note are covered by mcp-gateway's tests.
        self.expect(
            "start_agent by path turns on Remote Control",
            remote_controlled(commands) == [True],
            commands,
        )
        self.expect(
            "start_agent by path doesn't say Remote Control is off",
            "Remote Control is off" not in text,
            text,
        )

        (error, text), commands = self.call_logged("start_agent", project="nope")
        self.expect("start_agent with a bad name is refused", error, text)
        self.expect(
            "start_agent with a bad name starts nothing",
            started_in(commands) == [],
            commands,
        )

        # An older gateway has no broadcast.
        if not self.old_gateway:
            self.check_broadcast()

        if self.new_bridge:
            self.check_rename()

    def check_broadcast(self) -> None:
        """An emergency broadcast from the owner: a bridge that knows message types queues it
        into every agent it may control, the working one too; an older one takes it as the
        owner's prompt, so the working agent refuses it. Both name the agent outside every
        root (w2:p1), which no bridge lets a prompt reach."""
        schemas = self.bridge_dir / "agent-bridge/src/agent_bridge/schemas.py"
        knows_types = "EMERGENCY_BROADCAST" in schemas.read_text()
        state = json.loads((self.tmp / "herdr.json").read_text())
        ids = sorted(
            agent["pane_id"] for agent in state["agents"] if agent["cwd"] != OUTSIDE
        )
        (error, text), commands = self.call_logged(
            "emergency_broadcast", text="stop", sender="owner"
        )
        prompts = {
            command[2]: command[3:]
            for command in commands
            if command[:2] == ["agent", "prompt"]
        }
        self.expect("emergency_broadcast answers", not error, text)
        if knows_types:
            reached = f"Sent to {len(ids)} agents.\nNot received by 1 agent: w2:p1."
            self.expect(
                "emergency_broadcast reaches every agent it may control",
                text == reached,
                text,
            )
            self.expect(
                "emergency_broadcast types it into them",
                sorted(prompts) == ids,
                commands,
            )
            self.expect(
                "emergency_broadcast is queued with its prefix",
                all(
                    rest == ["[broadcast from owner] stop"] for rest in prompts.values()
                ),
                commands,
            )
        else:
            missed = f"Sent to {len(ids) - 1} agents.\nNot received by 2 agents: w1:p1, w2:p1."
            self.expect(
                "emergency_broadcast names the working agent", text == missed, text
            )
            self.expect(
                "emergency_broadcast types it into the others",
                sorted(prompts) == [i for i in ids if i != "w1:p1"],
                commands,
            )
            self.expect(
                "emergency_broadcast reaches the others as the owner's prompt",
                all(
                    rest[0] == "stop" and "--wait" in rest for rest in prompts.values()
                ),
                commands,
            )

    def check_rename(self) -> None:
        """Enrolls the bridge, then renames it from the bridge: this branch's gateway must
        take it; an older one may lack the route, and the bridge must then exit 6 with the
        command to run on the gateway host, renaming nothing."""
        port = self.gateway_url.rsplit(":", 1)[1]
        opened = self.command(
            self.gateway_dir,
            "mcp-gateway",
            ["enroll", "--address", "127.0.0.1", "--port", port],
            self.gateway_env,
        )
        string = next(
            (
                word.strip("'")
                for word in opened.stdout.split()
                if word.startswith("'crm1@")
            ),
            None,
        )
        if string is None:
            self.fail(
                f"mcp-gateway enroll printed no enrollment string\n      got: {opened.stdout}{opened.stderr}"
            )
            return
        bridge_port = self.bridge_url.rsplit(":", 1)[1]
        env = {
            **self.bridge_env,
            "AGENT_BRIDGE_HOST": "127.0.0.1",
            "AGENT_BRIDGE_PORT": bridge_port,
            "AGENT_BRIDGE_NAME": "compat",
        }
        enrolled = self.command(
            self.bridge_dir, "agent-bridge", ["enroll", string], env
        )
        self.expect(
            "agent-bridge enroll enrolls",
            enrolled.returncode == 0,
            enrolled.stdout + enrolled.stderr,
        )

        renamed = self.command(
            self.bridge_dir, "agent-bridge", ["rename", "studio"], env
        )
        output = renamed.stdout + renamed.stderr
        name = json.loads((self.tmp / "bridge-state.json").read_text())["gateway"][
            "name"
        ]
        hosts = self.command(
            self.gateway_dir, "mcp-gateway", ["bridges", "list"], self.gateway_env
        ).stdout
        if renamed.returncode == 0 or not self.old_gateway:
            self.expect("agent-bridge rename renames", renamed.returncode == 0, output)
            self.expect("agent-bridge rename saves the name", name == "studio", name)
            self.expect(
                "the gateway has the new name",
                "studio" in hosts and "compat" not in hosts,
                hosts,
            )
        else:
            self.expect(
                "agent-bridge rename says the gateway is too old",
                renamed.returncode == 6,
                output,
            )
            self.expect(
                "agent-bridge rename prints the gateway's command",
                "sudo mcp-gateway bridges rename compat studio" in output,
                output,
            )
            self.expect("agent-bridge rename keeps the name", name == "compat", name)
            self.expect(
                "the gateway keeps the name",
                "compat" in hosts and "studio" not in hosts,
                hosts,
            )

    def call(self, tool: str, **arguments) -> tuple[bool, str]:
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
        status, reply = http("POST", f"{self.gateway_url}/mcp", GATEWAY_TOKEN, body)
        if status != 200:
            raise RuntimeError(f"{tool}: HTTP {status}: {reply}")
        result = json.loads(reply)["result"]
        return result.get("isError", False), result["content"][0]["text"]

    def call_logged(
        self, tool: str, **arguments
    ) -> tuple[tuple[bool, str], list[list[str]]]:
        """The reply, and the herdr commands the call led to."""
        seen = len(self.herdr_log.read_text().splitlines())
        reply = self.call(tool, **arguments)
        lines = self.herdr_log.read_text().splitlines()[seen:]
        return reply, [json.loads(line) for line in lines]

    def expect(self, what: str, passed: bool, detail: object) -> None:
        if passed:
            print(f"ok    {what}")
        else:
            self.fail(f"{what}\n      got: {detail}")

    def fail(self, message: str) -> None:
        self.failures += 1
        print(f"FAIL  {message}")


def agent(pane_id: str, name: str, status: str, cwd: str) -> dict:
    return {
        "pane_id": pane_id,
        "workspace_id": pane_id.split(":")[0],
        "name": name,
        "agent_status": status,
        "cwd": cwd,
        "foreground_cwd": cwd,
        "terminal_title_stripped": "claude",
    }


def started_in(commands: list[list[str]]) -> list[str]:
    """The folders herdr was asked to create a workspace in."""
    return [
        c[c.index("--cwd") + 1] for c in commands if c[:2] == ["workspace", "create"]
    ]


def started_as(commands: list[list[str]]) -> list[str]:
    """The names herdr was asked to start agents with."""
    return [c[2] for c in commands if c[:2] == ["agent", "start"]]


def remote_controlled(commands: list[list[str]]) -> list[bool]:
    """Whether each agent herdr was asked to start has Remote Control."""
    return ["--remote-control" in c for c in commands if c[:2] == ["agent", "start"]]


def http(
    method: str, url: str, token: str | None, body: dict | None = None
) -> tuple[int, str]:
    """Status and body; raises OSError only when nothing answered."""
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


if __name__ == "__main__":
    sys.exit(main())
