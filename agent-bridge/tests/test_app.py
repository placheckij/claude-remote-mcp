import asyncio
import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import psutil
import pytest
from fastapi.testclient import TestClient

from agent_bridge import app as app_module, host
from agent_bridge.agents.errors import AgentError
from agent_bridge.agents.policy.accounts import Accounts
from agent_bridge.app import build_services, create_app
from agent_bridge.gateway import AddressKeeper
from agent_bridge.herdr import Herdr, HerdrError, subprocess_runner
from agent_bridge.host import host_name, platform_name
from agent_bridge.infra.paths import agents_file
from agent_bridge.restore import Watcher
from agent_bridge.saved.models import SavedAgent, SavedAgents
from agent_bridge.saved.store import SavedAgentsStore
from agent_bridge.settings import Settings
from agent_bridge.state import Gateway, State, StateError
from fakes import FakeRunner, err, ok
from stores import load_agents as load, save_agents as save

TOKEN = "t" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}
# A real permission prompt, as herdr reads a blocked agent's screen.
PERMISSION = (Path(__file__).parent / "screens" / "macos-permission.txt").read_text(
    encoding="utf-8"
)


def agent(
    pane_id: str = "w1:p1", status: str = "idle", cwd: str = "/tmp/project"
) -> dict:
    return {
        "agent": "claude",
        "agent_status": status,
        "cwd": cwd,
        "foreground_cwd": cwd,
        "name": "probe",
        "pane_id": pane_id,
        "terminal_title_stripped": "repo-1",
        "workspace_id": pane_id.split(":")[0],
    }


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "project").mkdir()
    return tmp_path


def client(runner: FakeRunner, root: Path, **overrides) -> TestClient:
    # Trust writes are covered in test_trust.py; keep these tests off the real config.
    overrides.setdefault("trust_root", root / "no-trust-writes")
    settings = Settings(token=TOKEN, allowed_roots=(root.resolve(),), **overrides)
    return TestClient(create_app(settings, Herdr(runner=runner)))


def test_rejects_missing_and_wrong_token(root: Path) -> None:
    c = client(FakeRunner({}), root)
    for headers in ({}, {"Authorization": "Bearer nope"}):
        response = c.get("/agents", headers=headers)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    "path", ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"]
)
def test_api_docs_are_not_served(root: Path, path: str) -> None:
    # FastAPI's doc routes skip app-level dependencies, so they would answer without a token.
    assert client(FakeRunner({}), root).get(path).status_code == 404


@pytest.mark.parametrize(
    "agent_id", ["--help", "-h", "w1", "w1:p1;x", "p1:w1", "w1:p1:p2", "w 1:p1"]
)
def test_malformed_agent_ids_never_reach_herdr(root: Path, agent_id: str) -> None:
    # A leading "-" would reach herdr's argv as an option.
    runner = FakeRunner({})
    c = client(runner, root)
    for method, path in [
        ("GET", ""),
        ("GET", "/output"),
        ("POST", "/keys"),
        ("PATCH", ""),
        ("DELETE", ""),
    ]:
        body = (
            {"keys": ["1"]}
            if path == "/keys"
            else {"name": "x"}
            if method == "PATCH"
            else None
        )
        response = c.request(
            method, f"/agents/{agent_id}{path}", headers=AUTH, json=body
        )
        assert response.status_code == 422, (method, path, response.text)
    assert runner.calls == []


def test_lists_agents_as_summaries(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "list"): ok({"agents": [agent()]}),
            ("agent", "read"): (0, "⏺ Done.\n", ""),
        }
    )
    response = client(runner, root).get("/agents", headers=AUTH)
    assert response.json() == [
        {
            "id": "w1:p1",
            "name": "probe",
            "title": "repo-1",
            "status": "idle",
            "cwd": "/tmp/project",
            "workspace_id": "w1",
            "question": None,
            "project": None,
            "account": None,
            "context": None,
        }
    ]


ASKED = "⏺ The fix is ready.\n  Do you want me to commit it?\n✻ Baked for 3s\n"


def test_an_idle_agent_that_asked_something_says_what(root: Path) -> None:
    # Herdr calls an agent that ended its turn with a question idle, like any other.
    runner = FakeRunner(
        {
            ("agent", "list"): ok(
                {"agents": [agent(), agent("w2:p1", status="working")]}
            ),
            ("agent", "get"): ok({"agent": agent()}),
            ("agent", "read"): (0, ASKED, ""),
        }
    )
    c = client(runner, root)
    listed = c.get("/agents", headers=AUTH).json()
    assert [a["question"] for a in listed] == ["Do you want me to commit it?", None]
    assert (
        c.get("/agents/w1:p1", headers=AUTH).json()["question"]
        == "Do you want me to commit it?"
    )
    # Only finished agents are read, unwrapped so a long question comes back whole.
    reads = runner.called("agent", "read")
    assert [call[2] for call in reads] == ["w1:p1", "w1:p1"]
    assert all(call[call.index("--source") + 1] == "recent-unwrapped" for call in reads)


def test_a_failed_read_leaves_the_question_out(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "list"): ok({"agents": [agent()]}),
            ("agent", "read"): err("cli_failed"),
        }
    )
    response = client(runner, root).get("/agents", headers=AUTH)
    assert response.status_code == 200
    assert (
        response.json()[0]["status"] == "idle"
        and response.json()[0]["question"] is None
    )


def test_a_prompt_that_ends_in_a_question_reports_it(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent(cwd=str(root / "project"))}),
            ("agent", "prompt"): ok(
                {"agent": agent(cwd=str(root / "project"), status="done")}
            ),
            ("agent", "read"): (0, ASKED, ""),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "fix it", "timeout_s": 5}
    )
    assert response.json()["agent"]["question"] == "Do you want me to commit it?"


def test_unknown_agent_is_404(root: Path) -> None:
    runner = FakeRunner({("agent", "get"): err("agent_not_found")})
    response = client(runner, root).get("/agents/w9:p1", headers=AUTH)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "agent_not_found"


def test_output_keeps_the_tail_when_capped(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent()}),
            ("agent", "read"): (0, "a" * 50 + "END", ""),
        }
    )
    response = client(runner, root, max_output_chars=10).get(
        "/agents/w1:p1/output", headers=AUTH
    )
    assert response.json() == {
        "text": "a" * 7 + "END",
        "truncated": True,
        "source": "screen",
    }


def test_output_of_a_busy_agent_falls_back_to_the_visible_screen(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent(status="blocked")}),
            ("agent", "read", "w1:p1", "--lines", "500", "--source", "visible"): (
                0,
                "Allow rm?\n",
                "",
            ),
            ("agent", "read", "w1:p1", "--lines", "41", "--source", "recent"): err(
                "agent_not_idle"
            ),
            ("agent", "read", "w1:p1", "--lines", "41", "--source", "visible"): (
                0,
                "Allow rm?\n",
                "",
            ),
        }
    )
    response = client(runner, root).get("/agents/w1:p1/output", headers=AUTH)
    assert response.json() == {
        "text": "Allow rm?",
        "truncated": False,
        "source": "screen",
    }


SCREEN = "\n".join(f"line {n}" for n in range(1, 61)) + "\n"


def test_output_comes_from_the_screen_when_it_holds_enough(root: Path) -> None:
    # herdr takes ~37 ms per line of history above the screen: 16 s for the 500 lines this
    # used to read, on top of every prompt's wait.
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent()}),
            ("agent", "read"): (0, SCREEN, ""),
        }
    )
    response = client(runner, root).get("/agents/w1:p1/output?lines=20", headers=AUTH)
    assert response.json()["text"].splitlines() == [f"line {n}" for n in range(41, 61)]
    assert runner.called("agent", "read") == [
        [
            "agent",
            "read",
            "w1:p1",
            "--lines",
            "500",
            "--source",
            "visible",
            "--format",
            "text",
        ]
    ]


def test_output_reads_history_only_for_what_the_screen_lacks(root: Path) -> None:
    screen = "\n".join(f"line {n}" for n in range(71, 101)) + "\n"
    history = "\n".join(f"line {n}" for n in range(1, 101)) + "\n"
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent()}),
            ("agent", "read", "w1:p1", "--lines", "500", "--source", "visible"): (
                0,
                screen,
                "",
            ),
            # The screen's 30 rows plus the 60 lines wanted.
            ("agent", "read", "w1:p1", "--lines", "90", "--source", "recent"): (
                0,
                history,
                "",
            ),
        }
    )
    response = client(runner, root).get("/agents/w1:p1/output?lines=60", headers=AUTH)
    assert response.json()["text"].splitlines() == [f"line {n}" for n in range(41, 101)]


def test_visible_read_failures_are_not_retried(root: Path) -> None:
    runner = FakeRunner({("agent", "read"): err("agent_not_idle")})
    response = client(runner, root).get(
        "/agents/w1:p1/output?source=visible", headers=AUTH
    )
    assert response.status_code == 502
    assert len(runner.called("agent", "read")) == 1


def test_prompt_waits_then_returns_status_and_output(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="idle", cwd=str(root / "project"))}
            ),
            ("agent", "prompt"): ok({"agent": agent(status="done")}),
            ("agent", "read"): (0, "OK\n", ""),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "hi", "timeout_s": 30}
    )
    body = response.json()
    assert body["agent"]["status"] == "done"
    assert body["output"]["text"] == "OK"
    assert body["timed_out"] is False
    assert runner.called("agent", "prompt")[0] == [
        "agent",
        "prompt",
        "w1:p1",
        "hi",
        "--wait",
        "--timeout",
        "30000",
    ]


def test_prompt_to_a_blocked_agent_is_refused_without_typing(root: Path) -> None:
    # herdr types the text and presses Enter, which would pick the highlighted answer
    # (often "Yes") of the pending question.
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="blocked", cwd=str(root / "project"))}
            ),
            ("agent", "read"): (0, PERMISSION, ""),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "hi"}
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "agent_blocked"
    assert "answer_agent" in error["message"]
    assert runner.called("agent", "prompt") == []


def test_prompt_timeout_reports_still_working(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "prompt"): err("timeout"),
            # Idle when the prompt is sent, still working on it when the wait runs out.
            ("agent", "get"): [
                ok({"agent": agent(status="idle", cwd=str(root / "project"))}),
                ok({"agent": agent(status="working", cwd=str(root / "project"))}),
            ],
            ("agent", "read"): (0, "thinking", ""),
        }
    )
    body = (
        client(runner, root)
        .post("/agents/w1:p1/prompt", headers=AUTH, json={"text": "hi"})
        .json()
    )
    assert body["timed_out"] is True
    assert body["agent"]["status"] == "working"


def test_wait_returns_once_the_agent_settles(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent(status="working")}),
            ("agent", "wait"): ok({"agent": agent(status="done")}),
            ("agent", "read"): (0, "All tests pass\n", ""),
        }
    )
    body = (
        client(runner, root)
        .post("/agents/w1:p1/wait", headers=AUTH, json={"timeout_s": 60, "lines": 5})
        .json()
    )
    assert (body["agent"]["status"], body["output"]["text"], body["timed_out"]) == (
        "done",
        "All tests pass",
        False,
    )
    # A plain wait matches herdr's default settled states, not "working".
    assert runner.called("agent", "wait") == [
        ["agent", "wait", "w1:p1", "--timeout", "60000"]
    ]


def test_wait_timeout_reports_still_working(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "wait"): err("timeout"),
            ("agent", "get"): ok({"agent": agent(status="working")}),
            ("agent", "read"): (0, "thinking", ""),
        }
    )
    body = client(runner, root).post("/agents/w1:p1/wait", headers=AUTH, json={}).json()
    assert body["timed_out"] is True
    assert body["agent"]["status"] == "working"


def test_wait_after_an_answer_skips_the_stale_blocked_state(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent(status="blocked")}),
            ("agent", "wait", "w1:p1", "--until", "working"): ok(
                {"agent": agent(status="working")}
            ),
            ("agent", "wait", "w1:p1", "--timeout"): ok(
                {"agent": agent(status="idle")}
            ),
            ("agent", "read"): (0, "Done.", ""),
        }
    )
    body = (
        client(runner, root)
        .post(
            "/agents/w1:p1/wait",
            headers=AUTH,
            json={"timeout_s": 60, "expect_change": True},
        )
        .json()
    )
    assert body["agent"]["status"] == "idle"
    assert runner.called("agent", "wait") == [
        ["agent", "wait", "w1:p1", "--until", "working", "--timeout", "5000"],
        ["agent", "wait", "w1:p1", "--timeout", "55000"],
    ]


def test_wait_after_an_answer_without_a_change_reports_current_state(
    root: Path,
) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent(status="blocked")}),
            ("agent", "wait", "w1:p1", "--until", "working"): err("timeout"),
            ("agent", "wait", "w1:p1", "--timeout"): ok(
                {"agent": agent(status="blocked")}
            ),
            ("agent", "read"): (0, "Allow rm?", ""),
        }
    )
    body = (
        client(runner, root)
        .post(
            "/agents/w1:p1/wait",
            headers=AUTH,
            json={"timeout_s": 30, "expect_change": True},
        )
        .json()
    )
    assert (body["agent"]["status"], body["timed_out"]) == ("blocked", False)


def test_wait_for_unknown_agent_is_404(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): err("agent_not_found"),
            ("agent", "wait"): err("agent_not_found"),
        }
    )
    response = client(runner, root).post("/agents/w9:p9/wait", headers=AUTH, json={})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "agent_not_found"


