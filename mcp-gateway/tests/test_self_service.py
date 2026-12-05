"""Agent-bridges enrolling and changing their own records (enrollment/self_service.py),
called with plain values: no app, no HTTP."""

import logging
from pathlib import Path

import httpx
import pytest

from fake_bridge import TOKEN, info
from mcp_gateway.bridge import AgentBridge
from mcp_gateway.enrollment.self_service import (
    BridgeMismatch,
    BridgeUnreachable,
    InvalidField,
    SelfService,
    WrongToken,
)
from mcp_gateway.enrollment.window import Enrollment, WrongSecret
from mcp_gateway.infra.network import BadUrl, NotOnLan
from mcp_gateway.state.registry import NameTaken, Registry, UnknownBridge

BRIDGE_ID = "1" * 32
OTHER_ID = "2" * 32
URL = "http://192.168.1.20:8765"
OTHER_URL = "http://192.168.1.21:8765"
PEER = "192.168.1.20"
INFO = info(bridge_id=BRIDGE_ID)


class Bridges:
    """Fake agent-bridges answering /info by URL; a URL not here refuses connections."""

    def __init__(self) -> None:
        self.answers: dict[str, httpx.Response] = {URL: httpx.Response(200, json=INFO)}
        self.asked: list[httpx.Request] = []

    def connect(self, url: str, token: str) -> AgentBridge:
        def answer(request: httpx.Request) -> httpx.Response:
            self.asked.append(request)
            if url not in self.answers:
                raise httpx.ConnectError("connection refused", request=request)
            return self.answers[url]

        return AgentBridge(
            httpx.AsyncClient(
                base_url=url,
                transport=httpx.MockTransport(answer),
                headers={"Authorization": f"Bearer {token}"},
            )
        )

    def answer_as(self, url: str, bridge_id: str, **changes) -> None:
        self.answers[url] = httpx.Response(
            200, json={**INFO, "bridge_id": bridge_id, **changes}
        )


class Setup:
    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self.registry = Registry(state_dir / "bridges.json")
        self.window = Enrollment(state_dir / "enrollment.json")
        self.bridges = Bridges()
        self.service = SelfService(self.registry, self.window, self.bridges.connect)
        self.secret, _ = self.window.open()

    async def enroll(self, **fields):
        values = {
            "secret": self.secret,
            "peer": PEER,
            "bridge_id": BRIDGE_ID,
            "url": URL,
            "token": TOKEN,
            "name": "mac",
            **fields,
        }
        return await self.service.enroll(**values)

    def hosts(self) -> list[tuple[str, str, str]]:
        registry = Registry(self.state_dir / "bridges.json")
        return [(r.name, r.url, r.token) for r in registry.bridges]


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


@pytest.mark.asyncio
async def test_enrolls_a_bridge_that_answers_as_itself(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        record = await setup.enroll()

    assert (record.bridge_id, record.name, record.url, record.token, record.info) == (
        BRIDGE_ID,
        "mac",
        URL,
        TOKEN,
        INFO,
    )
    assert setup.hosts() == [("mac", URL, TOKEN)]
    # Asked with the bridge's own token.
    assert setup.bridges.asked[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert f"Enrolled mac at {URL}" in caplog.text and PEER in caplog.text


@pytest.mark.asyncio
async def test_checks_the_secret_before_anything_else(setup: Setup) -> None:
    with pytest.raises(WrongSecret):
        await setup.enroll(secret="0" * 24, url="http://8.8.8.8:8765", name="x y")

    assert setup.bridges.asked == []
    assert setup.hosts() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "error"),
    [
        ("http://8.8.8.8:8765", NotOnLan),
        ("http://agents.example.com:8765", NotOnLan),
        ("ftp://192.168.1.20", BadUrl),
    ],
)
async def test_refuses_a_url_off_the_lan_without_asking_it(
    setup: Setup, url: str, error: type[Exception]
) -> None:
    with pytest.raises(error):
        await setup.enroll(url=url)

    assert setup.bridges.asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"), [("name", "Studio Mac"), ("token", "é" * 32)]
)
async def test_refuses_fields_that_wont_do(
    setup: Setup, field: str, value: str
) -> None:
    with pytest.raises(InvalidField, match=rf"^The {field} "):
        await setup.enroll(**{field: value})

    assert setup.bridges.asked == []


@pytest.mark.asyncio
async def test_refuses_a_bridge_id_that_isnt_the_bridge_at_that_address(
    setup: Setup,
) -> None:
    with pytest.raises(BridgeMismatch):
        await setup.enroll(bridge_id="9" * 32)

    assert setup.hosts() == []


