import subprocess
import sys
from pathlib import Path

import pytest

from agent_bridge import settings as settings_module
from agent_bridge.agents.errors import AgentError
from agent_bridge.agents.policy.accounts import Accounts
from agent_bridge.agents.policy.trust import Trust
from agent_bridge.api.errors import status_of
from agent_bridge.app import build_services
from agent_bridge.herdr import Herdr
from agent_bridge.settings import Settings
from fakes import FakeRunner

TOKEN = "t" * 32


def settings_in(root: Path, **overrides) -> Settings:
    return Settings(token=TOKEN, allowed_roots=(root.resolve(),), **overrides)


def test_policy_is_built_from_settings(tmp_path: Path) -> None:
    settings = settings_in(
        tmp_path,
        accounts={"work": {"config_dir": tmp_path / ".claude-work"}},
        claude_config_dir=tmp_path / ".claude-agents",
        trust_root=tmp_path,
    )

    service = build_services(settings, Herdr(runner=FakeRunner({})))

    assert service.access.roots == settings.allowed_roots
    assert service.projects.access is service.access
    assert service.accounts.names() == ["work"]
    assert service.accounts.default_config_dir == tmp_path / ".claude-agents"
    assert service.trust.trust_root == tmp_path


def test_settings_holds_only_settings() -> None:
    # Module functions once, now the policy's: neither the module nor the class has them.
    for name in (
        "account_for",
        "account_using",
        "is_allowed",
        "claude_env",
        "_same_config",
    ):
        assert not hasattr(settings_module, name), name
        assert not hasattr(Settings, name), name


def test_choose_refuses_an_unknown_account_naming_the_known_ones(
    tmp_path: Path,
) -> None:
    with_accounts = Accounts.from_settings(
        settings_in(
            tmp_path,
            accounts={"work": {"config_dir": tmp_path / "w"}, "home": {}},
        )
    )
    with pytest.raises(AgentError) as error:
        with_accounts.choose(tmp_path, "Nope")
    assert (status_of(error.value), error.value.code) == (422, "unknown_account")
    assert error.value.message == (
        "There is no account named 'Nope'. The accounts are home, work."
    )

    without = Accounts.from_settings(settings_in(tmp_path))
    with pytest.raises(AgentError) as error:
        without.choose(tmp_path, "nope")
    assert error.value.message == (
        "There is no account named 'nope'. No accounts are set up (AGENT_BRIDGE_ACCOUNTS)."
    )


def test_untrusted_message_variants(tmp_path: Path) -> None:
    folder = tmp_path / "app"
    config_dir = tmp_path / ".claude-agents"
    head = f"Claude Code does not trust {folder}, so the agent was not started."

    assert Trust(None).untrusted_message(folder, config_dir) == (
        f"{head} Automatic trust is off: trust the folder once by opening Claude Code "
        "there, or set AGENT_BRIDGE_TRUST_ROOT and AGENT_BRIDGE_CLAUDE_CONFIG_DIR."
    )
    assert Trust(tmp_path).untrusted_message(folder, None) == (
        f"{head} Its account uses Claude Code's default config, which agent-bridge "
        "never edits: trust the folder once by opening Claude Code there."
    )
    other = tmp_path / "other"
    assert Trust(other).untrusted_message(folder, config_dir) == (
        f"{head} It is outside the trust root {other}: trust it once "
        "by opening Claude Code there."
    )
    assert Trust(tmp_path).untrusted_message(folder, config_dir) == (
        f"{head} It is trusted in {config_dir / '.claude.json'}, yet Claude Code still "
        "showed the trust dialog: check the folder's entry there, or trust it once by "
        "opening Claude Code there."
    )


def test_claude_config_is_below_settings() -> None:
    code = (
        "import sys\n"
        "import agent_bridge.settings\n"
        "bad = [m for m in sys.modules if m.startswith('agent_bridge.agents')]\n"
        "assert not bad, bad\n"
    )

    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)
