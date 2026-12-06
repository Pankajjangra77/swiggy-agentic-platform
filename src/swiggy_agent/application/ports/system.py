"""Ports for process-level concerns (time, locking), so services stay deterministic in tests."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime:
        """Current time, timezone-aware (UTC)."""
        ...


class KeyedLock(Protocol):
    """Mutual exclusion per key, e.g. one token refresh per user at a time.

    The in-process implementation is enough for a single worker. Swap in a Redis-backed one
    when running several workers.
    """

    def hold(self, key: str) -> AbstractAsyncContextManager[None]: ...
