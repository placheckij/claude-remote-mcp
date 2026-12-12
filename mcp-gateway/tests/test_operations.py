"""The operations package on its own: each run on a real Fleet whose hosts are fake
agent-bridges, with no MCP in it."""

import json
import re
from pathlib import Path

import httpx
import pytest

from fake_bridge import (
    AGENT,
    INFO,
    TOKEN,
    Hosts,
    agents,
    info,
    refusal,
    refused,
    result,
    run,
    url,
)
from mcp_gateway import operations
from mcp_gateway.bridge import AgentBridge, BridgeError, BridgeTimeout
from mcp_gateway.fleet import Fleet, NoHosts
from mcp_gateway.operations import (
    AgentDetails,
    AnswerAgent,
    Effect,
    EmergencyBroadcast,
    ListAgents,
    Operation,
    ReadOutput,
    Refusal,
    RenameAgent,
    Reply,
    SendPrompt,
    StartAgent,
    StopAgent,
    Unconfirmed,
    WaitForAgent,
)

LATE = httpx.ReadTimeout("read timed out")


def test_an_operation_runs_on_a_fleet_alone(fleet: Fleet, hosts: Hosts) -> None:
    hosts.route(
        "mac",
        "GET",
        "/agents/w1:p1/output",
        httpx.Response(200, json={"text": "Done.", "truncated": True}),
    )
    reply = run(ReadOutput(fleet).run("w1:p1", 5))
    assert isinstance(reply, Reply)
    assert reply == "(earlier output cut)\nDone."
    assert hosts.fakes["mac"].requests[-1].url.params["lines"] == "5"


def test_read_output_asks_for_no_source_by_default(fleet: Fleet, hosts: Hosts) -> None:
    hosts.route(
        "mac",
        "GET",
        "/agents/w1:p1/output",
        httpx.Response(200, json={"text": "Done.", "truncated": False}),
    )
    run(ReadOutput(fleet).run("w1:p1", 20))
    assert dict(hosts.fakes["mac"].requests[-1].url.params) == {"lines": "20"}


def test_read_output_with_terminal_asks_for_the_recent_screen(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "GET",
        "/agents/w1:p1/output",
        httpx.Response(
            200, json={"text": "Done.", "truncated": False, "source": "screen"}
        ),
    )
    reply = run(ReadOutput(fleet).run("w1:p1", 20, terminal=True))
    assert reply == "Done."
    assert dict(hosts.fakes["mac"].requests[-1].url.params) == {
        "lines": "20",
        "source": "recent",
    }


def test_an_output_without_a_source_is_still_read(fleet: Fleet, hosts: Hosts) -> None:
    # An older agent-bridge sends no source field.
    hosts.route(
        "mac",
        "GET",
        "/agents/w1:p1/output",
        httpx.Response(200, json={"text": "Done.", "truncated": False}),
    )
    assert run(ReadOutput(fleet).run("w1:p1")) == "Done."


def test_a_bridge_error_is_a_refusal_with_its_text(fleet: Fleet, hosts: Hosts) -> None:
    hosts.route(
        "mac",
        "GET",
        "/agents/w1:p1/output",
        refusal(404, "agent_not_found", "No agent w1:p1."),
    )
    with pytest.raises(Refusal) as raised:
        run(ReadOutput(fleet).run("w1:p1"))
    assert str(raised.value) == "No agent w1:p1."
    assert isinstance(raised.value.__cause__, BridgeError)


@pytest.mark.parametrize(
    "call",
    [
        lambda fleet: ListAgents(fleet).run(),
        lambda fleet: EmergencyBroadcast(fleet).run("hi", "owner"),
    ],
)
def test_asking_every_host_without_hosts_is_refused(hosts: Hosts, call) -> None:
    with pytest.raises(NoHosts):
        run(call(hosts.fleet()))


