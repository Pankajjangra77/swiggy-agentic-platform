"""Swiggy's MCP servers and the per-tool safety facts the rest of the system relies on."""

from __future__ import annotations

from enum import StrEnum


class SwiggyServer(StrEnum):
    """The four independent Swiggy MCP servers. Value = URL path segment."""

    FOOD = "food"
    INSTAMART = "im"
    DINEOUT = "dineout"
    SCENES = "scenes"


# The docs say these tools must never be retried blindly: there is no idempotency key, and the
# server does not de-duplicate. After a failure, check order status before doing anything else.
UNSAFE_TO_RETRY: frozenset[str] = frozenset(
    {"place_food_order", "checkout", "book_table", "place_event_order"}
)


def is_retry_safe(tool_name: str) -> bool:
    """True when a failed call to ``tool_name`` may be retried automatically."""
    return tool_name not in UNSAFE_TO_RETRY
