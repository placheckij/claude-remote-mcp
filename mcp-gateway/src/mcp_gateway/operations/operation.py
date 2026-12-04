"""What an operation is: one tool's work, free of MCP, and what it comes back with."""

from enum import Enum, auto
from typing import Any, Protocol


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


class Operation(Protocol):
    """One tool. `run`'s parameters, declared with the types in `params`, are the tool's
    arguments and its docstring is the tool's description. A refused call raises a
    Refusal."""

    name: str
    effect: Effect

    async def run(self, *args: Any, **kwargs: Any) -> Outcome: ...
