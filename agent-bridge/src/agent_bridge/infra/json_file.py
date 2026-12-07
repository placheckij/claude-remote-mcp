"""A JSON file read and written as one pydantic model."""

from pathlib import Path
from typing import Generic, TypeVar

from pydantic import BaseModel, ValidationError

from agent_bridge.infra.atomic import (
    PRIVATE,
    WritePolicy,
    native_newlines,
    remove_with_leftovers,
    write_atomic,
)

M = TypeVar("M", bound=BaseModel)


class InvalidFile(Exception):
    """A file that isn't the model's JSON. The message names where it is wrong, never what is
    there: the file may hold a token."""

    def __init__(self, path: Path, locations: list[str]) -> None:
        super().__init__(f"{path} isn't valid ({', '.join(locations)})")
        self.path = path
        self.locations = locations


class JsonFile(Generic[M]):
    def __init__(
        self, path: Path, model: type[M], policy: WritePolicy = PRIVATE
    ) -> None:
        self.path = path
        self.model = model
        self.policy = policy

    def read(self) -> M | None:
        """The model, or None when there is no file. Raises OSError when it can't be read,
        InvalidFile when it isn't the model."""
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return None
        try:
            return self.model.model_validate_json(data)
        except ValidationError as error:
            locations = [
                ".".join(str(part) for part in item["loc"]) or "the whole file"
                for item in error.errors(include_input=False)
            ]
            raise InvalidFile(self.path, locations) from None

    def write(self, value: M) -> None:
        """Raises OSError."""
        write_atomic(
            self.path,
            native_newlines(value.model_dump_json(indent=2)),
            self.policy,
        )

    def remove(self) -> list[tuple[Path, OSError]]:
        """Removes the file and what a write left beside it; what couldn't be removed is
        returned. The lock files stay: another process may be using them."""
        return remove_with_leftovers(self.path, lock=False)
