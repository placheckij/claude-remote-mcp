import pytest

from mcp_gateway.infra import time_budget
from mcp_gateway.infra.time_budget import Budget


def test_a_budget_gives_each_request_what_is_left_but_at_least_a_second(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    monkeypatch.setattr(time_budget, "monotonic", lambda: clock[0])
    budget = Budget(10)
    clock[0] += 4
    assert budget.remaining() == 6
    clock[0] += 30
    assert budget.remaining() == 1
