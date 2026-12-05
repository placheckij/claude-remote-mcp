"""What setup decides from its answers, with no I/O (decide.py), and the one rule for where an
answer comes from: passed in, else installed, else asked (questions.pick)."""

import ast
from collections.abc import Callable
from pathlib import Path

import pytest

from agent_bridge.infra.exit_codes import Refused
from agent_bridge.install.flow import decide
from agent_bridge.install.flow.model import Answers, Installed, Options
from agent_bridge.install.flow.questions import pick
from agent_bridge.state import Gateway

INSTALLED_TOKEN = "a" * 64
FRESH_TOKEN = "b" * 64
ENROLLMENT = "crm1@10.0.0.1:8766#" + "c" * 24
DECIDE = Path(decide.__file__)


def answers(**changes: object) -> Answers:
    values: dict = {
        "roots": ("/home/me/Projects",),
        "name": "studio",
        "host": "192.168.1.20",
        "port": 8765,
        "herdr_bin": "/opt/homebrew/bin/herdr",
        "claude_config_dir": "",
        "trust_root": "",
        "login_hint": "",
        "accounts": "",
        "restore_agents": True,
        "gone": False,
        "enrolled": Gateway(url="http://10.0.0.1:8766", gateway_id="g1", name="studio"),
    }
    values.update(changes)
    return Answers(**values)


def installed(**values: str) -> Installed:
    return Installed(
        "env_file",
        {"AGENT_BRIDGE_TOKEN": INSTALLED_TOKEN}
        | {f"AGENT_BRIDGE_{key}": value for key, value in values.items()},
    )


def test_pick_takes_passed_then_installed_then_asks() -> None:
    calls: list[str] = []

    def kept(value: str | None) -> Callable[[], str | None]:
        def installed() -> str | None:
            calls.append("installed")
            return value

        return installed

    def ask() -> str:
        calls.append("ask")
        return "asked"

    assert pick("passed", kept("kept"), ask) == "passed"
    assert calls == []
    assert pick(None, kept("kept"), ask) == "kept"
    assert calls == ["installed"]
    calls.clear()
    # An installed "" is an answer (as a folder trust answered with none).
    assert pick(None, kept(""), ask) == ""
    assert calls == ["installed"]
    calls.clear()
    assert pick(None, kept(None), ask) == "asked"
    assert calls == ["installed", "ask"]


@pytest.mark.parametrize(
    ("env", "rotate", "token"),
    [
        (installed(), False, INSTALLED_TOKEN),
        (installed(), True, FRESH_TOKEN),
        (installed(TOKEN=""), False, FRESH_TOKEN),
        (Installed("", {}), False, FRESH_TOKEN),
    ],
    ids=["kept", "rotating", "empty", "no-env-file"],
)
def test_config_keeps_the_installed_token_unless_rotating_or_missing(
    env: Installed, rotate: bool, token: str
) -> None:
    config = decide.config(answers(restore_agents=False), env, rotate, FRESH_TOKEN)

    assert config.token == token
    assert config.name == "studio"
    assert config.roots == ("/home/me/Projects",)
    assert config.restore_agents is False


def test_config_keeps_the_env_files_other_settings() -> None:
    env = installed(LOG_LEVEL="debug")

    config = decide.config(answers(), env, False, FRESH_TOKEN)

    assert config.others == (("AGENT_BRIDGE_LOG_LEVEL", "debug"),)


def test_config_refuses_an_installed_token_that_wont_do() -> None:
    with pytest.raises(Refused) as refused:
        decide.config(answers(), installed(TOKEN="short"), False, FRESH_TOKEN)

    assert str(refused.value) == (
        "the installed token won't do; run again with --rotate-token"
    )


def test_plan_refuses_an_enrollment_string_that_wont_parse() -> None:
    env = installed()
    config = decide.config(answers(), env, False, FRESH_TOKEN)

    with pytest.raises(Refused) as refused:
        decide.plan(config, answers(), env, Options(enrollment="garbage"))

    assert str(refused.value).startswith("That isn't an enrollment string.")
    # A good one, or none, is fine.
    decide.plan(config, answers(), env, Options(enrollment=ENROLLMENT))
    decide.plan(config, answers(), env, Options(enrollment=""))


def _renames(
    passed: str | None = "renamed",
    rotate: bool = False,
    env: Installed | None = None,
    **changes: object,
) -> bool:
    """Whether setup renames the host enrolled as studio to the name answered: `passed`, else
    the one installed (renamed)."""
    env = installed() if env is None else env
    given = answers(name="renamed" if passed is None else passed, **changes)
    config = decide.config(given, env, rotate, FRESH_TOKEN)
    return decide.plan(
        config, given, env, Options(name=passed, rotate_token=rotate)
    ).rename


@pytest.mark.parametrize(
    "changes",
    [
        {"passed": None},
        {"enrolled": None},
        {"gone": True},
        {"passed": "studio"},
        {"rotate": True},
        # The source alone: a token, but not from an env file.
        {"env": Installed("", {"AGENT_BRIDGE_TOKEN": INSTALLED_TOKEN})},
    ],
    ids=[
        "no name passed",
        "not enrolled",
        "gone",
        "same name",
        "new token",
        "no env file",
    ],
)
def test_a_new_name_is_renamed_only_with_the_installed_token(changes: dict) -> None:
    assert _renames() is True
    assert _renames(**changes) is False


def test_the_plan_carries_what_was_decided() -> None:
    env = installed()
    given = answers(login_hint="log in", gone=True)
    config = decide.config(given, env, True, FRESH_TOKEN)

    plan = decide.plan(config, given, env, Options(rotate_token=True))

    assert plan.config is config
    assert plan.login_hint == "log in"
    assert plan.installed_token == INSTALLED_TOKEN
    assert plan.new_token is True
    assert plan.rotate is True
    # The gateway said it has no record of this host: not enrolled as anything.
    assert plan.enrolled_as == ""
    assert plan.gone is True
    assert plan.rename is False


ALLOWED_IMPORTS = {
    "dataclasses",
    "typing",
    "agent_bridge.install.flow.model",
    "agent_bridge.install.flow.config",
    "agent_bridge.gateway.enrollment",
    "agent_bridge.settings",
    "agent_bridge.infra.exit_codes",
}


def test_decide_does_no_io() -> None:
    tree = ast.parse(DECIDE.read_text(encoding="utf-8"))
    imported: set[str] = set()
    called: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "decide.py imports by absolute name"
            imported.add(node.module or "")
            if node.module == "agent_bridge.settings":
                assert [alias.name for alias in node.names] == ["check_token_format"]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            called.add(node.func.id)

    assert imported <= ALLOWED_IMPORTS, imported - ALLOWED_IMPORTS
    assert not called & {"print", "open", "input"}
