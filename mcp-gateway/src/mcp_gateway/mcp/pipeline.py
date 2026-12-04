"""What happens around each tool call: a chain of middleware, each given the call and the
rest of the chain (`next`), the SDK's own call at its end."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from pydantic import ValidationError

from mcp_gateway.infra.wording import invalid


@dataclass(frozen=True)
class Call:
    """One tools/call: the tool's name, its arguments and the SDK's request context."""

    name: str
    arguments: dict[str, Any]
    context: Any = None


Next = Callable[[Call], Awaitable[Any]]
Middleware = Callable[[Call, Next], Awaitable[Any]]


async def run(chain: Sequence[Middleware], call: Call, last: Next) -> Any:
    """`call` through `chain`, the first middleware outermost, then `last`."""
    if not chain:
        return await last(call)
    first, rest = chain[0], chain[1:]
    return await first(call, lambda passed: run(rest, passed, last))


class ArgumentWording:
    """Reports invalid tool arguments in one plain sentence; pydantic's own report is
    several lines with the pattern, the input and a URL, and it would be read aloud."""

    async def __call__(self, call: Call, next: Next) -> Any:
        try:
            return await next(call)
        except ToolError as error:
            cause = error.__cause__
            if isinstance(error, UnexpectedToolError) or not isinstance(
                cause, ValidationError
            ):
                raise
            # Chained to the ValidationError so the SDK still logs the rejected fields.
            raise ToolError(
                f"Error executing tool {call.name}: {invalid(cause.errors())}"
            ) from cause