def test_list_agents_asks_each_host_on_the_real_fleet(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.add("pc")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    hosts.route("pc", "GET", "/agents", agents())
    assert run(ListAgents(fleet).run()) == (
        "1 agent on 2 hosts.\nmac, 1 agent:\nmac/w1:p1 · webapp · idle · webapp\nNo agents on pc."
    )


def test_emergency_broadcast_reaches_the_agents_on_the_real_fleet(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "GET", "/agents", agents("w1:p1", "w2:p1"))
    for agent_id in ("w1:p1", "w2:p1"):
        hosts.route("mac", "POST", f"/agents/{agent_id}/prompt", result("working"))
    reply = run(EmergencyBroadcast(fleet).run("stop now", "owner"))
    assert reply == "Sent to 2 agents."
    assert hosts.fakes["mac"].paths()[-2:] == [
        "/agents/w1:p1/prompt",
        "/agents/w2:p1/prompt",
    ]


async def _raise(error: Exception) -> None:
    raise error


async def _value() -> str:
    return "done"


def _act(fleet: Fleet, call, **kwargs):
    phrases = {"happened": "it may have", "check_with": "list_agents", "retry": "it"}
    return run(StopAgent(fleet).act(call, **phrases, **kwargs))


def test_an_acting_call_that_timed_out_says_it_may_have_gone_through(
    fleet: Fleet,
) -> None:
    outcome = _act(fleet, _raise(BridgeTimeout("No answer in time.")))
    assert isinstance(outcome, Unconfirmed)
    assert (
        outcome
        == "No answer in time; it may have. Check with list_agents before it again."
    )


def test_an_acting_call_answered_passes_its_answer_through(fleet: Fleet) -> None:
    assert _act(fleet, _value()) == "done"


def test_an_acting_call_refused_is_a_refusal_with_its_text(fleet: Fleet) -> None:
    with pytest.raises(Refusal) as raised:
        _act(fleet, _raise(BridgeError("No such agent.", status=404)))
    assert str(raised.value) == "No such agent."
    with pytest.raises(Refusal) as raised:
        _act(
            fleet,
            _raise(BridgeError("No.", status=409)),
            refusal=lambda _: "Said otherwise.",
        )
    assert str(raised.value) == "Said otherwise."


def test_a_prompt_that_timed_out_is_unconfirmed_not_refused(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", LATE)
    outcome = run(SendPrompt(fleet).run("w1:p1", "hi", "owner"))
    assert isinstance(outcome, Unconfirmed)
    assert outcome == (
        "The agent host didn't answer in time; the prompt may have been sent. Check with "
        "wait_for_agent before sending it again."
    )


def test_keys_that_timed_out_are_unconfirmed_not_refused(
    fleet: Fleet, hosts: Hosts
) -> None:
    # The keys were most likely typed; answering again would answer the agent's next
    # question. Nor is the wait asked for: the keys may not have gone through.
    hosts.route("mac", "POST", "/agents/w1:p1/keys", LATE)
    outcome = run(AnswerAgent(fleet).run("w1:p1", ["Down", "Enter"], wait_seconds=20))
    assert isinstance(outcome, Unconfirmed)
    assert outcome == (
        "The agent host didn't answer in time; Down Enter may have been sent to w1:p1. "
        "Check with agent_details before answering again."
    )
    assert hosts.fakes["mac"].paths() == ["/agents/w1:p1/keys"]


def test_a_prompt_to_a_blocked_agent_is_refused_with_what_to_do(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        refusal(409, "agent_blocked", "Blocked."),
    )
    assert refused(SendPrompt(fleet).run("w1:p1", "hi", "owner")) == "Blocked."
    assert refused(SendPrompt(fleet).run("w1:p1", "hi", "w2:p2")) == (
        "Not sent: the agent is waiting for an approval; read it with read_output."
    )


def test_prompting_operations_keep_their_effects() -> None:
    assert SendPrompt.effect is Effect.ACTION
    assert EmergencyBroadcast.effect is Effect.ACTION
    assert WaitForAgent.effect is Effect.READ_ONLY
    assert AnswerAgent.effect is Effect.DESTRUCTIVE


def test_a_start_that_timed_out_is_unconfirmed_not_refused(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents", LATE)
    outcome = run(StartAgent(fleet).run("webapp"))
    assert isinstance(outcome, Unconfirmed)
    assert outcome == (
        "The agent host didn't answer in time; the agent may still be starting. Check with "
        "list_agents before starting it again."
    )


def test_a_stop_that_timed_out_is_unconfirmed_not_refused(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "DELETE", "/agents/w1:p1", LATE)
    outcome = run(StopAgent(fleet).run("w1:p1"))
    assert isinstance(outcome, Unconfirmed)
    assert outcome == (
        "The agent host didn't answer in time; w1:p1 may still stop. Check with list_agents "
        "before stopping it again."
    )


def test_an_absolute_path_on_several_hosts_is_refused_with_which_to_name(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.add("pc")
    assert refused(StartAgent(fleet).run("/srv/app")) == (
        "Say which host has /srv/app: hosts mac and pc."
    )
    assert hosts.fakes["mac"].requests == hosts.fakes["pc"].requests == []


def test_lifecycle_operations_keep_their_effects() -> None:
    assert StartAgent.effect is Effect.ACTION
    assert RenameAgent.effect is Effect.RENAME
    assert StopAgent.effect is Effect.STOP


def test_every_tool_is_an_operation() -> None:
    tools = [
        ListAgents,
        AgentDetails,
        ReadOutput,
        SendPrompt,
        EmergencyBroadcast,
        WaitForAgent,
        AnswerAgent,
        StartAgent,
        RenameAgent,
        StopAgent,
    ]
    assert all(issubclass(tool, Operation) for tool in tools)


def test_an_operation_without_a_name_effect_or_description_fails_to_load() -> None:
    with pytest.raises(TypeError, match="sets no tool name"):

        class NoName(Operation):
            effect = Effect.READ_ONLY

            async def run(self) -> Reply:
                """Described."""
                return Reply("")

    with pytest.raises(TypeError, match="sets no Effect"):

        class NoEffect(Operation):
            name = "no_effect"

            async def run(self) -> Reply:
                """Described."""
                return Reply("")

    with pytest.raises(TypeError, match="has no docstring"):

        class NoDescription(Operation):
            name = "no_description"
            effect = Effect.READ_ONLY

            async def run(self) -> Reply:
                return Reply("")


def test_an_operation_without_run_fails_to_load() -> None:
    with pytest.raises(TypeError, match="has no run"):

        class NoRun(Operation):
            name = "no_run"
            effect = Effect.READ_ONLY


def test_operations_import_nothing_from_mcp_or_tools() -> None:
    folder = Path(operations.__file__).parent
    for source in folder.glob("*.py"):
        found = re.findall(
            r"^(?:from|import) (?:mcp\b|mcp_gateway\.tools\b).*$",
            source.read_text(),
            flags=re.MULTILINE,
        )
        assert not found, f"{source.name}: {found}"


# --- list_agents ----------------------------------------------------------------------


def listed(fleet: Fleet, **filters) -> str:
    return run(ListAgents(fleet).run(**filters))


def test_list_agents_says_each_agents_account(fleet: Fleet, hosts: Hosts) -> None:
    hosts.route(
        "mac",
        "GET",
        "/agents",
        httpx.Response(
            200,
            json=[
                {**AGENT, "account": "work"},
                {**AGENT, "id": "w2:p1", "account": None},
            ],
        ),
    )
    assert listed(fleet) == (
        "2 agents:\nw1:p1 · webapp · idle · webapp · work account\nw2:p1 · webapp · idle · webapp"
    )


LISTED = [
    {**AGENT, "account": "work"},
    {
        **AGENT,
        "id": "w2:p1",
        "name": "api",
        "project": "Webapp/api",
        "account": "personal",
    },
    {**AGENT, "id": "w3:p1", "name": "notes", "project": "notes", "account": "work"},
    {**AGENT, "id": "w4:p1", "name": "webapps", "project": "webapps", "account": None},
]


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        (
            {"project": "webapp"},
            "2 agents in webapp:\nw1:p1 · webapp · idle · webapp · work account\n"
            "w2:p1 · api · idle · Webapp/api · personal account",
        ),
        (
            {"account": "Work"},
            "2 agents on the Work account:\nw1:p1 · webapp · idle · webapp · work account\n"
            "w3:p1 · notes · idle · notes · work account\n"
            "mac has 1 agent not known to be on any account.",
        ),
        (
            {"project": "notes", "account": "personal"},
            "No agents in notes on the personal account.",
        ),
    ],
)
def test_list_agents_filters_by_project_and_account(
    fleet: Fleet, hosts: Hosts, filters: dict, expected: str
) -> None:
    hosts.route(
        "mac",
        "GET",
        "/info",
        httpx.Response(200, json=info(accounts=["personal", "work"])),
    )
    hosts.route("mac", "GET", "/agents", httpx.Response(200, json=LISTED))
    assert listed(fleet, **filters) == expected


def test_list_agents_by_an_absolute_folder(fleet: Fleet, hosts: Hosts) -> None:
    # Outside every project an agent's folder is its path, and the filter takes it as shown.
    outside = {
        **AGENT,
        "id": "w5:p1",
        "name": "tool",
        "cwd": "/srv/tool",
        "project": None,
    }
    hosts.route("mac", "GET", "/agents", httpx.Response(200, json=[AGENT, outside]))
    assert listed(fleet, project="/srv/tool/") == (
        "1 agent in /srv/tool/:\nw5:p1 · tool · idle · /srv/tool"
    )


def test_list_agents_by_account_counts_agents_whose_account_is_unknown(
    fleet: Fleet, hosts: Hosts
) -> None:
    # The host has the account, but couldn't read these agents' (e.g. a herdr without
    # process-info): they may be on it, so "no agents" alone would mislead.
    hosts.route(
        "mac", "GET", "/info", httpx.Response(200, json=info(accounts=["work"]))
    )
    hosts.route(
        "mac",
        "GET",
        "/agents",
        httpx.Response(
            200,
            json=[
                {**AGENT, "account": None},
                {**AGENT, "id": "w2:p1", "account": None},
                {**AGENT, "id": "w3:p1", "project": "notes", "account": None},
            ],
        ),
    )
    assert listed(fleet, account="work", project="webapp") == (
        "No agents in webapp on the work account.\nmac has 2 agents not known to be on any account."
    )


def test_list_agents_by_a_projects_full_path(fleet: Fleet, hosts: Hosts) -> None:
    # Listed as "webapp"; its path names it too, and the projects root every agent under it.
    hosts.route(
        "mac",
        "GET",
        "/agents",
        httpx.Response(
            200,
            json=[AGENT, {**AGENT, "id": "w2:p1", "cwd": "/srv/x", "project": None}],
        ),
    )
    assert listed(fleet, project="/home/me/projects/webapp") == (
        "1 agent in /home/me/projects/webapp:\nw1:p1 · webapp · idle · webapp"
    )
    assert listed(fleet, project="/home/me/projects").startswith(
        "1 agent in /home/me/projects:\nw1:p1"
    )


def test_list_agents_by_a_windows_folder(fleet: Fleet, hosts: Hosts) -> None:
    below = {
        **AGENT,
        "id": "w5:p1",
        "name": "tool",
        "cwd": "C:\\srv\\tool\\sub",
        "project": None,
    }
    hosts.route("mac", "GET", "/agents", httpx.Response(200, json=[AGENT, below]))
    assert listed(fleet, project="c:\\SRV\\tool\\") == (
        "1 agent in c:\\SRV\\tool\\:\nw5:p1 · tool · idle · C:\\srv\\tool\\sub"
    )


def test_list_agents_by_account_says_the_host_has_no_such_account(
    fleet: Fleet, hosts: Hosts
) -> None:
    # Without that account every agent there is on none: "no agents" alone would mislead.
    hosts.route("mac", "GET", "/agents", agents("w1:p1", account=None))
    assert listed(fleet, account="Work") == (
        "No agents on the Work account.\nmac has no work account."
    )


ASKING = {**AGENT, "status": "done", "question": "Do you want me to commit it?"}


def test_an_agent_that_asked_something_is_waiting_for_an_answer(
    fleet: Fleet, hosts: Hosts
) -> None:
    # Herdr calls it idle or done, which made a question nobody had heard sound finished.
    hosts.route(
        "mac",
        "GET",
        "/agents",
        httpx.Response(200, json=[ASKING, {**AGENT, "id": "w2:p1"}]),
    )
    hosts.route("mac", "GET", "/agents/w1:p1", httpx.Response(200, json=ASKING))
    expected = "w1:p1 · webapp · waiting for an answer · webapp\n  Asked: Do you want me to commit it?"
    assert listed(fleet) == f"2 agents:\n{expected}\nw2:p1 · webapp · idle · webapp"
    assert run(AgentDetails(fleet).run("w1:p1")) == f"{expected}\n  context unknown"


def test_list_agents_leaves_the_context_out(fleet: Fleet, hosts: Hosts) -> None:
    context = {"percent": 34, "tokens": 340_123, "window": 1_000_000}
    hosts.route("mac", "GET", "/agents", agents("w1:p1", context=context))
    assert listed(fleet) == "1 agent:\nw1:p1 · webapp · idle · webapp"


def test_folders_are_named_by_their_project(fleet: Fleet, hosts: Hosts) -> None:
    # Read aloud, "/home/me/projects/webapp" after every agent is noise; the project is
    # what the user said when starting it. Folders outside every project keep their path.
    hosts.route(
        "mac",
        "GET",
        "/agents",
        httpx.Response(
            200,
            json=[
                {
                    **AGENT,
                    "cwd": "/home/me/projects/webapp/api",
                    "project": "webapp/api",
                },
                {
                    **AGENT,
                    "id": "w2:p1",
                    "name": "notes",
                    "cwd": "C:\\Users\\me\\notes",
                    "project": None,
                },
                {**AGENT, "id": "w3:p1", "name": "lost", "cwd": None, "project": None},
            ],
        ),
    )
    assert listed(fleet) == (
        "3 agents:\n"
        "w1:p1 · webapp · idle · webapp/api\n"
        "w2:p1 · notes · idle · C:\\Users\\me\\notes\n"
        "w3:p1 · lost · idle · ?"
    )


def test_a_connect_timeout_says_the_host_may_be_asleep(
    fleet: Fleet, hosts: Hosts
) -> None:
    asleep = httpx.ConnectTimeout("timed out")
    hosts.route("mac", "GET", "/info", asleep)
    hosts.route("mac", "GET", "/agents", asleep)
    assert refused(ListAgents(fleet).run()) == (
        "The agent host is not reachable (ConnectTimeout). It may be asleep or offline."
    )


# --- agent_details --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("context", "line"),
    [
        (
            {"percent": 34, "tokens": 340_123, "window": 1_000_000},
            "  context 34% (340k/1M)",
        ),
        ({"percent": 0, "tokens": 850, "window": 200_000}, "  context 0% (850/200k)"),
        (
            {"percent": 82, "tokens": 1_234_567, "window": 1_500_000},
            "  context 82% (1.2M/1.5M)",
        ),
        (
            {"percent": 99, "tokens": 999_600, "window": 1_000_000},
            "  context 99% (1M/1M)",
        ),
        (None, "  context unknown"),
    ],
)
def test_agent_details_says_how_full_the_context_is(
    fleet: Fleet, hosts: Hosts, context: dict | None, line: str
) -> None:
    hosts.route(
        "mac",
        "GET",
        "/agents/w1:p1",
        httpx.Response(200, json={**AGENT, "context": context}),
    )
    assert run(AgentDetails(fleet).run("w1:p1")) == (
        f"w1:p1 · webapp · idle · webapp\n{line}"
    )


def test_agent_details_without_the_context_is_refused(
    fleet: Fleet, hosts: Hosts
) -> None:
    without_context = {key: value for key, value in AGENT.items() if key != "context"}
    hosts.route(
        "mac", "GET", "/agents/w1:p1", httpx.Response(200, json=without_context)
    )
    assert refused(AgentDetails(fleet).run("w1:p1")) == (
        "The agent host's answer couldn't be used; update its agent-bridge."
    )


# --- send_prompt ----------------------------------------------------------------------


def prompted(fleet: Fleet, text: str = "hi", **arguments) -> str:
    return run(SendPrompt(fleet).run("w1:p1", text, "owner", **arguments))


def test_send_prompt_says_the_agents_account(fleet: Fleet, hosts: Hosts) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        result(text="⏺ PONG", agent={**AGENT, "status": "done", "account": "work"}),
    )
    assert prompted(fleet, "say pong").startswith(
        "Agent is done.\nw1:p1 · webapp · done · webapp · work account\n---\n"
    )