@pytest.mark.asyncio
async def test_refuses_a_bridge_without_info_or_that_is_down(setup: Setup) -> None:
    setup.bridges.answers[URL] = httpx.Response(500, json={"detail": "private metrics"})
    with pytest.raises(BridgeUnreachable) as refused:
        await setup.enroll()
    # Nothing of what the address answered comes back.
    assert str(refused.value) == (
        f"The gateway couldn't ask {URL} about itself (HTTP 500)."
    )

    del setup.bridges.answers[URL]
    with pytest.raises(BridgeUnreachable, match="no answer from an agent-bridge"):
        await setup.enroll()
    assert setup.hosts() == []


@pytest.mark.asyncio
async def test_re_enrolling_replaces_the_record_in_place(setup: Setup) -> None:
    setup.bridges.answer_as(OTHER_URL, OTHER_ID)
    await setup.enroll()
    await setup.enroll(bridge_id=OTHER_ID, url=OTHER_URL, name="linux")
    setup.bridges.answer_as("http://192.168.1.22:9000", BRIDGE_ID)

    record = await setup.enroll(
        url="http://192.168.1.22:9000", token="c" * 32, name="studio"
    )

    assert record.name == "studio"
    assert setup.hosts() == [
        ("studio", "http://192.168.1.22:9000", "c" * 32),
        ("linux", OTHER_URL, TOKEN),
    ]


@pytest.mark.asyncio
async def test_a_bridge_now_at_an_old_records_address_replaces_it(
    setup: Setup,
) -> None:
    # E.g. added by hand with `bridges add`, or enrolled before a reinstall.
    setup.registry.add("mac", URL, "a" * 32, {"api_version": 2})

    record = await setup.enroll()

    assert [(r.bridge_id, r.token) for r in setup.registry.bridges] == [
        (BRIDGE_ID, TOKEN)
    ]
    assert record.bridge_id == BRIDGE_ID


@pytest.mark.asyncio
async def test_refuses_a_name_another_bridge_has(setup: Setup) -> None:
    setup.registry.add("mac", "http://192.168.1.50:8765", "a" * 32, None)

    with pytest.raises(NameTaken, match=r"Choose another name\.$"):
        await setup.enroll()

    assert setup.hosts() == [("mac", "http://192.168.1.50:8765", "a" * 32)]


@pytest.mark.asyncio
async def test_a_bridge_reports_a_new_address(setup: Setup) -> None:
    await setup.enroll()
    setup.bridges.answer_as("http://192.168.1.20:9999", BRIDGE_ID)

    record = await setup.service.report_address(
        BRIDGE_ID, TOKEN, "http://192.168.1.20:9999"
    )

    assert record.name == "mac"
    assert setup.hosts() == [("mac", "http://192.168.1.20:9999", TOKEN)]


@pytest.mark.asyncio
async def test_an_address_report_records_what_the_bridge_says(setup: Setup) -> None:
    # A bridge reports its address on every start, which is when its version changes.
    await setup.enroll()
    setup.bridges.answer_as(URL, BRIDGE_ID, bridge_version="0.2.0")

    record = await setup.service.report_address(BRIDGE_ID, TOKEN, URL)

    assert record.info is not None and record.info["bridge_version"] == "0.2.0"


@pytest.mark.asyncio
async def test_an_unchanged_report_leaves_the_file_alone(setup: Setup) -> None:
    # The gateway may run from an SD card.
    await setup.enroll()
    path = setup.state_dir / "bridges.json"
    # A write replaces the file, so its inode changes even within one tick of a coarse clock.
    before = path.stat().st_ino, path.stat().st_mtime_ns

    await setup.service.report_address(BRIDGE_ID, TOKEN, URL)

    assert (path.stat().st_ino, path.stat().st_mtime_ns) == before


