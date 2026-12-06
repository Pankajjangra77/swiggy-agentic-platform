import pytest
from hypothesis import given
from hypothesis import strategies as st

from swiggy_agent.domain.errors import RateLimited, ToolCallFailed, TransientUpstreamError
from swiggy_agent.infrastructure.resilience.retry import Retrier, RetryPolicy


class Recorder:
    def __init__(self) -> None:
        self.sleeps: list[float] = []
        self.now = 0.0

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.now += s

    def monotonic(self) -> float:
        return self.now


def _retrier(rec: Recorder, policy: RetryPolicy | None = None, rnd: float = 0.0) -> Retrier:
    return Retrier(
        policy or RetryPolicy(), sleep=rec.sleep, unit_random=lambda: rnd, monotonic=rec.monotonic
    )


def _failing(errors: list[Exception], value: str = "ok"):
    calls = {"n": 0}

    async def op() -> str:
        calls["n"] += 1
        if errors:
            raise errors.pop(0)
        return value

    return op, calls


async def test_docs_backoff_schedule_without_jitter() -> None:
    rec = Recorder()
    op, calls = _failing([TransientUpstreamError("x")] * 3)
    assert await _retrier(rec).run(op) == "ok"
    assert rec.sleeps == [0.5, 1.0, 2.0]
    assert calls["n"] == 4


async def test_gives_up_after_four_attempts() -> None:
    rec = Recorder()
    op, calls = _failing([TransientUpstreamError("x")] * 10)
    with pytest.raises(TransientUpstreamError):
        await _retrier(rec).run(op)
    assert calls["n"] == 4


@given(st.integers(min_value=1, max_value=4), st.floats(min_value=0, max_value=0.999))
def test_jitter_adds_at_most_30_percent(attempt: int, rnd: float) -> None:
    policy = RetryPolicy()
    base = 0.5 * 2 ** (attempt - 1)
    assert base <= policy.backoff_s(attempt, rnd) <= base * 1.3


async def test_rate_limit_waits_exactly_retry_after_not_stacked() -> None:
    rec = Recorder()
    op, _ = _failing([RateLimited("429", retry_after_s=7)])
    await _retrier(rec, rnd=0.9).run(op)
    assert rec.sleeps == [7]


async def test_rate_limit_without_header_uses_default() -> None:
    rec = Recorder()
    op, _ = _failing([RateLimited("429")])
    await _retrier(rec, RetryPolicy(default_retry_after_s=3)).run(op)
    assert rec.sleeps == [3]


async def test_stops_when_next_wait_would_exceed_30s_budget() -> None:
    rec = Recorder()
    op, calls = _failing([RateLimited("429", retry_after_s=31)])
    with pytest.raises(RateLimited):
        await _retrier(rec).run(op)
    assert (rec.sleeps, calls["n"]) == ([], 1)


async def test_non_transient_errors_are_not_retried() -> None:
    rec = Recorder()
    op, calls = _failing([ToolCallFailed("t", "bad args")])
    with pytest.raises(ToolCallFailed):
        await _retrier(rec).run(op)
    assert calls["n"] == 1
