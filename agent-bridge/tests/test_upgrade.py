"""`agent-bridge upgrade`, against a fake system: reading the install from uv's receipt,
upgrading it or moving it to the published package, and running its setup again. Never runs
uv, brew or Task Scheduler, so it runs on any platform."""

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from agent_bridge.context.relay import encode
from agent_bridge.infra.paths import Paths
from agent_bridge.infra.platform import Os, os_of
from agent_bridge.install import upgrade
from agent_bridge.install.common import Refused
from agent_bridge.install.upgrade import PACKAGE

UV = "/usr/bin/uv"
PLAIN = f'{{ name = "{PACKAGE}" }}'


@dataclass
class FakeHost:
    """What upgrade asks of the host. `installed` is the version `agent-bridge --version` gives
    (None: gone or broken); an upgrade or reinstall that works installs `published`."""

    tools: Path | None
    platform: str = "linux"
    prefix: Path = Path("/home/me/.cache/uv/archive-v0/abc")
    uv_cache: bool = True
    uv_path: str | None = UV
    installed: str | None = "0.3.0"
    published: str = "0.3.1"
    upgrade_code: int = 0
    reinstall_code: int = 0
    # brew update's exit code: it changes no install.
    update_code: int = 0
    # A failed reinstall removed the package, as an interrupted one does.
    reinstall_removes: bool = False
    installs: list[str] = field(default_factory=list)
    homebrew: str | None = None
    stop_refusal: str | None = None
    # Raised by stop_bridge, as Ctrl+C while it waits for the bridge to end does.
    stop_error: BaseException | None = None
    # Windows: an earlier upgrade stopped the task and was cut short before its setup.
    stopped_before: bool = False
    setup_code: int = 0
    # Raised by run_installed / run, as a setup that can't start or Ctrl+C does.
    setup_error: BaseException | None = None
    run_error: BaseException | None = None
    # Windows: the Claude configs whose status line or hooks may run the install's programs.
    configs: list[Path] = field(default_factory=list)
    # The relays and hooks running from the install, as each look finds them; the last stays.
    relay_polls: list[list[str]] = field(default_factory=lambda: [[]])
    # Raised by sleep, as Ctrl+C while waiting for the relays does.
    sleep_error: BaseException | None = None
    now: float = 0.0
    calls: list[tuple[str, ...]] = field(default_factory=list)
    # The status line command of configs[0] as uv and setup found it.
    status_lines: list[tuple[str, str | None]] = field(default_factory=list)
    # The hooks of configs[0] as uv and setup found them.
    hooks: list[tuple[str, object]] = field(default_factory=list)

    @property
    def os(self) -> Os | None:
        return os_of(self.platform)

    def in_uv_cache(self) -> bool:
        return self.uv_cache

    def uv(self) -> str | None:
        return self.uv_path

    def tool_dir(self) -> Path | None:
        return self.tools

    def mac_installs(self) -> list[str]:
        return self.installs

    def homebrew_command(self) -> str | None:
        return self.homebrew

    def version(self, command: str) -> str | None:
        return self.installed

    def run(self, *argv: str) -> int:
        self.calls.append(("run", *argv))
        self._see("run")
        if self.run_error:
            raise self.run_error
        if argv[1:] == ("update",):
            return self.update_code
        if argv[1:] in (
            ("tool", "upgrade", PACKAGE),
            ("upgrade", "placheckij/tap/agent-bridge"),
        ):
            code = self.upgrade_code
        else:
            code = self.reinstall_code
            if code and self.reinstall_removes:
                self.installed = None
        if code == 0:
            self.installed = self.published
        return code

    def run_installed(self, command: str, *args: str) -> int:
        self.calls.append(("installed", command, *args, str(self.installed)))
        self._see("installed")
        if self.setup_error:
            raise self.setup_error
        return self.setup_code

    def stop_bridge(self, install: upgrade.Install) -> None:
        self.calls.append(("stop", str(install.environment), *install.programs))
        if self.stop_error:
            raise self.stop_error
        if self.stop_refusal:
            raise Refused(self.stop_refusal)

    def left_stopped(self) -> bool:
        return self.stopped_before

    def relay_configs(self) -> list[Path]:
        return self.configs

    def relays(self, install: upgrade.Install) -> list[str]:
        self.calls.append(("relays",))
        return (
            self.relay_polls.pop(0)
            if len(self.relay_polls) > 1
            else self.relay_polls[0]
        )

    def sleep(self, seconds: float) -> None:
        if self.sleep_error:
            raise self.sleep_error
        self.now += seconds

    def clock(self) -> float:
        return self.now

    def _see(self, when: str) -> None:
        if self.configs:
            path = self.configs[0] / "settings.json"
            settings = (
                json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            )
            status = settings.get("statusLine")
            self.status_lines.append((when, status and status.get("command")))
            self.hooks.append((when, settings.get("hooks")))

    def ran(self, kind: str) -> list[tuple[str, ...]]:
        return [call[1:] for call in self.calls if call[0] == kind]


