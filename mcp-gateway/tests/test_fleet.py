"""The host fleet on its own: clients in step with the registry, addressing, the version
gate, asking every host at once, and the refusals it raises."""

import asyncio
import json
import logging
from pathlib import Path

import httpx
import pytest

from mcp_gateway.bridge import AgentBridge, BridgeError, Info
from mcp_gateway.fleet import (
    AmbiguousAgentId,
    Answered,
    Failed,
    Fleet,
    Host,
    HostFailed,
    HostOutdated,
    NoHosts,
    Outdated,
    Refusal,
    UnknownHost,
)
from mcp_gateway.state.registry import Registry

# Test modules can't import each other under the root run's importlib mode, so these
# repeat test_hosts.py's.
INFO = {
    "api_version": 2,
    "bridge_id": None,
    "name": "mac",
    "platform": "darwin",
    "bridge_version": "0.1.0",
    "herdr_version": "0.9.5",
    "roots": ["/Users/me/projects"],
    "projects_root": "/Users/me/projects",
    "accounts": [],
    "max_agents": 10,
}
TOKEN = "b" * 32


def info(name: str, api_version: int = 2) -> dict:
    return {**INFO, "name": name, "api_version": api_version}


def url(name: str) -> str:
    return f"http://{name}.lan:8765"


# --- Clients --------------------------------------------------------------------------


Made = list[tuple[str, str, AgentBridge]]


def hosts_on(tmp_path: Path) -> tuple[Fleet, Registry, Made]:
    """A fleet over a registry with mac, and the clients it made, in order, with the URL
    and token each was made for."""
    made: Made = []

    def connect(bridge_url: str, token: str) -> AgentBridge:
        made.append(
            (bridge_url, token, AgentBridge(httpx.AsyncClient(base_url=bridge_url)))
        )
        return made[-1][2]

    registry = Registry(tmp_path / "bridges.json")
    registry.add("mac", url("mac"), TOKEN, info("mac"))
    return Fleet(registry, connect), registry, made


def test_a_change_taken_in_by_the_gateways_own_save_gets_a_client(
    tmp_path: Path,
) -> None:
    # The CLI adds a host just before the gateway saves what mac said about itself; that
    # save starts from the file, so it takes linux in without a reload.
    hosts, registry, _ = hosts_on(tmp_path)
    Registry(tmp_path / "bridges.json").add("linux", url("linux"), TOKEN, info("linux"))
    registry.update_info(registry.bridges[0].bridge_id, info("mac", 1))
    assert [host.name for host in hosts.all()] == ["mac", "linux"]


@pytest.mark.parametrize(
    ("field", "value"), [("url", url("studio")), ("token", "n" * 32)]
)
def test_a_new_url_or_token_gets_a_new_client(
    tmp_path: Path, field: str, value: str
) -> None:
    hosts, _, made = hosts_on(tmp_path)
    path = tmp_path / "bridges.json"
    data = json.loads(path.read_text())
    data["bridges"][0][field] = value
    path.write_text(json.dumps(data))
    asyncio.run(hosts.refresh())
    (host,) = hosts.all()
    (_, _, old), (new_url, new_token, new) = made
    assert (new_url, new_token)[field == "token"] == value and new_url == host.url
    # The old one may still be in use by a request; closed at shutdown.
    assert not old.client.is_closed
    asyncio.run(hosts.aclose())
    assert old.client.is_closed and new.client.is_closed


def test_a_new_url_taken_in_by_the_gateways_own_save_gets_a_new_client(
    tmp_path: Path,
) -> None:
    # The edit arrives through seen()'s save rather than a reload; the host's record then
    # already shows the new URL when the clients are compared.
    hosts, registry, made = hosts_on(tmp_path)
    (host,) = hosts.all()
    path = tmp_path / "bridges.json"
    data = json.loads(path.read_text())
    data["bridges"][0]["url"] = url("studio")
    path.write_text(json.dumps(data))
    registry.update_info(host.bridge_id, info("mac", 1))
    host.follow(registry.bridges[0])
    (host,) = hosts.all()
    assert [made_for for made_for, _, _ in made] == [url("mac"), url("studio")]
    assert host.url == url("studio")