def test_a_prompt_that_ends_in_a_question_says_to_relay_it(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac", "POST", "/agents/w1:p1/prompt", result(text="⏺ Fixed.", agent=ASKING)
    )
    reply = prompted(fleet, "fix it")
    assert isinstance(reply, Reply)
    assert reply.startswith(
        "The agent asked a question. Tell the user, then send their answer with send_prompt.\n"
        "w1:p1 · webapp · waiting for an answer · webapp\n  Asked: Do you want me to commit it?"
    )


def test_send_prompt_reports_status_and_output(fleet: Fleet, hosts: Hosts) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", result(text="⏺ PONG"))
    reply = prompted(fleet, "say pong", wait_seconds=15)
    assert isinstance(reply, Reply)
    assert reply.startswith("Agent is done.")
    assert reply.endswith("⏺ PONG")
    assert json.loads(hosts.fakes["mac"].requests[0].content) == {
        "text": "say pong",
        "timeout_s": 15,
        "lines": 20,
    }


def test_send_prompt_flags_blocked_and_timed_out(fleet: Fleet, hosts: Hosts) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        result("blocked", "Allow rm?", truncated=True),
    )
    assert "waiting for an approval" in prompted(fleet, "x")
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        result("working", "Allow rm?", truncated=True, timed_out=True),
    )
    reply = prompted(fleet, "x")
    assert reply.startswith(
        "Still working after 20s. Keep waiting with wait_for_agent."
    )
    assert "(earlier output cut)" in reply