def receipt(tools: Path, requirement: str = PLAIN) -> Path:
    """A uv tool install of agent-bridge, as uv-receipt.toml has it. Returns its environment."""
    environment = tools / PACKAGE
    environment.mkdir(parents=True)
    bin = tools.parent / "bin"
    (environment / "uv-receipt.toml").write_text(
        "[tool]\n"
        f"requirements = [{requirement}]\n"
        "entrypoints = [\n"
        f'    {{ name = "agent-bridge", install-path = "{(bin / "agent-bridge").as_posix()}", from = "{PACKAGE}" }},\n'
        f'    {{ name = "agent-bridgew", install-path = "{(bin / "agent-bridgew").as_posix()}", from = "{PACKAGE}" }},\n'
        "]\n",
        encoding="utf-8",
    )
    return environment


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeHost:
    # uvx@latest runs the latest release.
    monkeypatch.setattr(upgrade.steps, "BRIDGE_VERSION", "0.3.1")
    receipt(tmp_path / "tools")
    return FakeHost(tools=tmp_path / "tools")


# --- Reading the install --------------------------------------------------------------


def test_a_plain_requirement_is_upgraded_with_uv_tool_upgrade(
    host: FakeHost, tmp_path: Path
) -> None:
    install = upgrade.find_install(host)

    assert install.kind == "uv"
    assert install.upgrade == (UV, "tool", "upgrade", PACKAGE)
    assert install.command == (tmp_path / "bin" / "agent-bridge").as_posix()
    assert install.environment == tmp_path / "tools" / PACKAGE
    assert install.programs == (
        (tmp_path / "bin" / "agent-bridge").as_posix(),
        (tmp_path / "bin" / "agent-bridgew").as_posix(),
    )


def test_a_pinned_requirement_is_still_from_the_package_index() -> None:
    text = (
        f'[tool]\nrequirements = [{{ name = "{PACKAGE}", specifier = "==0.3.0" }}]\n'
        'entrypoints = [{ name = "agent-bridge", install-path = "/b/agent-bridge" }]\n'
    )

    assert upgrade.parse_receipt(text, Path("/t"), UV).kind == "uv"


def test_an_editable_install_is_moved_to_the_published_package() -> None:
    text = (
        f'[tool]\nrequirements = [{{ name = "{PACKAGE}", editable = "C:/src/claude remote/agent-bridge" }}]\n'
        'entrypoints = [{ name = "agent-bridge", install-path = "/b/agent-bridge" }]\n'
    )

    install = upgrade.parse_receipt(text, Path("/t"), UV)

    assert install.kind == "source"
    assert install.source == "C:/src/claude remote/agent-bridge"
    assert install.upgrade == (UV, "tool", "install", "--reinstall", PACKAGE)
    assert (
        install.back
        == 'uv tool install --reinstall --editable "C:/src/claude remote/agent-bridge"'
    )


@pytest.mark.parametrize(
    ("key", "value", "back"),
    [
        (
            "path",
            "/w/claude_remote_mcp_agent_bridge-0.4.0-py3-none-any.whl",
            "uv tool install --reinstall /w/claude_remote_mcp_agent_bridge-0.4.0-py3-none-any.whl",
        ),
        (
            "directory",
            "/src/agent-bridge",
            "uv tool install --reinstall /src/agent-bridge",
        ),
        ("git", "https://example.com/r.git", ""),
        ("url", "https://example.com/a.whl", ""),
    ],
)
def test_other_sources_are_moved_too(key: str, value: str, back: str) -> None:
    text = (
        f'[tool]\nrequirements = [{{ name = "{PACKAGE}", {key} = "{value}" }}]\n'
        'entrypoints = [{ name = "agent-bridge", install-path = "/b/agent-bridge" }]\n'
    )

    install = upgrade.parse_receipt(text, Path("/t"), UV)

    assert (install.kind, install.source, install.back) == ("source", value, back)


def test_a_receipt_without_agent_bridge_is_refused() -> None:
    with pytest.raises(Refused, match="reinstall"):
        upgrade.parse_receipt(
            '[tool]\nrequirements = [{ name = "other" }]\n', Path("/t"), UV
        )


def test_a_receipt_that_isnt_toml_is_refused() -> None:
    with pytest.raises(Refused, match="can't read"):
        upgrade.parse_receipt("[tool\n", Path("/t"), UV)


def test_a_receipt_that_isnt_utf8_is_refused(host: FakeHost, tmp_path: Path) -> None:
    (tmp_path / "tools" / PACKAGE / "uv-receipt.toml").write_bytes(b"[tool]\n\xff\n")

    with pytest.raises(
        Refused, match=r"can't read .*uv-receipt\.toml \(not UTF-8 at byte 7\)"
    ):
        upgrade.find_install(host)


def test_no_uv_tool_install_is_refused(tmp_path: Path) -> None:
    with pytest.raises(Refused, match=f"uv tool install {PACKAGE}"):
        upgrade.find_install(FakeHost(tools=tmp_path / "empty"))


def test_without_uv_it_is_refused() -> None:
    with pytest.raises(Refused, match="can't find uv"):
        upgrade.find_install(FakeHost(tools=None, uv_path=None))