def test_a_removed_hosts_client_is_closed_only_at_shutdown(tmp_path: Path) -> None:
    # A request that looked it up before the removal may still be using it.
    hosts, _, made = hosts_on(tmp_path)
    ((_, _, mac),) = made
    Registry(tmp_path / "bridges.json").remove("mac")
    asyncio.run(hosts.refresh())
    assert hosts.all() == [] and not mac.client.is_closed
    asyncio.run(hosts.aclose())
    assert mac.client.is_closed


# --- Fleets over fake bridges ---------------------------------------------------------


def fleet_of(tmp_path: Path, answers: dict[str, dict[str, object]]) -> Fleet:
    """A fleet whose hosts answer by path: {host: {path: response or exception}}; /info
    says the host is current unless given."""

    def connect(bridge_url: str, token: str) -> AgentBridge:
        name = bridge_url.removeprefix("http://").split(".")[0]
        routes = {"/info": httpx.Response(200, json=info(name)), **answers[name]}

        async def handle(request: httpx.Request) -> httpx.Response:
            answer = routes[request.url.path]
            if isinstance(answer, Exception):
                raise answer
            if callable(answer):
                return await answer(request)
            assert isinstance(answer, httpx.Response)
            return answer

        return AgentBridge(
            httpx.AsyncClient(
                base_url=bridge_url, transport=httpx.MockTransport(handle)
            )
        )

    registry = Registry(tmp_path / "bridges.json")
    for name in answers:
        registry.add(name, url(name), TOKEN, info(name))
    return Fleet(registry, connect)


async def agent_count(host: Host, info: Info) -> int:
    return len(await host.agents())


def run(fleet: Fleet, ask, timeout: float | None = None) -> list:
    async def go() -> list:
        try:
            return await fleet.ask_each(fleet.all(), ask, timeout)
        finally:
            await fleet.aclose()

    return asyncio.run(go())


def test_ask_each_answers_in_the_hosts_order(tmp_path: Path) -> None:
    fleet = fleet_of(
        tmp_path,
        {
            "mac": {"/agents": httpx.Response(200, json=[])},
            "linux": {"/agents": httpx.Response(200, json=[])},
        },
    )
    answers = run(fleet, agent_count)
    assert [type(answer) for answer in answers] == [Answered, Answered]
    assert [(answer.host.name, answer.answer) for answer in answers] == [
        ("mac", 0),
        ("linux", 0),
    ]


def test_ask_each_hands_ask_what_the_host_said_and_records_it(tmp_path: Path) -> None:
    fleet = fleet_of(
        tmp_path,
        {
            "mac": {
                "/info": httpx.Response(200, json={**info("mac"), "accounts": ["w"]})
            }
        },
    )

    async def accounts(host: Host, info: Info) -> list[str]:
        return info.accounts

    (answer,) = run(fleet, accounts)
    assert isinstance(answer, Answered) and answer.answer == ["w"]
    assert fleet.registry.bridges[0].info["accounts"] == ["w"]


@pytest.mark.parametrize(
    ("api_version", "problem"),
    [
        (1, "mac needs an update: its agent-bridge is too old for this gateway."),
        (
            3,
            "mac needs an update: its agent-bridge is newer than this gateway, so update the gateway.",
        ),
    ],
)
def test_ask_each_doesnt_ask_an_outdated_host(
    tmp_path: Path, api_version: int, problem: str
) -> None:
    fleet = fleet_of(
        tmp_path,
        {
            "mac": {
                "/info": httpx.Response(200, json=info("mac", api_version)),
                "/agents": AssertionError("asked"),
            }
        },
    )
    (answer,) = run(fleet, agent_count)
    assert isinstance(answer, Outdated) and answer.problem == problem


