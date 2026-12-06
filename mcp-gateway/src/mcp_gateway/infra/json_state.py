"""One JSON state file, which the gateway and `mcp-gateway …` (cli/) may both change: read
and checked against its pydantic model, written whole beside the old one and renamed over
it, changed under its lock file (`<name>.lock` beside it), and stamped so a change by
another process shows. A write or delete is synced, file and folder, so a power cut can't
undo it. What a missing or invalid file means is up to its owner."""

import contextlib
import json
import logging
import os
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Generic, NamedTuple, TypeVar

from pydantic import BaseModel, ValidationError
from pydantic_core import ErrorDetails

from mcp_gateway.infra.state_lock import STATE_DIR_LOCK

if sys.platform != "win32":  # Windows: no lock, as for the state folder's.
    import fcntl

log = logging.getLogger(__name__)

Model = TypeVar("Model", bound=BaseModel)

# Nothing here follows a link put in place of the lock or the file.
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class Stamp(NamedTuple):
    """What changes whenever the file is written: a write replaces it, so even within one
    tick of a coarse clock its inode does."""

    mtime_ns: int
    size: int
    ino: int


def dotted(loc: tuple[int | str, ...]) -> str:
    """A field's place in the file, like `bridges.0.url`."""
    return ".".join(str(part) for part in loc) or "file"


class InvalidState(Exception):
    """The file doesn't hold a valid state. The problems leave out the file's values: a
    record may hold a token."""

    def __init__(self, problems: list[ErrorDetails]):
        self.problems = problems
        super().__init__(self.describe())

    def describe(self, where: Callable[[tuple[int | str, ...]], str] = dotted) -> str:
        """The problems in one line, each at its place as `where` names it."""
        return "; ".join(
            f"{where(item['loc'])}: {item['msg']}" for item in self.problems
        )


class Disk:
    """The steps that put a change to a state file on disk; tests fail them here."""

    def sync_file(self, fd: int) -> None:
        os.fsync(fd)

    def rename(self, source: Path, target: Path) -> None:
        os.replace(source, target)

    def sync_folder(self, folder: Path) -> None:
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def delete(self, path: Path) -> None:
        path.unlink(missing_ok=True)


class JsonState(Generic[Model]):
    def __init__(
        self,
        path: Path,
        model: type[Model],
        indent: int | None = 2,
        *,
        locked: bool,
        disk: Disk | None = None,
    ):
        """`locked`: changed under `<name>.lock` beside `path`; False for a file that only
        one process ever changes."""
        self.path = path
        self.model = model
        # None: all on one line.
        self.indent = indent
        # Until #313: also the previous version's lock (bridges.lock for bridges.json), so
        # a process still running it is kept out. Taken in this order, after the new one.
        lock_paths = (path.with_name(f"{path.name}.lock"), path.with_suffix(".lock"))
        if locked and lock_paths[1].name == STATE_DIR_LOCK:
            raise ValueError(
                f"{lock_paths[1]} is the state folder's lock (StateDirLock)"
            )
        # Without a suffix both are one file, which must be taken only once.
        self.lock_paths = tuple(dict.fromkeys(lock_paths)) if locked else ()
        self.disk = disk or Disk()

    def locked(self) -> AbstractContextManager[None]:
        """Holds the lock files, for a change that reads the file and writes it back."""
        if not self.lock_paths:
            raise RuntimeError(f"{self.path} has no lock file")
        return _locked(self.lock_paths)

    def read(self) -> Model | None:
        """The file's state, or None if there is no file. Raises InvalidState, or OSError
        if it can't be read."""
        try:
            with os.fdopen(os.open(self.path, os.O_RDONLY | NOFOLLOW), "rb") as file:
                data = file.read()
        except FileNotFoundError:
            return None
        try:
            return self.model.model_validate_json(data)
        except ValidationError as error:
            raise InvalidState(
                error.errors(include_input=False, include_url=False)
            ) from None

    def write(self, state: Model) -> OSError | None:
        """Writes the file whole beside the old one and renames it over it, so a crash never
        leaves half a file. Raises OSError if the file isn't in place; returns the error if
        it is but its folder couldn't be synced, so a power cut could still undo it."""
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # A leftover temporary file is removed first, so its old mode can't stay.
        temporary = self.path.with_name(f"{self.path.name}.tmp")
        temporary.unlink(missing_ok=True)
        try:
            with os.fdopen(
                os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
            ) as file:
                json.dump(state.model_dump(mode="json"), file, indent=self.indent)
                file.flush()
                self.disk.sync_file(file.fileno())
            self.disk.rename(temporary, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                temporary.unlink()
            raise
        return self._unsynced("Saved")

    def delete(self) -> OSError | None:
        """Deletes the file, if there is one. Raises OSError if it is still there; returns
        the error if its folder couldn't be synced, so a power cut could bring it back."""
        self.disk.delete(self.path)
        return self._unsynced("Deleted")

    def sync_folder(self) -> OSError | None:
        """Makes the last rename or delete in the file's folder survive a power cut; returns
        the error if it couldn't."""
        if os.name != "posix":
            return None
        try:
            self.disk.sync_folder(self.path.parent)
        except OSError as error:
            return error
        return None

    def stamp(self) -> Stamp | None:
        """The file's stamp, or None if there is no file. Raises OSError if it can't be
        looked at."""
        try:
            status = self.path.stat()
        except FileNotFoundError:
            return None
        return Stamp(status.st_mtime_ns, status.st_size, status.st_ino)

    def _unsynced(self, done: str) -> OSError | None:
        error = self.sync_folder()
        if error is not None:
            log.warning(
                "%s %s but couldn't sync its folder (%s): a power cut could undo it.",
                done,
                self.path,
                error,
            )
        return error


@contextlib.contextmanager
def _locked(lock_paths: tuple[Path, ...]) -> Iterator[None]:
    with contextlib.ExitStack() as held:
        for lock_path in lock_paths:
            held.enter_context(_lock(lock_path))
        yield


@contextlib.contextmanager
def _lock(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(lock_path, os.O_RDWR | os.O_CREAT | NOFOLLOW, 0o600)
    try:
        if sys.platform != "win32":
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield
    finally:
        os.close(lock)
