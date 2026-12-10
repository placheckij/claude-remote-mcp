"""agent-bridge's answers as the client returns them: parsed once, a malformed one refused."""

import asyncio

import httpx
import pytest

import fake_bridge
from fake_bridge import info, url
from mcp_gateway.bridge import (
    Agent,
    AgentBridge,
    AgentDetails,
    Approval,
    BridgeError,
    Info,
    Output,
    PromptResult,
    StartedAgent,
)

UNUSABLE = "The agent host's answer couldn't be used; update its agent-bridge."
# Some fields null, as a current agent-bridge may send them.
INFO = info(herdr_version=None, accounts=["work"])
AGENT = {**fake_bridge.AGENT, "title": None}
OUTPUT = {"text": "done", "truncated": False}
APPROVAL = {"question": "Proceed?", "options": [{"key": "1", "label": "Yes"}]}
RESULT = {
    "agent": AGENT,
    "output": OUTPUT,
    "timed_out": False,
    "unconfirmed": False,
    "delivery": "waited",
    "approval": None,
}
STARTED = {**AGENT, "remote_control": "on"}


def bridge(method: str, path: str, response: httpx.Response) -> AgentBridge:
    def answer(request: httpx.Request) -> httpx.Response:
        assert (request.method, request.url.path) == (method, path)
        return response

    return AgentBridge(
        httpx.AsyncClient(base_url=url("mac"), transport=httpx.MockTransport(answer))
    )


# Each call, the route it asks and a full answer to it.
CALLS = {
    "info": (lambda b: b.info(), "GET", "/info", INFO),
    "list_agents": (lambda b: b.list_agents(), "GET", "/agents", [AGENT]),
    "get_agent": (lambda b: b.get_agent("w1:p1"), "GET", "/agents/w1:p1", AGENT),
    "read_output": (
        lambda b: b.read_output("w1:p1", 20),
        "GET",
        "/agents/w1:p1/output",
        OUTPUT,
    ),
    "prompt": (
        lambda b: b.prompt("w1:p1", "hi", 20, 20),
        "POST",
        "/agents/w1:p1/prompt",
        RESULT,
    ),
    "wait": (lambda b: b.wait("w1:p1", 20, 20), "POST", "/agents/w1:p1/wait", RESULT),
    "start_agent": (
        lambda b: b.start_agent(project="webapp"),
        "POST",
        "/agents",
        STARTED,
    ),
    "rename_agent": (
        lambda b: b.rename_agent("w1:p1", "api"),
        "PATCH",
        "/agents/w1:p1",
        AGENT,
    ),
}


def ask(call: str, answer=None):
    send, method, path, full = CALLS[call]
    response = httpx.Response(200, json=full if answer is None else answer)
    return asyncio.run(send(bridge(method, path, response)))


@pytest.mark.parametrize(
    ("call", "model"),
    [
        ("info", Info),
        ("get_agent", AgentDetails),
        ("read_output", Output),
        ("prompt", PromptResult),
        ("wait", PromptResult),
        ("start_agent", StartedAgent),
        ("rename_agent", Agent),
    ],
)
def test_a_full_answer_comes_back_as_its_model(call: str, model: type) -> None:
    assert isinstance(ask(call), model)


def test_answers_read_as_attributes() -> None:
    (agent,) = ask("list_agents")
    assert (agent.id, agent.project, agent.account) == ("w1:p1", "webapp", None)
    result = ask("prompt", {**RESULT, "approval": APPROVAL})
    assert result.approval.options[0].label == "Yes" and result.output.text == "done"
    context = {"percent": 34, "tokens": 340_000, "window": 1_000_000}
    assert ask("get_agent", {**AGENT, "context": context}).context.percent == 34
    assert ask("start_agent").remote_control == "on"