def test_ask_each_names_a_host_that_failed(tmp_path: Path) -> None:
    fleet = fleet_of(
        tmp_path,
        {
            "mac": {"/agents": httpx.Response(200, json=[])},
            "down": {"/info": httpx.ConnectError("refused")},
            "odd": {"/agents": httpx.Response(200, json={"agents": []})},
        },
    )
    mac, down, odd = run(fleet, agent_count)
    assert isinstance(mac, Answered)
    assert isinstance(down, Failed) and str(down.error) == (
        "The agent host is not reachable (ConnectError). It may be asleep or offline."
    )
    assert isinstance(odd, Failed) and str(odd.error) == (
        "The agent host answered /agents with something other than a list of agents."
    )


def test_ask_each_fails_a_host_that_answers_too_late(tmp_path: Path) -> None:
    async def too_slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200, json=[])

    fleet = fleet_of(
        tmp_path,
        {
            "mac": {"/agents": httpx.Response(200, json=[])},
            "slow": {"/agents": too_slow},
        },
    )
    mac, slow = run(fleet, agent_count, timeout=0.2)
    assert isinstance(mac, Answered)
    assert isinstance(slow, Failed) and str(slow.error) == (
        "It didn't answer within 0.2 s."
    )


def test_ask_each_fails_only_the_host_of_an_unexpected_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fleet = fleet_of(tmp_path, {"mac": {}, "odd": {}})

    async def buggy(host: Host, info: Info) -> str:
        if host.name == "odd":
            raise AttributeError("a bug")
        return host.name

    with caplog.at_level(logging.ERROR):
        mac, odd = run(fleet, buggy)
    assert isinstance(mac, Answered) and mac.answer == "mac"
    assert isinstance(odd, Failed) and str(odd.error) == (
        "Its answer couldn't be used (AttributeError)."
    )
    assert "Asking odd failed unexpectedly" in caplog.text


def test_ask_all_records_every_hosts_answer(tmp_path: Path) -> None:
    fleet = fleet_of(
        tmp_path,
        {
            "mac": {"/info": httpx.Response(200, json=info("mac", 3))},
            "down": {"/info": httpx.ConnectError("refused")},
        },
    )

    async def go() -> list:
        try:
            return await fleet.ask_all()
        finally:
            await fleet.aclose()

    (mac, mac_info), (down, error) = asyncio.run(go())
    assert (mac.name, down.name) == ("mac", "down")
    assert isinstance(mac_info, Info) and mac.api_version == 3
    assert isinstance(error, BridgeError)


# --- Refusals -------------------------------------------------------------------------


def test_refusals_are_speakable_and_not_tool_errors() -> None:
    # The fleet knows nothing of MCP: the tools turn a Refusal into a tool error.
    for refusal in (NoHosts, UnknownHost, AmbiguousAgentId, HostOutdated, HostFailed):
        assert issubclass(refusal, Refusal)
    assert Refusal.__mro__[1:] == (Exception, BaseException, object)


def test_no_hosts_says_how_to_add_one(tmp_path: Path) -> None:
    fleet = fleet_of(tmp_path, {})
    message = "No agent hosts are set up. Add one on the gateway host with `sudo mcp-gateway bridges add <url>`."
    with pytest.raises(NoHosts) as named:
        fleet.named("mac")
    with pytest.raises(NoHosts) as routed:
        fleet.locate("w1:p1")
    assert str(named.value) == str(routed.value) == message


def test_an_unknown_host_lists_the_hosts(tmp_path: Path) -> None:
    fleet = fleet_of(tmp_path, {"mac": {}, "linux": {}})
    with pytest.raises(UnknownHost) as refused:
        fleet.locate("pi/w1:p1")
    assert str(refused.value) == "No host named pi; hosts: mac, linux."


def test_a_bare_id_among_several_hosts_is_ambiguous(tmp_path: Path) -> None:
    fleet = fleet_of(tmp_path, {"mac": {}, "linux": {}})
    with pytest.raises(AmbiguousAgentId) as refused:
        fleet.locate("w1:p1")
    assert str(refused.value) == (
        'Several hosts are set up; give the agent id with its host, like "mac/w1:p1". '
        "Hosts: mac, linux."
    )


