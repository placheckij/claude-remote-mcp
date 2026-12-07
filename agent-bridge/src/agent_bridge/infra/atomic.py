"""Writing a file so a crash or a reader never sees half of it: beside it, then renamed over it.
Standard library only (the context relay imports it)."""

import contextlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class WritePolicy:
    """How a file is made. The defaults are for a file only the user may read."""

    # The file's mode; with `keep_mode`, only for a file that isn't there yet.
    mode: int = 0o600
    # Sets the mode on the temporary file before the rename (otherwise it has the mode it was
    # created with: `mode` for a `<name>.tmp`, 0600 for a unique one).
    chmod: bool = False
    # The mode an existing file has stays.
    keep_mode: bool = False
    # Made with this mode when missing; None for the default mode.
    folder_mode: int | None = 0o700
    # Set on the folder after it exists, even when it did already.
    folder_chmod: int | None = None
    # The temporary file has a name of its own (`<name>.<random>.tmp`) instead of `<name>.tmp`,
    # which a leftover can't get in the way of.
    unique_temp: bool = False
    fsync: bool = False


PRIVATE = WritePolicy(fsync=True)
# Claude Code's settings.json and .claude.json: other processes write them too; they keep the
# mode they have.
CLAUDE_SETTINGS = WritePolicy(chmod=True, keep_mode=True, unique_temp=True)
HERDR_CONFIG = WritePolicy(mode=0o644, chmod=True, keep_mode=True, folder_mode=None)
# The context relay's files: written on every status line render.
RELAY = WritePolicy(folder_mode=None, unique_temp=True)


def install_file(mode: int, folder_mode: int | None) -> WritePolicy:
    """A file setup installs: made with `mode`, in a folder set to `folder_mode` if given."""
    return WritePolicy(mode=mode, folder_mode=None, folder_chmod=folder_mode)


def write_atomic(path: Path, data: bytes, policy: WritePolicy = PRIVATE) -> None:
    """Writes `data` to `path` as `policy` says. Raises OSError, with no temporary file left."""
    if policy.folder_mode is None:
        path.parent.mkdir(parents=True, exist_ok=True)
    else:
        path.parent.mkdir(mode=policy.folder_mode, parents=True, exist_ok=True)
    if policy.folder_chmod is not None:
        path.parent.chmod(policy.folder_chmod)
    fd, temporary = _create_temporary(path, policy)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            if policy.fsync:
                file.flush()
                os.fsync(file.fileno())
        if policy.chmod:
            os.chmod(temporary, _final_mode(path, policy))
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise


def _create_temporary(path: Path, policy: WritePolicy) -> tuple[int, Path]:
    if policy.unique_temp:
        fd, name = tempfile.mkstemp(
            dir=path.parent, prefix=f"{path.name}.", suffix=".tmp"
        )
        return fd, Path(name)
    temporary = path.with_name(f"{path.name}.tmp")
    # A leftover is removed first so its old mode can't stay. With a chmod to follow, the
    # file starts private.
    temporary.unlink(missing_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    return os.open(temporary, flags, 0o600 if policy.chmod else policy.mode), temporary


def _final_mode(path: Path, policy: WritePolicy) -> int:
    if policy.keep_mode:
        with contextlib.suppress(FileNotFoundError):
            return path.stat().st_mode & 0o777
    return policy.mode


def native_newlines(text: str) -> bytes:
    """`text` as UTF-8 with the line endings a text-mode write gives: CRLF on Windows."""
    return text.replace("\n", os.linesep).encode("utf-8")


def remove_with_leftovers(
    path: Path, *, lock: bool = True
) -> list[tuple[Path, OSError]]:
    """Removes `path`, the temporary file `write_atomic` leaves beside it when interrupted, and,
    with `lock`, its `FileLock` files: only when no process can be using that lock, as removing
    the OS lock's file races one that has it open. Returns what couldn't be removed, with why."""
    failed: list[tuple[Path, OSError]] = []
    files = [path, path.with_name(f"{path.name}.tmp")]
    if lock:
        # .lock: the previous version's lock, until #313.
        files += [path.with_name(f"{path.name}.{ext}") for ext in ("oslock", "lock")]
    for file in files:
        try:
            file.unlink(missing_ok=True)
        except OSError as error:
            failed.append((file, error))
    return failed