@pytest.mark.asyncio
async def test_an_unchanged_address_is_taken_even_if_it_cant_be_asked(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    # The report itself got through; only what the bridge says isn't recorded.
    await setup.enroll()
    setup.bridges.answer_as(URL, "9" * 32, bridge_version="9.9.9")
    await setup.service.report_address(BRIDGE_ID, TOKEN, URL)
    del setup.bridges.answers[URL]
    with caplog.at_level(logging.WARNING):
        await setup.service.report_address(BRIDGE_ID, TOKEN, URL)

    assert [(r.url, r.info) for r in setup.registry.bridges] == [(URL, INFO)]
    assert f"Couldn't ask mac at {URL} about itself: The gateway" in caplog.text


@pytest.mark.asyncio
async def test_a_new_address_must_answer_as_the_bridge(setup: Setup) -> None:
    await setup.enroll()
    setup.bridges.answers["http://127.0.0.1:2000"] = httpx.Response(500)
    setup.bridges.answer_as("http://127.0.0.1:2001", "9" * 32)

    with pytest.raises(BridgeUnreachable):
        await setup.service.report_address(BRIDGE_ID, TOKEN, "http://127.0.0.1:2000")
    with pytest.raises(BridgeMismatch):
        await setup.service.report_address(BRIDGE_ID, TOKEN, "http://127.0.0.1:2001")
    with pytest.raises(BridgeUnreachable):
        await setup.service.report_address(BRIDGE_ID, TOKEN, "http://127.0.0.1:2002")
    with pytest.raises(NotOnLan):
        await setup.service.report_address(BRIDGE_ID, TOKEN, "http://8.8.8.8:8765")

    assert setup.hosts() == [("mac", URL, TOKEN)]


@pytest.mark.asyncio
async def test_a_bridge_now_at_another_records_address_takes_it(setup: Setup) -> None:
    # E.g. two hosts that swapped addresses: the one still holding it is out of date.
    setup.bridges.answer_as(OTHER_URL, OTHER_ID)
    await setup.enroll()
    await setup.enroll(bridge_id=OTHER_ID, url=OTHER_URL, name="linux")
    setup.bridges.answer_as(OTHER_URL, BRIDGE_ID)

    await setup.service.report_address(BRIDGE_ID, TOKEN, OTHER_URL)

    assert setup.hosts() == [("mac", OTHER_URL, TOKEN)]


@pytest.mark.asyncio
async def test_changes_need_the_bridges_own_token(setup: Setup) -> None:
    await setup.enroll()
    setup.bridges.answer_as("http://192.168.1.20:9999", BRIDGE_ID)
    asked = len(setup.bridges.asked)

    with pytest.raises(WrongToken):
        await setup.service.report_address(
            BRIDGE_ID, "x" * 32, "http://192.168.1.20:9999"
        )
    with pytest.raises(WrongToken):
        setup.service.rename(BRIDGE_ID, "x" * 32, "studio")
    with pytest.raises(WrongToken):
        setup.service.unenroll(BRIDGE_ID, "")

    assert len(setup.bridges.asked) == asked
    assert setup.hosts() == [("mac", URL, TOKEN)]


@pytest.mark.asyncio
async def test_a_host_removed_by_hand_is_refused_at_once(setup: Setup) -> None:
    await setup.enroll()
    # In another process, as `sudo mcp-gateway bridges remove mac` runs.
    Registry(setup.state_dir / "bridges.json").remove("mac")
    asked = len(setup.bridges.asked)

    with pytest.raises(UnknownBridge, match="isn't enrolled"):
        await setup.service.report_address(BRIDGE_ID, TOKEN, URL)
    with pytest.raises(UnknownBridge):
        setup.service.rename("9" * 32, TOKEN, "studio")
    assert len(setup.bridges.asked) == asked


@pytest.mark.asyncio
async def test_a_bridge_renames_itself(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    await setup.enroll()

    with caplog.at_level(logging.WARNING):
        record = setup.service.rename(BRIDGE_ID, TOKEN, "studio")
        # Its own name again is no change.
        setup.service.rename(BRIDGE_ID, TOKEN, "studio")

    assert record.name == "studio"
    assert setup.hosts() == [("studio", URL, TOKEN)]
    assert caplog.text.count("mac renamed itself studio.") == 1


@pytest.mark.asyncio
async def test_a_rename_is_refused_for_a_name_taken_or_that_wont_do(
    setup: Setup,
) -> None:
    await setup.enroll()
    setup.registry.add("studio", "http://192.168.1.50:8765", "a" * 32, None)

    with pytest.raises(NameTaken, match=r"Choose another name\.$"):
        setup.service.rename(BRIDGE_ID, TOKEN, "studio")
    with pytest.raises(InvalidField, match=r"^The name "):
        setup.service.rename(BRIDGE_ID, TOKEN, "Studio Mac")

    assert [r.name for r in setup.registry.bridges] == ["mac", "studio"]


@pytest.mark.asyncio
async def test_a_bridge_unenrolls(setup: Setup) -> None:
    await setup.enroll()

    record = setup.service.unenroll(BRIDGE_ID, TOKEN)

    assert record.name == "mac"
    assert setup.hosts() == []
    with pytest.raises(UnknownBridge):
        setup.service.unenroll(BRIDGE_ID, TOKEN)