@pytest.mark.parametrize("body", [{"timeout_s": 0}, {"timeout_s": 3601}, {"lines": 0}])
def test_wait_rejects_out_of_range_values(root: Path, body: dict) -> None:
    runner = FakeRunner({})
    assert (
        client(runner, root)
        .post("/agents/w1:p1/wait", headers=AUTH, json=body)
        .status_code
        == 422
    )
    assert runner.calls == []


def start_responses(trust_dialog: bool, running: int = 0) -> dict:
    return {
        ("agent", "list"): ok({"agents": [agent(f"w{i}:p1") for i in range(running)]}),
        ("workspace", "create"): ok(
            {"workspace": {"workspace_id": "w5"}, "root_pane": {"pane_id": "w5:p1"}}
        ),
        ("pane", "wait-output"): ok({"matched_line": "Yes, I trust this folder"})
        if trust_dialog
        else err("timeout"),
        ("agent", "start"): ok({"agent": agent("w5:p1")}),
        ("workspace", "close"): ok({"type": "ok"}),
    }


def claude_args(runner: FakeRunner, index: int = 0) -> list[str]:
    """The arguments the `index`th agent start gave claude, checked to end in
    `--session-id <uuid4>` and without it."""
    start = runner.called("agent", "start")[index]
    args = start[start.index("--") + 1 :]
    assert args[-2] == "--session-id"
    assert uuid.UUID(args[-1]).version == 4
    return args[:-2]


def test_start_uses_auto_mode_and_the_default_config(root: Path) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = client(runner, root).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "probe"},
    )
    assert response.status_code == 201
    assert response.json()["id"] == "w5:p1"
    create = runner.called("workspace", "create")[0]
    assert not any(arg.startswith("CLAUDE_CONFIG_DIR=") for arg in create)
    assert claude_args(runner) == ["--permission-mode", "auto", "--name", "probe"]
    assert not runner.called("workspace", "close")


def test_start_agent_pins_session_id(root: Path) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False))
    started = client(runner, root)
    for _ in range(2):
        assert (
            started.post(
                "/agents", headers=AUTH, json={"project": str(root / "project")}
            ).status_code
            == 201
        )
    # A fresh one for each agent, so a restore can resume exactly its conversation.
    first, second = (runner.called("agent", "start")[i][-1] for i in range(2))
    assert (
        claude_args(runner, 0)
        == claude_args(runner, 1)
        == ["--permission-mode", "auto"]
    )
    assert first != second


@pytest.mark.parametrize(
    "configured",
    [
        ("--continue",),
        ("-c",),
        ("--resume",),
        ("-r", "abc"),
        (f"--resume={uuid.uuid4()}",),
        ("--session-id", str(uuid.uuid4())),
        (f"--session-id={uuid.uuid4()}",),
    ],
)
def test_start_agent_pins_no_session_id_when_the_claude_args_pick_one(
    root: Path, configured: tuple[str, ...]
) -> None:
    # Claude Code refuses --session-id with --continue or --resume, and takes one id only.
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = client(runner, root, claude_args=configured).post(
        "/agents", headers=AUTH, json={"project": str(root / "project")}
    )
    assert response.status_code == 201
    start = runner.called("agent", "start")[0]
    assert start[start.index("--") + 1 :] == [*configured]


def start_with_remote_control(
    root: Path, runner: "FakeRunner", asked: bool, **overrides
) -> dict:
    response = client(runner, root, **overrides).post(
        "/agents",
        headers=AUTH,
        json={
            "project": str(root / "project"),
            "name": "Probe",
            "remote_control": asked,
        },
    )
    assert response.status_code == 201
    return response.json()


def test_start_turns_on_remote_control_named_like_the_agent(root: Path) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False))
    assert start_with_remote_control(root, runner, True)["remote_control"] == "on"
    assert claude_args(runner) == [
        "--permission-mode",
        "auto",
        "--name",
        "Probe",
        "--remote-control",
        "Probe",
    ]
    # The trust dialog and the policy notice are looked for in one wait.
    probe = runner.called("pane", "wait-output")[0]
    assert (
        probe[probe.index("--regex") + 1]
        == "Yes, I trust this folder|Remote Control is disabled"
    )


def test_start_without_remote_control_passes_no_flag(root: Path) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False))
    assert start_with_remote_control(root, runner, False)["remote_control"] == "off"
    assert claude_args(runner) == ["--permission-mode", "auto", "--name", "Probe"]
    assert "--match" in runner.called("pane", "wait-output")[0]


@pytest.mark.parametrize(
    "configured", [("--remote-control",), ("--remote-control=mine",)]
)
@pytest.mark.parametrize("asked", [True, False])
def test_remote_control_in_the_claude_args_is_not_passed_twice(
    root: Path, configured: tuple[str, ...], asked: bool
) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False))
    body = start_with_remote_control(root, runner, asked, claude_args=configured)
    # On for every agent, asked or not: the start says so.
    assert body["remote_control"] == "on"
    assert claude_args(runner) == [*configured, "--name", "Probe"]


def test_a_start_whose_organization_disables_remote_control_says_so(root: Path) -> None:
    runner = FakeRunner(
        {
            **start_responses(trust_dialog=False),
            ("pane", "wait-output"): ok(
                {
                    "matched_line": "  Remote Control is disabled by your organization's policy.",
                    "read": {
                        "text": "Welcome to Claude Code\n  Remote Control is disabled by your organization's policy.\n"
                    },
                }
            ),
        }
    )
    body = start_with_remote_control(root, runner, True)
    assert (body["id"], body["remote_control"]) == ("w5:p1", "blocked")
    assert not runner.called("workspace", "close")


def test_the_trust_dialog_wins_over_the_remote_control_notice(root: Path) -> None:
    runner = FakeRunner(
        {
            **start_responses(trust_dialog=False),
            ("pane", "wait-output"): ok(
                {
                    "matched_line": "Remote Control is disabled",
                    "read": {
                        "text": "Remote Control is disabled\n> 1. Yes, I trust this folder\n"
                    },
                }
            ),
        }
    )
    response = client(runner, root).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "remote_control": True},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "folder_not_trusted"


def test_a_match_herdr_doesnt_describe_is_taken_for_the_trust_dialog(
    root: Path,
) -> None:
    # herdr 0.8.0+ names the matched line; if it ever didn't, refusing is the safe guess:
    # the trust dialog defaults to "No, exit", so a prompt sent to it would quit Claude.
    runner = FakeRunner(
        {**start_responses(trust_dialog=False), ("pane", "wait-output"): ok({})}
    )
    response = client(runner, root).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "remote_control": True},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "folder_not_trusted"


def test_start_leaves_remote_control_off_for_gateways_that_dont_ask(root: Path) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = client(runner, root).post(
        "/agents", headers=AUTH, json={"project": str(root / "project")}
    )
    assert response.json()["remote_control"] == "off"
    assert "--remote-control" not in runner.called("agent", "start")[0]


def test_listed_agents_say_nothing_about_remote_control(root: Path) -> None:
    runner = FakeRunner(
        {("agent", "list"): ok({"agents": [agent()]}), ("agent", "read"): (0, "", "")}
    )
    assert (
        "remote_control"
        not in client(runner, root).get("/agents", headers=AUTH).json()[0]
    )


def test_start_passes_a_configured_claude_config_dir(root: Path) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False))
    config_dir = root / ".claude-agents"
    response = client(runner, root, claude_config_dir=config_dir).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "probe"},
    )
    assert response.status_code == 201
    assert f"CLAUDE_CONFIG_DIR={config_dir}" in runner.called("workspace", "create")[0]


def accounts_client(runner: FakeRunner, root: Path, **overrides) -> TestClient:
    """Work in root/work on the default config, personal everywhere else in root."""
    (root / "work" / "app").mkdir(parents=True)
    overrides.setdefault("claude_config_dir", root / ".claude-personal")
    return client(
        runner,
        root,
        accounts={
            "work": {"config_dir": None, "folders": [root / "work"]},
            "personal": {"config_dir": root / ".claude-personal", "folders": []},
        },
        **overrides,
    )


def start_config(runner: FakeRunner) -> str | None:
    create = runner.called("workspace", "create")[-1]
    found = [arg for arg in create if arg.startswith("CLAUDE_CONFIG_DIR=")]
    return found[0].removeprefix("CLAUDE_CONFIG_DIR=") if found else None


def test_start_uses_the_account_of_its_folder(root: Path) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False))
    c = accounts_client(runner, root)
    response = c.post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "work" / "app"), "name": "x"},
    )
    assert response.status_code == 201 and response.json()["account"] == "work"
    # The work login is Claude Code's default config: no CLAUDE_CONFIG_DIR at all.
    assert start_config(runner) is None
    response = c.post(
        "/agents", headers=AUTH, json={"project": str(root / "project"), "name": "x"}
    )
    # Outside every account's folders: AGENT_BRIDGE_CLAUDE_CONFIG_DIR, named after the
    # account with that config dir.
    assert response.json()["account"] == "personal"
    assert start_config(runner) == str(root / ".claude-personal")


def test_start_can_be_told_the_account(root: Path) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = accounts_client(runner, root).post(
        "/agents",
        headers=AUTH,
        json={
            "project": str(root / "work" / "app"),
            "name": "x",
            "account": " Personal ",
        },
    )
    assert response.status_code == 201 and response.json()["account"] == "personal"
    assert start_config(runner) == str(root / ".claude-personal")


def test_start_refuses_an_unknown_account(root: Path) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = accounts_client(runner, root).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "x", "account": "private"},
    )
    assert response.status_code == 422
    assert response.json()["error"] == {
        "code": "unknown_account",
        "message": "There is no account named 'private'. The accounts are personal, work.",
    }
    assert runner.calls == []


def test_an_unnamed_default_config_starts_without_an_account(root: Path) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = accounts_client(
        runner, root, claude_config_dir=root / ".claude-other"
    ).post(
        "/agents", headers=AUTH, json={"project": str(root / "project"), "name": "x"}
    )
    assert response.status_code == 201 and response.json()["account"] is None
    assert start_config(runner) == str(root / ".claude-other")


@pytest.fixture
def claude_process():
    """Starts a process standing in for an agent's Claude Code, with CLAUDE_CONFIG_DIR set
    to the folder given or (None) left out; returns its pid."""
    processes: list[subprocess.Popen] = []

    def start(config_dir: Path | None) -> int:
        env = {
            key: value
            for key, value in os.environ.items()
            if key != "CLAUDE_CONFIG_DIR"
        }
        # This test process lacks the marker, so only the stand-in's own environment has it.
        env["STAND_IN_CLAUDE"] = "1"
        if config_dir is not None:
            env["CLAUDE_CONFIG_DIR"] = str(config_dir)
        process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"], env=env
        )
        processes.append(process)
        # macOS can briefly refuse to read a just-started process's environment, or read it
        # empty or still as this process's (#97): wait for the marker, not just the variable.
        expected = None if config_dir is None else str(config_dir)
        deadline = time.monotonic() + 5
        while True:
            try:
                environ = psutil.Process(process.pid).environ()
                if (
                    environ.get("STAND_IN_CLAUDE") == "1"
                    and environ.get("CLAUDE_CONFIG_DIR") == expected
                ):
                    return process.pid
            except (psutil.Error, OSError):
                pass
            if time.monotonic() > deadline:
                pytest.fail(
                    f"could not read CLAUDE_CONFIG_DIR={expected} from the stand-in claude"
                )
            time.sleep(0.01)

    yield start
    for process in processes:
        process.kill()
        process.wait()


def process_info(pid: int, name: str = "claude") -> tuple[int, str, str]:
    """herdr's `pane process-info` with the agent's Claude Code under one of its MCP servers."""
    mcp_server = {"argv0": "node", "name": "node", "pid": os.getpid()}
    return ok(
        {
            "process_info": {
                "foreground_processes": [
                    mcp_server,
                    {"argv0": name, "name": name, "pid": pid},
                ]
            }
        }
    )


def test_listed_agents_carry_the_account_their_claude_runs_on(
    root: Path, claude_process
) -> None:
    # Read from the process, so it is also right for an agent started by hand, or with
    # another account than its folder's.
    runner = FakeRunner(
        {
            ("agent", "list"): ok(
                {"agents": [agent("w1:p1", cwd=str(root / "work")), agent("w2:p1")]}
            ),
            ("agent", "read"): (0, "", ""),
            ("pane", "process-info", "--pane", "w1:p1"): process_info(
                claude_process(root / ".claude-personal")
            ),
            # Claude Code's default config, which the work account is on.
            ("pane", "process-info", "--pane", "w2:p1"): process_info(
                claude_process(None), name="claude.exe"
            ),
        }
    )
    listed = accounts_client(runner, root).get("/agents", headers=AUTH).json()
    assert [agent["account"] for agent in listed] == ["personal", "work"]


def test_an_agent_on_a_config_no_account_has_carries_none(
    root: Path, claude_process
) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent()}),
            ("agent", "read"): (0, "", ""),
            ("pane", "process-info"): process_info(
                claude_process(root / ".claude-other")
            ),
        }
    )
    assert (
        accounts_client(runner, root)
        .get("/agents/w1:p1", headers=AUTH)
        .json()["account"]
        is None
    )


SESSION = "145550d5-22e8-42fc-8263-0bd7b29cddb9"
# No question on screen, no account: the context is all these tests look at.
NO_DETAILS = {
    ("agent", "read"): (0, "", ""),
    ("pane", "process-info"): err("pane_not_found"),
}


