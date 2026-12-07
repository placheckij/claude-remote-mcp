"""WindowsService: agent-bridge's scheduled task, the herdr task and the firewall rule,
as flow's setup and uninstall drive them; each step but the task's is its own module."""

import contextlib
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

from agent_bridge.install import flow
from agent_bridge.install.common import PREFIX, Read, Refused
from agent_bridge.install.flow import InstallConfig, Options, Plan, ServiceFacts
from agent_bridge.install.windows.bridge_process import is_bridge
from agent_bridge.install.windows.machine import quoted
from agent_bridge.install.windows.model import System, WindowsPaths
from agent_bridge.install.windows.service import firewall, herdr_task, stopping
from agent_bridge.install.windows.tasks import HERDR_TASK, TASK, enabled, task_xml


@dataclass
class WindowsService:
    system: System
    read: Read
    machine: str = "PC"
    runner: str = "scheduled task"
    name_fallback: str = "pc"
    # How often the task tries again, e.g. until the LAN address exists.
    retries: str = "every minute"
    # The port the bridge being replaced had, to stop it there.
    installed_port: int = 0
    # The task as it was, to put back when setup stops after stopping it.
    previous: str | None = None
    # abandon() ran: flow's refusal handler and setup()'s finally both call it.
    abandoned: bool = False
    # Lines for the end: what setup couldn't do.
    notes: list[str] = field(default_factory=list)

    @property
    def paths(self) -> WindowsPaths:
        return self.system.paths

    @property
    def env_file(self) -> Path:
        return self.paths.env_file

    @property
    def state_file(self) -> Path:
        return self.paths.state_file

    def _xml(self) -> str:
        return task_xml(
            self.system.user(),
            self.system.service_command(),
            self.paths.log,
            self.paths.state,
        )

    def check(self, plan: Plan, options: Options) -> ServiceFacts:
        # The task gets your lasting environment, where these win over the env file.
        for scope, names in self.system.lasting_settings().items():
            target = "Machine" if scope == "machine" else "User"
            remove = "; ".join(
                f"[Environment]::SetEnvironmentVariable('{name}', $null, '{target}')"
                for name in names
            )
            raise Refused(
                f"{', '.join(names)} set in your {scope} environment would win over {self.env_file} for "
                f"the task. Remove {'them' if len(names) > 1 else 'it'}"
                f"{' as administrator' if scope == 'machine' else ''}, then run setup again:\n  {remove}"
            )
        command = self.system.service_command()
        if not Path(command).is_file():
            raise Refused(
                f"{command}, the windowless agent-bridge the task runs, isn't there: reinstall the "
                "package (uv tool install --reinstall claude-remote-mcp-agent-bridge)"
            )
        if console := self.system.console_programs():
            are = "are console programs" if len(console) > 1 else "is a console program"
            raise Refused(
                f"{' and '.join(console)} {are}, so agent-bridge would open a terminal window at every "
                "start. uv before 0.12.4 makes them so (astral-sh/uv#19235): update uv (uv self update), "
                "reinstall the package with agent-bridge stopped (uv tool install --reinstall "
                "claude-remote-mcp-agent-bridge), then run agent-bridge setup again"
            )
        # The task that starts herdr's server at logon. Kept as the last setup left it unless
        # passed: off only after --no-herdr-service.
        if options.herdr_service is not None:
            herdr_service = options.herdr_service
        else:
            herdr_service = not self.paths.no_herdr_task.exists()
        # Refused here, before anything changes, rather than when the tasks are registered.
        self._xml()
        if herdr_service:
            herdr_task.herdr_xml(self.system, self.paths, plan.config.herdr_bin)
        login_hint = ""
        if plan.login_hint:
            config = plan.config.claude_config_dir
            login_hint = (
                "Log in to Claude once in the agents' config, or new agents can't start. In "
                f"PowerShell:\n  $env:CLAUDE_CONFIG_DIR = {quoted(config)}; claude"
            )
        return ServiceFacts(herdr_service=herdr_service, login_hint=login_hint)

    def prepare(self) -> None:
        self.previous = self.system.task()
        self.installed_port = _installed_port(self.env_file)

    def abandon(self) -> None:
        """Puts back the task setup stopped (this one, or one killed before), so a setup that
        stops halfway doesn't leave the bridge off. Registering it, enabled, starts it."""
        if self.abandoned or not self.paths.disabled_marker.exists():
            return
        self.abandoned = True
        xml = self.previous if self.previous is not None else self.system.task()
        if xml is None:
            # Unregistered since: nothing to bring back.
            with contextlib.suppress(OSError):
                self.paths.disabled_marker.unlink()
            return
        try:
            registered = self.system.register(
                enabled(xml), self.paths.state / "task-before-setup.xml"
            )
        except Refused as error:
            print(f"warning: {error}", file=sys.stderr)
            registered = False
        if registered:
            with contextlib.suppress(OSError):
                self.paths.disabled_marker.unlink()
        else:
            # The marker stays, so the next setup brings it back.
            print(
                "warning: couldn't start the agent-bridge task again; run setup again",
                file=sys.stderr,
            )

    def install(self, config: InstallConfig, facts: ServiceFacts) -> None:
        self.notes += firewall.open_port(
            self.system, self.read, config.host, config.port
        )
        if facts.herdr_service:
            if note := herdr_task.register(self.system, self.paths, config.herdr_bin):
                self.notes.append(note)
        else:
            self.notes += herdr_task.keep_off(self.system, self.paths)

    def start(self, config: InstallConfig) -> None:
        print(f"\n==> Starting the scheduled task {TASK}")
        self.stop_ports((config.port, self.installed_port))
        print(
            "If Windows asks whether to let Python through the firewall, allow it on Private networks: Cancel "
            "adds a rule that blocks Python, which wins over setup's rule."
        )
        xml = self._xml()
        if not self.system.register(xml, self.paths.task_file):
            raise Refused(f"schtasks couldn't register the task {TASK}")
        # What a later stop (another name, a token put back) puts back, not the old one.
        self.previous = xml
        with contextlib.suppress(OSError):
            self.paths.disabled_marker.unlink()

    def stop_ports(self, ports: Iterable[int]) -> None:
        stopping.stop(self.system, self.paths, ports)

    def done(self, url: str, config: InstallConfig, facts: ServiceFacts) -> list[str]:
        lines = [
            f"Done. agent-bridge listens on {url} and starts at every logon.",
            f"herdr's server starts at every logon too (the task {HERDR_TASK})."
            if facts.herdr_service
            else "Open herdr after each logon: its server must run for agents to start.",
            f"If a check failed: see its log, {self.paths.log} (herdr failing means its server isn't running).",
        ]
        program = next(
            (
                listener.path
                for listener in self.system.listeners(config.port)
                if is_bridge(listener.command_line) and listener.path
            ),
            "",
        )
        if program and self.system.blocked(program):
            lines += [
                f"warning: a firewall rule blocks {program}, so the gateway can't reach agent-bridge. In a "
                "PowerShell run as administrator:",
                f"  Get-NetFirewallApplicationFilter -Program {quoted(program)} | Get-NetFirewallRule | "
                "Where-Object Action -eq Block | Remove-NetFirewallRule",
            ]
        if " " in (command := self.system.command()):
            lines.append(
                f"In PowerShell, run agent-bridge as & {quoted(command)} (its path has a space)."
            )
        return lines + self.notes

    def remove(self) -> None:
        print(f"\n==> Removing the scheduled task {TASK}")
        self.previous = self.system.task()
        self.stop_ports((_installed_port(self.env_file),))
        if (
            self.previous is not None
            and self.system.schtasks("/Delete", "/TN", f"\\{TASK}", "/F") != 0
        ):
            self.abandon()
            raise Refused(
                f"couldn't remove the scheduled task {TASK}; it is left as it was. Run uninstall again."
            )
        if self.system.task(HERDR_TASK) is not None:
            print(f"\n==> Removing the scheduled task {HERDR_TASK}")
            if note := herdr_task.remove(self.system):
                self.notes.append(note)
            print(
                "herdr's server, if it runs, keeps running with its agents until you stop it (herdr server stop) "
                "or log off."
            )
        firewall.remove_rule(self.system)
        for path in (
            self.paths.log,
            self.paths.log.with_name(f"{self.paths.log.name}.1"),
            self.paths.task_file,
            self.paths.herdr_task_file,
            self.paths.no_herdr_task,
            self.paths.state / "task-before-setup.xml",
            self.paths.disabled_marker,
        ):
            self._remove(path)

    def _remove(self, path: Path) -> None:
        # A process that has only just exited may still hold the log for a moment.
        for attempt in range(5):
            try:
                path.unlink(missing_ok=True)
                return
            except OSError as error:
                if attempt == 4:
                    print(
                        f"warning: couldn't remove {path} ({error.strerror}); delete it by hand",
                        file=sys.stderr,
                    )
                    return
                self.system.sleep(1)

    def folders(self) -> Iterable[Path]:
        return (self.paths.settings, self.paths.state)


def _installed_port(env_file: Path) -> int:
    """The port the env file sets, else agent-bridge's default; 0 without an env file, when no
    port is ours."""
    try:
        values = dotenv_values(env_file) if env_file.exists() else None
    except OSError:
        values = None
    if values is None:
        return 0
    port = {key.upper(): value for key, value in values.items()}.get(
        f"{PREFIX}PORT"
    ) or ""
    return (
        int(port) if port.isdigit() and 1 <= int(port) <= 65535 else flow.DEFAULT_PORT
    )
