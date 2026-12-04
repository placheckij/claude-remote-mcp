"""herdr's server: starting it, and reading whether it runs."""

import json
import subprocess

from agent_bridge.infra.platform import BREAKAWAY_FROM_JOB, NO_WINDOW, Os, current


def spawn_server(binary: str, cwd: str) -> None:
    """Starts `herdr server` in the background and leaves it running: in a new session on
    POSIX; on Windows with a console no one sees, which the shells herdr runs share, and out
    of the job of whatever started this (uv's launcher, a scheduled task), so it outlives it.
    herdr refuses to start a second server, so a race costs nothing."""

    def start(*, creationflags: int = 0, start_new_session: bool = False) -> None:
        subprocess.Popen(
            [binary, "server"],
            cwd=cwd,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            start_new_session=start_new_session,
        )

    if current() is not Os.WINDOWS:
        start(start_new_session=True)
        return
    # No CREATE_NEW_PROCESS_GROUP: it turns off Ctrl+C for the server and, inherited, for
    # what runs in its panes. Its own console already keeps the starter's Ctrl+C from it.
    try:
        start(creationflags=NO_WINDOW | BREAKAWAY_FROM_JOB)
    except PermissionError:
        # A job that doesn't allow breakaway: then it starts in the job.
        start(creationflags=NO_WINDOW)


def server_running(stdout: str | bytes) -> bool:
    """Whether `herdr status server --json` printed `stdout` for a running server: an object
    whose `running` is truthy. Anything else, output that isn't JSON included, is not. Setup's
    rule, kept apart from ServerStatus, which refuses an answer with a field of another type."""
    try:
        status = json.loads(stdout)
    except ValueError:
        return False
    return isinstance(status, dict) and bool(status.get("running"))
