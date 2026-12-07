"""Fakes shared by the bridge tests: herdr, and the roster's clock."""

import asyncio
import json
from collections.abc import Callable, Sequence


def ok(result: dict) -> tuple[int, str, str]:
    return 0, json.dumps({"id": "cli", "result": result}), ""


def err(code: str) -> tuple[int, str, str]:
    # Like the real CLI: exit 1 with the error envelope on stderr.
    return 1, "", json.dumps({"id": "cli", "error": {"code": code, "message": code}})


class FakeRunner:
    """Answers herdr invocations by matching their leading arguments."""

    def __init__(self, responses: dict[tuple[str, ...], tuple[int, str, str] | list]):
        self.responses = responses
        self.calls: list[list[str]] = []

    async def __call__(self, argv: Sequence[str]) -> tuple[int, str, str]:
        args = list(argv[1:])
        self.calls.append(args)
        for prefix in sorted(self.responses, key=len, reverse=True):
            if tuple(args[: len(prefix)]) == prefix:
                response = self.responses[prefix]
                # A list is consumed in order, its last entry repeating.
                if isinstance(response, list):
                    return response.pop(0) if len(response) > 1 else response[0]
                return response
        raise AssertionError(f"unexpected herdr call: {args}")

    def called(self, *prefix: str) -> list[list[str]]:
        return [call for call in self.calls if tuple(call[: len(prefix)]) == prefix]


class FakeClock:
    """Stands in for the roster's clock and asyncio.sleep, so a wait takes no time: each
    sleep moves the clock on, then runs `then` once (to change things mid-wait)."""

    def __init__(self, monkeypatch, then: Callable[[], None] | None = None):
        self.now = 1000.0
        self.slept: list[float] = []
        self.then = then
        monkeypatch.setattr("agent_bridge.agents.roster.monotonic", lambda: self.now)
        monkeypatch.setattr(asyncio, "sleep", self.sleep)

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        then, self.then = self.then, None
        if then is not None:
            then()
