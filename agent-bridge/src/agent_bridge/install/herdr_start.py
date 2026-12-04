"""The wait for herdr's server after setup loads the launch agent (macOS) or registers the task
(Windows) that starts it, shared by both."""

import sys
from pathlib import Path
from typing import Protocol

# How long setup waits for herdr's server to start: 40 looks, 0.5 s apart.
HERDR_LOOKS = 40


class HerdrHost(Protocol):
    def sleep(self, seconds: float) -> None: ...
    def herdr_running(self, herdr: str) -> bool: ...


def start_and_wait(host: HerdrHost, herdr: str, running: bool, log: Path) -> str | None:
    """Leaves a server that was `running` before as it is; else waits for the one just started,
    warning, with `log` named, when it doesn't answer. Returns the line for the end then, else
    None."""
    if running:
        print("herdr's server already runs; it is left as it is.")
        return None
    print("Starting herdr's server")
    for _ in range(HERDR_LOOKS):
        host.sleep(0.5)
        if host.herdr_running(herdr):
            print("ok")
            return None
    print(f"warning: herdr's server didn't start; see {log}", file=sys.stderr)
    return "herdr's server didn't start (see above), so agents can't start until you open herdr."
