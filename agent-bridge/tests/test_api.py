"""The API layer: each domain error's HTTP status, code and text, the prompt result, and
where output comes from."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent_bridge.agents import errors
from agent_bridge.agents.errors import (
    AgentBlocked,
    AgentBusy,
    AgentError,
    AgentLimitReached,
    AgentNotAllowed,
    AgentNotDetected,
    BadProject,
    FolderNotTrusted,
    NotADirectory,
    PathNotAllowed,
    ProjectNotFound,
    TrustRefused,
    UnknownAccount,
)
from agent_bridge.agents.models import AgentSummary, Delivery, Output, Prompted
from agent_bridge.api.errors import (
    STATUS,
    ApiError,
    install_error_handlers,
    status_of,
)
from agent_bridge.api.schemas import Approval, ApprovalOption, PromptResult
from agent_bridge.app import create_app
from agent_bridge.herdr import Herdr, HerdrError
from agent_bridge.screen import ApprovalPrompt, Option
from agent_bridge.settings import Settings
from agent_bridge.turns import hook
from fakes import FakeRunner, ok

PROMPT = ApprovalPrompt(
    question="Bash\nls\nDo you want to proceed?",
    options=[Option(key="1", label="Yes"), Option(key="2", label="No")],
)


def answer_to(error: Exception) -> tuple[int, bytes]:
    app = FastAPI()
    install_error_handlers(app)

    @app.get("/")
    async def refuse() -> None:
        raise error

    response = TestClient(app).get("/")
    return response.status_code, response.content


@pytest.mark.parametrize(
    ("error", "status", "code", "text"),
    [
        (
            ApiError(401, "unauthorized", "invalid token"),
            401,
            "unauthorized",
            "invalid token",
        ),
        (
            ProjectNotFound("There is no project named 'nope'."),
            404,
            "project_not_found",
            "There is no project named 'nope'.",
        ),
        (
            PathNotAllowed("/etc is outside the allowed roots"),
            403,
            "path_not_allowed",
            "/etc is outside the allowed roots",
        ),
        (
            NotADirectory("/work/file is not a directory"),
            404,
            "not_a_directory",
            "/work/file is not a directory",
        ),
        (
            AgentNotAllowed("Agent w1:p1 works in /elsewhere."),
            403,
            "agent_not_allowed",
            "Agent w1:p1 works in /elsewhere.",
        ),
        (
            BadProject("Give the project as one folder name."),
            422,
            "bad_project",
            "Give the project as one folder name.",
        ),
        (
            UnknownAccount("There is no account named 'nope'."),
            422,
            "unknown_account",
            "There is no account named 'nope'.",
        ),
        (
            TrustRefused("refusing to edit the default Claude config"),
            409,
            "trust_refused",
            "refusing to edit the default Claude config",
        ),
        (
            AgentLimitReached("Refusing to start a new agent."),
            409,
            "agent_limit_reached",
            "Refusing to start a new agent.",
        ),
        (AgentBusy("Still working."), 409, "agent_busy", "Still working."),
        (AgentBlocked("Waiting."), 409, "agent_blocked", "Waiting."),
        (
            FolderNotTrusted("Claude Code does not trust /work."),
            409,
            "folder_not_trusted",
            "Claude Code does not trust /work.",
        ),
        (
            AgentNotDetected("Claude Code didn't come up."),
            502,
            "agent_not_detected",
            "Claude Code didn't come up.",
        ),
        (
            HerdrError("pane_not_found", "No pane w9:p9."),
            404,
            "pane_not_found",
            "No pane w9:p9.",
        ),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_every_domain_error_has_todays_status_and_code(
    error: AgentError | ApiError | HerdrError, status: int, code: str, text: str
) -> None:
    assert (error.code, error.message) == (code, text)
    assert str(error) == f"{code}: {text}"
    if isinstance(error, AgentError):
        assert status_of(error) == status
    body = f'{{"error":{{"code":"{code}","message":"{text}"}}}}'.encode()
    assert answer_to(error) == (status, body)


def test_every_domain_error_has_a_status() -> None:
    domain = [
        cls
        for cls in vars(errors).values()
        if isinstance(cls, type)
        and issubclass(cls, AgentError)
        and cls is not AgentError
    ]
    assert len(domain) == 12
    assert set(STATUS) == set(domain)
    assert len({cls.code for cls in domain}) == 12


def test_an_unlisted_domain_error_still_gets_an_error_body() -> None:
    class StillBusy(AgentBusy):
        pass

    class Unlisted(AgentError):
        code = "unlisted"

    assert answer_to(StillBusy("Busy.")) == (
        409,
        b'{"error":{"code":"agent_busy","message":"Busy."}}',
    )
    assert answer_to(Unlisted("Odd.")) == (
        500,
        b'{"error":{"code":"unlisted","message":"Odd."}}',
    )


def test_a_blocked_refusal_carries_the_approval_only_when_read() -> None:
    status, body = answer_to(AgentBlocked("Waiting.", PROMPT))
    assert status == 409
    assert body == (
        b'{"error":{"code":"agent_blocked","message":"Waiting.","approval":'
        b'{"question":"Bash\\nls\\nDo you want to proceed?","options":'
        b'[{"key":"1","label":"Yes"},{"key":"2","label":"No"}],"cut":false}}}'
    )

    assert answer_to(AgentBlocked("Waiting.", None)) == (
        409,
        b'{"error":{"code":"agent_blocked","message":"Waiting."}}',
    )


def test_prompt_result_from_prompted_maps_the_approval() -> None:
    agent = AgentSummary(
        id="w1:p1",
        name="probe",
        title=None,
        status="blocked",
        cwd=None,
        workspace_id="w1",
    )
    output = Output(text="", truncated=False)

    asked = PromptResult.from_prompted(
        Prompted(
            agent=agent,
            output=output,
            unconfirmed=True,
            delivery=Delivery.SENT,
            approval=PROMPT,
        )
    )
    assert asked == PromptResult(
        agent=agent,
        output=output,
        unconfirmed=True,
        delivery="sent",
        approval=Approval(
            question="Bash\nls\nDo you want to proceed?",
            options=[
                ApprovalOption(key="1", label="Yes"),
                ApprovalOption(key="2", label="No"),
            ],
            cut=False,
        ),
    )

    waited = PromptResult.from_prompted(
        Prompted(agent=agent, output=output, timed_out=True)
    )
    assert waited == PromptResult(agent=agent, output=output, timed_out=True)
    assert waited.approval is None
    assert waited.delivery == "waited"


def test_the_domain_imports_no_web_framework() -> None:
    code = (
        "import sys\n"
        "import agent_bridge.agents.lifecycle\n"
        "import agent_bridge.agents.prompter\n"
        "import agent_bridge.agents.roster\n"
        "import agent_bridge.restore\n"
        "web = ('fastapi', 'starlette', 'agent_bridge.api')\n"
        "bad = [m for m in sys.modules if m in web or m.startswith(tuple(w + '.' for w in web))]\n"
        "assert not bad, bad\n"
    )

    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


# --- Where output comes from ------------------------------------------------------------

TOKEN = "t" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}
STOP = (Path(__file__).parent / "hooks" / "stop.json").read_bytes()
REPLY = json.loads(STOP)["last_assistant_message"]


def stopped_agent(root: Path, status: str) -> dict:
    """An agent whose Stop hook saved a reply."""
    hook.record(STOP, root / ".claude-agents", "w1:p1", 100.0)
    return {
        "agent": "claude",
        "agent_status": status,
        "cwd": str(root),
        "pane_id": "w1:p1",
        "workspace_id": "w1",
        "agent_session": {"kind": "id", "value": json.loads(STOP)["session_id"]},
    }


def output_client(root: Path, runner: FakeRunner) -> TestClient:
    settings = Settings(
        token=TOKEN,
        allowed_roots=(root.resolve(),),
        claude_config_dir=root / ".claude-agents",
    )
    return TestClient(create_app(settings, Herdr(runner=runner)))


@pytest.mark.parametrize(
    ("status", "text", "source"),
    [("idle", REPLY, "reply"), ("working", "on screen", "screen")],
)
def test_output_says_where_it_came_from(
    tmp_path: Path, status: str, text: str, source: str
) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": stopped_agent(tmp_path, status)}),
            ("agent", "read"): (0, "on screen\n", ""),
        }
    )

    response = output_client(tmp_path, runner).get("/agents/w1:p1/output", headers=AUTH)

    assert response.json() == {"text": text, "truncated": False, "source": source}


@pytest.mark.parametrize("source", ["visible", "recent", "recent-unwrapped"])
def test_output_with_a_source_never_returns_the_reply(
    tmp_path: Path, source: str
) -> None:
    stopped_agent(tmp_path, "idle")
    runner = FakeRunner({("agent", "read"): (0, "on screen\n", "")})

    response = output_client(tmp_path, runner).get(
        f"/agents/w1:p1/output?source={source}", headers=AUTH
    )

    assert response.json() == {
        "text": "on screen",
        "truncated": False,
        "source": "screen",
    }
    # Exactly the calls made before replies: herdr isn't asked for the agent.
    assert runner.called("agent", "get") == []


def test_a_wait_that_ends_blocked_returns_the_approval(tmp_path: Path) -> None:
    request = Path(__file__).parent / "hooks" / "permission_request_bash.json"
    screen = Path(__file__).parent / "screens" / "macos-bash-permission.txt"
    blocked = stopped_agent(tmp_path, "blocked")
    saved = request.read_text(encoding="utf-8").replace(
        "a204d5d6-0613-46aa-a5a3-1eabfcb0dcd7", json.loads(STOP)["session_id"]
    )
    hook.record(saved.encode(), tmp_path / ".claude-agents", "w1:p1", 200.0)
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": blocked}),
            ("agent", "wait"): ok({"agent": blocked}),
            ("agent", "read"): (0, screen.read_text(encoding="utf-8"), ""),
        }
    )

    response = output_client(tmp_path, runner).post(
        "/agents/w1:p1/wait", json={"timeout_s": 5}, headers=AUTH
    )

    assert response.json()["approval"] == {
        "question": "Bash\ndate",
        "options": [{"key": "1", "label": "Yes"}, {"key": "2", "label": "No"}],
        "cut": False,
    }