def test_addressing_with_one_and_several_hosts(tmp_path: Path) -> None:
    one = fleet_of(tmp_path / "one", {"mac": {}})
    (mac,) = one.all()
    for given in ("w1:p1", "mac/w1:p1"):
        agent = one.locate(given)
        assert (agent.host, agent.bare, agent.id) == (mac, "w1:p1", "w1:p1")
    several = fleet_of(tmp_path / "several", {"mac": {}, "linux": {}})
    agent = several.locate("linux/w1:p1")
    assert (agent.host, agent.bare) == (several.named("linux"), "w1:p1")
    assert agent.id == "linux/w1:p1"


AGENT = {
    "id": "w1:p1",
    "name": "webapp",
    "title": None,
    "status": "idle",
    "cwd": "/home/me/projects/webapp",
    "question": None,
    "project": "webapp",
    "account": None,
}
WAITED = {
    "agent": AGENT,
    "output": {"text": "", "truncated": False},
    "timed_out": False,
    "unconfirmed": False,
    "delivery": "waited",
    "approval": None,
}


def test_an_agents_answers_carry_its_id_as_the_user_gives_it(tmp_path: Path) -> None:
    # The bridge knows only bare ids; with several hosts the user gives and hears them
    # with the host in front, and a sender is passed on as the user gives it.
    bodies: list[dict] = []

    async def prompted(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=WAITED)

    fleet = fleet_of(
        tmp_path,
        {
            "mac": {},
            "linux": {
                "/agents": httpx.Response(200, json=[AGENT]),
                "/agents/w1:p1": httpx.Response(200, json={**AGENT, "context": None}),
                "/agents/w1:p1/wait": httpx.Response(200, json=WAITED),
                "/agents/w1:p1/prompt": prompted,
            },
        },
    )

    async def go() -> list[str]:
        try:
            agent = await fleet.route("linux/w1:p1")
            sender = fleet.locate("mac/w2:p1")
            return [
                (await agent.wait(5, 1)).agent.id,
                (await agent.prompt("hi", 5, 1, sender=sender)).agent.id,
                (await agent.details()).id,
                *[listed.id for _, listed in await agent.host.agents()],
            ]
        finally:
            await fleet.aclose()

    assert asyncio.run(go()) == ["linux/w1:p1"] * 4
    assert bodies[0]["sender"] == "mac/w2:p1"


def test_a_host_offers_its_agents_as_handles_and_whether_it_has_a_project(
    tmp_path: Path,
) -> None:
    fleet = fleet_of(
        tmp_path,
        {
            "mac": {},
            "linux": {
                "/agents": httpx.Response(200, json=[AGENT]),
                "/projects/webapp": httpx.Response(200, json={"cwd": "/srv/webapp"}),
                "/projects/blog": httpx.Response(404, json={"error": "not_found"}),
            },
        },
    )
    linux = fleet.named("linux")

    async def go() -> tuple[list[tuple[str, str, str]], bool, bool]:
        try:
            listed = [
                (handle.id, handle.bare, agent.id)
                for handle, agent in await linux.agents()
            ]
            return (
                listed,
                await linux.has_project("webapp"),
                await linux.has_project("blog"),
            )
        finally:
            await fleet.aclose()

    assert asyncio.run(go()) == (
        [("linux/w1:p1", "w1:p1", "linux/w1:p1")],
        True,
        False,
    )


