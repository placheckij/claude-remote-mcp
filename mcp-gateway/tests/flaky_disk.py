"""A Disk that records its steps and fails the ones a test names."""

import contextlib
import errno
from collections.abc import Iterator
from pathlib import Path

from mcp_gateway.infra.json_state import Disk

FULL = OSError(errno.ENOSPC, "No space left on device")
READ_ONLY = OSError(errno.EROFS, "Read-only file system")
IO_ERROR = OSError(errno.EIO, "Input/output error")


class FlakyDisk(Disk):
    def __init__(self) -> None:
        self.steps: list[str] = []
        self._failing: dict[str, BaseException] = {}

    @contextlib.contextmanager
    def failing(self, **steps: BaseException) -> Iterator[None]:
        """Each named step (sync_file, rename, sync_folder, delete) raises its error."""
        self._failing.update(steps)
        try:
            yield
        finally:
            for name in steps:
                del self._failing[name]

    def _step(self, name: str) -> None:
        self.steps.append(name)
        error = self._failing.get(name)
        if error is not None:
            raise type(error)(*error.args)

    def sync_file(self, fd: int) -> None:
        self._step("sync_file")
        super().sync_file(fd)

    def rename(self, source: Path, target: Path) -> None:
        self._step("rename")
        super().rename(source, target)

    def sync_folder(self, folder: Path) -> None:
        self._step("sync_folder")
        super().sync_folder(folder)

    def delete(self, path: Path) -> None:
        self._step("delete")
        super().delete(path)
