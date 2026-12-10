"""A time limit on async tests, so a hung one fails at the line it waits on instead of
running until the CI job is cancelled (#300)."""

import asyncio
import functools
import inspect
import sys
from collections.abc import Callable, Coroutine, Iterator
from typing import Any, TypeVar

import pytest

LIMIT_S = 60
T = TypeVar("T")


def bounded(
    func: Callable[..., Coroutine[Any, Any, T]], limit_s: float = LIMIT_S
) -> Callable[..., Coroutine[Any, Any, T]]:
    """`func` failing with TimeoutError past `limit_s`, after printing every task's stack."""

    @functools.wraps(func)
    async def run(*args: Any, **kwargs: Any) -> T:
        loop = asyncio.get_running_loop()

        def print_tasks() -> None:
            print(f"Test hung for {limit_s:g} s; its tasks:", file=sys.stderr)
            for task in asyncio.all_tasks(loop):
                task.print_stack(file=sys.stderr)

        # Before the timeout cancels them, while each task still waits where it hung.
        handle = loop.call_later(limit_s * 0.99, print_tasks)
        try:
            async with asyncio.timeout(limit_s):
                return await func(*args, **kwargs)
        except TimeoutError as error:
            raise TimeoutError(f"hung for {limit_s:g} s") from error
        finally:
            handle.cancel()

    return run


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    """Bounds each async test; import it into a conftest to apply it."""
    func = getattr(item, "obj", None)
    if not inspect.iscoroutinefunction(func):
        return (yield)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(item, "obj", bounded(func, LIMIT_S))
        return (yield)
