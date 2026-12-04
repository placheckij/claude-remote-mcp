"""What herdr's answers look like as models: what passes through, what is ignored, and
what is refused."""

import pytest
from pydantic import ValidationError

from agent_bridge.herdr.models import (
    FINISHED,
    SERVER_NOT_RUNNING,
    AgentStatus,
    HerdrAgent,
    HerdrErrorCode,
    HerdrPane,
    Process,
    ProcessInfo,
    ProcessInfoAnswer,
)


def test_a_status_newer_herdr_adds_passes_through() -> None:
    pane = HerdrPane.model_validate({"pane_id": "w1:p1", "agent_status": "thinking"})

    assert pane.agent_status == "thinking"


def test_missing_status_is_unknown_and_null_stays_none() -> None:
    assert HerdrPane.model_validate({"pane_id": "w1:p1"}).agent_status == "unknown"
    null = HerdrPane.model_validate({"pane_id": "w1:p1", "agent_status": None})
    assert null.agent_status is None


def test_unknown_fields_are_ignored() -> None:
    agent = HerdrAgent.model_validate(
        {"pane_id": "w1:p1", "workspace_id": "w1", "tab_id": "t1", "revision": 7}
    )

    assert not hasattr(agent, "tab_id")
    assert "revision" not in agent.model_dump()


# (kind, value) -> what each caller's rule reads from it: kind-checked, unchecked.
SESSIONS = {
    ("id", "abc"): ("abc", "abc"),
    ("id", ""): ("", ""),
    ("name", "abc"): (None, "abc"),
    ("name", ""): (None, ""),
    (None, "abc"): (None, "abc"),
    (None, ""): (None, ""),
}


@pytest.mark.parametrize("kind_checked", [True, False])
@pytest.mark.parametrize("kind, value", list(SESSIONS))
def test_session_id_rules(kind: str | None, value: str, kind_checked: bool) -> None:
    session = {"value": value} if kind is None else {"kind": kind, "value": value}
    pane = HerdrPane.model_validate({"pane_id": "w1:p1", "agent_session": session})

    checked, unchecked = SESSIONS[(kind, value)]
    expected = checked if kind_checked else unchecked
    assert pane.session_id(kind_checked=kind_checked) == expected


def test_session_id_without_a_session_is_none() -> None:
    pane = HerdrPane.model_validate({"pane_id": "w1:p1"})

    assert pane.session_id(kind_checked=True) is None
    assert pane.session_id(kind_checked=False) is None


def test_no_process_info_reads_as_none_running() -> None:
    assert ProcessInfoAnswer.model_validate({}).process_info is None
    answer = ProcessInfoAnswer.model_validate({"process_info": None})
    assert answer.process_info is None
    assert ProcessInfo().foreground_processes == []


def test_an_agent_without_pane_id_is_not_handled_yet() -> None:
    # PR 6b turns this into a refused answer.
    with pytest.raises(ValidationError):
        HerdrAgent.model_validate({"workspace_id": "w1"})


def test_enums_equal_herdrs_strings() -> None:
    assert AgentStatus.IDLE == "idle"
    assert AgentStatus.BLOCKED == "blocked"
    assert FINISHED == (AgentStatus.IDLE, AgentStatus.DONE)
    assert "done" in FINISHED
    assert HerdrErrorCode.AGENT_NOT_FOUND == "agent_not_found"
    assert HerdrErrorCode("server_not_running") is HerdrErrorCode.SERVER_NOT_RUNNING
    assert SERVER_NOT_RUNNING is HerdrErrorCode.SERVER_NOT_RUNNING


@pytest.mark.parametrize("pid", [True, "12", 1.5])
def test_a_pid_that_is_not_an_integer_is_refused(pid: object) -> None:
    with pytest.raises(ValidationError):
        Process.model_validate({"pid": pid})
    with pytest.raises(ValidationError):
        ProcessInfo.model_validate({"shell_pid": pid})