@pytest.mark.parametrize(
    ("call", "answer"),
    [
        ("info", {k: v for k, v in INFO.items() if k != "platform"}),
        ("info", {k: v for k, v in INFO.items() if k != "bridge_id"}),
        ("list_agents", [{k: v for k, v in AGENT.items() if k != "question"}]),
        ("get_agent", {k: v for k, v in AGENT.items() if k != "context"}),
        ("read_output", {"text": "done"}),
        ("prompt", {k: v for k, v in RESULT.items() if k != "delivery"}),
        (
            "wait",
            {**RESULT, "agent": {k: v for k, v in AGENT.items() if k != "account"}},
        ),
        ("start_agent", AGENT),
        ("rename_agent", {"name": "api"}),
    ],
)
def test_an_answer_without_a_field_is_refused(call: str, answer) -> None:
    # A current agent-bridge sends every field, some as null.
    with pytest.raises(BridgeError) as refused:
        ask(call, answer)
    assert str(refused.value) == UNUSABLE


@pytest.mark.parametrize(
    ("call", "answer"),
    [
        ("list_agents", [{**AGENT, "project": 5}]),
        ("prompt", {**RESULT, "delivery": "later"}),
        ("start_agent", {**STARTED, "remote_control": "maybe"}),
        ("get_agent", ["w1:p1"]),
    ],
)
def test_an_answer_of_the_wrong_kind_is_refused(call: str, answer) -> None:
    with pytest.raises(BridgeError) as refused:
        ask(call, answer)
    assert str(refused.value) == UNUSABLE and refused.value.status is None


def test_fields_the_gateway_doesnt_read_are_ignored() -> None:
    info = ask("info", {**INFO, "uptime_s": 5})
    assert "uptime_s" not in info.model_dump() and "roots" not in info.model_dump()
    (agent,) = ask("list_agents", [{**AGENT, "pid": 7}])
    assert agent.name == "webapp" and "pid" not in agent.model_dump()


def test_fields_the_gateway_doesnt_read_may_be_missing() -> None:
    # A later agent-bridge may drop them; the gateway still calls it.
    unread = ("herdr_version", "roots", "projects_root", "max_agents")
    assert ask("info", {k: v for k, v in INFO.items() if k not in unread}).name == "mac"
    agent = {k: v for k, v in AGENT.items() if k not in ("workspace_id", "context")}
    assert ask("list_agents", [agent])[0].id == "w1:p1"


def test_an_approval_without_cut_is_not_cut() -> None:
    # An older agent-bridge sends no cut.
    assert Approval.model_validate({"question": "q", "options": []}).cut is False


def test_stored_info_is_the_whole_answer() -> None:
    # bridges.json records /info as the bridge sent it, fields the gateway ignores too.
    answer = {**INFO, "uptime_s": 5}
    assert ask("info", answer).answer == answer
    # The model keeps it itself, however it is made, and as a copy of what it was given.
    made = Info.model_validate(answer)
    answer["uptime_s"] = 6
    assert made.answer == {**INFO, "uptime_s": 5}


def blocked(approval: dict) -> BridgeError:
    """What a prompt to a blocked agent raises, its question given as `approval`."""
    error = {"code": "agent_blocked", "message": "Blocked.", "approval": approval}
    response = httpx.Response(409, json={"error": error})
    prompting = bridge("POST", "/agents/w1:p1/prompt", response)
    with pytest.raises(BridgeError) as refused:
        asyncio.run(prompting.prompt("w1:p1", "hi", 20, 20))
    return refused.value


def test_a_blocked_agents_question_comes_with_the_refusal() -> None:
    refused = blocked(APPROVAL)
    assert refused.code == "agent_blocked"
    assert refused.approval == Approval.model_validate(APPROVAL)


def test_an_unreadable_question_leaves_the_refusal_without_one() -> None:
    refused = blocked({"options": []})
    assert str(refused) == "Blocked." and refused.approval is None


@pytest.mark.parametrize(
    "body",
    [
        {"error": {"code": "cli_failed", "message": ""}},
        {"error": {"code": "cli_failed", "message": "  "}},
        {"error": {"code": "cli_failed"}},
        {"detail": ""},
        [],
    ],
)
def test_a_refusal_without_a_reason_still_says_something(body) -> None:
    # agent-bridge restarting mid-prompt once answered with an empty message.
    prompting = bridge("POST", "/agents/w1:p1/prompt", httpx.Response(502, json=body))
    with pytest.raises(BridgeError) as refused:
        asyncio.run(prompting.prompt("w1:p1", "hi", 20, 20))
    assert str(refused.value) == "agent-bridge returned HTTP 502 without saying why."
