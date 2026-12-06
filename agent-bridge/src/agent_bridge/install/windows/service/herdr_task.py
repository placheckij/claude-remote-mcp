"""The scheduled task that starts herdr's server at logon: registered and waited for, removed,
or kept off after --no-herdr-service."""

import contextlib
import sys

from agent_bridge.install.common import Refused
from agent_bridge.install.herdr_start import start_and_wait
from agent_bridge.install.windows.model import System, WindowsPaths
from agent_bridge.install.windows.tasks import HERDR_TASK, herdr_task_xml


def herdr_xml(system: System, paths: WindowsPaths, herdr: str) -> str:
    return herdr_task_xml(
        system.user(),
        system.service_command(),
        herdr,
        paths.log,
        paths.state,
    )


def register(system: System, paths: WindowsPaths, herdr: str) -> str | None:
    """Registers the task that starts herdr's server at logon. Registering it runs it once,
    which starts the server unless one runs; a running one is never restarted. Returns the
    line for the end when the server didn't start."""
    print(
        f"\n==> The scheduled task {HERDR_TASK}, which starts herdr's server at every logon"
    )
    running = system.herdr_running(herdr)
    if not system.register(
        herdr_xml(system, paths, herdr), paths.herdr_task_file, HERDR_TASK
    ):
        raise Refused(f"schtasks couldn't register the task {HERDR_TASK}")
    with contextlib.suppress(OSError):
        paths.no_herdr_task.unlink(missing_ok=True)
    return start_and_wait(system, herdr, running, paths.log)


def remove(system: System) -> str | None:
    """Deletes the task; returns the line for the end when it couldn't."""
    if system.schtasks("/Delete", "/TN", f"\\{HERDR_TASK}", "/F") != 0:
        print(
            f"warning: couldn't remove the scheduled task {HERDR_TASK}; remove it in Task Scheduler",
            file=sys.stderr,
        )
        return f"The scheduled task {HERDR_TASK} is still there (see above)."
    return None


def keep_off(system: System, paths: WindowsPaths) -> list[str]:
    """Removes the task, and remembers that, so the next setup doesn't add it back. herdr's
    server keeps running. Returns the lines for the end."""
    notes = []
    try:
        paths.state.mkdir(parents=True, exist_ok=True)
        paths.no_herdr_task.write_text("setup --no-herdr-service\n", encoding="utf-8")
    except OSError as error:
        raise Refused(f"can't write {paths.no_herdr_task} ({error.strerror})") from None
    if system.task(HERDR_TASK) is not None:
        print(
            f"\n==> Removing the scheduled task {HERDR_TASK} (herdr's server keeps running)"
        )
        if note := remove(system):
            notes.append(note)
    with contextlib.suppress(OSError):
        paths.herdr_task_file.unlink(missing_ok=True)
    return notes
