"""WindowsService: agent-bridge's scheduled task, the herdr task and the firewall rule,
as flow's setup and uninstall drive them."""

import contextlib
import shutil
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

from agent_bridge.install import flow
from agent_bridge.install.common import PREFIX, Read, Refused, ask
from agent_bridge.install.flow import Installed, Options, Plan
from agent_bridge.install.windows.firewall import (
    firewall_rule_commands,
    remove_rule_command,
)
from agent_bridge.install.windows.machine import quoted
from agent_bridge.install.windows.model import Paths, System
from agent_bridge.install.windows.processes import is_bridge
from agent_bridge.install.windows.tasks import (
    HERDR_TASK,
    TASK,
    Task,
    enabled,
    herdr_task_xml,
    task_xml,
)

# How long setup waits for the herdr task to start herdr's server: 40 looks, 0.5 s apart.
HERDR_LOOKS = 40


@dataclass
class WindowsService:
    system: System
    read: Read
    machine: str = "PC"
    runner: str = "scheduled task"
    name_fallback: str = "pc"
    # How often the task tries again, e.g. until the LAN address exists.
    retries: str = "every minute"
    host: str = ""
    port: int = 0
    # The port the bridge being replaced had, to stop it there.
    installed_port: int = 0
    # The task as it was, to put back when setup stops after stopping it.
    previous: str | None = None
    # abandon() ran: flow's refusal handler and setup()'s finally both call it.
    abandoned: bool = False
    # The task that starts herdr's server at logon, and the herdr it starts.
    herdr_service: bool = True
    herdr: str = ""
    # Lines for the end: what setup couldn't do.
    notes: list[str] = field(default_factory=list)

    @property
    def paths(self) -> Paths:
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

    def _herdr_xml(self) -> str:
        return herdr_task_xml(
            self.system.user(),
            self.system.service_command(),
            self.herdr,
            self.paths.log,
            self.paths.state,
        )

    def check(self, plan: Plan, options: Options) -> None:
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
        # Kept as the last setup left it unless passed: off only after --no-herdr-service.
        if options.herdr_service is not None:
            self.herdr_service = options.herdr_service
        else:
            self.herdr_service = not self.paths.no_herdr_task.exists()
        self.herdr = plan.values[f"{PREFIX}HERDR_BIN"]
        # Refused here, before anything changes, rather than when the tasks are registered.
        self._xml()
        if self.herdr_service:
            self._herdr_xml()
        if plan.login_hint:
            config = plan.values[f"{PREFIX}CLAUDE_CONFIG_DIR"]
            plan.login_hint = (
                "Log in to Claude once in the agents' config, or new agents can't start. In "
                f"PowerShell:\n  $env:CLAUDE_CONFIG_DIR = {quoted(config)}; claude"
            )
        self.host = plan.values[f"{PREFIX}HOST"]
        self.port = int(plan.values[f"{PREFIX}PORT"])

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

    def legacy(self) -> Installed | None:
        # setup.ps1 wrote the same env file.
        return None

    def install(self, plan: Plan) -> None:
        self._firewall()
        if self.herdr_service:
            self._herdr_task()
        else:
            self._no_herdr_task()

    def _herdr_task(self) -> None:
        """Registers the task that starts herdr's server at logon. Registering it runs it once,
        which starts the server unless one runs; a running one is never restarted."""
        print(
            f"\n==> The scheduled task {HERDR_TASK}, which starts herdr's server at every logon"
        )
        running = self.system.herdr_running(self.herdr)
        if not self.system.register(
            self._herdr_xml(), self.paths.herdr_task_file, HERDR_TASK
        ):
            raise Refused(f"schtasks couldn't register the task {HERDR_TASK}")
        with contextlib.suppress(OSError):
            self.paths.no_herdr_task.unlink(missing_ok=True)
        if running:
            print("herdr's server already runs; it is left as it is.")
            return
        print("Starting herdr's server")
        for _ in range(HERDR_LOOKS):
            self.system.sleep(0.5)
            if self.system.herdr_running(self.herdr):
                print("ok")
                return
        print(
            f"warning: herdr's server didn't start; see {self.paths.log}",
            file=sys.stderr,
        )
        self.notes.append(
            "herdr's server didn't start (see above), so agents can't start until you open herdr."
        )

    def _no_herdr_task(self) -> None:
        """Removes the herdr task, and remembers that, so the next setup doesn't add it back.
        herdr's server keeps running."""
        try:
            self.paths.state.mkdir(parents=True, exist_ok=True)
            self.paths.no_herdr_task.write_text(
                "setup --no-herdr-service\n", encoding="utf-8"
            )
        except OSError as error:
            raise Refused(
                f"can't write {self.paths.no_herdr_task} ({error.strerror})"
            ) from None
        if self.system.task(HERDR_TASK) is not None:
            print(
                f"\n==> Removing the scheduled task {HERDR_TASK} (herdr's server keeps running)"
            )
            self._delete_herdr_task()
        with contextlib.suppress(OSError):
            self.paths.herdr_task_file.unlink(missing_ok=True)

    def _delete_herdr_task(self) -> None:
        if self.system.schtasks("/Delete", "/TN", f"\\{HERDR_TASK}", "/F") != 0:
            print(
                f"warning: couldn't remove the scheduled task {HERDR_TASK}; remove it in Task Scheduler",
                file=sys.stderr,
            )
            self.notes.append(
                f"The scheduled task {HERDR_TASK} is still there (see above)."
            )

    def _firewall(self) -> None:
        print(f"\n==> Firewall rule for TCP {self.port}, on Private networks only")
        commands = []
        if self.system.firewall_rule() != (
            True,
            "Inbound",
            "Allow",
            "Private",
            "TCP",
            str(self.port),
        ):
            commands.append(firewall_rule_commands(self.port))
        network = self.system.network(self.host)
        if network is not None and network[1] == "Public":
            index, _, name = network
            print(
                f"Windows treats the network {self.host} is on ({name}) as Public, where the rule doesn't apply, "
                "so the gateway couldn't reach agent-bridge. On your own network, make it Private."
            )
            if (
                ask(self.read, f"Make {name} a Private network?", "n", "y/N")
                .lower()
                .startswith("y")
            ):
                commands.append(
                    f"Set-NetConnectionProfile -InterfaceIndex {index} -NetworkCategory Private"
                )
            else:
                self.notes.append(
                    f"The network {name} is Public, so the gateway can't reach agent-bridge until you "
                    "make it Private."
                )
        elif network is not None and network[1] != "Private":
            print(
                f"warning: the network {self.host} is on is {network[1]}; the rule applies only on Private "
                "networks",
                file=sys.stderr,
            )
        if not commands:
            print("The rule is already there.")
            return
        print("Windows asks for admin rights for this.")
        failed = self.system.elevated(commands)
        by_hand = [
            command
            for i, command in enumerate(commands)
            if failed == -1 or failed & (1 << i)
        ]
        if not by_hand:
            print("ok")
            return
        print(
            "warning: not done, so the gateway can't reach agent-bridge. In a PowerShell run as administrator:",
            file=sys.stderr,
        )
        for command in by_hand:
            print(f"  {command}", file=sys.stderr)
        self.notes.append(
            "The firewall step wasn't done (see above), so the gateway can't reach agent-bridge yet."
        )

    def start(self) -> None:
        print(f"\n==> Starting the scheduled task {TASK}")
        self._stop((self.port, self.installed_port))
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
        # What setup.ps1 used and the package's setup doesn't; only now, as the task it had,
        # which abandon() would put back, may run run.cmd.
        for path in self.paths.leftovers():
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
        shutil.rmtree(self.paths.check_folder(), ignore_errors=True)

    def _stop(self, ports: Iterable[int]) -> None:
        """Stops the task and the bridge it runs, and any agent-bridge still holding one of
        `ports`. The task is left disabled, or its every-minute repeat could start the old
        bridge again meanwhile; registering it enables it again."""
        known = {self.system.service_command(), self.system.command()}
        xml = self.system.task()
        if xml is not None:
            # Brought back by a setup that stops early only if it was on, or setup had turned it
            # off before (the marker is there): one you disabled stays off then. Marked first, so
            # a setup killed in between leaves the mark too.
            marked = False
            if Task.parse(xml).enabled and not self.paths.disabled_marker.exists():
                try:
                    self.paths.state.mkdir(parents=True, exist_ok=True)
                    self.paths.disabled_marker.write_text("setup\n", encoding="utf-8")
                    marked = True
                except OSError as error:
                    raise Refused(
                        f"can't write {self.paths.disabled_marker} ({error.strerror})"
                    ) from None
            if self.system.schtasks("/Change", "/TN", f"\\{TASK}", "/DISABLE") != 0:
                # Still enabled and running: nothing to put back.
                if marked:
                    with contextlib.suppress(OSError):
                        self.paths.disabled_marker.unlink()
                raise Refused(
                    f"schtasks couldn't disable the task {TASK}, which would start the old agent-bridge "
                    "again; nothing was stopped"
                )
            self.system.schtasks("/End", "/TN", f"\\{TASK}")
            # The one it ran, e.g. a checkout's, and the agent-bridge.exe beside it.
            if command := Task.parse(xml).command:
                known |= {command, str(Path(command).with_name("agent-bridge.exe"))}
        # Ending the task ends the agent-bridgew.exe it runs, which takes its python.exe along.
        # Not so for a bridge started by hand, or by setup.ps1's older task, which ran run.cmd
        # under cmd.exe, leaving everything below it running.
        run_file = str(self.paths.state / "run.cmd").lower()
        known_lower = [path.lower() for path in known]
        self.system.stop(
            [
                process.pid
                for process in self.system.processes()
                if (
                    (
                        process.name.lower() == "cmd.exe"
                        and run_file in process.command_line.lower()
                    )
                    or (
                        is_bridge(process.command_line, known)
                        and any(
                            path in process.command_line.lower() for path in known_lower
                        )
                    )
                )
            ]
        )
        for port in {port for port in ports if port}:
            # Even beside another program on the port, on another address.
            bridges = [
                listener.pid
                for listener in self.system.listeners(port)
                if is_bridge(listener.command_line)
            ]
            if bridges:
                print(
                    f"Stopping the agent-bridge on port {port} (PID {', '.join(map(str, bridges))})"
                )
                self.system.stop(bridges)
            for _ in range(20):
                if not any(
                    is_bridge(listener.command_line)
                    for listener in self.system.listeners(port)
                ):
                    break
                self.system.sleep(0.5)

    def done(self, url: str) -> list[str]:
        lines = [
            f"Done. agent-bridge listens on {url} and starts at every logon.",
            f"herdr's server starts at every logon too (the task {HERDR_TASK})."
            if self.herdr_service
            else "Open herdr after each logon: its server must run for agents to start.",
            f"If a check failed: see its log, {self.paths.log} (herdr failing means its server isn't running).",
        ]
        program = next(
            (
                listener.path
                for listener in self.system.listeners(self.port)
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
        self._stop((_installed_port(self.env_file),))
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
            self._delete_herdr_task()
            print(
                "herdr's server, if it runs, keeps running with its agents until you stop it (herdr server stop) "
                "or log off."
            )
        print("\n==> Removing the firewall rule")
        rule = self.system.firewall_rule()
        if rule is None:
            print("not there")
        else:
            if rule == ():
                print("Couldn't tell whether it is there; removing it if it is.")
            print("Windows asks for admin rights for this.")
            if self.system.elevated([remove_rule_command()]) == 0:
                print("removed")
            else:
                print(
                    f"warning: not removed. In a PowerShell run as administrator:\n  {remove_rule_command()}",
                    file=sys.stderr,
                )
        for path in (
            self.paths.log,
            self.paths.log.with_name(f"{self.paths.log.name}.1"),
            self.paths.task_file,
            self.paths.herdr_task_file,
            self.paths.no_herdr_task,
            self.paths.state / "task-before-setup.xml",
            self.paths.disabled_marker,
            *self.paths.leftovers(),
        ):
            self._remove(path)
        shutil.rmtree(self.paths.check_folder(), ignore_errors=True)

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