def in_session(found: dict, session_id: str = SESSION) -> dict:
    return {
        **found,
        "agent_session": {
            "agent": "claude",
            "kind": "id",
            "source": "herdr:claude",
            "value": session_id,
        },
    }


def save_context(
    config: Path, session_id: str = SESSION, percent: float = 34.5
) -> None:
    path = config / "agent-bridge" / "context" / f"{session_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    usage = {
        "input_tokens": 12,
        "cache_creation_input_tokens": 1_000,
        "cache_read_input_tokens": 339_000,
    }
    path.write_text(
        json.dumps(
            {
                "context_window": {
                    "context_window_size": 1_000_000,
                    "used_percentage": percent,
                    "current_usage": usage,
                }
            }
        )
    )


@pytest.fixture
def home(
    tmp_path_factory: pytest.TempPathFactory, set_home: Callable[[Path], None]
) -> Path:
    # Outside root: a root holding the home folder is refused as too broad.
    home = tmp_path_factory.mktemp("home")
    set_home(home)
    return home


@pytest.mark.parametrize("default", [False, True])
def test_agent_details_say_how_full_the_context_is(
    root: Path, home: Path, default: bool
) -> None:
    # Found in whichever config the agent runs on: an account's, or the default one.
    save_context(home / ".claude" if default else root / ".claude-personal")
    runner = FakeRunner(
        {("agent", "get"): ok({"agent": in_session(agent())}), **NO_DETAILS}
    )
    reply = accounts_client(runner, root).get("/agents/w1:p1", headers=AUTH).json()
    assert reply["context"] == {"percent": 34, "tokens": 340_012, "window": 1_000_000}


@pytest.mark.parametrize(
    "found",
    [
        agent(),  # herdr doesn't know its conversation (no hook)
        in_session(
            agent(), "4529f763-3898-405c-b06d-4306cd087ed2"
        ),  # nothing saved for it
        {**agent(), "agent_session": {"kind": "path", "value": SESSION}},
    ],
)
def test_agent_details_without_a_known_context_say_none(
    root: Path, home: Path, found: dict
) -> None:
    save_context(root / ".claude-personal")
    runner = FakeRunner({("agent", "get"): ok({"agent": found}), **NO_DETAILS})
    assert (
        accounts_client(runner, root)
        .get("/agents/w1:p1", headers=AUTH)
        .json()["context"]
        is None
    )


def test_listed_agents_leave_the_context_out(root: Path, home: Path) -> None:
    save_context(home / ".claude")
    runner = FakeRunner(
        {
            ("agent", "list"): ok({"agents": [in_session(agent())]}),
            ("agent", "read"): (0, "", ""),
        }
    )
    assert (
        client(runner, root).get("/agents", headers=AUTH).json()[0]["context"] is None
    )


def test_agent_details_carry_the_account(root: Path, claude_process) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent()}),
            ("agent", "read"): (0, "", ""),
            ("pane", "process-info"): process_info(
                claude_process(root / ".claude-personal")
            ),
        }
    )
    assert (
        accounts_client(runner, root)
        .get("/agents/w1:p1", headers=AUTH)
        .json()["account"]
        == "personal"
    )


@pytest.mark.parametrize(
    "answer",
    [
        err("unknown_command"),  # a herdr without process-info
        ok(
            {
                "process_info": {
                    "foreground_processes": [{"argv0": "zsh", "name": "zsh", "pid": 1}]
                }
            }
        ),
        process_info(2**22 + 12345),  # gone by now
        ok({}),
        ok({"process_info": {"foreground_processes": None}}),
        # No pid: psutil would read this bridge's own process instead.
        ok(
            {
                "process_info": {
                    "foreground_processes": [
                        {"name": "claude"},
                        {"name": "claude", "pid": None},
                    ]
                }
            }
        ),
        ok({"process_info": {"foreground_processes": [{"name": "claude", "pid": -1}]}}),
        ok({"process_info": [{"name": "claude", "pid": 1}]}),
    ],
)
def test_an_account_that_cant_be_read_is_none(root: Path, answer) -> None:
    runner = FakeRunner(
        {
            ("agent", "list"): ok({"agents": [agent()]}),
            ("agent", "read"): (0, "", ""),
            ("pane", "process-info"): answer,
        }
    )
    response = accounts_client(runner, root).get("/agents", headers=AUTH)
    assert response.status_code == 200 and response.json()[0]["account"] is None


def test_a_claude_the_agents_tools_run_doesnt_name_its_account(
    root: Path, claude_process
) -> None:
    # herdr lists the group's newer processes first; the agent's own Claude Code leads it.
    agent_pid, nested_pid = (
        claude_process(root / ".claude-personal"),
        claude_process(root / ".claude-other"),
    )
    processes = [
        {"name": "claude", "pid": nested_pid},
        {"name": "claude", "pid": agent_pid},
    ]
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent()}),
            ("agent", "read"): (0, "", ""),
            ("pane", "process-info"): ok(
                {
                    "process_info": {
                        "foreground_process_group_id": agent_pid,
                        "foreground_processes": processes,
                    }
                }
            ),
        }
    )
    assert (
        accounts_client(runner, root)
        .get("/agents/w1:p1", headers=AUTH)
        .json()["account"]
        == "personal"
    )


def test_without_a_claude_group_leader_the_oldest_claude_names_the_account(
    root: Path, claude_process
) -> None:
    # E.g. a wrapper script that started claude leads the group.
    agent_pid, nested_pid = (
        claude_process(root / ".claude-personal"),
        claude_process(root / ".claude-other"),
    )
    processes = [
        {"name": "claude", "pid": nested_pid},
        {"name": "claude", "pid": agent_pid},
    ]
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent()}),
            ("agent", "read"): (0, "", ""),
            ("pane", "process-info"): ok(
                {
                    "process_info": {
                        "foreground_process_group_id": 1,
                        "foreground_processes": processes,
                    }
                }
            ),
        }
    )
    assert (
        accounts_client(runner, root)
        .get("/agents/w1:p1", headers=AUTH)
        .json()["account"]
        == "personal"
    )


def test_prompt_and_rename_replies_carry_the_account(
    root: Path, claude_process
) -> None:
    runner = FakeRunner(
        {
            **rename_responses(root),
            ("agent", "prompt"): ok({"agent": agent(status="done")}),
            ("agent", "read"): (0, "⏺ Done.\n", ""),
            ("pane", "process-info"): process_info(
                claude_process(root / ".claude-personal")
            ),
        }
    )
    c = accounts_client(runner, root)
    prompted = c.post("/agents/w1:p1/prompt", headers=AUTH, json={"text": "go"}).json()
    assert prompted["agent"]["account"] == "personal"
    assert (
        c.patch("/agents/w1:p1", headers=AUTH, json={"name": "x"}).json()["account"]
        == "personal"
    )


def test_a_config_is_matched_however_it_is_spelled(
    root: Path, set_home, symlink, tmp_path_factory: pytest.TempPathFactory
) -> None:
    home = tmp_path_factory.mktemp("home")
    set_home(home)
    (home / ".claude").mkdir()
    (root / ".claude-personal").mkdir()
    symlink(root / "personal-link", root / ".claude-personal")
    settings = Settings(
        token=TOKEN,
        allowed_roots=(root.resolve(),),
        accounts={
            "alt": {"config_dir": home / ".claude"},
            "personal": {"config_dir": root / "personal-link"},
        },
    )
    assert (
        Accounts.from_settings(settings).using(root / ".claude-personal") == "personal"
    )
    assert (
        Accounts.from_settings(settings).using(home / ".." / home.name / ".claude")
        == "alt"
    )
    # No CLAUDE_CONFIG_DIR logs in with ~/.claude.json; CLAUDE_CONFIG_DIR=~/.claude with the
    # .claude.json inside it: two logins.
    assert Accounts.from_settings(settings).using(None) is None


def test_a_config_dir_in_a_link_loop_matches_only_as_written(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Python before 3.13 raises RuntimeError resolving a link loop; it must not fail a listing.
    settings = Settings(
        token=TOKEN,
        allowed_roots=(root.resolve(),),
        accounts={
            "loop": {"config_dir": root / "loop"},
            "personal": {"config_dir": root / ".claude-personal"},
        },
    )

    def loops(self: Path, strict: bool = False) -> Path:
        raise RuntimeError(f"Symlink loop from {self}")

    monkeypatch.setattr(Path, "resolve", loops)
    assert Accounts.from_settings(settings).using(root / "loop") == "loop"
    assert Accounts.from_settings(settings).using(root / "elsewhere") is None


def test_a_relative_config_dir_names_no_account(root: Path, claude_process) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent()}),
            ("agent", "read"): (0, "", ""),
            ("pane", "process-info"): process_info(
                claude_process(Path(".claude-personal"))
            ),
        }
    )
    assert (
        accounts_client(runner, root)
        .get("/agents/w1:p1", headers=AUTH)
        .json()["account"]
        is None
    )


def test_a_config_inside_the_default_one_is_another_account(
    root: Path, set_home, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # Only ~/.claude itself is the default config, not a folder in it.
    home = tmp_path_factory.mktemp("home")
    set_home(home)
    runner = FakeRunner(start_responses(trust_dialog=False))
    c = client(
        runner,
        root,
        accounts={
            "work": {"config_dir": None},
            "alt": {"config_dir": home / ".claude" / "alt"},
        },
    )
    response = c.post(
        "/agents", headers=AUTH, json={"project": str(root / "project"), "name": "x"}
    )
    assert response.json()["account"] == "work"


def test_without_accounts_no_process_is_looked_at(root: Path) -> None:
    runner = FakeRunner(
        {("agent", "list"): ok({"agents": [agent()]}), ("agent", "read"): (0, "", "")}
    )
    assert (
        client(runner, root).get("/agents", headers=AUTH).json()[0]["account"] is None
    )
    assert not runner.called("pane", "process-info")


def test_folders_are_trusted_in_the_accounts_own_config(root: Path) -> None:
    config_dir = root / ".claude-personal"
    config_dir.mkdir()
    (config_dir / ".claude.json").write_text("{}")
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = accounts_client(
        runner, root, trust_root=root, claude_config_dir=root / ".claude-other"
    ).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "x", "account": "personal"},
    )
    assert response.status_code == 201
    assert (root / "project").resolve().as_posix() in json.loads(
        (config_dir / ".claude.json").read_text()
    )["projects"]


def test_a_work_folder_under_the_trust_root_starts_without_touching_the_default_config(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Refusing it (trust_refused) made every start on an account with the default config
    # fail whenever the trust root covered its folders.
    home = separate_home(root, monkeypatch)
    (home / ".claude.json").write_text("{}")
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = accounts_client(runner, root, trust_root=root).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "work" / "app"), "name": "x"},
    )
    assert response.status_code == 201 and response.json()["account"] == "work"
    assert (home / ".claude.json").read_text() == "{}"


def test_an_untrusted_work_folder_says_to_trust_it_by_hand(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    separate_home(root, monkeypatch)
    runner = FakeRunner(start_responses(trust_dialog=True))
    response = accounts_client(runner, root, trust_root=root).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "work" / "app"), "name": "x"},
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "folder_not_trusted"
    assert "default config, which agent-bridge never edits" in error["message"]
    assert runner.called("workspace", "close")


def test_start_retries_while_the_new_shell_is_busy(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_bridge.herdr.starting.SHELL_READY_POLL_S", 0)
    responses = start_responses(trust_dialog=False)
    responses[("agent", "start")] = [
        err("agent_pane_busy"),
        err("agent_pane_busy"),
        ok({"agent": agent("w5:p1")}),
    ]
    runner = FakeRunner(responses)
    response = client(runner, root).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "probe"},
    )
    assert response.status_code == 201
    assert len(runner.called("agent", "start")) == 3


def test_start_refuses_and_cleans_up_when_folder_untrusted(root: Path) -> None:
    runner = FakeRunner(start_responses(trust_dialog=True))
    response = client(runner, root, trust_root=None).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "probe"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "folder_not_trusted"
    assert runner.called("workspace", "close")[0] == ["workspace", "close", "w5"]
    message = response.json()["error"]["message"]
    assert message.startswith(
        f"Claude Code does not trust {(root / 'project').resolve()}"
    )
    assert "AGENT_BRIDGE_TRUST_ROOT and AGENT_BRIDGE_CLAUDE_CONFIG_DIR" in message


# {anchor} is / or a drive such as D:\ (here and below): /etc has no drive, so it is not
# an absolute path on Windows.
@pytest.mark.parametrize(
    "project", ["{anchor}etc", "{root}/../outside", "{root}/project/../../escape"]
)
def test_start_rejects_paths_outside_allowed_roots(root: Path, project: str) -> None:
    runner = FakeRunner({})
    project = project.format(root=root, anchor=root.anchor)
    response = client(runner, root).post(
        "/agents", headers=AUTH, json={"project": project, "name": "probe"}
    )
    assert response.status_code == 403
    assert runner.calls == []