def test_homebrew_on_macos_is_upgraded_with_brew() -> None:
    host = FakeHost(
        tools=None,
        platform="darwin",
        installs=["Homebrew"],
        homebrew="/opt/homebrew/opt/agent-bridge/bin/agent-bridge",
    )

    install = upgrade.find_install(host)

    assert install.kind == "Homebrew"
    assert install.command == "/opt/homebrew/opt/agent-bridge/bin/agent-bridge"
    # The full name: brew upgrade loads a formula so named from an untrusted tap, and refuses its short name.
    assert install.upgrade == (
        str(Path("/opt/homebrew/bin/brew")),
        "upgrade",
        "placheckij/tap/agent-bridge",
    )
    assert install.refresh == (str(Path("/opt/homebrew/bin/brew")), "update")


def test_two_installs_on_macos_are_refused() -> None:
    with pytest.raises(Refused, match="both Homebrew and uv"):
        upgrade.find_install(
            FakeHost(tools=None, platform="darwin", installs=["Homebrew", "uv"])
        )


def test_pipx_is_left_to_pipx() -> None:
    with pytest.raises(Refused, match=f"pipx upgrade {PACKAGE}"):
        upgrade.find_install(FakeHost(tools=None, platform="darwin", installs=["pipx"]))


# --- Upgrading ------------------------------------------------------------------------


def test_upgrades_then_runs_the_new_setup(
    host: FakeHost, tmp_path: Path, capsys
) -> None:
    assert upgrade.run(host) == 0

    assert host.ran("run") == [(UV, "tool", "upgrade", PACKAGE)]
    assert host.ran("installed") == [
        ((tmp_path / "bin" / "agent-bridge").as_posix(), "setup", "0.3.1")
    ]
    assert host.ran("stop") == []
    assert "agent-bridge 0.3.0 -> 0.3.1" in capsys.readouterr().out


def test_setups_exit_code_is_upgrades(host: FakeHost) -> None:
    host.setup_code = 3

    assert upgrade.run(host) == 3


def test_under_uvx_the_latest_release_installed_already_changes_nothing(
    host: FakeHost, capsys
) -> None:
    host.installed = "0.3.1"

    assert upgrade.run(host) == 0

    assert host.calls == []
    assert "up to date (0.3.1)" in capsys.readouterr().out


def test_on_windows_after_an_upgrade_cut_short_the_latest_installed_is_set_up_again(
    host: FakeHost, capsys
) -> None:
    # The first run's uv upgraded it, then it was closed before its setup started the task again.
    host.platform, host.installed, host.published, host.stopped_before = (
        "win32",
        "0.3.1",
        "0.3.1",
        True,
    )

    assert upgrade.run(host) == 0

    assert host.ran("stop")
    assert host.ran("installed")[0][1:] == ("setup", "0.3.1")


def test_on_windows_the_latest_installed_with_nothing_left_stopped_changes_nothing(
    host: FakeHost,
) -> None:
    host.platform, host.installed = "win32", "0.3.1"

    assert upgrade.run(host) == 0

    assert host.calls == []


def test_an_upgrade_whose_new_version_doesnt_answer_is_set_up_all_the_same(
    host: FakeHost, capsys
) -> None:
    # uv installed it, but `agent-bridge --version` timed out: setup says if something is wrong.
    host.published, host.setup_code = None, 4

    assert upgrade.run(host) == 4

    assert host.ran("installed")[0][1] == "setup"
    err = capsys.readouterr().err
    assert "doesn't say its version" in err
    assert "the upgrade failed" not in err


def test_run_from_the_install_on_posix_the_version_after_decides(
    host: FakeHost, capsys
) -> None:
    # A plain `agent-bridge upgrade`: its own version is the installed one, not the latest.
    host.uv_cache, host.installed, host.published = False, "0.3.1", "0.3.1"

    assert upgrade.run(host) == 0

    assert host.ran("run") == [(UV, "tool", "upgrade", PACKAGE)]
    assert host.ran("installed") == []
    assert "up to date (0.3.1)" in capsys.readouterr().out


def test_a_failed_upgrade_falls_back_to_a_reinstall(host: FakeHost, capsys) -> None:
    host.upgrade_code = 2

    assert upgrade.run(host) == 0

    assert host.ran("run") == [
        (UV, "tool", "upgrade", PACKAGE),
        (UV, "tool", "install", "--reinstall", PACKAGE),
    ]
    assert host.ran("installed")[0][1:] == ("setup", "0.3.1")
    assert "reinstalling" in capsys.readouterr().err


def test_on_posix_a_failed_upgrade_leaves_the_service_as_it_was(
    host: FakeHost, capsys
) -> None:
    host.upgrade_code = host.reinstall_code = 2

    assert upgrade.run(host) == 1

    assert host.ran("installed") == []
    assert "the upgrade failed" in capsys.readouterr().err


def test_a_package_the_failed_reinstall_removed_says_how_to_get_it_back(
    host: FakeHost, capsys
) -> None:
    host.upgrade_code = host.reinstall_code = 2
    host.reinstall_removes = True

    assert upgrade.run(host) == 1

    assert f"uv tool install --reinstall {PACKAGE}" in capsys.readouterr().err