def test_a_wait_that_ends_blocked_shows_the_approval_instead_of_the_screen(
    fleet: Fleet, hosts: Hosts
) -> None:
    approval = {
        "question": "Bash\ndate",
        "options": [{"key": "1", "label": "Yes"}, {"key": "2", "label": "No"}],
    }
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        result("blocked", "Allow date?", approval=approval),
    )
    reply = prompted(fleet, "x")
    assert reply.startswith("The agent is waiting for an approval.")
    assert reply.endswith("---\nBash\ndate\n1. Yes\n2. No")
    assert "Allow date?" not in reply


def test_a_cut_approval_says_to_read_the_screen(fleet: Fleet, hosts: Hosts) -> None:
    approval = {
        "question": "Bash\ndate",
        "options": [{"key": "1", "label": "Yes"}, {"key": "2", "label": "No"}],
        "cut": True,
    }
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        result("blocked", "Allow date?", approval=approval),
    )
    assert (
        "Bash\ndate\n1. Yes\n2. No\nThis approval is cut: read it with read_output "
        "terminal=true lines=60 before the user decides. If its start is still not "
        "shown, tell the user it can't be read in full here."
    ) in prompted(fleet, "x")


def test_answer_agent_with_a_wait_that_ends_blocked_shows_the_approval(
    fleet: Fleet, hosts: Hosts
) -> None:
    approval = {
        "question": "Bash\ndate",
        "options": [{"key": "1", "label": "Yes"}, {"key": "2", "label": "No"}],
    }
    hosts.route("mac", "POST", "/agents/w1:p1/keys", httpx.Response(204))
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/wait",
        result("blocked", "Allow date?", approval=approval),
    )
    reply = run(AnswerAgent(fleet).run("w1:p1", ["1"], wait_seconds=20))
    assert isinstance(reply, Reply)
    assert reply.endswith("---\nBash\ndate\n1. Yes\n2. No")


