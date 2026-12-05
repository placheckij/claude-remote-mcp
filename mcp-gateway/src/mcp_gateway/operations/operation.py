"""What an operation is: one tool's work, free of MCP, and what it comes back with."""

from abc import ABC, abstractmethod
from collections.abc import Awaitable
from enum import Enum, auto
from typing import Any, ClassVar, TypeVar

from mcp_gateway.bridge import BridgeError
from mcp_gateway.fleet import Fleet, Refusal

T = TypeVar("T")


class Effect(Enum):
    """What a call does to the agents; the MCP surface turns it into the tool's hints."""

    READ_ONLY = auto()
    ACTION = auto()
    RENAME = auto()
    DESTRUCTIVE = auto()
    STOP = auto()


class Reply(str):
    """The finished, speakable answer the caller hears."""


class Unconfirmed(str):
    """A call that may have gone through though no answer came: its text says so, and to
    check before trying again. Not a failure: trying again could do the work twice."""


Outcome = Reply | Unconfirmed


class Operation(ABC):
    """One tool. A subclass sets `name` and `effect` and implements `run`: its parameters,
    declared with the types in `params`, are the tool's arguments and its docstring is the
    tool's description. A refused call raises a Refusal."""

    name: ClassVar[str]
    effect: ClassVar[Effect]

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        # Checked as the module loads, so a tool missing any of them fails every test run.
        if not isinstance(cls.__dict__.get("name"), str) or not cls.name:
            raise TypeError(f"{cls.__name__} sets no tool name")
        if not isinstance(cls.__dict__.get("effect"), Effect):
            raise TypeError(f"{cls.__name__} sets no Effect")
        if getattr(cls.run, "__isabstractmethod__", False):
            raise TypeError(f"{cls.__name__} has no run")
        if not (cls.run.__doc__ or "").strip():
            raise TypeError(
                f"{cls.__name__}.run has no docstring (the tool's description)"
            )

    def __init__(self, fleet: Fleet):
        self.fleet = fleet

    async def _call(self, call: Awaitable[T]) -> T:
        """A bridge call whose BridgeError becomes a Refusal with its text."""
        try:
            return await call
        except BridgeError as error:
            raise Refusal(str(error)) from error

    @abstractmethod
    async def run(self, *args: Any, **kwargs: Any) -> Outcome: ...