def test_a_checkout_install_is_moved_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(upgrade.steps, "BRIDGE_VERSION", "0.3.1")
    receipt(
        tmp_path / "tools", f'{{ name = "{PACKAGE}", editable = "/src/agent-bridge" }}'
    )
    # The same version as the latest: moved all the same, and set up again.
    host = FakeHost(tools=tmp_path / "tools", installed="0.3.1")

    assert upgrade.run(host) == 0

    assert host.ran("run") == [(UV, "tool", "install", "--reinstall", PACKAGE)]
    assert host.ran("installed")[0][1:] == ("setup", "0.3.1")
    out = capsys.readouterr().out
    assert "installed from /src/agent-bridge" in out
    assert "left as it is" in out


def test_moving_a_newer_checkout_to_the_release_warns_and_says_how_to_go_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(upgrade.steps, "BRIDGE_VERSION", "0.3.1")
    receipt(
        tmp_path / "tools", f'{{ name = "{PACKAGE}", editable = "/src/agent-bridge" }}'
    )
    host = FakeHost(tools=tmp_path / "tools", installed="0.4.0.dev0")

    assert upgrade.run(host) == 0

    err = capsys.readouterr().err
    assert "older than the 0.4.0.dev0" in err
    assert (
        "uv tool install --reinstall --editable /src/agent-bridge, then agent-bridge setup"
        in err
    )


def test_on_windows_the_way_back_from_a_downgrade_says_to_stop_agent_bridge_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(upgrade.steps, "BRIDGE_VERSION", "0.3.1")
    receipt(
        tmp_path / "tools", f'{{ name = "{PACKAGE}", editable = "/src/agent-bridge" }}'
    )
    host = FakeHost(tools=tmp_path / "tools", installed="0.4.0.dev0", platform="win32")

    assert upgrade.run(host) == 0

    assert (
        "--editable /src/agent-bridge with agent-bridge stopped first"
        in capsys.readouterr().err
    )


def test_homebrew_is_upgraded_with_brew_then_set_up(capsys) -> None:
    host = FakeHost(
        tools=None,
        platform="darwin",
        installs=["Homebrew"],
        uv_cache=False,
        homebrew="/opt/homebrew/opt/agent-bridge/bin/agent-bridge",
    )

    assert upgrade.run(host) == 0

    # brew update first: brew upgrade skips its own when it ran lately or HOMEBREW_NO_AUTO_UPDATE is set.
    assert host.ran("run") == [
        (str(Path("/opt/homebrew/bin/brew")), "update"),
        (str(Path("/opt/homebrew/bin/brew")), "upgrade", "placheckij/tap/agent-bridge"),
    ]
    assert host.ran("installed") == [
        ("/opt/homebrew/opt/agent-bridge/bin/agent-bridge", "setup", "0.3.1")
    ]


def test_a_failed_brew_update_still_upgrades(capsys) -> None:
    host = FakeHost(
        tools=None,
        platform="darwin",
        installs=["Homebrew"],
        uv_cache=False,
        update_code=1,
        homebrew="/opt/homebrew/opt/agent-bridge/bin/agent-bridge",
    )

    assert upgrade.run(host) == 0

    assert host.ran("run")[1][1:] == ("upgrade", "placheckij/tap/agent-bridge")
    assert "brew update failed" in capsys.readouterr().err


def test_a_failed_brew_upgrade_says_how_to_trust_the_tap(capsys) -> None:
    host = FakeHost(
        tools=None,
        platform="darwin",
        installs=["Homebrew"],
        uv_cache=False,
        homebrew="/opt/homebrew/opt/agent-bridge/bin/agent-bridge",
        upgrade_code=1,
    )

    assert upgrade.run(host) == 1

    assert "brew trust placheckij/tap" in capsys.readouterr().err


def test_a_homebrew_package_the_failed_upgrade_removed_says_how_to_get_it_back(
    capsys,
) -> None:
    host = FakeHost(
        tools=None,
        platform="darwin",
        installs=["Homebrew"],
        uv_cache=False,
        installed=None,
        homebrew="/opt/homebrew/opt/agent-bridge/bin/agent-bridge",
        upgrade_code=1,
    )

    assert upgrade.run(host) == 1

    assert "brew reinstall placheckij/tap/agent-bridge" in capsys.readouterr().err


def test_other_platforms_are_refused(host: FakeHost, capsys) -> None:
    host.platform = "freebsd14"

    assert upgrade.run(host) == 1

    assert "macOS, Linux and Windows" in capsys.readouterr().err


# --- Windows --------------------------------------------------------------------------


def test_on_windows_the_installed_agent_bridge_points_at_uvx(
    host: FakeHost, capsys
) -> None:
    host.platform, host.uv_cache = "win32", False
    host.prefix = host.tools / PACKAGE

    assert upgrade.run(host) == 1

    assert host.calls == []
    assert upgrade.UVX in capsys.readouterr().err


def test_on_windows_the_task_is_stopped_before_uv_runs(
    host: FakeHost, tmp_path: Path, capsys
) -> None:
    host.platform = "win32"

    assert upgrade.run(host) == 0

    assert [call[0] for call in host.calls] == ["stop", "run", "installed"]
    assert host.ran("stop")[0][0] == str(tmp_path / "tools" / PACKAGE)
    assert "the gateway can't reach them meanwhile" in capsys.readouterr().out