def test_start_with_a_config_dir_that_has_no_login_explains_the_fix(root: Path) -> None:
    # A fresh AGENT_BRIDGE_CLAUDE_CONFIG_DIR has no .claude.json until Claude is logged in.
    (root / ".claude-fresh").mkdir()
    runner = FakeRunner({("agent", "list"): ok({"agents": []})})
    c = client(runner, root, claude_config_dir=root / ".claude-fresh", trust_root=root)
    response = c.post(
        "/agents", headers=AUTH, json={"project": str(root / "project"), "name": "x"}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "trust_refused"
    assert "no Claude login yet" in response.json()["error"]["message"]


async def missing_binary(argv) -> tuple[int, str, str]:
    raise FileNotFoundError(2, "No such file or directory", argv[0])


def test_a_missing_herdr_binary_is_reported_plainly(root: Path) -> None:
    c = TestClient(
        create_app(
            Settings(
                token=TOKEN, allowed_roots=(root.resolve(),), herdr_bin="/nowhere/herdr"
            ),
            Herdr(binary="/nowhere/herdr", runner=missing_binary),
        )
    )
    response = c.get("/agents", headers=AUTH)
    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "herdr_not_found"
    assert "AGENT_BRIDGE_HERDR_BIN" in error["message"]


def test_output_from_herdr_that_is_not_json_is_reported_plainly(root: Path) -> None:
    runner = FakeRunner(
        {("agent", "list"): (0, "Usage: herdr agent list [OPTIONS]\n", "")}
    )
    response = client(runner, root).get("/agents", headers=AUTH)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "bad_output"


def test_an_agent_herdr_lists_without_pane_id_is_bad_output(root: Path) -> None:
    runner = FakeRunner({("agent", "list"): ok({"agents": [{"name": "webapp"}]})})
    response = client(runner, root).get("/agents", headers=AUTH)
    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "bad_output"
    assert "agents.0.pane_id" in error["message"]


CONTROL = [
    ("POST", "/agents/w1:p1/prompt", {"text": "hi"}, ("agent", "prompt")),
    ("POST", "/agents/w1:p1/keys", {"keys": ["1"]}, ("agent", "send-keys")),
    ("DELETE", "/agents/w1:p1", None, ("pane", "close")),
]


@pytest.mark.parametrize(("method", "path", "body", "herdr_call"), CONTROL)
def test_agents_outside_the_allowed_roots_can_be_read_but_not_controlled(
    root: Path, method: str, path: str, body: dict | None, herdr_call: tuple[str, ...]
) -> None:
    # Every herdr agent is listed, including ones in unrelated folders; a misheard id must
    # not prompt, answer or close those.
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent(cwd="/elsewhere/work-repo")}),
            ("agent", "read"): (0, "", ""),
        }
    )
    c = client(runner, root)
    response = c.request(method, path, headers=AUTH, json=body)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "agent_not_allowed"
    assert runner.called(*herdr_call) == []
    assert c.get("/agents/w1:p1", headers=AUTH).status_code == 200


def claude_argv(argv: list[str]) -> tuple[int, str, str]:
    return ok(
        {
            "process_info": {
                "foreground_processes": [
                    {"argv0": "claude", "name": "claude", "pid": 4242, "argv": argv}
                ]
            }
        }
    )


@pytest.mark.parametrize(("method", "path", "body", "herdr_call"), CONTROL[1:])
def test_agents_inside_the_allowed_roots_can_be_controlled(
    root: Path, method: str, path: str, body: dict | None, herdr_call: tuple[str, ...]
) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent(cwd=str(root / "project"))}),
            ("pane", "process-info"): claude_argv(["claude"]),
            herdr_call: ok({"type": "ok"}),
        }
    )
    response = client(runner, root).request(method, path, headers=AUTH, json=body)
    assert response.status_code == 204
    assert len(runner.called(*herdr_call)) == 1


def test_stop_refuses_panes_that_are_not_agents(root: Path) -> None:
    # A plain shell or dev-server pane has a pane id too.
    runner = FakeRunner({("agent", "get"): err("agent_not_found")})
    response = client(runner, root).delete("/agents/w1:p1", headers=AUTH)
    assert response.status_code == 404
    assert runner.called("pane", "close") == []


def test_stop_closes_the_pane(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent(cwd=str(root / "project"))}),
            ("pane", "close"): ok({"type": "ok"}),
            ("pane", "process-info"): claude_argv(["claude"]),
        }
    )
    assert client(runner, root).delete("/agents/w1:p1", headers=AUTH).status_code == 204
    assert runner.called("pane", "close") == [["pane", "close", "w1:p1"]]


def saved(terminal_id: str) -> SavedAgent:
    return SavedAgent(
        name="probe",
        cwd="/tmp/project",
        config_dir=None,
        args=[],
        session_id=None,
        pane_id="w1:p1",
        terminal_id=terminal_id,
    )


def test_stop_agent_forgets_saved_entry(root: Path, tmp_path: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": {**agent(cwd=str(root / "project")), "terminal_id": "t1"}}
            ),
            ("pane", "close"): ok({"type": "ok"}),
            ("pane", "process-info"): claude_argv(["claude"]),
        }
    )
    path = tmp_path / "agents.json"
    save(path, SavedAgents(agents=[saved("t1"), saved("t2")]))
    settings = Settings(token=TOKEN, allowed_roots=(root.resolve(),))
    service = build_services(settings, Herdr(runner=runner), saved_path=path).lifecycle

    asyncio.run(service.stop_agent("w1:p1"))

    assert runner.called("pane", "close") == [["pane", "close", "w1:p1"]]
    # Stopped on purpose, so it isn't brought back after a restart.
    assert [entry.terminal_id for entry in load(path).agents] == ["t2"]


@pytest.mark.parametrize("known_by", ["hook", "saved entry"])
def test_stop_agent_forgets_an_entry_a_restore_kept_for_its_conversation(
    root: Path, tmp_path: Path, known_by: str
) -> None:
    # A restore kept the agent under its old terminal while this pane may have run its
    # conversation: stopping the pane stops the conversation, so that entry goes too.
    session = "11111111-2222-3333-4444-555555555555"
    found = {**agent(cwd=str(root / "project")), "terminal_id": "t1"}
    if known_by == "hook":
        found["agent_session"] = {"kind": "id", "value": session}
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": found}),
            ("pane", "process-info"): claude_argv(["claude"]),
            ("pane", "close"): ok({"type": "ok"}),
        }
    )
    path = tmp_path / "agents.json"
    kept = saved("t-old").model_copy(
        update={"session_id": session, "restore_failed": True}
    )
    other = saved("t3").model_copy(
        update={
            "session_id": "99999999-2222-3333-4444-555555555555",
            "restore_failed": True,
        }
    )
    agents = [kept, other, saved("t2")]
    if known_by == "saved entry":
        agents.append(saved("t1").model_copy(update={"session_id": session}))
    save(path, SavedAgents(agents=agents))
    service = build_services(
        Settings(token=TOKEN, allowed_roots=(root.resolve(),)),
        Herdr(runner=runner),
        saved_path=path,
    ).lifecycle

    asyncio.run(service.stop_agent("w1:p1"))

    assert [entry.terminal_id for entry in load(path).agents] == ["t3", "t2"]


@pytest.mark.parametrize(
    "process",
    [
        claude_argv(["claude", "--resume", "11111111-2222-3333-4444-555555555555"]),
        claude_argv(["claude", "--session-id", "11111111-2222-3333-4444-555555555555"]),
    ],
)
def test_stop_agent_takes_the_conversation_from_the_command_line_when_the_hook_gives_none(
    root: Path, tmp_path: Path, process: tuple[int, str, str]
) -> None:
    # A conversation resumed from the command line, whose hook gives a name, with an older
    # entry for it under another terminal: that entry goes too, or a restart brings it back.
    session = "11111111-2222-3333-4444-555555555555"
    found = {
        **agent(cwd=str(root / "project")),
        "terminal_id": "t1",
        "agent_session": {"kind": "name", "value": "my-title"},
    }
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": found}),
            ("pane", "process-info"): process,
            ("pane", "close"): ok({"type": "ok"}),
        }
    )
    path = tmp_path / "agents.json"
    older = saved("t-old").model_copy(
        update={"session_id": session, "restore_failed": True}
    )
    save(path, SavedAgents(agents=[older, saved("t1"), saved("t2")]))
    service = build_services(
        Settings(token=TOKEN, allowed_roots=(root.resolve(),)),
        Herdr(runner=runner),
        saved_path=path,
    ).lifecycle

    asyncio.run(service.stop_agent("w1:p1"))

    assert [entry.terminal_id for entry in load(path).agents] == ["t2"]
    assert session in service.ledger.stopped_sessions


@pytest.mark.parametrize("process", [claude_argv(["claude"]), err("pane_not_found")])
def test_stop_agent_ignores_a_hook_session_that_is_not_an_id(
    root: Path, tmp_path: Path, process: tuple[int, str, str]
) -> None:
    # Not a conversation's id: an entry whose id it happens to equal is another agent's.
    # Nor does the command line give one, or it can't be read.
    session = "11111111-2222-3333-4444-555555555555"
    found = {
        **agent(cwd=str(root / "project")),
        "terminal_id": "t1",
        "agent_session": {"kind": "name", "value": session},
    }
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": found}),
            ("pane", "process-info"): process,
            ("pane", "close"): ok({"type": "ok"}),
        }
    )
    path = tmp_path / "agents.json"
    other = saved("t-old").model_copy(
        update={"session_id": session, "restore_failed": True}
    )
    save(path, SavedAgents(agents=[other, saved("t1")]))
    service = build_services(
        Settings(token=TOKEN, allowed_roots=(root.resolve(),)),
        Herdr(runner=runner),
        saved_path=path,
    ).lifecycle

    asyncio.run(service.stop_agent("w1:p1"))

    assert [entry.terminal_id for entry in load(path).agents] == ["t-old"]
    assert session not in service.ledger.stopped_sessions


def test_stop_agent_succeeds_when_agents_json_cant_be_written(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": {**agent(cwd=str(root / "project")), "terminal_id": "t1"}}
            ),
            ("pane", "close"): ok({"type": "ok"}),
            ("pane", "process-info"): claude_argv(["claude"]),
        }
    )

    def unwritable(self: SavedAgentsStore, terminal_id: str, *args, **kwargs) -> None:
        raise StateError(f"Can't write {self.path} (No space left on device).")

    monkeypatch.setattr(SavedAgentsStore, "forget", unwritable)
    service = build_services(
        Settings(token=TOKEN, allowed_roots=(root.resolve(),)),
        Herdr(runner=runner),
        saved_path=tmp_path / "agents.json",
    ).lifecycle

    # The pane is closed, so the stop worked; only the saved entry couldn't be dropped.
    asyncio.run(service.stop_agent("w1:p1"))
    assert service.ledger.stopped == {"t1"}


def test_a_stop_that_fails_to_close_the_pane_leaves_the_agent_saved(
    root: Path, tmp_path: Path
) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": {**agent(cwd=str(root / "project")), "terminal_id": "t1"}}
            ),
            ("pane", "close"): err("pane_not_found"),
            ("pane", "process-info"): claude_argv(["claude"]),
        }
    )
    path = tmp_path / "agents.json"
    save(path, SavedAgents(agents=[saved("t1")]))
    service = build_services(
        Settings(token=TOKEN, allowed_roots=(root.resolve(),)),
        Herdr(runner=runner),
        saved_path=path,
    ).lifecycle

    with pytest.raises(HerdrError):
        asyncio.run(service.stop_agent("w1:p1"))
    # Still running, so the watcher must keep saving it.
    assert service.ledger.stopped == set()
    assert [entry.terminal_id for entry in load(path).agents] == ["t1"]


@pytest.mark.parametrize("existing", [False, True])
def test_with_restore_off_stopping_an_agent_leaves_agents_json_alone(
    root: Path, existing: bool
) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": {**agent(cwd=str(root / "project")), "terminal_id": "t1"}}
            ),
            ("pane", "close"): ok({"type": "ok"}),
            ("pane", "process-info"): claude_argv(["claude"]),
        }
    )
    if existing:
        save(agents_file(), SavedAgents(agents=[saved("t1")]))
    before = agents_file().read_bytes() if existing else None

    response = client(runner, root, restore_agents=False).delete(
        "/agents/w1:p1", headers=AUTH
    )

    assert response.status_code == 204
    assert (agents_file().read_bytes() if agents_file().exists() else None) == before


def rename_responses(root: Path, others: list[dict] = (), status: str = "idle") -> dict:
    mine = agent(cwd=str(root / "project"), status=status)
    return {
        ("agent", "get"): ok({"agent": mine}),
        ("agent", "list"): ok({"agents": [mine, *others]}),
        ("agent", "rename"): ok({"agent": {**mine, "name": "renamed"}}),
        ("workspace", "rename"): ok({"workspace": {"workspace_id": "w1"}}),
        ("agent", "read"): (0, "", ""),
        ("agent", "prompt"): ok({"agent": mine}),
    }