def test_a_blocked_result_without_an_approval_shows_the_screen_alone(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", result("blocked", "Allow date?"))
    assert prompted(fleet, "x") == (
        "The agent is waiting for an approval. Ask the user, then use answer_agent.\n"
        "w1:p1 · webapp · blocked · webapp\n---\nAllow date?"
    )


def test_an_approval_without_options_isnt_shown_twice(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        result(
            "blocked",
            "Allow date?",
            approval={"question": "Allow date?", "options": []},
        ),
    )
    reply = prompted(fleet, "x")
    assert reply.count("Allow date?") == 1
    assert "Its screen shows" not in reply


def test_waits_default_to_the_longest_one_that_comes_back(
    fleet: Fleet, hosts: Hosts
) -> None:
    # The old defaults (90 s, then 45 s) outlasted claude.ai: every prompt that ran longer
    # came back as a generic failure, though it had been sent.
    hosts.route(
        "mac", "POST", "/agents/w1:p1/prompt", result("working", timed_out=True)
    )
    reply = prompted(fleet)
    assert isinstance(reply, Reply) and reply.startswith("Still working after 20s.")
    assert json.loads(hosts.fakes["mac"].requests[0].content)["timeout_s"] == 20


def test_an_unconfirmed_prompt_tells_the_model_not_to_send_it_again(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        result("idle", "> hi", unconfirmed=True),
    )
    reply = prompted(fleet)
    assert "hasn't started" in reply and "don't send it again" in reply.lower()


def test_a_sleeping_agent_host_is_reported_within_seconds(
    fleet: Fleet, hosts: Hosts
) -> None:
    # A host that is asleep drops packets, so only the connect timeout decides how long the
    # user waits; the long read timeout of a prompt must not apply to connecting.
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", result("idle"))
    hosts.route("mac", "GET", "/agents", agents())
    prompted(fleet, wait_seconds=20)
    listed(fleet)
    timeouts = {
        request.url.path: request.extensions["timeout"]
        for request in hosts.fakes["mac"].requests
    }
    prompt_timeout, list_timeout = timeouts["/agents/w1:p1/prompt"], timeouts["/agents"]
    assert prompt_timeout["connect"] <= 5 and prompt_timeout["read"] == 25
    assert list_timeout["connect"] <= 5 and list_timeout["read"] == 30
    assert AgentBridge.connect(url("mac"), TOKEN).client.timeout.connect <= 5


# Below the 30 s after which voice mode reported a prompt as failed (MAX_WAIT_SECONDS'
# comment), with a few seconds for claude.ai, Cloudflare and the gateway.
CLIENT_PATIENCE_S = 25


@pytest.mark.parametrize(
    ("call", "path"),
    [
        (
            lambda fleet: WaitForAgent(fleet).run("w1:p1", wait_seconds=20),
            "/agents/w1:p1/wait",
        ),
        (
            lambda fleet: SendPrompt(fleet).run(
                "w1:p1", "hi", "owner", wait_seconds=20
            ),
            "/agents/w1:p1/prompt",
        ),
        (
            lambda fleet: AnswerAgent(fleet).run("w1:p1", ["1"], wait_seconds=20),
            "/agents/w1:p1/wait",
        ),
    ],
    ids=["wait_for_agent", "send_prompt", "answer_agent"],
)
def test_the_longest_wait_ends_before_claude_gives_up(
    fleet: Fleet, hosts: Hosts, call, path: str
) -> None:
    # Even if agent-bridge never answers, the tool returns before claude.ai drops the call.
    hosts.route("mac", "POST", "/agents/w1:p1/keys", httpx.Response(204))
    hosts.route("mac", "POST", path, result("idle", timed_out=True))
    run(call(fleet))
    last = hosts.fakes["mac"].requests[-1]
    assert json.loads(last.content)["timeout_s"] == 20
    assert last.extensions["timeout"]["read"] <= CLIENT_PATIENCE_S


# --- wait_for_agent -------------------------------------------------------------------


def test_wait_for_agent_reports_how_it_ended(fleet: Fleet, hosts: Hosts) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/wait", result(text="Tests pass"))
    reply = run(WaitForAgent(fleet).run("w1:p1", wait_seconds=20))
    assert reply.startswith("Agent is done.") and reply.endswith("Tests pass")
    assert json.loads(hosts.fakes["mac"].requests[0].content) == {
        "timeout_s": 20,
        "lines": 20,
        "expect_change": False,
    }


def test_wait_for_unknown_agent_passes_the_error_through(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents/w9:p9/wait",
        refusal(404, "agent_not_found", "agent target w9:p9 not found"),
    )
    assert refused(WaitForAgent(fleet).run("w9:p9")) == "agent target w9:p9 not found"


def test_a_late_answer_to_a_wait_is_not_called_unreachable(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/wait", LATE)
    assert refused(WaitForAgent(fleet).run("w1:p1")) == (
        "The agent host didn't answer in time."
    )


# --- answer_agent ---------------------------------------------------------------------


def test_answer_agent_only_sends_keys_by_default(fleet: Fleet, hosts: Hosts) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/keys", httpx.Response(204))
    assert run(AnswerAgent(fleet).run("w1:p1", ["1"])) == "Sent 1 to w1:p1."
    assert hosts.fakes["mac"].paths() == ["/agents/w1:p1/keys"]


def test_answer_agent_can_wait_for_the_result(fleet: Fleet, hosts: Hosts) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/keys", httpx.Response(204))
    hosts.route("mac", "POST", "/agents/w1:p1/wait", result("idle", "Removed."))
    reply = run(AnswerAgent(fleet).run("w1:p1", ["1"], wait_seconds=20))
    assert isinstance(reply, Reply)
    assert reply.startswith("Sent 1 to w1:p1.\nAgent is idle.") and reply.endswith(
        "Removed."
    )
    fake = hosts.fakes["mac"]
    assert fake.paths() == ["/agents/w1:p1/keys", "/agents/w1:p1/wait"]
    # The agent is still "blocked" right after the key press; agent-bridge must skip that.
    assert json.loads(fake.requests[1].content)["expect_change"] is True


@pytest.mark.parametrize(
    "wait_failure",
    [
        refusal(504, "timeout", "timed out"),
        refusal(502, "cli_failed", "herdr hiccup"),
    ],
)
def test_answer_agent_says_the_keys_went_through_when_the_wait_fails(
    fleet: Fleet, hosts: Hosts, wait_failure: httpx.Response
) -> None:
    # An error alone would read as "the answer didn't go through", and answering again would
    # answer the agent's next question without the user.
    hosts.route("mac", "POST", "/agents/w1:p1/keys", httpx.Response(204))
    hosts.route("mac", "POST", "/agents/w1:p1/wait", wait_failure)
    reply = run(AnswerAgent(fleet).run("w1:p1", ["1"], wait_seconds=20))
    assert isinstance(reply, Reply)
    assert reply.startswith("Sent 1 to w1:p1.")
    assert "couldn't confirm" in reply.lower() and "agent_details" in reply
    assert ". Check with agent_details" in reply and ".. " not in reply


def test_validation_errors_from_the_bridge_are_one_sentence(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/keys",
        httpx.Response(
            422,
            json={
                "detail": [
                    {
                        "type": "value_error",
                        "loc": ["body", "keys", 0],
                        "msg": "Value error, must not contain NUL characters",
                        "input": "1\x00",
                    },
                ]
            },
        ),
    )
    assert refused(AnswerAgent(fleet).run("w1:p1", ["1\x00"])) == (
        "agent-bridge refused the request: keys.0 must not contain NUL characters."
    )


# --- start_agent ----------------------------------------------------------------------


STARTED = httpx.Response(201, json={**AGENT, "id": "w9:p1", "remote_control": "on"})


def start_body(hosts: Hosts) -> dict:
    """What start_agent sent to POST /agents."""
    starts = [
        request
        for request in hosts.fakes["mac"].requests
        if (request.method, request.url.path) == ("POST", "/agents")
    ]
    assert len(starts) == 1
    return json.loads(starts[0].content)


def started(fleet: Fleet, project: str = "webapp", **arguments) -> str:
    return run(StartAgent(fleet).run(project, **arguments))


@pytest.mark.parametrize(
    "project",
    ["webapp", "/home/me/projects/webapp/", "C:\\Users\\me\\projects\\webapp", "../x"],
)
def test_start_agent_leaves_the_project_to_the_agent_host(
    fleet: Fleet, hosts: Hosts, project: str
) -> None:
    # agent-bridge resolves names, checks paths and names the agent after the folder; the
    # gateway never reads a path, so a Windows host's paths pass as they are.
    hosts.route("mac", "POST", "/agents", STARTED)
    reply = started(fleet, project)
    assert isinstance(reply, Reply) and reply.startswith("Started w9:p1")
    assert start_body(hosts) == {"project": project, "remote_control": True}


def test_start_agent_passes_a_bad_project_refusal_through(
    fleet: Fleet, hosts: Hosts
) -> None:
    message = (
        'Give the project as one folder name, like "webapp", or as an absolute path.'
    )
    hosts.route("mac", "POST", "/agents", refusal(422, "bad_project", message))
    assert refused(StartAgent(fleet).run("..")) == message


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404, json={"detail": "Not Found"}),
        httpx.Response(500, json={"error": {"message": "boom"}}),
        httpx.ReadTimeout("read timed out"),
    ],
)
def test_start_agent_starts_nothing_when_the_host_cannot_describe_itself(
    fleet: Fleet, hosts: Hosts, answer
) -> None:
    # Any failing answer, a 404 from a bridge without /info included, is a failed start.
    hosts.route("mac", "GET", "/info", answer)
    with pytest.raises(Refusal):
        started(fleet)
    assert hosts.fakes["mac"].paths() == ["/info"]