def test_on_windows_setup_runs_even_when_the_version_didnt_change(
    host: FakeHost,
) -> None:
    # From a checkout's .venv: not uvx, so its version isn't the latest's.
    host.platform, host.uv_cache, host.installed, host.published = (
        "win32",
        False,
        "0.3.1",
        "0.3.1",
    )

    assert upgrade.run(host) == 0

    assert host.ran("installed")[0][1:] == ("setup", "0.3.1")


def test_on_windows_a_refused_stop_changes_nothing(host: FakeHost, capsys) -> None:
    host.platform, host.stop_refusal = "win32", "agent-bridge.exe (PID 5000) still runs"

    assert upgrade.run(host) == 1

    assert host.ran("run") == []
    assert "PID 5000" in capsys.readouterr().err


def test_on_windows_a_failed_upgrade_sets_the_old_version_up_again(
    host: FakeHost, capsys
) -> None:
    host.platform = "win32"
    host.upgrade_code = host.reinstall_code = 2

    assert upgrade.run(host) == 1

    assert host.ran("installed")[0][1:] == ("setup", "0.3.0")
    assert "the version still installed" in capsys.readouterr().out


def test_on_windows_a_removed_package_stays_stopped_with_how_to_recover(
    host: FakeHost, capsys
) -> None:
    host.platform = "win32"
    host.upgrade_code = host.reinstall_code = 2
    host.reinstall_removes = True

    assert upgrade.run(host) == 1

    assert host.ran("installed") == []
    err = capsys.readouterr().err
    assert f"uv tool install --reinstall {PACKAGE}" in err
    assert "agent-bridge setup" in err


# --- Windows: the status line relay and the hooks --------------------------------------

STATUS_LINE = "bash ~/sl.sh"


def wrapped_config(
    tmp_path: Path, name: str = ".claude", relay: str = ""
) -> tuple[Path, dict]:
    """A Claude config whose status line runs the install's relay (or `relay`), as it was."""
    config = tmp_path / "home" / name
    config.mkdir(parents=True)
    relay = relay or (tmp_path / "bin" / "agent-bridge-statusline").as_posix()
    value = {
        "statusLine": {
            "type": "command",
            "command": f"{relay} --then {encode(STATUS_LINE)}",
            "padding": 0,
        },
        "model": "opus",
    }
    (config / "settings.json").write_text(json.dumps(value, indent=4), encoding="utf-8")
    return config, value


def settings_of(config: Path) -> dict:
    return json.loads((config / "settings.json").read_text(encoding="utf-8"))


@pytest.fixture
def windows_host(host: FakeHost, tmp_path: Path) -> tuple[FakeHost, Path, dict]:
    host.platform = "win32"
    config, before = wrapped_config(tmp_path)
    host.configs = [config]
    return host, config, before


def test_on_windows_the_relay_is_out_of_the_status_line_while_uv_runs_and_back_before_setup(
    windows_host: tuple[FakeHost, Path, dict], capsys
) -> None:
    host, config, before = windows_host

    assert upgrade.run(host) == 0

    assert host.status_lines == [
        ("run", STATUS_LINE),
        ("installed", before["statusLine"]["command"]),
    ]
    assert settings_of(config) == before
    assert str(config / "settings.json") in capsys.readouterr().out


def test_on_windows_every_config_running_the_relay_gets_it_back(
    windows_host: tuple[FakeHost, Path, dict], tmp_path: Path
) -> None:
    host, config, before = windows_host
    agents, agents_before = wrapped_config(tmp_path, ".claude-agents")
    host.configs.append(agents)

    assert upgrade.run(host) == 0

    assert (settings_of(config), settings_of(agents)) == (before, agents_before)


def test_on_windows_a_status_line_running_another_installs_relay_is_left_alone(
    host: FakeHost, tmp_path: Path
) -> None:
    host.platform = "win32"
    config, before = wrapped_config(
        tmp_path, relay="/other/bin/agent-bridge-statusline"
    )
    host.configs = [config]

    assert upgrade.run(host) == 0

    assert host.status_lines == [
        ("run", before["statusLine"]["command"]),
        ("installed", before["statusLine"]["command"]),
    ]
    assert host.ran("relays") == []


def test_on_windows_the_upgrade_waits_for_the_running_relays_before_stopping(
    windows_host: tuple[FakeHost, Path, dict], capsys
) -> None:
    host, _config, _before = windows_host
    host.relay_polls = [
        ["agent-bridge-statusline.exe (PID 7)"],
        ["agent-bridge-statusline.exe (PID 7)"],
        [],
    ]

    assert upgrade.run(host) == 0

    assert [call[0] for call in host.calls] == [
        "relays",
        "relays",
        "relays",
        "stop",
        "run",
        "installed",
    ]
    assert 0 < host.now < upgrade.RELAY_WAIT
    assert "agent-bridge-statusline.exe (PID 7)" in capsys.readouterr().out


