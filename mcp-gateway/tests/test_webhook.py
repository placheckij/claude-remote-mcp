"""The webhook's state: the gateway key and the registration."""

import hashlib
import stat
from pathlib import Path

import pytest

from mcp_gateway.enrollment import Refused
from mcp_gateway.webhook import Registration, WebhookState

SECRET = "s" * 32


def test_a_new_key_is_stored_only_as_its_hash(tmp_path: Path) -> None:
    state = WebhookState(tmp_path / "webhook.json")
    key = state.new_key()
    text = (tmp_path / "webhook.json").read_text()
    assert key not in text and hashlib.sha256(key.encode()).hexdigest() in text
    assert stat.S_IMODE((tmp_path / "webhook.json").stat().st_mode) == 0o600


def test_a_new_key_replaces_the_old_at_once(tmp_path: Path) -> None:
    running = WebhookState(tmp_path / "webhook.json")
    old = running.new_key()
    new = WebhookState(tmp_path / "webhook.json").new_key()  # as the CLI would
    running.check_key(new, "192.168.1.20")
    with pytest.raises(Refused) as refused:
        running.check_key(old, "192.168.1.20")
    assert (refused.value.status, refused.value.code) == (401, "wrong_key")


def test_wrong_keys_lock_out_one_address_for_a_while(tmp_path: Path) -> None:
    now = [1000.0]
    state = WebhookState(tmp_path / "webhook.json", clock=lambda: now[0])
    key = state.new_key()
    for _ in range(5):
        with pytest.raises(Refused):
            state.check_key("x" * 64, "192.168.1.66")
    with pytest.raises(Refused) as refused:
        state.check_key(key, "192.168.1.66")
    assert refused.value.status == 429
    state.check_key(key, "192.168.1.20")  # other addresses unaffected
    now[0] += 15 * 60
    state.check_key(key, "192.168.1.66")
    # The count was cleared with the lockout: one wrong key doesn't start it again.
    with pytest.raises(Refused) as again:
        state.check_key("x" * 64, "192.168.1.66")
    assert again.value.status == 401


def test_no_key_says_how_to_make_one(tmp_path: Path) -> None:
    with pytest.raises(Refused) as refused:
        WebhookState(tmp_path / "webhook.json").check_key("x" * 64, "192.168.1.20")
    assert (refused.value.status, refused.value.code) == (401, "no_key")
    assert "mcp-gateway webhook key" in str(refused.value)


def test_a_registration_survives_a_restart(tmp_path: Path) -> None:
    state = WebhookState(tmp_path / "webhook.json")
    assert state.registration() is None
    registration = Registration(url="http://192.168.1.20:9000/hook", secret=SECRET, tools={"send_prompt": "both"})
    state.register(registration)
    assert state.registration() == registration
    assert WebhookState(tmp_path / "webhook.json").registration() == registration


def test_registering_keeps_the_key_and_replaces_the_registration(tmp_path: Path) -> None:
    state = WebhookState(tmp_path / "webhook.json")
    key = state.new_key()
    state.register(Registration(url="http://192.168.1.20:9000", secret=SECRET, tools={"send_prompt": "both"}))
    newer = Registration(url="http://192.168.1.21:9000", secret=SECRET, tools={"list_agents": "request"})
    state.register(newer)
    state.check_key(key, "192.168.1.20")
    state.new_key()  # rotating the key leaves the registration
    assert WebhookState(tmp_path / "webhook.json").registration() == newer
    with pytest.raises(Refused):
        state.check_key(key, "192.168.1.20")


def test_a_registration_says_which_events_it_wants() -> None:
    registration = Registration(
        url="http://192.168.1.20:9000", secret=SECRET, tools={"a": "request", "b": "response", "c": "both"}
    )
    wanted = {(tool, kind) for tool in "abcd" for kind in ("request", "response") if registration.wants(tool, kind)}
    assert wanted == {("a", "request"), ("b", "response"), ("c", "request"), ("c", "response")}


@pytest.mark.parametrize("fields", [
    {"secret": "short"},
    {"secret": "é" * 32},
    {"tools": {}},
    {"tools": {"send_prompt": "sometimes"}},
])
def test_a_registration_is_checked(fields: dict) -> None:
    with pytest.raises(ValueError):
        Registration(**{"url": "http://192.168.1.20:9000", "secret": SECRET, "tools": {"a": "both"}, **fields})


def test_an_unreadable_file_starts_over(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    (tmp_path / "webhook.json").write_text("{nope")
    state = WebhookState(tmp_path / "webhook.json")
    assert state.registration() is None and "webhook.json" in caplog.text
    with pytest.raises(Refused) as refused:
        state.check_key("x" * 64, "192.168.1.20")
    assert refused.value.code == "no_key"