def test_rename_keeps_the_name_as_given_for_the_workspace_and_session(
    root: Path,
) -> None:
    # herdr takes only slugs; the workspace label and Claude Code take the name as said.
    runner = FakeRunner(rename_responses(root))
    response = client(runner, root).patch(
        "/agents/w1:p1", headers=AUTH, json={"name": "N|Stick/with:me|w7r:p1\n"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["name"], body["label"], body["session_renamed"]) == (
        "renamed",
        "N|Stick/with:me|w7r:p1",
        True,
    )
    assert runner.called("agent", "rename") == [
        ["agent", "rename", "w1:p1", "n-stick-with-me-w7r-p1"]
    ]
    assert runner.called("workspace", "rename") == [
        ["workspace", "rename", "w1", "N|Stick/with:me|w7r:p1"]
    ]
    assert runner.called("agent", "prompt") == [
        ["agent", "prompt", "w1:p1", "/rename N|Stick/with:me|w7r:p1"]
    ]


@pytest.mark.parametrize("status", ["working", "blocked"])
def test_rename_leaves_a_busy_or_blocked_session_alone(root: Path, status: str) -> None:
    # Typed into a working agent it would be queued as a message; into a blocked one, its
    # Enter would answer the approval.
    runner = FakeRunner(rename_responses(root, status=status))
    response = client(runner, root).patch(
        "/agents/w1:p1", headers=AUTH, json={"name": "Webapp fix!"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["session_renamed"] is False
    assert runner.called("workspace", "rename") == [
        ["workspace", "rename", "w1", "Webapp fix!"]
    ]
    assert runner.called("agent", "prompt") == []


def test_rename_picks_a_free_name_but_may_keep_its_own(root: Path) -> None:
    others = [{**agent("w2:p1"), "name": "webapp"}]
    runner = FakeRunner(rename_responses(root, others))
    c = client(runner, root)
    c.patch("/agents/w1:p1", headers=AUTH, json={"name": "webapp"})
    assert runner.called("agent", "rename")[-1][-1] == "webapp-2"

    # Renaming an agent to the name it already has is not a clash with itself.
    runner.responses[("agent", "list")] = ok(
        {"agents": [{**agent(cwd=str(root / "project")), "name": "probe"}]}
    )
    c.patch("/agents/w1:p1", headers=AUTH, json={"name": "probe"})
    assert runner.called("agent", "rename")[-1][-1] == "probe"


def test_rename_refuses_agents_outside_the_allowed_roots(root: Path) -> None:
    runner = FakeRunner(
        {("agent", "get"): ok({"agent": agent(cwd="/elsewhere/work-repo")})}
    )
    response = client(runner, root).patch(
        "/agents/w1:p1", headers=AUTH, json={"name": "x"}
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "agent_not_allowed"
    assert (
        runner.called("agent", "rename") == []
        and runner.called("workspace", "rename") == []
    )


def test_rename_of_an_unknown_agent_is_404(root: Path) -> None:
    runner = FakeRunner({("agent", "get"): err("agent_not_found")})
    response = client(runner, root).patch(
        "/agents/w1:p1", headers=AUTH, json={"name": "x"}
    )
    assert response.status_code == 404
    assert runner.called("agent", "rename") == []


@pytest.mark.parametrize("name", ["", "x" * 201])
def test_rename_rejects_empty_and_absurdly_long_names(root: Path, name: str) -> None:
    runner = FakeRunner({})
    response = client(runner, root).patch(
        "/agents/w1:p1", headers=AUTH, json={"name": name}
    )
    assert response.status_code == 422
    assert runner.calls == []


@pytest.mark.parametrize("running", [10, 12])
def test_start_refuses_at_the_agent_limit(root: Path, running: int) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False, running=running))
    response = client(runner, root).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "probe"},
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "agent_limit_reached"
    assert error["message"] == (
        f"Refusing to start a new agent: {running} agents are already running "
        "and the limit is 10. Stop an agent first."
    )
    assert not runner.called("workspace", "create")


def test_start_allowed_just_below_the_limit(root: Path) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False, running=9))
    response = client(runner, root).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "probe"},
    )
    assert response.status_code == 201


def test_start_trusts_folders_under_the_trust_root(root: Path) -> None:
    config_dir = root / "claude-config"
    config_dir.mkdir()
    (config_dir / ".claude.json").write_text("{}")
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = client(runner, root, trust_root=root, claude_config_dir=config_dir).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "probe"},
    )
    assert response.status_code == 201
    trusted = json.loads((config_dir / ".claude.json").read_text())["projects"]
    assert trusted == {
        (root / "project").resolve().as_posix(): {"hasTrustDialogAccepted": True}
    }


