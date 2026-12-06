"""The state folder's lock, which keeps a second mcp-gateway process off the same state
(see the identity package's docstring), and the advice for a folder it can't use. The
composition root (app.py) takes it before reading any state file."""

import errno
import os
import sys
from pathlib import Path

from mcp_gateway.infra.settings import StartupError

if sys.platform != "win32":  # Windows: no lock, one process is up to whoever runs it.
    import fcntl

# Beside oauth.json, which never takes a lock file of its own.
STATE_DIR_LOCK = "oauth.lock"


class StateDirLock:
    """Locks the state folder for this process, or fails if another one has.

    A POSIX lock is per process, so a restart within one process (as in the tests) can
    take it again, and the system drops it when the process ends, however it ends.
    """

    def __init__(self, state_dir: Path):
        self._fd = _lock(state_dir)

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


def _lock(state_dir: Path) -> int | None:
    path = state_dir / STATE_DIR_LOCK
    try:
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if sys.platform == "win32":
            return None
        lock = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as error:
        hint = advice(
            error, otherwise=" MCP_GATEWAY_STATE_DIR must be a writable folder."
        )
        raise StartupError(f"Can't open {path} ({error.strerror}).{hint}") from None
    try:
        fcntl.lockf(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        os.close(lock)
        if error.errno not in (errno.EACCES, errno.EAGAIN):
            raise StartupError(f"Can't lock {path} ({error.strerror}).") from None
        raise StartupError(
            f"Another mcp-gateway process is using {state_dir}. Run one process only (no "
            "uvicorn --workers): each keeps sign-ins, tokens and wrong-passphrase counts in "
            "its memory."
        ) from None
    return lock


def advice(error: OSError, otherwise: str = "") -> str:
    """What to fix for a state file the gateway can't open, or `otherwise`."""
    # E.g. a file left owned by root after starting the gateway by hand as root.
    if error.errno in (errno.EACCES, errno.EPERM):
        return " The folder and its files must belong to the user mcp-gateway runs as."
    return otherwise
