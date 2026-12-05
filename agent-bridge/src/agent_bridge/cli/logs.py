"""The --log-file of serve and start-herdr: set aside when it grows too large, with
tracebacks kept out of the console."""

import contextlib
import logging
import logging.handlers
import os
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from agent_bridge.infra.exit_codes import Refused

# A --log-file larger than this is set aside as <name>.1.
LOG_LIMIT = 1024 * 1024


class _NoTraceback(logging.Formatter):
    """Writes a logged exception as its type alone: its message or traceback may hold a
    setting. Works on a copy, since another handler may have put the traceback in the
    record already."""

    def format(self, record: logging.LogRecord) -> str:
        copy = logging.makeLogRecord(record.__dict__)
        kind = record.exc_info[0] if record.exc_info else None
        copy.exc_text = f"{kind.__name__} (traceback left out)" if kind else None
        copy.exc_info = copy.stack_info = None
        if kind and isinstance(copy.msg, str):
            copy.msg = copy.msg.rstrip()
        return super().format(copy)


class _RotatingLog(logging.handlers.RotatingFileHandler):
    """Moved to `<name>.1` once past `maxBytes`. On Windows that fails while another process
    has it open, e.g. `Get-Content -Wait`: it is then appended to and tried again at the next
    line, where RotatingFileHandler would drop each line until it can."""

    def doRollover(self) -> None:
        # Not RotatingFileHandler's: it deletes the old `.1` before it tries the move.
        if self.stream:
            self.stream.close()
            self.stream = None
        with contextlib.suppress(OSError):
            os.replace(self.baseFilename, f"{self.baseFilename}.1")
        self.stream = self._open()


def _open_log(path: Path, starting: str = "agent-bridge") -> logging.Handler:
    """Sends logging, and only logging, to `path`, after a line for this start (of `starting`). What is
    printed stays out of it, as do tracebacks: they may hold settings. The log is moved to
    `<name>.1` once it passes 1 MB, also while agent-bridge runs."""
    with contextlib.suppress(OSError):  # not there yet, or held open by another bridge
        if path.stat().st_size > LOG_LIMIT:
            os.replace(path, path.with_name(f"{path.name}.1"))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = _RotatingLog(
            path, maxBytes=LOG_LIMIT, backupCount=1, encoding="utf-8"
        )
    except OSError as error:
        raise Refused(f"Can't write {path} ({error.strerror}).") from None
    # Open already: the handler isn't delayed.
    assert handler.stream is not None
    handler.stream.write(
        f"==== {datetime.now():%Y-%m-%d %H:%M:%S} starting {starting}\n"
    )
    handler.setFormatter(
        _NoTraceback("%(asctime)s %(levelname)-9s %(message)s", "%Y-%m-%d %H:%M:%S")
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    return handler


@contextlib.contextmanager
def logging_to(
    log_file: Path | None, starting: str = "agent-bridge"
) -> Iterator[logging.Handler | None]:
    """Logging to `log_file` (see `_open_log`), else to stderr; the file's handler, None for
    stderr. A log file that can't be written is refused before anything runs."""
    if log_file is None:
        logging.basicConfig(level=logging.INFO, format="%(levelname)-9s %(message)s")
        yield None
        return
    handler = _open_log(log_file, starting)
    try:
        yield handler
    finally:
        logging.getLogger().removeHandler(handler)
        handler.close()
