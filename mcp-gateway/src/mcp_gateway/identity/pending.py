"""What a caller can make the gateway keep before it signs in: new clients, sign-ins in
progress and authorization codes. Each kind is kept in memory and bounded."""

from collections import OrderedDict
from typing import Generic, TypeVar

from mcp_gateway.identity.rules import MAX_PENDING

V = TypeVar("V")


class Pending(Generic[V]):
    """At most MAX_PENDING entries by key; a new one drops the oldest past that."""

    def __init__(self) -> None:
        self._entries: OrderedDict[str, V] = OrderedDict()

    def add(self, key: str, value: V) -> None:
        self._entries[key] = value
        while len(self._entries) > MAX_PENDING:
            self._entries.popitem(last=False)

    def get(self, key: str) -> V | None:
        return self._entries.get(key)

    def take(self, key: str) -> V | None:
        """The entry, which is gone after this."""
        return self._entries.pop(key, None)