def test_a_start_ends_before_claude_gives_up(fleet: Fleet, hosts: Hosts) -> None:
    # It used to wait 120 s for agent-bridge, long after voice mode had dropped the call.
    hosts.route("mac", "POST", "/agents", STARTED)
    started(fleet)
    last = hosts.fakes["mac"].requests[-1]
    assert last.extensions["timeout"]["read"] <= CLIENT_PATIENCE_S


def test_asking_the_host_about_itself_counts_against_the_start(
    fleet: Fleet, hosts: Hosts, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both calls must end before claude.ai gives up, so a slow /info shortens the start.
    clock = [100.0]
    monkeypatch.setattr("mcp_gateway.infra.time_budget.monotonic", lambda: clock[0])

    def slow_info(request: httpx.Request) -> httpx.Response:
        clock[0] += 4
        return httpx.Response(200, json=INFO)

    hosts.route("mac", "GET", "/info", slow_info)
    hosts.route("mac", "POST", "/agents", STARTED)
    started(fleet)
    info_read, start_read = (
        request.extensions["timeout"]["read"] for request in hosts.fakes["mac"].requests
    )
    assert info_read <= 5 and start_read <= CLIENT_PATIENCE_S - 4


def test_start_agent_passes_the_account_and_says_which_it_got(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents",
        httpx.Response(
            201,
            json={**AGENT, "id": "w9:p1", "account": "work", "remote_control": "on"},
        ),
    )
    assert started(fleet, account="work") == (
        "Started on the work account: w9:p1 · webapp · idle · webapp"
    )
    assert start_body(hosts)["account"] == "work"


def test_start_agent_turns_on_remote_control_without_a_word(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents", STARTED)
    assert started(fleet) == "Started w9:p1 · webapp · idle · webapp"
    assert start_body(hosts)["remote_control"] is True


def test_start_agent_leaves_remote_control_off_when_asked(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents",
        httpx.Response(201, json={**AGENT, "id": "w9:p1", "remote_control": "off"}),
    )
    assert started(fleet, remote_control=False) == (
        "Started w9:p1 · webapp · idle · webapp"
    )
    assert "remote_control" not in start_body(hosts)


@pytest.mark.parametrize(
    ("asked", "state", "note"),
    [
        (
            True,
            "blocked",
            "Remote Control is off: the account's organization doesn't allow it.",
        ),
        (
            False,
            "on",
            "Remote Control is still on: the host turns it on for every agent.",
        ),
    ],
)
def test_start_agent_says_when_remote_control_is_not_as_asked(
    fleet: Fleet, hosts: Hosts, asked: bool, state: str, note: str
) -> None:
    answer = {**AGENT, "id": "w9:p1", "remote_control": state}
    hosts.route("mac", "POST", "/agents", httpx.Response(201, json=answer))
    assert started(fleet, remote_control=asked) == (
        f"Started w9:p1 · webapp · idle · webapp\n{note}"
    )


def test_a_start_answer_without_a_field_is_refused(fleet: Fleet, hosts: Hosts) -> None:
    # A current agent-bridge always says whether Remote Control is on.
    hosts.route(
        "mac", "POST", "/agents", httpx.Response(201, json={**AGENT, "id": "w9:p1"})
    )
    assert refused(StartAgent(fleet).run("webapp")) == (
        "The agent host's answer couldn't be used; update its agent-bridge."
    )


def test_start_agent_leaves_the_account_to_the_agent_host(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents",
        httpx.Response(
            201,
            json={
                **AGENT,
                "id": "w9:p1",
                "account": "personal",
                "remote_control": "on",
            },
        ),
    )
    assert started(fleet).startswith("Started on the personal account: w9:p1")
    assert "account" not in start_body(hosts)


def test_start_agent_passes_an_unknown_account_refusal_through(
    fleet: Fleet, hosts: Hosts
) -> None:
    message = "There is no account named 'private'. The accounts are personal, work."
    hosts.route("mac", "POST", "/agents", refusal(422, "unknown_account", message))
    assert refused(StartAgent(fleet).run("webapp", account="private")) == message


@pytest.mark.parametrize("name", ["my agent", "N|Stick/with:me|w7r:p1", "łódź"])
def test_start_agent_passes_the_name_on_as_given(
    fleet: Fleet, hosts: Hosts, name: str
) -> None:
    # agent-bridge makes herdr's slug and keeps the name for the workspace and session.
    hosts.route("mac", "POST", "/agents", STARTED)
    assert isinstance(started(fleet, name=name), Reply)
    assert start_body(hosts)["name"] == name


def test_refusals_from_the_bridge_reach_the_model_verbatim(
    fleet: Fleet, hosts: Hosts
) -> None:
    message = (
        "Refusing to start a new agent: 10 agents are already running "
        "and the limit is 10. Stop an agent first."
    )
    hosts.route("mac", "POST", "/agents", refusal(409, "agent_limit_reached", message))
    assert refused(StartAgent(fleet).run("webapp")) == message
    hosts.route(
        "mac",
        "POST",
        "/agents",
        httpx.Response(403, json={"detail": "/etc is outside the allowed roots"}),
    )
    assert refused(StartAgent(fleet).run("/etc")) == "/etc is outside the allowed roots"


# --- rename_agent ---------------------------------------------------------------------


def test_rename_agent_passes_the_spoken_name_and_reports_the_slug(
    fleet: Fleet, hosts: Hosts
) -> None:
    # The slug is agent-bridge's to pick, since only it knows which names are taken.
    hosts.route(
        "mac",
        "PATCH",
        "/agents/w1:p1",
        httpx.Response(200, json={**AGENT, "name": "webapp-fix-2"}),
    )
    assert run(RenameAgent(fleet).run("w1:p1", "Webapp fix!")) == (
        "Renamed w1:p1 to webapp-fix-2."
    )
    assert json.loads(hosts.fakes["mac"].requests[0].content) == {"name": "Webapp fix!"}


@pytest.mark.parametrize(
    ("session_renamed", "reply"),
    [
        (
            True,
            'Renamed w1:p1 to "N|Stick/with:me|w7r:p1" (herdr name n-stick-with-me-w7r-p1).',
        ),
        (
            False,
            'Renamed w1:p1 to "N|Stick/with:me|w7r:p1" (herdr name n-stick-with-me-w7r-p1).'
            " Its Claude Code session kept its old name, as the agent is busy or waiting"
            " for an approval: rename it again when it is idle.",
        ),
    ],
)
def test_rename_agent_reports_the_name_as_given_and_whether_the_session_took_it(
    fleet: Fleet, hosts: Hosts, session_renamed: bool, reply: str
) -> None:
    hosts.route(
        "mac",
        "PATCH",
        "/agents/w1:p1",
        httpx.Response(
            200,
            json={
                **AGENT,
                "name": "n-stick-with-me-w7r-p1",
                "label": "N|Stick/with:me|w7r:p1",
                "session_renamed": session_renamed,
            },
        ),
    )
    assert run(RenameAgent(fleet).run("w1:p1", "N|Stick/with:me|w7r:p1")) == reply


def test_rename_agent_passes_refusals_through(fleet: Fleet, hosts: Hosts) -> None:
    message = "Agent w1:p1 works in /elsewhere, outside the allowed folders, so it can't be renamed."
    hosts.route(
        "mac", "PATCH", "/agents/w1:p1", refusal(403, "agent_not_allowed", message)
    )
    assert refused(RenameAgent(fleet).run("w1:p1", "x")) == message
