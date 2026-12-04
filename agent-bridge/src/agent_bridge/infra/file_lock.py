"""A lock held by a file beside the one it guards."""

import os
import time
from pathlib import Path
from types import TracebackType


class FileLock:
    """Holds `<path>.lock`, so processes don't write `path` over each other. A lock older than
    `stale_s` was left by a process that died and is taken over; `wait_s` is how long to wait
    for a fresh one before raising TimeoutError."""

    def __init__(
        self,
        path: Path,
        *,
        wait_s: float = 10,
        retry_s: float = 0.1,
        stale_s: float = 30,
    ) -> None:
        self.lock = path.with_name(f"{path.name}.lock")
        self.wait_s = wait_s
        self.retry_s = retry_s
        self.stale_s = stale_s

    def __enter__(self) -> None:
        self.lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        deadline = time.monotonic() + self.wait_s
        while True:
            try:
                os.close(
                    os.open(self.lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                )
                return
            except FileExistsError:
                pass
            try:
                if time.time() - self.lock.stat().st_mtime > self.stale_s:
                    self.lock.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            if time.monotonic() >= deadline:
                raise TimeoutError(f"{self.lock} is held by another process.")
            time.sleep(self.retry_s)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.lock.unlink(missing_ok=True)
