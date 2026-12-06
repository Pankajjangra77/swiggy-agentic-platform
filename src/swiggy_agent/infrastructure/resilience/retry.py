"""Retry with the backoff policy from Swiggy's ship-to-production guide.

The policy is a value object (Strategy). The Retrier executes it with injected sleep, randomness
and time sources, so tests are deterministic. Rules from the docs:

* backoff 500 ms, 1 s, 2 s, 4 s, plus up to 30% jitter, at most 4 attempts in total;
* on 429, wait exactly Retry-After and do not stack it on top of backoff;
* never spend more than 30 s of wall-clock time on retries the user is waiting for.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from swiggy_agent.domain.errors import RateLimited, TransientUpstreamError


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = 4
    base_delay_s: float = 0.5
    multiplier: float = 2.0
    jitter_ratio: float = 0.3
    total_budget_s: float = 30.0
    default_retry_after_s: float = 30.0  # docs' sample code uses 30 s when the header is missing

    def backoff_s(self, failed_attempt: int, unit_random: float) -> float:
        """Delay after the ``failed_attempt``-th failure (1-based). ``unit_random`` in [0, 1)."""
        base = self.base_delay_s * self.multiplier ** (failed_attempt - 1)
        return base * (1 + self.jitter_ratio * unit_random)

    def delay_for(self, error: TransientUpstreamError, failed_attempt: int, rnd: float) -> float:
        if isinstance(error, RateLimited):
            return (
                error.retry_after_s
                if error.retry_after_s is not None
                else self.default_retry_after_s
            )
        return self.backoff_s(failed_attempt, rnd)


NO_RETRY = RetryPolicy(max_attempts=1)


class Retrier:
    def __init__(
        self,
        policy: RetryPolicy,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        unit_random: Callable[[], float] = random.random,  # not crypto: jitter only
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._policy = policy
        self._sleep = sleep
        self._random = unit_random
        self._monotonic = monotonic

    async def run[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        started = self._monotonic()
        attempt = 0
        while True:
            attempt += 1
            try:
                return await operation()
            except TransientUpstreamError as error:
                if attempt >= self._policy.max_attempts:
                    raise
                delay = self._policy.delay_for(error, attempt, self._random())
                elapsed = self._monotonic() - started
                if elapsed + delay > self._policy.total_budget_s:
                    raise
                await self._sleep(delay)
