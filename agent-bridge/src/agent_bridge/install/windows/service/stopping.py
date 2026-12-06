"""Stopping agent-bridge's task and the bridges it ran, as setup, uninstall and the upgrade do."""

import contextlib
from collections.abc import Iterable
from pathlib import Path

from agent_bridge.install.common import Refused
from agent_bridge.install.windows.bridge_process import is_bridge
from agent_bridge.install.windows.model import System, WindowsPaths
from agent_bridge.install.windows.tasks import TASK, Task


def stop(system: System, paths: WindowsPaths, ports: Iterable[int]) -> None:
    """Stops the task and the bridge it runs, and any agent-bridge still holding one of
    `ports`. The task is left disabled, or its every-minute repeat could start the old
    bridge again meanwhile; registering it enables it again."""
    known = {system.service_command(), system.command()}
    xml = system.task()
    if xml is not None:
        # Brought back by a setup that stops early only if it was on, or setup had turned it
        # off before (the marker is there): one you disabled stays off then. Marked first, so
        # a setup killed in between leaves the mark too.
        marked = False
        if Task.parse(xml).enabled and not paths.disabled_marker.exists():
            try:
                paths.state.mkdir(parents=True, exist_ok=True)
                paths.disabled_marker.write_text("setup\n", encoding="utf-8")
                marked = True
            except OSError as error:
                raise Refused(
                    f"can't write {paths.disabled_marker} ({error.strerror})"
                ) from None
        if system.schtasks("/Change", "/TN", f"\\{TASK}", "/DISABLE") != 0:
            # Still enabled and running: nothing to put back.
            if marked:
                with contextlib.suppress(OSError):
                    paths.disabled_marker.unlink()
            raise Refused(
                f"schtasks couldn't disable the task {TASK}, which would start the old agent-bridge "
                "again; nothing was stopped"
            )
        system.schtasks("/End", "/TN", f"\\{TASK}")
        # The one it ran, e.g. a checkout's, and the agent-bridge.exe beside it.
        if command := Task.parse(xml).command:
            known |= {command, str(Path(command).with_name("agent-bridge.exe"))}
    # Ending the task ends the agent-bridgew.exe it runs, which takes its python.exe along.
    # Not so for a bridge started by hand.
    known_lower = [path.lower() for path in known]
    system.stop(
        [
            process.pid
            for process in system.processes()
            if is_bridge(process.command_line, known)
            and any(path in process.command_line.lower() for path in known_lower)
        ]
    )
    for port in {port for port in ports if port}:
        # Even beside another program on the port, on another address.
        bridges = [
            listener.pid
            for listener in system.listeners(port)
            if is_bridge(listener.command_line)
        ]
        if bridges:
            print(
                f"Stopping the agent-bridge on port {port} (PID {', '.join(map(str, bridges))})"
            )
            system.stop(bridges)
        for _ in range(20):
            if not any(
                is_bridge(listener.command_line) for listener in system.listeners(port)
            ):
                break
            system.sleep(0.5)
