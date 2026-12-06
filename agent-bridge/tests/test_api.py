"""The API layer: each domain error's HTTP status, code and text, and the prompt result."""

import subprocess
import sys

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
from agent_bridge.herdr import HerdrError
from agent_bridge.screen import ApprovalPrompt, Option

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
        b'[{"key":"1","label":"Yes"},{"key":"2","label":"No"}]}}}'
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
