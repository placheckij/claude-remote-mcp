from pathlib import Path

import pytest

from mcp_gateway.infra.settings import Settings

REQUIRED = {
    "MCP_GATEWAY_OAUTH_PASSPHRASE": "p" * 24,
    "MCP_GATEWAY_STATE_DIR": "/var/lib/mcp-gateway",
    "MCP_GATEWAY_PUBLIC_HOST": "mcp.example.com",
}


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    # from_env reads .env from the working directory; start each test without one.
    monkeypatch.chdir(tmp_path)
    for name, value in REQUIRED.items():
        monkeypatch.setenv(name, value)
    return monkeypatch


def test_reads_every_setting(env: pytest.MonkeyPatch) -> None:
    settings = Settings.from_env()
    assert settings.oauth_passphrase == "p" * 24
    assert settings.state_dir == Path("/var/lib/mcp-gateway")
    assert settings.public_host == "mcp.example.com"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MCP_GATEWAY_PROJECTS_ROOT", "/home/me/projects"),
        ("MCP_GATEWAY_TOKEN", "short"),
        ("MCP_GATEWAY_BRIDGE_URL", "agents.lan:8765"),
        ("MCP_GATEWAY_BRIDGE_TOKEN", "b" * 31 + " "),
    ],
)
def test_an_unknown_setting_is_ignored(
    env: pytest.MonkeyPatch, name: str, value: str
) -> None:
    # E.g. one an env file kept from an older gateway: it doesn't stop startup.
    env.setenv(name, value)
    field = name.removeprefix("MCP_GATEWAY_").lower()
    assert not hasattr(Settings.from_env(), field)


def test_an_unknown_setting_in_the_dotenv_file_is_ignored(
    env: pytest.MonkeyPatch,
) -> None:
    Path(".env").write_text(
        "MCP_GATEWAY_TOKEN=short\nMCP_GATEWAY_BRIDGE_URL=http://agents.lan:8765\n"
    )
    settings = Settings.from_env()
    assert not hasattr(settings, "token") and not hasattr(settings, "bridge_url")


@pytest.mark.parametrize("name", sorted(REQUIRED))
def test_every_setting_is_required(env: pytest.MonkeyPatch, name: str) -> None:
    env.delenv(name)
    with pytest.raises(RuntimeError, match=f"{name}: must be set"):
        Settings.from_env()


def test_an_empty_setting_counts_as_unset(env: pytest.MonkeyPatch) -> None:
    env.setenv("MCP_GATEWAY_PUBLIC_HOST", "")
    with pytest.raises(RuntimeError, match="MCP_GATEWAY_PUBLIC_HOST: must be set"):
        Settings.from_env()


def test_refuses_a_short_passphrase(env: pytest.MonkeyPatch) -> None:
    env.setenv("MCP_GATEWAY_OAUTH_PASSPHRASE", "hunter2")
    with pytest.raises(
        RuntimeError, match=r"MCP_GATEWAY_OAUTH_PASSPHRASE: .*at least 16"
    ):
        Settings.from_env()


def test_the_sign_in_lasts_90_days_unless_set(env: pytest.MonkeyPatch) -> None:
    assert Settings.from_env().refresh_token_days == 90
    env.setenv("MCP_GATEWAY_REFRESH_TOKEN_DAYS", "30")
    assert Settings.from_env().refresh_token_days == 30


@pytest.mark.parametrize("days", ["0", "366", "thirty", "1.5"])
def test_refuses_a_sign_in_lifetime_outside_1_to_365_days(
    env: pytest.MonkeyPatch, days: str
) -> None:
    env.setenv("MCP_GATEWAY_REFRESH_TOKEN_DAYS", days)
    with pytest.raises(RuntimeError, match="MCP_GATEWAY_REFRESH_TOKEN_DAYS: "):
        Settings.from_env()


def test_reads_a_dotenv_file_under_the_environment(env: pytest.MonkeyPatch) -> None:
    env.delenv("MCP_GATEWAY_STATE_DIR")
    Path(".env").write_text(
        "MCP_GATEWAY_STATE_DIR=/srv/state\nMCP_GATEWAY_PUBLIC_HOST=dotenv.example.com\n"
        "AGENT_BRIDGE_TOKEN=not-ours\n"
    )
    settings = Settings.from_env()
    assert (settings.state_dir, settings.public_host) == (
        Path("/srv/state"),
        "mcp.example.com",
    )