def test_on_windows_relays_that_dont_end_in_time_stop_the_upgrade_with_the_status_lines_back(
    windows_host: tuple[FakeHost, Path, dict], capsys
) -> None:
    host, config, before = windows_host
    host.relay_polls = [["agent-bridge-statusline.exe (PID 7)"]]

    assert upgrade.run(host) == 1

    assert host.ran("stop") == host.ran("run") == []
    assert host.now >= upgrade.RELAY_WAIT
    assert settings_of(config) == before
    captured = capsys.readouterr()
    assert "agent-bridge-statusline.exe (PID 7)" in captured.err
    assert f"Put the status line back in {config / 'settings.json'}" in captured.out


def test_on_windows_a_refused_stop_puts_the_status_lines_back(
    windows_host: tuple[FakeHost, Path, dict],
) -> None:
    host, config, before = windows_host
    host.stop_refusal = "agent-bridge.exe (PID 5000) still runs"

    assert upgrade.run(host) == 1

    assert settings_of(config) == before


def test_on_windows_a_removed_package_still_gets_its_status_lines_back(
    windows_host: tuple[FakeHost, Path, dict],
) -> None:
    host, config, before = windows_host
    host.upgrade_code = host.reinstall_code = 2
    host.reinstall_removes = True

    assert upgrade.run(host) == 1

    assert settings_of(config) == before


def test_on_windows_ctrl_c_during_the_upgrade_puts_the_status_lines_back(
    windows_host: tuple[FakeHost, Path, dict],
) -> None:
    host, config, before = windows_host
    host.run_error = KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        upgrade.run(host)

    assert settings_of(config) == before


def test_on_windows_ctrl_c_while_waiting_for_the_relays_leaves_agent_bridge_running(
    windows_host: tuple[FakeHost, Path, dict], capsys
) -> None:
    host, config, before = windows_host
    host.relay_polls, host.sleep_error = (
        [["agent-bridge-statusline.exe (PID 7)"]],
        KeyboardInterrupt(),
    )

    with pytest.raises(KeyboardInterrupt):
        upgrade.run(host)

    assert host.ran("stop") == []
    assert settings_of(config) == before
    assert "agent-bridge is stopped" not in capsys.readouterr().err


def test_on_windows_settings_that_cant_be_read_are_skipped(
    windows_host: tuple[FakeHost, Path, dict], tmp_path: Path, capsys
) -> None:
    host, _config, _before = windows_host
    broken = tmp_path / "home" / ".claude-broken"
    broken.mkdir()
    (broken / "settings.json").write_text("{broken", encoding="utf-8")
    host.configs.append(broken)

    assert upgrade.run(host) == 0

    assert host.status_lines[0] == ("run", STATUS_LINE)
    assert "not valid JSON" in capsys.readouterr().err


def test_on_windows_a_status_line_that_cant_be_taken_out_stops_the_upgrade_with_the_others_back(
    windows_host: tuple[FakeHost, Path, dict],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
) -> None:
    host, config, before = windows_host
    agents, _ = wrapped_config(tmp_path, ".claude-agents")
    host.configs.append(agents)
    pause = upgrade.relays.statusline.pause

    def failing(config_dir: Path, ours):
        if config_dir == agents:
            raise PermissionError(13, "Permission denied")
        return pause(config_dir, ours)

    monkeypatch.setattr(upgrade.relays.statusline, "pause", failing)

    assert upgrade.run(host) == 1

    assert host.ran("stop") == host.ran("run") == []
    assert settings_of(config) == before
    assert "Permission denied" in capsys.readouterr().err


