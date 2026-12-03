"""setup, uninstall, and the upgrade's stop and relays: what the CLI and the upgrade
call, each refused when run as another account than the desktop's."""

import os
import sys
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path, PureWindowsPath

from dotenv import dotenv_values

from agent_bridge.context import RELAY
from agent_bridge.install import flow
from agent_bridge.install.common import PREFIX, Read, Refused
from agent_bridge.install.flow import Options
from agent_bridge.install.windows.model import Listener, Paths, System
from agent_bridge.install.windows.service import WindowsService
from agent_bridge.install.windows.tasks import TASK, Task


def setup(options: Options, system: System, read: Read) -> int:
    # Before any question.
    if (refusal := _other_account(system)) is not None:
        print(f"error: {refusal}", file=sys.stderr)
        return flow.FAILED
    service = WindowsService(system, read)
    code = flow.FAILED
    try:
        code = flow.setup(
            _setup_ps1_answers(options, system.paths), system, service, read
        )
    finally:
        # However it stopped (a refusal, Ctrl+C), and also before it stopped anything, after
        # an earlier setup was killed with the task disabled.
        if code != flow.OK:
            service.abandon()
    return code


def uninstall(system: System) -> int:
    if (refusal := _other_account(system)) is not None:
        print(f"error: {refusal}", file=sys.stderr)
        return flow.FAILED
    return flow.uninstall(system, WindowsService(system, lambda: None))


def stop_for_upgrade(
    system: System, environment: Path | None, programs: Iterable[str]
) -> None:
    """For `agent-bridge upgrade`: stops the task and the bridge it runs, as setup does, leaving
    the task disabled for the setup that follows to bring back. Refused, with the task put back,
    while anything else still runs from the install (e.g. an agent-bridge check in another
    terminal): uv wouldn't be able to replace its files, and would leave the package half removed."""
    if (refusal := _other_account(system)) is not None:
        raise Refused(refusal)
    service = WindowsService(system, lambda: None)
    service.prepare()
    if service.previous is not None:
        print(f"\n==> Stopping the scheduled task {TASK}")
    service._stop((service.installed_port,))
    # Resolved once, so a junction or an 8.3 short name in `uv tool dir` still matches.
    resolved = (
        None if environment is None else os.path.normcase(os.path.realpath(environment))
    )
    programs = [os.path.normcase(os.path.realpath(program)) for program in programs]
    held = [
        process
        for process in system.processes()
        if _runs_from(process, resolved, programs)
    ]
    if held:
        service.abandon()
        # Told from the task itself: abandon() leaves it off when the user had disabled it, when none
        # is registered, or when registering it fails, and a bridge started by hand was stopped anyway.
        xml = system.task()
        again = xml is not None and Task.parse(xml).enabled
        running = ", ".join(f"{process.name} (PID {process.pid})" for process in held)
        raise Refused(
            f"{running} still {'run' if len(held) > 1 else 'runs'} from the installed agent-bridge, so uv "
            "wouldn't be able to replace its files. Close them, then run the upgrade again; "
            + (
                "agent-bridge was started again meanwhile"
                if again
                else "agent-bridge is stopped meanwhile: start it again with agent-bridge setup"
            )
        )


def relays(
    system: System, environment: Path | None, programs: Iterable[str]
) -> list[str]:
    """The status line relays running from the install, "name (PID n)" each: the relay's own
    program, and the Python it runs in."""
    resolved = (
        None if environment is None else os.path.normcase(os.path.realpath(environment))
    )
    programs = [os.path.normcase(os.path.realpath(program)) for program in programs]
    return [
        f"{process.name} (PID {process.pid})"
        for process in system.processes()
        if _runs_from(process, resolved, programs)
        and (
            PureWindowsPath(process.path).stem.lower() == RELAY
            or RELAY in process.command_line.lower()
        )
    ]


def _runs_from(
    process: Listener, environment: str | None, programs: Iterable[str]
) -> bool:
    """Whether `process` is one of `programs` or runs from `environment`, both resolved and
    normcased by the caller."""
    if not process.path:
        return False
    path = os.path.normcase(os.path.realpath(process.path))
    if environment is not None and path.startswith(environment + os.sep):
        return True
    return path in programs


def _setup_ps1_answers(options: Options, paths: Paths) -> Options:
    """setup.ps1 set up folder trust only when it was passed, and asked nothing about it: on a
    host it set up, a folder-trust setting its env file doesn't have was answered none. Not the
    trust root when a config folder is passed now: that is folder trust set up on this run."""
    if not paths.env_file.exists() or not _from_setup_ps1(paths):
        return options
    try:
        keys = {key.upper() for key in dotenv_values(paths.env_file)}
    except OSError:
        return options
    claude_config_dir, trust_root = options.claude_config_dir, options.trust_root
    if claude_config_dir is None and f"{PREFIX}CLAUDE_CONFIG_DIR" not in keys:
        claude_config_dir = ""
    if (
        trust_root is None
        and options.claude_config_dir is None
        and f"{PREFIX}TRUST_ROOT" not in keys
    ):
        trust_root = ""
    return replace(options, claude_config_dir=claude_config_dir, trust_root=trust_root)


def _from_setup_ps1(paths: Paths) -> bool:
    """Whether setup.ps1 wrote the env file: its first line says so, or its files are there."""
    try:
        with paths.env_file.open(encoding="utf-8", errors="replace") as file:
            first = file.readline()
    except OSError:
        first = ""
    return r"deploy\windows\setup.ps1" in first or any(
        path.exists() for path in paths.leftovers()
    )


def _other_account(system: System) -> str | None:
    """Why setup refuses to run as another account than the one whose desktop this is, e.g. an
    administrator's typed in at a UAC prompt: the task and the settings would be that
    account's, away from herdr."""
    owner, me = system.desktop_owner(), system.me()
    if owner is None or owner.lower() == me.lower():
        return None
    return (
        f"run this as {owner}, whose desktop this is, not as {me}: agent-bridge must run next to your herdr "
        "server. Open PowerShell normally; setup asks for admin rights only for the firewall rule."
    )
