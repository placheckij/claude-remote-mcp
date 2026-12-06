"""Another process with a gateway on a state folder, to check the state folder's lock from
outside: a POSIX lock is per process, so this process can always take it again."""

import select
import subprocess
import sys
from pathlib import Path

HOLD_STATE = """
import sys
from pathlib import Path
from mcp_gateway.app import create_app
from mcp_gateway.infra.settings import Settings
create_app(Settings(oauth_passphrase="p" * 16, state_dir=Path(sys.argv[1]),
                    public_host="host"), check_hosts=False)
print("started", flush=True)
sys.stdin.read()
"""


def hold_state(state_dir: Path) -> subprocess.Popen:
    """Another process with a gateway on `state_dir`; it ends when its stdin closes."""
    return subprocess.Popen(
        [sys.executable, "-c", HOLD_STATE, str(state_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def started(holder: subprocess.Popen) -> bool:
    """Whether the other process got the state, waiting at most 30 s rather than forever."""
    ready, _, _ = select.select([holder.stdout], [], [], 30)
    return bool(ready) and holder.stdout.readline() == "started\n"


def end(holder: subprocess.Popen) -> None:
    try:
        holder.communicate("", timeout=30)
    except subprocess.TimeoutExpired:
        holder.kill()
        holder.communicate()


def assert_state_is_free(state_dir: Path) -> None:
    holder = hold_state(state_dir)
    try:
        assert started(holder)
    finally:
        end(holder)