def separate_home(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home folder next to `root`, not containing it: an allowed root may not be home."""
    home = root.parent / f"{root.name}-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows
    return home


def test_start_refuses_when_config_is_the_default_one(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = separate_home(root, monkeypatch)
    (home / ".claude").mkdir()
    (home / ".claude" / ".claude.json").write_text("{}")
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = client(
        runner, root, trust_root=root, claude_config_dir=home / ".claude"
    ).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "probe"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "trust_refused"
    assert not runner.called("workspace", "create")


def test_start_without_a_separate_config_never_trusts(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No config dir means agents use the default config, which is never edited; the start
    # goes ahead, and the trust dialog check stops it if the folder isn't trusted.
    home = separate_home(root, monkeypatch)
    (home / ".claude.json").write_text("{}")
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = client(runner, root, trust_root=root).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "probe"},
    )
    assert response.status_code == 201
    assert (home / ".claude.json").read_text() == "{}"


def test_start_without_a_trust_root_never_writes_trust(root: Path) -> None:
    config_dir = root / "claude-config"
    config_dir.mkdir()
    (config_dir / ".claude.json").write_text("{}")
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = client(runner, root, trust_root=None, claude_config_dir=config_dir).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "probe"},
    )
    assert response.status_code == 201
    assert (config_dir / ".claude.json").read_text() == "{}"


# --- Starting agents anywhere else must fail ------------------------------------------


@pytest.fixture
def layout(tmp_path: Path, symlink: Callable[[Path, Path], None]) -> dict[str, Path]:
    """A typical setup: ~/projects is both allowed and trusted, with a separate Claude config."""
    home = tmp_path
    projects_dir = home / "projects"
    (projects_dir / "app").mkdir(parents=True)
    (home / "other").mkdir()
    (home / "projects-evil").mkdir()
    symlink(projects_dir / "link-out", home / "other")
    config_dir = home / ".claude-agents"
    config_dir.mkdir()
    (config_dir / ".claude.json").write_text('{"projects": {}}')
    return {"home": home, "projects_dir": projects_dir, "config_dir": config_dir}


def strict_client(
    runner: FakeRunner, layout: dict[str, Path], **overrides
) -> TestClient:
    defaults = {
        "allowed_roots": (layout["projects_dir"].resolve(),),
        "trust_root": layout["projects_dir"],
        "claude_config_dir": layout["config_dir"],
    }
    settings = Settings(token=TOKEN, **{**defaults, **overrides})
    return TestClient(create_app(settings, Herdr(runner=runner)))


@pytest.mark.parametrize(
    "project",
    [
        "{anchor}",
        "{anchor}etc",
        "{anchor}tmp",
        "{home}",
        "{home}/other",
        "{home}/projects-evil",
        "{home}/projects/../other",
        "{home}/projects/link-out",
        "{home}/.claude-agents",
    ],
)
def test_start_outside_allowed_roots_fails_without_side_effects(
    layout: dict[str, Path], project: str
) -> None:
    runner = FakeRunner({})
    response = strict_client(runner, layout).post(
        "/agents",
        headers=AUTH,
        json={
            "project": project.format(
                home=layout["home"], anchor=layout["home"].anchor
            ),
            "name": "probe",
        },
    )
    assert response.status_code == 403
    error = response.json()["error"]
    assert error["code"] == "path_not_allowed"
    assert "outside the allowed roots" in error["message"]
    assert runner.calls == []
    assert projects_in(layout["config_dir"]) == {}


def test_start_in_missing_folder_fails_without_side_effects(
    layout: dict[str, Path],
) -> None:
    runner = FakeRunner({})
    response = strict_client(runner, layout).post(
        "/agents",
        headers=AUTH,
        json={"project": str(layout["projects_dir"] / "missing"), "name": "x"},
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_a_directory"
    assert runner.calls == []
    assert projects_in(layout["config_dir"]) == {}


def test_allowed_but_outside_trust_root_is_never_trusted(
    layout: dict[str, Path],
) -> None:
    """With a broader allowlist, folders outside the trust root get no trust entry, and
    the trust dialog backstop refuses the start and closes the workspace."""
    runner = FakeRunner(start_responses(trust_dialog=True))
    client_ = strict_client(runner, layout, allowed_roots=(layout["home"].resolve(),))
    response = client_.post(
        "/agents",
        headers=AUTH,
        json={"project": str(layout["home"] / "other"), "name": "x"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "folder_not_trusted"
    assert "outside the trust root" in response.json()["error"]["message"]
    assert runner.called("workspace", "close")
    assert projects_in(layout["config_dir"]) == {}


def test_trust_dialog_despite_written_trust_names_the_config(
    layout: dict[str, Path],
) -> None:
    # It said "outside the trust root" for a folder inside it (#80).
    runner = FakeRunner(start_responses(trust_dialog=True))
    response = strict_client(runner, layout).post(
        "/agents",
        headers=AUTH,
        json={"project": str(layout["projects_dir"] / "app"), "name": "x"},
    )
    assert response.status_code == 409
    message = response.json()["error"]["message"]
    assert "outside the trust root" not in message
    assert f"It is trusted in {layout['config_dir'] / '.claude.json'}" in message
    assert projects_in(layout["config_dir"]) == {
        (layout["projects_dir"] / "app").resolve().as_posix(): {
            "hasTrustDialogAccepted": True
        }
    }


def test_rejects_empty_and_absurdly_long_names(layout: dict[str, Path]) -> None:
    # Anything else is turned into a name herdr accepts (see the tests below).
    runner = FakeRunner({})
    for name in ["", "x" * 201]:
        response = strict_client(runner, layout).post(
            "/agents",
            headers=AUTH,
            json={"project": str(layout["projects_dir"] / "app"), "name": name},
        )
        assert response.status_code == 422, name
    assert runner.calls == []


def projects_in(config_dir: Path) -> dict:
    return json.loads((config_dir / ".claude.json").read_text())["projects"]


@pytest.mark.parametrize(
    ("spoken", "herdr_name"),
    [
        ("Webapp fix!", "webapp-fix"),
        ("my.app", "my-app"),
        ("łódź", "lodz"),
        ("Żółw", "zolw"),
        ("1abc", "agent-1abc"),
        ("...", "agent"),
        ("x" * 40, "x" * 32),
        ("a b", "a-b"),
        ("../x", "x"),
        ("x;rm -rf", "x-rm-rf"),
        ("snake_case", "snake_case"),
    ],
)
def test_start_turns_any_name_into_one_herdr_accepts(
    root: Path, spoken: str, herdr_name: str
) -> None:
    # herdr only takes [a-z][a-z0-9_-]{0,31}; anything else failed after the workspace was
    # created (and folder trust written).
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = client(runner, root).post(
        "/agents", headers=AUTH, json={"project": str(root / "project"), "name": spoken}
    )
    assert response.status_code == 201, response.text
    assert re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", herdr_name)
    assert runner.called("agent", "start")[0][2] == herdr_name


def test_start_keeps_the_name_as_given_for_the_workspace_and_session(
    root: Path,
) -> None:
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = client(runner, root).post(
        "/agents",
        headers=AUTH,
        json={
            "project": str(root / "project"),
            "name": "N|Stick/with:me|w7r:p1",
            "remote_control": True,
        },
    )
    assert response.status_code == 201, response.text
    assert runner.called("agent", "start")[0][2] == "n-stick-with-me-w7r-p1"
    created = runner.called("workspace", "create")[0]
    assert created[created.index("--label") + 1] == "N|Stick/with:me|w7r:p1"
    assert claude_args(runner) == [
        "--permission-mode",
        "auto",
        "--name",
        "N|Stick/with:me|w7r:p1",
        "--remote-control",
        "N|Stick/with:me|w7r:p1",
    ]


@pytest.mark.parametrize("configured", [("--name", "mine"), ("-nmine",)])
def test_start_names_no_session_the_claude_args_name(
    root: Path, configured: tuple[str, ...]
) -> None:
    # Claude Code takes one name.
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = client(runner, root, claude_args=configured).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "Probe"},
    )
    assert response.status_code == 201, response.text
    assert claude_args(runner) == [*configured]


def test_start_picks_a_free_name_when_it_is_taken(root: Path) -> None:
    # herdr names must be unique among live agents.
    responses = start_responses(trust_dialog=False)
    responses[("agent", "list")] = ok(
        {
            "agents": [
                {**agent("w1:p1"), "name": "webapp"},
                {**agent("w2:p1"), "name": "webapp-2"},
            ]
        }
    )
    runner = FakeRunner(responses)
    response = client(runner, root).post(
        "/agents",
        headers=AUTH,
        json={"project": str(root / "project"), "name": "Webapp"},
    )
    assert response.status_code == 201
    assert runner.called("agent", "start")[0][2] == "webapp-3"


def test_prompt_to_a_working_agent_is_refused_without_typing(root: Path) -> None:
    # herdr's --wait can't tell turns apart: it would return the current turn's result as
    # the answer to this prompt.
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="working", cwd=str(root / "project"))}
            )
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "hi"}
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "agent_busy"
    assert "wait_for_agent" in error["message"]
    assert runner.called("agent", "prompt") == []


def test_a_stalled_prompt_is_reported_as_sent_but_unconfirmed(root: Path) -> None:
    # agent_prompt_stalled: the text was submitted but the agent showed no change within 5 s.
    # Calling that a failure would get the prompt sent twice.
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="idle", cwd=str(root / "project"))}
            ),
            ("agent", "prompt"): err("agent_prompt_stalled"),
            ("agent", "read"): (0, "> hi\n", ""),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "hi"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["unconfirmed"] is True and body["timed_out"] is False
    assert body["agent"]["status"] == "idle"
    assert body["output"]["text"] == "> hi"


def test_a_second_prompt_while_one_runs_is_refused(root: Path) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def runner(argv) -> tuple[int, str, str]:
        args = list(argv[1:])
        if args[:2] == ["agent", "get"]:
            return ok({"agent": agent(status="idle", cwd=str(root / "project"))})
        if args[:2] == ["agent", "prompt"]:
            started.set()
            await release.wait()
            return ok({"agent": agent(status="done")})
        if args[:2] == ["agent", "read"]:
            return 0, "OK\n", ""
        raise AssertionError(f"unexpected herdr call: {args}")

    settings = Settings(
        token=TOKEN, allowed_roots=(root.resolve(),), trust_root=root / "none"
    )
    service = build_services(settings, Herdr(runner=runner)).prompter

    async def scenario() -> None:
        first = asyncio.create_task(service.prompt("w1:p1", "one", 30, 5))
        await started.wait()
        try:
            # Without a guard the second prompt would wait behind the first, or be typed too.
            with pytest.raises(AgentError) as refused:
                await asyncio.wait_for(service.prompt("w1:p1", "two", 30, 5), timeout=2)
            assert refused.value.code == "agent_busy"
        finally:
            release.set()
        assert (await first).agent.status == "done"

    asyncio.run(scenario())


def test_a_prompt_from_an_agent_to_a_working_agent_is_queued(root: Path) -> None:
    # Claude Code queues text typed while it works and takes it in at its next step, so an
    # agent's message is handed over instead of refused; no --wait, which would report the
    # turn already running.
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="working", cwd=str(root / "project"))}
            ),
            ("agent", "prompt"): ok({"agent": agent(status="working")}),
            # Still working: returns at once. Had it just finished, this holds the agent busy
            # until the prompt's own turn starts.
            ("agent", "wait"): ok({"agent": agent(status="working")}),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt",
        headers=AUTH,
        json={"text": "status?", "sender": "mac/w2:p1"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["delivery"] == "queued"
    assert body["agent"]["status"] == "working"
    # As every reply shows the agent: the gateway names its project, not its folder.
    assert body["agent"]["project"] == "project"
    assert runner.called("agent", "prompt") == [
        ["agent", "prompt", "w1:p1", "[from mac/w2:p1] status?"]
    ]
    assert runner.called("agent", "read") == []
    assert [call[:2] for call in runner.calls if call[:2] != ["agent", "get"]] == [
        ["agent", "prompt"],
        ["agent", "wait"],
    ]


def working_agent_runner(root: Path) -> FakeRunner:
    return FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="working", cwd=str(root / "project"))}
            ),
            ("agent", "prompt"): ok({"agent": agent(status="working")}),
            ("agent", "wait"): ok({"agent": agent(status="working")}),
        }
    )


def test_an_owners_emergency_broadcast_to_a_working_agent_is_queued(root: Path) -> None:
    # The owner's prompt is otherwise refused while the agent works; a broadcast must reach
    # every agent, so it is handed over as an agent's prompt is.
    runner = working_agent_runner(root)
    response = client(runner, root).post(
        "/agents/w1:p1/prompt",
        headers=AUTH,
        json={"text": "stop", "message_type": "emergency_broadcast"},
    )
    assert response.status_code == 200
    assert response.json()["delivery"] == "queued"
    assert runner.called("agent", "prompt") == [
        ["agent", "prompt", "w1:p1", "[broadcast from owner] stop"]
    ]


def test_an_agents_emergency_broadcast_names_the_sender(root: Path) -> None:
    runner = working_agent_runner(root)
    response = client(runner, root).post(
        "/agents/w1:p1/prompt",
        headers=AUTH,
        json={
            "text": "stop",
            "sender": "mac/w2:p1",
            "message_type": "emergency_broadcast",
        },
    )
    assert response.status_code == 200
    assert runner.called("agent", "prompt") == [
        ["agent", "prompt", "w1:p1", "[broadcast from mac/w2:p1] stop"]
    ]


def test_an_emergency_broadcast_to_a_blocked_agent_is_refused(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="blocked", cwd=str(root / "project"))}
            ),
            ("agent", "read"): (0, PERMISSION, ""),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt",
        headers=AUTH,
        json={"text": "stop", "message_type": "emergency_broadcast"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "agent_blocked"
    assert runner.called("agent", "prompt") == []


def test_an_unknown_message_type_is_refused(root: Path) -> None:
    runner = FakeRunner({})
    response = client(runner, root).post(
        "/agents/w1:p1/prompt",
        headers=AUTH,
        json={"text": "hi", "message_type": "shout"},
    )
    assert response.status_code == 422
    assert runner.calls == []


def test_an_owners_message_to_a_working_agent_is_still_refused(root: Path) -> None:
    runner = working_agent_runner(root)
    response = client(runner, root).post(
        "/agents/w1:p1/prompt",
        headers=AUTH,
        json={"text": "hi", "message_type": "message"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "agent_busy"
    assert runner.called("agent", "prompt") == []


@pytest.mark.parametrize("status", ["working", "idle"])
def test_an_agents_prompt_typed_is_reported_delivered_even_if_herdr_then_fails(
    root: Path, status: str
) -> None:
    # Reported as a failure, it would be sent again and reach the agent twice.
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status=status, cwd=str(root / "project"))}
            ),
            ("agent", "prompt"): ok({}),
            ("agent", "wait"): err("cli_failed"),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "hi", "sender": "w2:p1"}
    )
    assert response.status_code == 200
    assert response.json()["delivery"] == ("queued" if status == "working" else "sent")
    assert response.json()["unconfirmed"] is True


def test_two_agents_prompts_to_one_agent_are_typed_one_after_the_other(
    root: Path,
) -> None:
    first_typing, release = asyncio.Event(), asyncio.Event()
    typed: list[str] = []
    statuses = iter(["idle", "working"])

    async def runner(argv) -> tuple[int, str, str]:
        args = list(argv[1:])
        if args[:2] == ["agent", "get"]:
            return ok(
                {"agent": agent(status=next(statuses), cwd=str(root / "project"))}
            )
        if args[:2] == ["agent", "prompt"]:
            typed.append(args[3])
            if len(typed) == 1:
                first_typing.set()
                await release.wait()
            return ok({})
        if args[:2] == ["agent", "wait"]:
            return ok({"agent": agent(status="working")})
        raise AssertionError(f"unexpected herdr call: {args}")

    settings = Settings(
        token=TOKEN, allowed_roots=(root.resolve(),), trust_root=root / "none"
    )
    service = build_services(settings, Herdr(runner=runner)).prompter

    async def scenario() -> None:
        first = asyncio.create_task(
            service.prompt("w1:p1", "one", 30, 5, sender="w2:p1")
        )
        await first_typing.wait()
        second = asyncio.create_task(
            service.prompt("w1:p1", "two", 30, 5, sender="w3:p1")
        )
        await asyncio.sleep(0.05)
        assert typed == ["[from w2:p1] one"], (
            "the second was typed while the first still was"
        )
        release.set()
        assert (await first).delivery == "sent"
        assert (await second).delivery == "queued"
        assert typed == ["[from w2:p1] one", "[from w3:p1] two"]

    asyncio.run(scenario())


def test_a_prompt_from_an_agent_to_an_idle_agent_returns_once_it_starts(
    root: Path,
) -> None:
    # Until herdr sees it working, an owner's prompt would pass the busy check and wait on
    # this turn as if it were its own, and the next sender would be told "sent" too.
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="idle", cwd=str(root / "project"))}
            ),
            ("agent", "prompt"): ok({}),
            ("agent", "wait"): ok({"agent": agent(status="working")}),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt",
        headers=AUTH,
        json={"text": "go", "sender": "w2:p1", "timeout_s": 30},
    )
    assert response.json()["delivery"] == "sent"
    assert runner.called("agent", "prompt") == [
        ["agent", "prompt", "w1:p1", "[from w2:p1] go"]
    ]
    assert runner.called("agent", "wait") == [
        [
            "agent",
            "wait",
            "w1:p1",
            "--until",
            "working",
            "--until",
            "blocked",
            "--timeout",
            "5000",
        ]
    ]
    assert [call[:2] for call in runner.calls if call[:2] != ["agent", "get"]] == [
        ["agent", "prompt"],
        ["agent", "wait"],
    ]


def test_an_idle_agent_that_doesnt_start_on_an_agents_prompt_is_reported_unconfirmed(
    root: Path,
) -> None:
    # As on the owner's path: typed but not started on, so it must not be sent again.
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="idle", cwd=str(root / "project"))}
            ),
            ("agent", "prompt"): ok({}),
            ("agent", "wait"): err("timeout"),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "go", "sender": "w2:p1"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["delivery"] == "sent" and body["unconfirmed"] is True


def test_an_agent_that_goes_straight_to_an_approval_on_an_agents_prompt_says_so(
    root: Path,
) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="idle", cwd=str(root / "project"))}
            ),
            ("agent", "prompt"): ok({}),
            ("agent", "wait"): ok({"agent": agent(status="blocked")}),
            ("agent", "read"): (0, PERMISSION, ""),
        }
    )
    body = (
        client(runner, root)
        .post(
            "/agents/w1:p1/prompt", headers=AUTH, json={"text": "go", "sender": "w2:p1"}
        )
        .json()
    )
    assert body["agent"]["status"] == "blocked" and body["unconfirmed"] is False
    assert body["approval"]["question"].endswith("Do you want to proceed?")
    assert body["approval"]["options"][-1] == {"key": "4", "label": "No"}


def test_an_owners_prompt_while_an_agents_prompt_is_typed_is_refused(
    root: Path,
) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def runner(argv) -> tuple[int, str, str]:
        args = list(argv[1:])
        if args[:2] == ["agent", "get"]:
            return ok({"agent": agent(status="idle", cwd=str(root / "project"))})
        if args[:2] == ["agent", "prompt"]:
            assert "--wait" not in args, "the owner's prompt must not be typed"
            started.set()
            await release.wait()
            return ok({})
        if args[:2] == ["agent", "wait"]:
            return ok({"agent": agent(status="working")})
        raise AssertionError(f"unexpected herdr call: {args}")

    settings = Settings(
        token=TOKEN, allowed_roots=(root.resolve(),), trust_root=root / "none"
    )
    service = build_services(settings, Herdr(runner=runner)).prompter

    async def scenario() -> None:
        sending = asyncio.create_task(
            service.prompt("w1:p1", "one", 30, 5, sender="w2:p1")
        )
        await started.wait()
        try:
            with pytest.raises(AgentError) as refused:
                await asyncio.wait_for(service.prompt("w1:p1", "two", 30, 5), timeout=2)
            assert refused.value.code == "agent_busy"
        finally:
            release.set()
        assert (await sending).delivery == "sent"

    asyncio.run(scenario())


def test_an_agents_prompt_after_the_owners_turn_ended_is_sent_not_queued(
    root: Path,
) -> None:
    # The owner's prompt still holds its lock while its output is read after the turn: the
    # agent never starts, so this prompt starts a turn of its own and is held until it does.
    turn_over, release = asyncio.Event(), asyncio.Event()
    calls: list[list[str]] = []
    starts = iter([err("timeout"), ok({"agent": agent(status="working")})])

    async def runner(argv) -> tuple[int, str, str]:
        args = list(argv[1:])
        calls.append(args[:2] + (["--wait"] if "--wait" in args else []))
        if args[:2] == ["agent", "get"]:
            return ok({"agent": agent(status="done", cwd=str(root / "project"))})
        if args[:2] == ["agent", "prompt"] and "--wait" in args:
            return ok({"agent": agent(status="done")})
        if args[:2] == ["agent", "read"]:
            turn_over.set()
            await release.wait()
            return 0, "OK\n", ""
        if args[:2] == ["agent", "prompt"]:
            return ok({})
        if args[:2] == ["agent", "wait"]:
            return next(starts)
        raise AssertionError(f"unexpected herdr call: {args}")

    settings = Settings(
        token=TOKEN, allowed_roots=(root.resolve(),), trust_root=root / "none"
    )
    service = build_services(settings, Herdr(runner=runner)).prompter

    async def scenario() -> None:
        owners = asyncio.create_task(service.prompt("w1:p1", "one", 30, 5))
        await turn_over.wait()
        try:
            sent = await asyncio.wait_for(
                service.prompt("w1:p1", "two", 30, 5, sender="w2:p1"), timeout=2
            )
            assert sent.delivery == "sent"
        finally:
            release.set()
        await owners
        send = calls.index(["agent", "prompt"])
        assert calls[send - 1] == calls[send + 1] == ["agent", "wait"]

    asyncio.run(scenario())


def test_an_agents_prompt_is_refused_when_the_owners_prompt_blocks_the_agent(
    root: Path,
) -> None:
    # The owner's prompt led straight to an approval: typing now would answer it.
    owner_typing, release = asyncio.Event(), asyncio.Event()
    typed: list[list[str]] = []

    async def runner(argv) -> tuple[int, str, str]:
        args = list(argv[1:])
        if args[:2] == ["agent", "get"]:
            return ok({"agent": agent(status="idle", cwd=str(root / "project"))})
        if args[:2] == ["agent", "prompt"] and "--wait" in args:
            owner_typing.set()
            await release.wait()
            return ok({"agent": agent(status="blocked")})
        if args[:2] == ["agent", "prompt"]:
            typed.append(args)
            return ok({})
        if args[:2] == ["agent", "wait"]:
            return ok({"agent": agent(status="blocked")})
        if args[:2] == ["agent", "read"]:
            return 0, "Allow?\n", ""
        raise AssertionError(f"unexpected herdr call: {args}")

    settings = Settings(
        token=TOKEN, allowed_roots=(root.resolve(),), trust_root=root / "none"
    )
    service = build_services(settings, Herdr(runner=runner)).prompter

    async def scenario() -> None:
        owners = asyncio.create_task(service.prompt("w1:p1", "one", 30, 5))
        await owner_typing.wait()
        try:
            with pytest.raises(AgentError) as refused:
                await asyncio.wait_for(
                    service.prompt("w1:p1", "two", 30, 5, sender="w2:p1"), timeout=2
                )
            assert refused.value.code == "agent_blocked"
        finally:
            release.set()
        await owners
        assert typed == []

    asyncio.run(scenario())


def test_an_agents_prompt_waits_for_the_owners_prompt_to_start_before_typing(
    root: Path,
) -> None:
    # The owner's prompt holds its lock while its status check and typing run, before the
    # agent shows it is working: typing then would interleave the two texts.
    owner_typing, release = asyncio.Event(), asyncio.Event()
    calls: list[list[str]] = []

    async def runner(argv) -> tuple[int, str, str]:
        args = list(argv[1:])
        calls.append(args[:2] + (["--wait"] if "--wait" in args else []))
        if args[:2] == ["agent", "get"]:
            return ok({"agent": agent(status="idle", cwd=str(root / "project"))})
        if args[:2] == ["agent", "prompt"] and "--wait" in args:
            owner_typing.set()
            await release.wait()
            return ok({"agent": agent(status="done")})
        if args[:2] == ["agent", "prompt"]:
            return ok({})
        if args[:2] == ["agent", "wait"]:
            return ok({"agent": agent(status="working")})
        if args[:2] == ["agent", "read"]:
            return 0, "OK\n", ""
        raise AssertionError(f"unexpected herdr call: {args}")

    settings = Settings(
        token=TOKEN, allowed_roots=(root.resolve(),), trust_root=root / "none"
    )
    service = build_services(settings, Herdr(runner=runner)).prompter

    async def scenario() -> None:
        owners = asyncio.create_task(service.prompt("w1:p1", "one", 30, 5))
        await owner_typing.wait()
        try:
            queued = await asyncio.wait_for(
                service.prompt("w1:p1", "two", 30, 5, sender="w2:p1"), timeout=2
            )
            assert queued.delivery == "queued"
        finally:
            release.set()
        await owners
        sends = [i for i, call in enumerate(calls) if call == ["agent", "prompt"]]
        assert len(sends) == 1 and calls[sends[0] - 1] == ["agent", "wait"]

    asyncio.run(scenario())


def test_a_prompt_from_an_agent_to_a_blocked_agent_is_refused_without_typing(
    root: Path,
) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="blocked", cwd=str(root / "project"))}
            ),
            ("agent", "read"): (0, PERMISSION, ""),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "hi", "sender": "w2:p1"}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "agent_blocked"
    assert runner.called("agent", "prompt") == []


def test_an_agent_that_becomes_blocked_before_the_prompt_is_refused_as_blocked(
    root: Path,
) -> None:
    # herdr checks again and refuses before typing; that is the caller's to handle, not a 502.
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="working", cwd=str(root / "project"))}
            ),
            ("agent", "prompt"): err("agent_blocked"),
            ("agent", "read"): (0, PERMISSION, ""),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "hi", "sender": "w2:p1"}
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "agent_blocked"
    assert "answer_agent" in error["message"]
    assert error["approval"]["options"][0] == {"key": "1", "label": "Yes"}


@pytest.mark.parametrize(
    "sender", ["owner", "", "--help", "w1", "mac/w1:p1/x", "Mac/w1:p1"]
)
def test_a_sender_that_is_not_an_agent_id_is_refused(root: Path, sender: str) -> None:
    runner = FakeRunner({})
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "hi", "sender": sender}
    )
    assert response.status_code == 422
    assert runner.calls == []


def test_a_prompt_from_an_agent_while_the_owners_prompt_runs_is_queued(
    root: Path,
) -> None:
    started, release = asyncio.Event(), asyncio.Event()
    statuses = iter(["idle", "working"])

    async def runner(argv) -> tuple[int, str, str]:
        args = list(argv[1:])
        if args[:2] == ["agent", "get"]:
            return ok(
                {"agent": agent(status=next(statuses), cwd=str(root / "project"))}
            )
        if args[:2] == ["agent", "prompt"] and "--wait" in args:
            started.set()
            await release.wait()
            return ok({"agent": agent(status="done")})
        if args[:2] == ["agent", "prompt"]:
            return ok({})
        if args[:2] == ["agent", "wait"]:
            return ok({"agent": agent(status="working")})
        if args[:2] == ["agent", "read"]:
            return 0, "OK\n", ""
        raise AssertionError(f"unexpected herdr call: {args}")

    settings = Settings(
        token=TOKEN, allowed_roots=(root.resolve(),), trust_root=root / "none"
    )
    service = build_services(settings, Herdr(runner=runner)).prompter

    async def scenario() -> None:
        owners = asyncio.create_task(service.prompt("w1:p1", "one", 30, 5))
        await started.wait()
        try:
            queued = await asyncio.wait_for(
                service.prompt("w1:p1", "two", 30, 5, sender="w2:p1"), timeout=2
            )
            assert queued.delivery == "queued"
        finally:
            release.set()
        assert (await owners).agent.status == "done"

    asyncio.run(scenario())


def waits(runner: FakeRunner) -> list[int]:
    return [
        int(call[call.index("--timeout") + 1])
        for call in runner.called("agent", "wait")
    ]


def test_a_short_wait_after_an_answer_stays_within_its_budget(root: Path) -> None:
    # The 5 s state-change window used the whole budget; a further 1 s wait overran it.
    runner = FakeRunner(
        {
            ("agent", "wait"): err("timeout"),
            ("agent", "get"): ok({"agent": agent(status="blocked")}),
            ("agent", "read"): (0, "Allow?\n", ""),
        }
    )
    body = (
        client(runner, root)
        .post(
            "/agents/w1:p1/wait",
            headers=AUTH,
            json={"timeout_s": 5, "expect_change": True},
        )
        .json()
    )
    assert sum(waits(runner)) <= 5000
    assert body["agent"]["status"] == "blocked"


def test_cancelling_a_start_still_closes_its_workspace(root: Path) -> None:
    started, closed = asyncio.Event(), []

    async def runner(argv) -> tuple[int, str, str]:
        args = list(argv[1:])
        if args[:2] == ["agent", "list"]:
            return ok({"agents": []})
        if args[:2] == ["workspace", "create"]:
            return ok(
                {"workspace": {"workspace_id": "w5"}, "root_pane": {"pane_id": "w5:p1"}}
            )
        if args[:2] == ["agent", "start"]:
            started.set()
            await asyncio.Event().wait()  # never answers
        if args[:2] == ["workspace", "close"]:
            closed.append(args[2])
            return ok({"type": "ok"})
        raise AssertionError(f"unexpected herdr call: {args}")

    settings = Settings(
        token=TOKEN, allowed_roots=(root.resolve(),), trust_root=root / "none"
    )
    service = build_services(settings, Herdr(runner=runner)).lifecycle

    async def scenario() -> None:
        task = asyncio.create_task(
            service.start_agent("x", project=str(root / "project"))
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert closed == ["w5"]


def test_a_failing_cleanup_does_not_hide_why_the_start_failed(root: Path) -> None:
    responses = start_responses(trust_dialog=False)
    responses[("agent", "start")] = err("agent_start_failed")
    responses[("workspace", "close")] = err("workspace_not_found")
    response = client(FakeRunner(responses), root).post(
        "/agents", headers=AUTH, json={"project": str(root / "project"), "name": "x"}
    )
    assert response.json()["error"]["code"] == "agent_start_failed"


def test_a_cancelled_herdr_call_kills_the_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    killed = []

    class Hanging:
        returncode = None

        async def communicate(self):
            await asyncio.Event().wait()

        def kill(self):
            killed.append(True)

        async def wait(self):
            return -9

    async def fake_exec(*argv, **kwargs):
        return Hanging()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    async def scenario() -> None:
        task = asyncio.create_task(subprocess_runner(["herdr", "agent", "list"]))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert killed == [True]


def not_detected() -> tuple[int, str, str]:
    # Seen once from herdr 0.8.0's `agent start` (not reproduced in 20 later tries): the
    # client found no agent in the pane when it checked.
    return (
        1,
        "",
        json.dumps(
            {
                "id": "cli",
                "error": {
                    "code": "cli_failed",
                    "message": "expected claude, detected ",
                },
            }
        ),
    )


def test_a_start_where_claude_is_not_detected_is_retried_once(root: Path) -> None:
    responses = start_responses(trust_dialog=False)
    responses[("agent", "start")] = [not_detected(), ok({"agent": agent("w5:p1")})]
    runner = FakeRunner(responses)
    response = client(runner, root).post(
        "/agents", headers=AUTH, json={"project": str(root / "project"), "name": "x"}
    )
    assert response.status_code == 201
    assert len(runner.called("workspace", "create")) == 2
    assert (
        len(runner.called("workspace", "close")) == 1
    )  # the failed attempt's workspace


def test_a_start_where_claude_is_never_detected_is_explained(root: Path) -> None:
    responses = start_responses(trust_dialog=False)
    responses[("agent", "start")] = not_detected()
    runner = FakeRunner(responses)
    response = client(runner, root).post(
        "/agents", headers=AUTH, json={"project": str(root / "project"), "name": "x"}
    )
    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "agent_not_detected"
    assert "try" in error["message"].lower()
    assert len(runner.called("workspace", "close")) == 2


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/agents/w1:p1/prompt", {"text": "say\x00hi"}),
        ("/agents/w1:p1/prompt", {"text": "x" * 20_001}),
        ("/agents/w1:p1/keys", {"keys": ["1\x00"]}),
        ("/agents", {"project": "{root}/project\x00", "name": "x"}),
    ],
)
def test_text_that_cannot_go_into_herdrs_argv_is_refused(
    root: Path, path: str, body: dict
) -> None:
    # A NUL byte can't be passed in argv at all (running herdr raised, a bare 500), and an
    # unbounded prompt could exceed the OS's limit on one argument.
    runner = FakeRunner({})
    body = {
        key: value.replace("{root}", str(root)) if isinstance(value, str) else value
        for key, value in body.items()
    }
    response = client(runner, root).post(path, headers=AUTH, json=body)
    assert response.status_code == 422, response.text
    assert runner.calls == []


# --- The host and its projects --------------------------------------------------------


def two_roots(tmp_path: Path) -> tuple[Path, Path]:
    first, second = tmp_path / "projects", tmp_path / "work"
    (first / "webapp" / "api").mkdir(parents=True)
    (second / "billing").mkdir(parents=True)
    (second / "webapp").mkdir()
    return first.resolve(), second.resolve()


def roots_client(
    runner: FakeRunner, roots: tuple[Path, ...], **overrides
) -> TestClient:
    overrides.setdefault("trust_root", roots[0] / "no-trust-writes")
    settings = Settings(token=TOKEN, allowed_roots=roots, **overrides)
    return TestClient(create_app(settings, Herdr(runner=runner)))


def test_info_describes_the_host(tmp_path: Path) -> None:
    roots = two_roots(tmp_path)
    runner = FakeRunner({("--version",): (0, "herdr 0.9.5\n", "")})
    c = roots_client(
        runner,
        roots,
        max_agents=4,
        accounts={
            "work": {"folders": [roots[1]]},
            "personal": {"config_dir": tmp_path / ".c"},
        },
    )
    info = c.get("/info", headers=AUTH).json()
    assert info.pop("platform") in ("darwin", "linux", "windows")
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", info.pop("name"))
    assert info.pop("bridge_version")
    assert info == {
        "api_version": 2,
        "bridge_id": None,
        "herdr_version": "0.9.5",
        "roots": [str(roots[0]), str(roots[1])],
        "accounts": ["personal", "work"],
        "max_agents": 4,
    }


def test_info_answers_after_the_install_folder_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An upgrade (brew cleanup, a uv reinstall) deletes the running version's package metadata.
    installed = version("claude-remote-mcp-agent-bridge")

    def gone(name: str) -> str:
        raise PackageNotFoundError(name)

    monkeypatch.setattr(host, "version", gone)
    runner = FakeRunner({("--version",): (0, "herdr 0.9.5\n", "")})
    response = roots_client(runner, (tmp_path.resolve(),)).get("/info", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["bridge_version"] == installed


def test_info_gives_the_bridge_id_and_the_name_set(tmp_path: Path) -> None:
    runner = FakeRunner({("--version",): (0, "herdr 0.9.5\n", "")})
    settings = Settings(token=TOKEN, allowed_roots=(tmp_path.resolve(),), name="studio")
    app = create_app(settings, Herdr(runner=runner), State(bridge_id="1" * 32))

    info = TestClient(app).get("/info", headers=AUTH).json()

    assert (info["bridge_id"], info["name"]) == ("1" * 32, "studio")


def test_info_needs_the_token(tmp_path: Path) -> None:
    assert (
        roots_client(FakeRunner({}), two_roots(tmp_path)).get("/info").status_code
        == 401
    )


def test_info_without_a_working_herdr_has_no_herdr_version(tmp_path: Path) -> None:
    runner = FakeRunner({("--version",): err("cli_failed")})
    info = roots_client(runner, two_roots(tmp_path)).get("/info", headers=AUTH).json()
    assert info["herdr_version"] is None


@pytest.mark.parametrize(
    ("hostname", "name"),
    [
        ("Studio-Mac.local", "studio-mac"),
        ("my_box", "my-box"),
        ("---.lan", "agent-host"),
    ],
)
def test_host_names_are_slugs(
    monkeypatch: pytest.MonkeyPatch, hostname: str, name: str
) -> None:
    monkeypatch.setattr("agent_bridge.host.socket.gethostname", lambda: hostname)
    assert host_name() == name


@pytest.mark.parametrize(
    ("sys_platform", "name"),
    [("darwin", "darwin"), ("linux", "linux"), ("win32", "windows")],
)
def test_platforms_are_named_alike(
    monkeypatch: pytest.MonkeyPatch, sys_platform: str, name: str
) -> None:
    monkeypatch.setattr("sys.platform", sys_platform)
    assert platform_name() == name


@pytest.mark.parametrize(
    ("name", "folder"),
    [
        ("webapp", "projects/webapp"),
        ("billing", "work/billing"),
        ("api", None),
        ("missing", None),
    ],
)
def test_projects_are_looked_up_under_each_root_in_turn(
    tmp_path: Path, name: str, folder: str | None
) -> None:
    # The first root wins a name both have; folders deeper down are not projects.
    response = roots_client(FakeRunner({}), two_roots(tmp_path)).get(
        f"/projects/{name}", headers=AUTH
    )
    if folder is None:
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "project_not_found"
    else:
        assert response.json() == {"cwd": str((tmp_path / folder).resolve())}


@pytest.mark.parametrize(
    "name",
    [
        ".",
        "x..y",
        "~webapp",
        "a\\b",
        "C:webapp",
        " ",
        "a%00b",
        "webapp/api",
        "webapp%2Fapi",
        "",
        "a" * 300,
    ],
)
def test_project_lookups_refuse_anything_but_a_folder_name(
    tmp_path: Path, name: str
) -> None:
    response = roots_client(FakeRunner({}), two_roots(tmp_path)).get(
        f"/projects/{name}", headers=AUTH
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "project_not_found"


def test_project_lookups_skip_links_out_of_the_roots(
    tmp_path: Path, symlink: Callable[[Path, Path], None]
) -> None:
    roots = two_roots(tmp_path)
    (tmp_path / "outside").mkdir()
    symlink(roots[0] / "link-out", tmp_path / "outside")
    response = roots_client(FakeRunner({}), roots).get(
        "/projects/link-out", headers=AUTH
    )
    assert response.status_code == 404


def test_project_lookups_skip_a_symlink_loop(
    tmp_path: Path, symlink: Callable[[Path, Path], None]
) -> None:
    # "billing" is a folder under the second root; the first has a loop by that name.
    roots = two_roots(tmp_path)
    symlink(roots[0] / "billing", roots[0] / "loop")
    symlink(roots[0] / "loop", roots[0] / "billing")
    response = roots_client(FakeRunner({}), roots).get(
        "/projects/billing", headers=AUTH
    )
    assert response.json() == {"cwd": str((roots[1] / "billing").resolve())}


def test_start_takes_a_project_name_and_names_the_agent_after_it(
    tmp_path: Path,
) -> None:
    roots = two_roots(tmp_path)
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = roots_client(runner, roots).post(
        "/agents", headers=AUTH, json={"project": "billing"}
    )
    assert response.status_code == 201, response.text
    created = runner.called("workspace", "create")[0]
    assert created[created.index("--cwd") + 1] == str(roots[1] / "billing")
    assert runner.called("agent", "start")[0][2] == "billing"


@pytest.mark.parametrize("given", ["alias", "{root}/alias"])
def test_start_names_the_agent_after_the_project_as_given(
    tmp_path: Path, given: str, symlink: Callable[[Path, Path], None]
) -> None:
    # Not after the folder a link leads to: the user said "alias".
    roots = two_roots(tmp_path)
    symlink(roots[0] / "alias", roots[0] / "webapp")
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = roots_client(runner, roots).post(
        "/agents", headers=AUTH, json={"project": given.format(root=roots[0])}
    )
    assert response.status_code == 201, response.text
    created = runner.called("workspace", "create")[0]
    assert created[created.index("--cwd") + 1] == str((roots[0] / "webapp").resolve())
    assert runner.called("agent", "start")[0][2] == "alias"


def test_start_takes_an_absolute_project_path(tmp_path: Path) -> None:
    roots = two_roots(tmp_path)
    runner = FakeRunner(start_responses(trust_dialog=False))
    response = roots_client(runner, roots).post(
        "/agents",
        headers=AUTH,
        json={"project": str(roots[0] / "webapp" / "api"), "name": "x"},
    )
    assert response.status_code == 201, response.text
    created = runner.called("workspace", "create")[0]
    assert created[created.index("--cwd") + 1] == str(roots[0] / "webapp" / "api")


@pytest.mark.parametrize(
    ("folder", "status", "code"),
    [
        ("outside", 403, "path_not_allowed"),
        ("projects/missing", 404, "not_a_directory"),
    ],
)
def test_start_refuses_an_absolute_project_path_it_may_not_use(
    tmp_path: Path, folder: str, status: int, code: str
) -> None:
    (tmp_path / "outside").mkdir()
    runner = FakeRunner({})
    response = roots_client(runner, two_roots(tmp_path)).post(
        "/agents", headers=AUTH, json={"project": str(tmp_path / folder)}
    )
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert runner.calls == []


@pytest.mark.parametrize(
    "project", ["..", ".", "webapp/api", "x..y", "~", "a\\b", "C:webapp"]
)
def test_start_refuses_a_project_that_is_neither_name_nor_absolute_path(
    tmp_path: Path, project: str
) -> None:
    runner = FakeRunner({})
    response = roots_client(runner, two_roots(tmp_path)).post(
        "/agents", headers=AUTH, json={"project": project}
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "bad_project"
    assert (
        error["message"]
        == 'Give the project as one folder name, like "webapp", or as an absolute path.'
    )
    assert runner.calls == []


def test_start_in_an_unknown_project_says_where_it_looked(tmp_path: Path) -> None:
    roots = two_roots(tmp_path)
    runner = FakeRunner({})
    response = roots_client(runner, roots).post(
        "/agents", headers=AUTH, json={"project": "nope"}
    )
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "project_not_found"
    assert (
        error["message"]
        == f"There is no project named 'nope' in {roots[0]} or {roots[1]}."
    )
    assert runner.calls == []


def test_start_with_cwd_only_is_refused(root: Path) -> None:
    runner = FakeRunner({})
    response = client(runner, root).post(
        "/agents", json={"cwd": str(root / "project")}, headers=AUTH
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "project"]
    assert runner.calls == []


def test_info_has_no_projects_root(tmp_path: Path) -> None:
    runner = FakeRunner({("--version",): (0, "herdr 0.9.5\n", "")})
    c = roots_client(runner, two_roots(tmp_path))
    assert "projects_root" not in c.get("/info", headers=AUTH).json()


def test_agents_say_which_project_they_work_in(tmp_path: Path) -> None:
    roots = two_roots(tmp_path)
    cwds = [
        roots[0] / "webapp" / "api",
        roots[1] / "billing",
        roots[1],
        Path("/elsewhere/repo"),
    ]
    working = [
        agent(f"w{i}:p1", status="working", cwd=str(cwd)) for i, cwd in enumerate(cwds)
    ]
    runner = FakeRunner({("agent", "list"): ok({"agents": working})})
    listed = roots_client(runner, roots).get("/agents", headers=AUTH).json()
    assert [a["project"] for a in listed] == ["webapp/api", "billing", None, None]


def test_a_blocked_agent_refuses_the_owner_with_its_approval(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="blocked", cwd=str(root / "project"))}
            ),
            ("agent", "read"): (0, PERMISSION, ""),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "hi"}
    )
    assert response.status_code == 409
    approval = response.json()["error"]["approval"]
    assert approval["options"][0] == {"key": "1", "label": "Yes"}
    assert "curl -sI https://example.com" in approval["question"].splitlines()
    assert runner.called("agent", "read")[0][-4:] == [
        "--source",
        "visible",
        "--format",
        "text",
    ]


def test_a_blocked_agent_refuses_a_sender_with_its_approval(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="blocked", cwd=str(root / "project"))}
            ),
            ("agent", "read"): (0, PERMISSION, ""),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "hi", "sender": "w2:p1"}
    )
    assert response.status_code == 409
    assert response.json()["error"]["approval"]["options"][0] == {
        "key": "1",
        "label": "Yes",
    }


def test_herdr_refusing_the_owners_prompt_is_agent_blocked(root: Path) -> None:
    # Blocked between the status check and the typing: herdr refuses, not a 502.
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="idle", cwd=str(root / "project"))}
            ),
            ("agent", "prompt"): err("agent_blocked"),
            ("agent", "read"): (0, PERMISSION, ""),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "hi"}
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "agent_blocked"
    assert error["approval"]["options"][0] == {"key": "1", "label": "Yes"}


def test_a_refusal_whose_screen_cant_be_read_has_no_approval(root: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok(
                {"agent": agent(status="blocked", cwd=str(root / "project"))}
            ),
            ("agent", "read"): err("pane_not_found"),
        }
    )
    response = client(runner, root).post(
        "/agents/w1:p1/prompt", headers=AUTH, json={"text": "hi"}
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "agent_blocked" and "approval" not in error


def test_shutdown_waits_for_the_background_tasks_to_finish_cleaning_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cleaned: list[str] = []

    def runs_until_cancelled(name: str):
        async def run(self) -> None:
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                # Cleanup that yields, as a write does.
                await asyncio.sleep(0.05)
                cleaned.append(name)
                raise

        return run

    monkeypatch.setattr(AddressKeeper, "run", runs_until_cancelled("keeper"))
    monkeypatch.setattr(Watcher, "run", runs_until_cancelled("watcher"))
    state = State(
        bridge_id="1" * 32,
        gateway=Gateway(url="https://gw.example", gateway_id="g", name="mac"),
    )
    settings = Settings(
        token=TOKEN,
        allowed_roots=(tmp_path.resolve(),),
        host="192.168.1.20",
        restore_agents=True,
    )

    with TestClient(
        create_app(
            settings,
            Herdr(runner=FakeRunner({})),
            state,
            agents_path=tmp_path / "agents.json",
        )
    ):
        pass

    assert sorted(cleaned) == ["keeper", "watcher"]


def test_shutdown_stops_waiting_for_a_cleanup_that_hangs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def hangs_on_cancel(self: object) -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            # A shielded herdr call that never returns.
            await asyncio.shield(asyncio.sleep(3600))

    monkeypatch.setattr(Watcher, "run", hangs_on_cancel)
    monkeypatch.setattr(app_module, "SHUTDOWN_WAIT_SECONDS", 0.1)
    settings = Settings(
        token=TOKEN,
        allowed_roots=(tmp_path.resolve(),),
        host="192.168.1.20",
        restore_agents=True,
    )

    started = time.monotonic()
    with TestClient(
        create_app(
            settings, Herdr(runner=FakeRunner({})), agents_path=tmp_path / "agents.json"
        )
    ):
        pass

    assert time.monotonic() - started < 5
    assert "still cleaning up" in caplog.text


def test_a_background_task_that_crashes_is_logged_while_the_bridge_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def crashes(self) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(Watcher, "run", crashes)
    settings = Settings(
        token=TOKEN,
        allowed_roots=(tmp_path.resolve(),),
        host="192.168.1.20",
        restore_agents=True,
    )

    with TestClient(
        create_app(
            settings, Herdr(runner=FakeRunner({})), agents_path=tmp_path / "agents.json"
        )
    ):
        deadline = time.monotonic() + 5
        while "boom" not in caplog.text and time.monotonic() < deadline:
            time.sleep(0.01)
        assert "boom" in caplog.text


@pytest.fixture
def on_the_loop(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Filesystem lookups made on the event loop's thread, where a slow or network-mounted
    folder would hold up every other request."""
    calls: list[str] = []

    def watched(name: str, original: Callable) -> Callable:
        def call(*args, **kwargs):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                calls.append(name)
            return original(*args, **kwargs)

        return call

    for name in ("resolve", "is_dir"):
        monkeypatch.setattr(Path, name, watched(name, getattr(Path, name)))
    monkeypatch.setattr(os.path, "samefile", watched("samefile", os.path.samefile))
    return calls


def test_requests_look_folders_up_off_the_event_loop(
    root: Path, monkeypatch: pytest.MonkeyPatch, on_the_loop: list[str]
) -> None:
    info = {"process_info": {"foreground_processes": [{"name": "claude", "pid": 1}]}}
    project = str(root / "project")
    runner = FakeRunner(
        {
            **start_responses(trust_dialog=False),
            ("agent", "get"): ok({"agent": agent(status="working", cwd=project)}),
            ("agent", "rename"): ok({"agent": agent(status="working", cwd=project)}),
            ("workspace", "rename"): ok({"type": "ok"}),
            ("pane", "process-info"): ok(info),
            ("pane", "close"): ok({"type": "ok"}),
        }
    )
    monkeypatch.setattr(
        "agent_bridge.agents.roster.claude_environ",
        lambda _: {"CLAUDE_CONFIG_DIR": str(root / ".claude-work")},
    )
    c = client(runner, root, accounts={"work": {"config_dir": root / ".claude-work"}})
    on_the_loop.clear()

    assert c.get("/projects/project", headers=AUTH).status_code == 200
    assert c.post("/agents", headers=AUTH, json={"project": project}).status_code == 201
    assert c.get("/agents/w1:p1", headers=AUTH).json()["account"] == "work"
    renamed = c.patch("/agents/w1:p1", headers=AUTH, json={"name": "x"})
    assert renamed.status_code == 200
    assert c.delete("/agents/w1:p1", headers=AUTH).status_code == 204

    assert on_the_loop == []