def test_on_windows_a_status_line_changed_meanwhile_is_left_as_it_is(
    windows_host: tuple[FakeHost, Path, dict], monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    host, _config, _before = windows_host
    monkeypatch.setattr(upgrade.relays.statusline, "resume", lambda paused: False)

    assert upgrade.run(host) == 0

    assert "changed during the upgrade" in capsys.readouterr().err


def test_on_windows_a_status_line_that_cant_be_put_back_says_what_it_was(
    windows_host: tuple[FakeHost, Path, dict], monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    host, _config, before = windows_host

    def failing(paused):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(upgrade.relays.statusline, "resume", failing)

    assert upgrade.run(host) == 0

    err = capsys.readouterr().err
    assert "Permission denied" in err
    assert before["statusLine"]["command"] in err


HERDR_HOOK = {"hooks": [{"type": "command", "command": "bash ~/herdr-state.sh"}]}


def hooked_config(tmp_path: Path) -> tuple[Path, dict]:
    """An agents' Claude config whose hooks run the install's agent-bridge-hook beside another
    hook, as it was."""
    config = tmp_path / "home" / ".claude-agents"
    config.mkdir(parents=True)
    program = (tmp_path / "bin" / "agent-bridge-hook").as_posix()
    ours = {"hooks": [{"type": "command", "command": program, "timeout": 10}]}
    value = {
        "hooks": {"UserPromptSubmit": [ours], "Stop": [HERDR_HOOK, ours]},
        "model": "opus",
    }
    (config / "settings.json").write_text(json.dumps(value, indent=4), encoding="utf-8")
    return config, value


def test_the_upgrade_takes_the_hooks_out_and_puts_them_back(
    host: FakeHost, tmp_path: Path, capsys
) -> None:
    host.platform = "win32"
    config, before = hooked_config(tmp_path)
    host.configs = [config]
    host.relay_polls = [["agent-bridge-hook.exe (PID 8)"], []]

    assert upgrade.run(host) == 0

    assert host.hooks == [
        ("run", {"Stop": [HERDR_HOOK]}),
        ("installed", before["hooks"]),
    ]
    assert settings_of(config) == before
    out = capsys.readouterr().out
    assert f"Took agent-bridge's hooks out of {config / 'settings.json'}" in out
    assert "agent-bridge-hook.exe (PID 8)" in out
    assert f"Put agent-bridge's hooks back in {config / 'settings.json'}" in out


def test_a_refused_pause_puts_both_back(
    host: FakeHost, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    host.platform = "win32"
    config, before = wrapped_config(tmp_path)
    program = (tmp_path / "bin" / "agent-bridge-hook").as_posix()
    before["hooks"] = {"Stop": [{"hooks": [{"type": "command", "command": program}]}]}
    (config / "settings.json").write_text(json.dumps(before), encoding="utf-8")
    agents, _ = hooked_config(tmp_path)
    host.configs = [config, agents]
    pause = upgrade.relays.claude_hooks.pause

    def failing(config_dir: Path, ours):
        if config_dir == agents:
            raise PermissionError(13, "Permission denied")
        return pause(config_dir, ours)

    monkeypatch.setattr(upgrade.relays.claude_hooks, "pause", failing)

    assert upgrade.run(host) == 1

    assert host.ran("stop") == host.ran("run") == []
    assert settings_of(config) == before
    err = capsys.readouterr().err
    assert "agent-bridge's hooks" in err
    assert "Permission denied" in err


def test_on_windows_hooks_that_cant_be_put_back_say_what_they_were(
    host: FakeHost, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    host.platform = "win32"
    config, before = hooked_config(tmp_path)
    host.configs = [config]

    def failing(paused):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(upgrade.relays.claude_hooks, "resume", failing)

    assert upgrade.run(host) == 0

    err = capsys.readouterr().err
    assert "Permission denied" in err
    assert json.dumps(before["hooks"]) in err


def test_on_posix_status_lines_are_left_alone(host: FakeHost, tmp_path: Path) -> None:
    config, before = wrapped_config(tmp_path)
    host.configs = [config]

    assert upgrade.run(host) == 0

    assert host.status_lines == [
        ("run", before["statusLine"]["command"]),
        ("installed", before["statusLine"]["command"]),
    ]
    assert host.ran("relays") == []


def test_the_real_system_finds_the_default_config_and_the_agents_configs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, set_home
) -> None:
    from agent_bridge.install import windows
    from agent_bridge.install.windows import WindowsPlatform

    set_home(tmp_path / "home")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    files = Paths.defaults(
        Os.WINDOWS, tmp_path / "home", {"APPDATA": str(tmp_path / "Roaming")}
    )
    files.env_file.parent.mkdir(parents=True)
    accounts = json.dumps(
        {
            "work": {"config_dir": (tmp_path / "work").as_posix()},
            "personal": {"config_dir": None},
        }
    )
    files.env_file.write_text(
        f"AGENT_BRIDGE_CLAUDE_CONFIG_DIR='{(tmp_path / 'agents').as_posix()}'\n"
        f"AGENT_BRIDGE_ACCOUNTS='{accounts}'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(windows, "system", lambda: type("Host", (), {"files": files})())

    found = upgrade.RealSystem(WindowsPlatform()).relay_configs()

    assert [path.resolve() for path in found] == [
        (tmp_path / "home" / ".claude").resolve(),
        (tmp_path / "agents").resolve(),
        (tmp_path / "work").resolve(),
    ]


# --- The command and the real system --------------------------------------------------


def test_the_command_runs_the_upgrade(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_bridge import cli

    ran = []
    monkeypatch.setattr(upgrade, "system", lambda: "the host")
    monkeypatch.setattr(upgrade, "run", lambda system: ran.append(system) or 7)

    assert cli.main(["upgrade"]) == 7
    assert ran == ["the host"]


def test_the_real_system_reads_the_version_agent_bridge_prints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = {}

    def fake_run(argv, **options):
        seen.update(argv=argv, env=options["env"])
        return type("Result", (), {"returncode": 0, "stdout": "agent-bridge 0.3.1\n"})()

    monkeypatch.setattr(upgrade.host.subprocess, "run", fake_run)
    monkeypatch.setenv("AGENT_BRIDGE_TOKEN", "secret")

    assert upgrade.RealSystem().version("/b/agent-bridge") == "0.3.1"
    assert seen["argv"] == ["/b/agent-bridge", "--version"]
    assert "AGENT_BRIDGE_TOKEN" not in seen["env"]


def test_the_real_system_finds_uv_where_uv_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # uv tells the programs it runs where it is.
    monkeypatch.setenv("UV", "/opt/uv/bin/uv")

    assert upgrade.RealSystem().uv() == "/opt/uv/bin/uv"


def test_uvx_environments_are_in_uvs_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    real = upgrade.RealSystem()
    real.prefix = Path("/home/me/.cache/uv/archive-v0/abc")
    assert real.in_uv_cache()
    real.prefix = Path("/home/me/.local/share/uv/tools") / PACKAGE
    assert not real.in_uv_cache()


class FakeSetup:
    """A started agent-bridge setup: wait() raises KeyboardInterrupt for each Ctrl+C in `interrupts`,
    then returns `code`."""

    def __init__(self, seen: dict, code: int = 0, interrupts: int = 0) -> None:
        self.seen, self.code, self.interrupts = seen, code, interrupts
        self.killed = False

    def __call__(self, argv, **options):
        self.seen.update(options, argv=argv)
        return self

    def wait(self) -> int:
        if self.interrupts:
            self.interrupts -= 1
            raise KeyboardInterrupt
        return self.code

    def kill(self) -> None:
        self.killed = True


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_the_new_setup_runs_from_the_temp_folder(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    seen = {}
    monkeypatch.setattr(upgrade.host.subprocess, "Popen", FakeSetup(seen))
    real = upgrade.RealSystem()
    real.platform = platform

    assert real.run_installed("/b/agent-bridge", "setup") == 0
    assert seen["cwd"] == upgrade.host.tempfile.gettempdir()
    assert seen["argv"] == ["/b/agent-bridge", "setup"]


def test_ctrl_c_lets_the_new_setup_finish_putting_things_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Ctrl+C reaches setup too; it is waited for, not killed, and its exit code is upgrade's.
    setup = FakeSetup({}, code=130, interrupts=2)
    monkeypatch.setattr(upgrade.host.subprocess, "Popen", setup)

    assert upgrade.RealSystem().run_installed("/b/agent-bridge", "setup") == 130
    assert not setup.killed


def test_a_setup_that_cant_start_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(argv, **options):
        raise FileNotFoundError(2, "No such file")

    monkeypatch.setattr(upgrade.host.subprocess, "Popen", fail)

    with pytest.raises(Refused, match=r"can't run /b/agent-bridge \(No such file\)"):
        upgrade.RealSystem().run_installed("/b/agent-bridge", "setup")


def test_a_receipt_with_entries_that_arent_tables_is_refused() -> None:
    with pytest.raises(Refused, match="doesn't list agent-bridge"):
        upgrade.parse_receipt(
            '[tool]\nrequirements = ["x"]\nentrypoints = ["y"]\n', Path("/t"), UV
        )


def test_on_windows_a_setup_that_cant_run_says_how_to_start_agent_bridge(
    host: FakeHost, capsys
) -> None:
    host.platform, host.setup_error = (
        "win32",
        Refused("can't run agent-bridge (No such file)"),
    )

    assert upgrade.run(host) == 1

    err = capsys.readouterr().err
    assert "can't run agent-bridge" in err
    assert "agent-bridge setup" in err


def test_on_windows_ctrl_c_during_the_upgrade_says_how_to_start_agent_bridge(
    host: FakeHost, capsys
) -> None:
    host.platform, host.run_error = "win32", KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        upgrade.run(host)

    err = capsys.readouterr().err
    assert "agent-bridge setup" in err
    assert f"uv tool install --reinstall {PACKAGE}" in err


def test_on_windows_ctrl_c_while_stopping_says_how_to_start_agent_bridge(
    host: FakeHost, capsys
) -> None:
    host.platform, host.stop_error = "win32", KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        upgrade.run(host)

    assert host.ran("run") == []
    assert "agent-bridge setup" in capsys.readouterr().err


def test_a_pinned_install_that_uv_keeps_back_isnt_called_up_to_date(
    host: FakeHost, capsys
) -> None:
    # uv tool upgrade keeps a pin (and says so) and exits 0; uvx@latest runs 0.3.1.
    host.published = "0.3.0"

    assert upgrade.run(host) == 0

    out = capsys.readouterr().out
    assert "up to date" not in out
    assert "agent-bridge stays at 0.3.0; the latest is 0.3.1" in out
    assert host.ran("installed") == []


def test_on_posix_ctrl_c_during_the_upgrade_adds_nothing(
    host: FakeHost, capsys
) -> None:
    host.run_error = KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        upgrade.run(host)

    assert "agent-bridge setup" not in capsys.readouterr().err


def test_the_real_system_tells_a_task_left_stopped_by_setups_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_bridge.install import windows
    from agent_bridge.install.linux import LinuxPlatform
    from agent_bridge.install.windows import WindowsPlatform

    paths = windows.WindowsPaths(tmp_path / "Roaming", tmp_path / "Local")
    monkeypatch.setattr(windows, "system", lambda: type("Host", (), {"paths": paths})())
    real = upgrade.RealSystem(WindowsPlatform())

    assert not real.left_stopped()
    paths.disabled_marker.parent.mkdir(parents=True)
    paths.disabled_marker.write_text("setup\n", encoding="utf-8")
    assert real.left_stopped()
    real.platform = LinuxPlatform()
    assert not real.left_stopped()
