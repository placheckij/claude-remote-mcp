"""What setup decides and carries: its settings (InstallConfig), its frozen plan, and what it
did since (Progress). The platforms' services are tested with their fakes."""

import dataclasses
import json
import os

import pytest

from agent_bridge.install import common
from agent_bridge.install.flow import InstallConfig, Installed, Plan, Progress

ROOTS = ("/home/me/Projects", "/srv/work")
ACCOUNTS = json.dumps({"work": {"config_dir": "/home/me/.claude-work"}})
OTHERS = (("AGENT_BRIDGE_LOG_LEVEL", "debug"), ("AGENT_BRIDGE_EXTRA", "it's \\ here"))


def config(**changes: object) -> InstallConfig:
    values: dict = {
        "token": "a" * 64,
        "roots": ROOTS,
        "host": "192.168.1.20",
        "port": 8765,
        "name": "studio",
        "herdr_bin": "/opt/homebrew/bin/herdr",
        "claude_config_dir": "",
        "trust_root": "",
        "restore_agents": True,
    }
    values.update(changes)
    return InstallConfig(**values)


def todays_values(
    token: str,
    roots: tuple[str, ...],
    host: str,
    port: int,
    name: str,
    herdr: str,
    config_dir: str,
    trust_root: str,
    restore: bool,
    accounts: str,
    others: dict[str, str],
) -> dict[str, str]:
    """The env file's settings as setup spelled them before InstallConfig."""
    values = {
        "AGENT_BRIDGE_TOKEN": token,
        "AGENT_BRIDGE_ALLOWED_ROOTS": os.pathsep.join(roots),
        "AGENT_BRIDGE_HOST": host,
        "AGENT_BRIDGE_PORT": str(port),
        "AGENT_BRIDGE_NAME": name,
        "AGENT_BRIDGE_HERDR_BIN": herdr,
        "AGENT_BRIDGE_CLAUDE_CONFIG_DIR": config_dir,
        "AGENT_BRIDGE_TRUST_ROOT": trust_root,
        "AGENT_BRIDGE_RESTORE_AGENTS": "true" if restore else "false",
    }
    if accounts:
        values["AGENT_BRIDGE_ACCOUNTS"] = accounts
    values.update(others)
    return values


def plan(**changes: object) -> Plan:
    values: dict = {
        "config": config(),
        "login_hint": "",
        "installed_token": "a" * 64,
        "new_token": False,
        "rotate": False,
        "enrolled_as": "studio",
        "gone": False,
        "rename": False,
    }
    values.update(changes)
    return Plan(**values)


@pytest.mark.parametrize(
    ("accounts", "others", "restore"),
    [
        ("", (), True),
        (ACCOUNTS, (), False),
        ("", OTHERS, True),
        (ACCOUNTS, OTHERS, False),
    ],
)
def test_install_config_writes_todays_env_text(
    accounts: str, others: tuple[tuple[str, str], ...], restore: bool
) -> None:
    written = config(
        claude_config_dir="/home/me/.claude-agents",
        trust_root="/home/me/Projects",
        restore_agents=restore,
        accounts=accounts,
        others=others,
    )

    assert (
        written.env_text().encode()
        == common.env_text(
            todays_values(
                "a" * 64,
                ROOTS,
                "192.168.1.20",
                8765,
                "studio",
                "/opt/homebrew/bin/herdr",
                "/home/me/.claude-agents",
                "/home/me/Projects",
                restore,
                accounts,
                dict(others),
            )
        ).encode()
    )


def test_a_new_name_or_token_keeps_the_env_files_order() -> None:
    before = config(accounts=ACCOUNTS, others=OTHERS)

    renamed = dataclasses.replace(before, name="studio-2")
    token_back = dataclasses.replace(before, token="b" * 64)

    assert list(renamed.values()) == list(before.values())
    assert list(token_back.values()) == list(before.values())
    assert renamed.values()["AGENT_BRIDGE_NAME"] == "studio-2"
    assert token_back.values()["AGENT_BRIDGE_TOKEN"] == "b" * 64


def test_a_plan_cant_change() -> None:
    decided = plan()

    with pytest.raises(dataclasses.FrozenInstanceError):
        decided.rename = True  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        decided.config.name = "other"  # type: ignore[misc]
    assert decided.name == "studio"


def test_renaming_follows_the_name_written_now() -> None:
    decided = plan(enrolled_as="studio")
    progress = Progress(decided.config)

    assert not progress.renaming(decided)
    progress.config = dataclasses.replace(progress.config, name="studio-2")
    assert progress.renaming(decided)
    # The plan keeps what was decided.
    assert decided.name == "studio"
    progress.renamed = "studio-2"
    assert not progress.renaming(decided)
    assert not Progress(decided.config, renamed="").renaming(plan(enrolled_as=""))


def test_the_token_is_in_no_repr() -> None:
    token, installed = "s3cret-new-token", "s3cret-installed-token"
    decided = plan(config=config(token=token), installed_token=installed)

    for shown in (repr(decided.config), repr(decided), repr(Progress(decided.config))):
        assert token not in shown
        assert installed not in shown
    assert "studio" in repr(decided)


def test_the_env_files_settings_are_in_no_repr() -> None:
    # The env file may hold secrets besides the token, in settings setup doesn't write.
    token, other = "s3cret-installed-token", "s3cret-other-setting"
    installed = Installed(
        "env_file", {"AGENT_BRIDGE_TOKEN": token, "AGENT_BRIDGE_EXTRA": other}
    )
    written = config(others=(("AGENT_BRIDGE_EXTRA", other),))

    for shown in (repr(installed), repr(written), repr(plan(config=written))):
        assert token not in shown
        assert other not in shown
    assert "env_file" in repr(installed)
    assert "studio" in repr(written)
