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


# Builtins that touch nothing outside the process.
PURE_BUILTINS = {
    "all",
    "any",
    "bool",
    "dict",
    "enumerate",
    "frozenset",
    "int",
    "isinstance",
    "len",
    "list",
    "max",
    "min",
    "range",
    "set",
    "sorted",
    "str",
    "tuple",
    "zip",
}
# Methods that read or change files, processes or the console, whatever their object.
IO_METHODS = {
    "call",
    "check_output",
    "exists",
    "glob",
    "is_dir",
    "is_file",
    "iterdir",
    "mkdir",
    "open",
    "Popen",
    "read",
    "read_bytes",
    "read_text",
    "remove",
    "rename",
    "rmdir",
    "run",
    "stat",
    "system",
    "touch",
    "unlink",
    "write",
    "write_bytes",
    "write_text",
}
# Modules whose calls do I/O, whatever the function.
IO_MODULES = {"os", "pathlib", "shutil", "socket", "subprocess", "sys", "tempfile"}
# Modules imported whole whose calls touch nothing outside the process.
PURE_MODULES = {"dataclasses", "typing"}


def io_calls(source: str) -> list[str]:
    """The calls in `source` that may do I/O, in source order: a bare name that is neither a
    pure builtin nor defined or imported by name in the module, a method in IO_METHODS on any
    object, or anything on a module in IO_MODULES or one imported whole but not in
    PURE_MODULES."""
    tree = ast.parse(source)
    known = set(PURE_BUILTINS)
    modules = set(IO_MODULES)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            known.update(alias.asname or alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            modules.update(
                alias.asname or alias.name
                for alias in node.names
                if alias.name not in PURE_MODULES
            )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            known.add(node.name)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name):
            suspect = func.id not in known
        elif isinstance(func, ast.Attribute):
            root = func.value
            while isinstance(root, ast.Attribute):
                root = root.value
            suspect = func.attr in IO_METHODS or (
                isinstance(root, ast.Name) and root.id in modules
            )
        else:
            suspect = False
        if suspect:
            found.append((node.lineno, node.col_offset, ast.unparse(func)))
    return [text for _, _, text in sorted(found)]


def test_decide_does_no_io() -> None:
    tree = ast.parse(DECIDE.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "decide.py imports by absolute name"
            imported.add(node.module or "")
            if node.module == "agent_bridge.settings":
                assert [alias.name for alias in node.names] == ["check_token_format"]

    assert imported <= ALLOWED_IMPORTS, imported - ALLOWED_IMPORTS
    assert io_calls(DECIDE.read_text(encoding="utf-8")) == []


def test_io_calls_finds_bare_and_method_calls() -> None:
    source = (
        "import dataclasses, json\n"
        "from agent_bridge.settings import check_token_format\n"
        "def f(path, given):\n"
        "    check_token_format('x'); str(1); f(path, given); given.get('x')\n"
        "    dataclasses.replace(given)\n"
        "    print('x'); open('f'); input()\n"
        "    os.getcwd(); json.dump({}, given); os.path.join('a')\n"
        "    path.write_text(''); path.parent.mkdir()\n"
    )

    assert io_calls(source) == [
        "print",
        "open",
        "input",
        "os.getcwd",
        "json.dump",
        "os.path.join",
        "path.write_text",
        "path.parent.mkdir",
    ]
