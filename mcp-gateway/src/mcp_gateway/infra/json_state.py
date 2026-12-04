"""One JSON state file: read and checked against its pydantic model, written whole, changed
under its lock file (`<name>.lock` beside it), and stamped so a change by another process
shows. What a missing or invalid file means is up to its owner."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Generic, NamedTuple, TypeVar

from pydantic import BaseModel, ValidationError
from pydantic_core import ErrorDetails

from mcp_gateway.infra.files import locked, read_bytes, write_json

Model = TypeVar("Model", bound=BaseModel)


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


class JsonState(Generic[Model]):
    def __init__(self, path: Path, model: type[Model], indent: int | None = 2):
        self.path = path
        self.model = model
        # None: all on one line.
        self.indent = indent
        self.lock_path = path.with_suffix(".lock")

    def locked(self) -> AbstractContextManager[None]:
        """Holds the lock file, for a change that reads the file and writes it back."""
        return locked(self.lock_path)

    def read(self) -> Model | None:
        """The file's state, or None if there is no file. Raises InvalidState, or OSError
        if it can't be read."""
        try:
            data = read_bytes(self.path)
        except FileNotFoundError:
            return None
        try:
            return self.model.model_validate_json(data)
        except ValidationError as error:
            raise InvalidState(
                error.errors(include_input=False, include_url=False)
            ) from None

    def write(self, state: Model) -> None:
        """Writes the file whole beside the old one and renames it over it."""
        write_json(self.path, state.model_dump(mode="json"), self.indent)

    def stamp(self) -> Stamp | None:
        """The file's stamp, or None if there is no file. Raises OSError if it can't be
        looked at."""
        try:
            status = self.path.stat()
        except FileNotFoundError:
            return None
        return Stamp(status.st_mtime_ns, status.st_size, status.st_ino)
