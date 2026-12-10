"""The time limit on async tests: a hung one fails, naming the line it waits on."""

import asyncio
import traceback

import pytest

from hang_limit import bounded


async def hung_helper() -> None:
    await asyncio.Event().wait()


def test_a_hung_test_fails_at_its_line_after_printing_every_task(
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def hangs() -> None:
        stuck = asyncio.create_task(hung_helper())
        await asyncio.sleep(0)
        await stuck

    with pytest.raises(TimeoutError, match=r"hung for 0\.1 s") as caught:
        asyncio.run(bounded(hangs, limit_s=0.1)())
    lines = "".join(traceback.format_exception(caught.value))
    assert "await stuck" in lines
    assert "hung_helper" in capsys.readouterr().err


def test_a_test_within_the_limit_passes_its_arguments_and_result() -> None:
    async def adds(a: int, b: int) -> int:
        await asyncio.sleep(0)
        return a + b

    assert asyncio.run(bounded(adds, limit_s=1)(a=1, b=2)) == 3
