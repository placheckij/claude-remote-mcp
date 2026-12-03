"""The state folder's lock, which keeps a second mcp-gateway process off the same state
(see the package's docstring), and the advice for a folder it can't use."""

import errno
import os
import sys
from pathlib import Path

from mcp_gateway.config import StartupError

if sys.platform != "win32":  # Windows: no lock, one process is up to whoever runs it.
    import fcntl


def _lock_state_dir(state_dir: Path) -> int | None:
    """Locks the state folder for this process, or fails if another one has (see the package's
    docstring).

    A POSIX lock is per process, so a restart within one process (as in the tests) can
    take it again, and the system drops it when the process ends, however it ends.
    """
    path = state_dir / "oauth.lock"
    try:
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if sys.platform == "win32":
            return None
        lock = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as error:
        advice = _advice(
            error, otherwise=" MCP_GATEWAY_STATE_DIR must be a writable folder."
        )
        raise StartupError(f"Can't open {path} ({error.strerror}).{advice}") from None
    try:
        fcntl.lockf(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        os.close(lock)
        if error.errno not in (errno.EACCES, errno.EAGAIN):
            raise StartupError(f"Can't lock {path} ({error.strerror}).") from None
        raise StartupError(
            f"Another mcp-gateway process is using {state_dir}. Run one process only (no "
            "uvicorn --workers): each reads oauth.json only at startup and keeps sign-ins and "
            "wrong-passphrase counts in its memory."
        ) from None
    return lock


def _advice(error: OSError, otherwise: str = "") -> str:
    # E.g. a file left owned by root after starting the gateway by hand as root.
    if error.errno in (errno.EACCES, errno.EPERM):
        return " The folder and its files must belong to the user mcp-gateway runs as."
    return otherwise
