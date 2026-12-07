"""A lock held by a file beside the one it guards."""

import os
import sys
import time
from pathlib import Path
from types import TracebackType

if sys.platform == "win32":
    import msvcrt

    def _try_lock(fd: int) -> bool:
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except PermissionError:
            return False
        return True

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


class FileLock:
    """Holds an OS lock on `<path>.oslock`, so processes don't write `path` over each other. The
    OS lets go of it when its holder's process ends, so a live holder is never taken over and
    a dead one never blocks. The file stays after release (removing it races a waiter that
    has it open). `wait_s` is how long to wait for a held lock before raising TimeoutError.

    Until #313, `<path>.lock` is also taken the previous version's way, so a process still
    running that version stays locked out."""

    def __init__(
        self,
        path: Path,
        *,
        wait_s: float = 10,
        retry_s: float = 0.1,
        stale_s: float = 30,
    ) -> None:
        self.lock = path.with_name(f"{path.name}.oslock")
        self.old_lock = path.with_name(f"{path.name}.lock")
        self.wait_s = wait_s
        self.retry_s = retry_s
        self.stale_s = stale_s
        self._fd: int | None = None

    def __enter__(self) -> None:
        if self._fd is not None:
            raise RuntimeError(f"{self.lock} is already held by this FileLock.")
        self.lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        deadline = time.monotonic() + self.wait_s
        fd = os.open(self.lock, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            while not _try_lock(fd):
                self._wait(self.lock, deadline)
            try:
                self._take_old_lock(deadline)
            except BaseException:
                _unlock(fd)
                raise
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd

    def _take_old_lock(self, deadline: float) -> None:
        """The previous version's lock: the file's existence, taken over once older than
        `stale_s`. Only a process of that version, or one that died holding it, holds it now."""
        while True:
            try:
                os.close(
                    os.open(self.old_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                )
                return
            except FileExistsError:
                pass
            try:
                if time.time() - self.old_lock.stat().st_mtime > self.stale_s:
                    self.old_lock.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            self._wait(self.old_lock, deadline)

    def _wait(self, lock: Path, deadline: float) -> None:
        if time.monotonic() >= deadline:
            raise TimeoutError(f"{lock} is held by another process.")
        time.sleep(self.retry_s)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            self.old_lock.unlink(missing_ok=True)
        finally:
            try:
                _unlock(fd)
            finally:
                os.close(fd)
