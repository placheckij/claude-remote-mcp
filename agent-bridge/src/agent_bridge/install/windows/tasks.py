"""The scheduled tasks: their XML, the commands they run, and reading one back."""

import importlib.resources
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree  # the user's own task, as schtasks exports it
from xml.sax.saxutils import escape

from agent_bridge.install.common import Refused

TASK = "agent-bridge"


# Starts herdr's server at logon; never stops it.
HERDR_TASK = "agent-bridge-herdr"


# The task's command and its arguments: Task Scheduler expands %...% in both, quoted or not.
NO_EXPANSION = "%"


def task_xml(user: str, command: str, log: Path, folder: Path) -> str:
    """The scheduled task: at logon, as `user` (a SID), runs `command` (agent-bridgew.exe) to
    serve and append to `log`, with nothing in between, so ending the task ends it."""
    for path in (command, str(log)):
        if NO_EXPANSION in path:
            raise Refused(f"agent-bridge can't run from a path with % in it: {path}")
    return _filled(
        "agent-bridge.task.xml", user, command, f'serve --log-file "{log}"', folder
    )


def herdr_task_xml(user: str, command: str, herdr: str, log: Path, folder: Path) -> str:
    """The task that starts herdr's server: at logon, as `user`, runs `command`
    (agent-bridgew.exe) start-herdr for `herdr`, which appends to `log`."""
    for path in (command, herdr, str(log)):
        if NO_EXPANSION in path:
            raise Refused(
                f"the task {HERDR_TASK} can't run a path with % in it: {path}"
            )
    return _filled(
        "agent-bridge-herdr.task.xml",
        user,
        command,
        f'start-herdr --herdr-bin "{herdr}" --log-file "{log}"',
        folder,
    )


def _filled(
    template: str, user: str, command: str, arguments: str, folder: Path
) -> str:
    fields = {
        "{{USER}}": user,
        "{{COMMAND}}": command,
        "{{ARGUMENTS}}": arguments,
        "{{WORKING_DIRECTORY}}": str(folder),
    }
    xml = (
        importlib.resources.files(__package__)
        .joinpath(template)
        .read_text(encoding="utf-8")
    )
    for placeholder, value in fields.items():
        xml = xml.replace(placeholder, escape(value, {'"': "&quot;"}))
    return xml


def service_command(invoked: str) -> str:
    """The windowless agent-bridgew.exe beside the agent-bridge that was run. uv's shim passes
    its own path without .exe; it is in uv tool's bin folder (~/.local/bin), which upgrades
    keep."""
    if os.sep not in invoked and "/" not in invoked:
        found = shutil.which(invoked)
        if found is None:
            raise Refused(f"can't find {invoked} on the PATH")
        invoked = found
    return str(Path(os.path.abspath(invoked)).with_name("agent-bridgew.exe"))


def bridge_command(invoked: str) -> str:
    """The agent-bridge that was run, as a path with its .exe."""
    if os.sep not in invoked and "/" not in invoked:
        invoked = shutil.which(invoked) or invoked
    path = Path(os.path.abspath(invoked))
    if not path.suffix and path.with_suffix(".exe").is_file():
        path = path.with_suffix(".exe")
    return str(path)


@dataclass(frozen=True)
class Task:
    """What setup reads from an installed task's XML."""

    command: str
    enabled: bool

    @classmethod
    def parse(cls, xml: str) -> "Task":
        try:
            root = ElementTree.fromstring(xml)
        except ElementTree.ParseError:
            return cls("", True)
        command = root.find("t:Actions/t:Exec/t:Command", _NS)
        # The task's own, not a trigger's; left out, it is enabled.
        enabled = root.find("t:Settings/t:Enabled", _NS)
        return cls(
            (command.text or "").strip().strip('"') if command is not None else "",
            enabled is None or (enabled.text or "").strip().lower() != "false",
        )


_NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


def enabled(xml: str) -> str:
    """The task with its Settings' Enabled true, so registering it starts it: a task setup puts
    back after an earlier setup was killed with it disabled."""
    if Task.parse(xml).enabled:
        return xml
    ElementTree.register_namespace("", _NS["t"])
    root = ElementTree.fromstring(xml)
    setting = root.find("t:Settings/t:Enabled", _NS)
    if setting is None:  # Left out, it is enabled: returned above.
        return xml
    setting.text = "true"
    return '<?xml version="1.0" encoding="UTF-16"?>\n' + ElementTree.tostring(
        root, encoding="unicode"
    )