def test_a_host_says_what_its_last_info_said(tmp_path: Path) -> None:
    fleet = fleet_of(tmp_path, {"mac": {}})
    (mac,) = fleet.all()
    assert (mac.api_version, mac.platform, mac.bridge_version) == (2, "darwin", "0.1.0")
    # An older bridge's answer, as bridges.json may still hold it: only api_version is
    # checked on reading, so anything else may be missing or of another type.
    fleet.registry.update_info(mac.bridge_id, {"api_version": 1, "platform": 7})
    (mac,) = fleet.all()
    assert (mac.api_version, mac.platform, mac.bridge_version) == (1, None, None)
    unknown = fleet_of(tmp_path / "unknown", {"pi": {}})
    path = tmp_path / "unknown" / "bridges.json"
    data = json.loads(path.read_text())
    data["bridges"][0]["info"] = None
    path.write_text(json.dumps(data))
    asyncio.run(unknown.refresh())
    (pi,) = unknown.all()
    assert (pi.api_version, pi.platform, pi.bridge_version) == (None, None, None)


def test_an_outdated_host_is_refused_and_a_down_one_fails(tmp_path: Path) -> None:
    fleet = fleet_of(
        tmp_path,
        {
            "old": {"/info": httpx.Response(200, json=info("old", 1))},
            "gone": {"/info": httpx.ConnectError("refused")},
        },
    )
    for record in fleet.registry.bridges:
        fleet.registry.update_info(record.bridge_id, info(record.name, 1))
    with pytest.raises(HostOutdated) as outdated:
        asyncio.run(fleet.route("old/w1:p1"))
    assert str(outdated.value) == (
        "old needs an update: its agent-bridge is too old for this gateway."
    )
    with pytest.raises(HostFailed) as failed:
        asyncio.run(fleet.route("gone/w1:p1"))
    assert str(failed.value) == (
        "The agent host is not reachable (ConnectError). It may be asleep or offline."
    )
    assert isinstance(failed.value.__cause__, BridgeError)


# --- Choosing and gating hosts ------------------------------------------------------


def test_asked_is_the_named_host_or_all_and_refuses_the_rest(tmp_path: Path) -> None:
    fleet = fleet_of(tmp_path / "several", {"mac": {}, "linux": {}})
    assert [host.name for host in fleet.asked(None)] == ["mac", "linux"]
    assert fleet.asked("linux") == [fleet.named("linux")]
    with pytest.raises(UnknownHost) as unknown:
        fleet.asked("pi")
    assert str(unknown.value) == "No host named pi; hosts: mac, linux."
    empty = fleet_of(tmp_path / "none", {})
    for name in (None, "mac"):
        with pytest.raises(NoHosts):
            empty.asked(name)


def test_usable_now_asks_even_when_the_recorded_version_is_called(
    tmp_path: Path,
) -> None:
    # The registry says version 2; since then one bridge went back to 1, one went down.
    fleet = fleet_of(
        tmp_path,
        {
            "old": {"/info": httpx.Response(200, json=info("old", 1))},
            "gone": {"/info": httpx.ConnectError("refused")},
            "mac": {"/info": httpx.Response(200, json=info("mac", 2))},
        },
    )

    async def go() -> None:
        try:
            with pytest.raises(HostOutdated) as outdated:
                await fleet.usable_now(fleet.named("old"))
            assert str(outdated.value) == (
                "old needs an update: its agent-bridge is too old for this gateway."
            )
            assert fleet.named("old").api_version == 1
            with pytest.raises(HostFailed) as failed:
                await fleet.usable_now(fleet.named("gone"))
            assert isinstance(failed.value.__cause__, BridgeError)
            await fleet.usable_now(fleet.named("mac"))
        finally:
            await fleet.aclose()

    asyncio.run(go())


def test_a_host_answers_result_is_its_answer_or_the_refusal(tmp_path: Path) -> None:
    fleet = fleet_of(tmp_path, {"mac": {}})
    (mac,) = fleet.all()
    assert Answered(mac, 3).result() == 3
    with pytest.raises(HostOutdated) as outdated:
        Outdated(mac, "mac needs an update.").result()
    assert str(outdated.value) == "mac needs an update."
    error = BridgeError("It didn't answer within 8 s.")
    with pytest.raises(HostFailed) as failed:
        Failed(mac, error).result()
    assert str(failed.value) == str(error) and failed.value.__cause__ is error
