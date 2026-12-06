"""The pool against a real MCP server (MCP SDK 2.x, streamable HTTP, stateless JSON mode like
Swiggy) running in-process. A small ASGI gate in front of it records requests and injects HTTP
failures (401, 429, 500) for specific JSON-RPC methods.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import pytest
import uvicorn
from mcp.server.mcpserver import MCPServer

from swiggy_agent.domain.errors import OutcomeUnknown, RateLimited, ReauthRequired
from swiggy_agent.domain.servers import SwiggyServer
from swiggy_agent.infrastructure.resilience.retry import RetryPolicy
from swiggy_agent.infrastructure.swiggy.mcp_pool import McpSessionPool
from tests.fakes import StaticTokens, user

Scope = dict[str, Any]


def _fake_food_server() -> MCPServer:
    server = MCPServer("fake-food")

    @server.tool()
    def get_food_cart(addressId: str) -> dict[str, Any]:  # noqa: N803 (Swiggy's param name)
        """Return the cart."""
        return {"success": True, "data": {"pricing": {"to_pay": 499}, "addressId": addressId}}

    @server.tool()
    def place_food_order(addressId: str) -> dict[str, Any]:  # noqa: N803
        """Place the order."""
        return {"success": True, "data": {"orderId": "o-1"}}

    return server


@dataclass
class Gate:
    """ASGI middleware: records (method, auth) per request and injects failures."""

    app: Any
    seen: list[tuple[str, str]] = field(default_factory=lambda: list[tuple[str, str]]())
    inject: dict[str, list[int]] = field(default_factory=lambda: dict[str, list[int]]())
    retry_after: str = "0"

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        method = _rpc_method(body)
        auth = dict(scope["headers"]).get(b"authorization", b"").decode()
        self.seen.append((method, auth))
        status = 401 if auth == "Bearer stale" else self._next_injected(method)
        if status is not None:
            await _respond(send, status, self.retry_after)
            return

        replayed = False

        async def replay() -> dict[str, Any]:
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)

    def _next_injected(self, method: str) -> int | None:
        queue = self.inject.get(method)
        return queue.pop(0) if queue else None

    def count(self, method: str) -> int:
        return sum(1 for m, _ in self.seen if m == method)


def _rpc_method(body: bytes) -> str:
    try:
        return str(json.loads(body).get("method", ""))
    except (ValueError, AttributeError):
        return ""


async def _respond(send: Any, status: int, retry_after: str) -> None:
    headers = [(b"content-type", b"application/json"), (b"retry-after", retry_after.encode())]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": b'{"error":"injected"}'})


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
async def gate() -> AsyncIterator[tuple[Gate, str]]:
    app = _fake_food_server().streamable_http_app(
        streamable_http_path="/food", json_response=True, stateless_http=True
    )
    g = Gate(app)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(g, host="127.0.0.1", port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110 (uvicorn exposes a flag, not an event)
        await asyncio.sleep(0.01)
    yield g, f"http://127.0.0.1:{port}"
    server.should_exit = True
    await task


def _pool(base: str, tokens: StaticTokens) -> McpSessionPool:
    fast = RetryPolicy(base_delay_s=0.01, default_retry_after_s=0.0)
    return McpSessionPool(base_url=base, tokens=tokens, retry_policy=fast, timeout_s=5)


async def test_lists_tools_and_reuses_one_session(gate: tuple[Gate, str]) -> None:
    g, base = gate
    pool = _pool(base, StaticTokens(initial="fresh"))
    try:
        first = await pool.list_tools(user(), SwiggyServer.FOOD)
        await pool.list_tools(user(), SwiggyServer.FOOD)
        await pool.call_tool(user(), SwiggyServer.FOOD, "get_food_cart", {"addressId": "a1"})
    finally:
        await pool.aclose()
    assert sorted(t.name for t in first) == ["get_food_cart", "place_food_order"]
    assert g.count("initialize") == 1
    assert all(auth == "Bearer fresh" for _, auth in g.seen)


async def test_call_returns_structured_content(gate: tuple[Gate, str]) -> None:
    _, base = gate
    pool = _pool(base, StaticTokens(initial="fresh"))
    try:
        result = await pool.call_tool(
            user(), SwiggyServer.FOOD, "get_food_cart", {"addressId": "a1"}
        )
    finally:
        await pool.aclose()
    assert not result.is_error
    assert result.structured is not None
    assert result.structured["data"]["pricing"]["to_pay"] == 499


async def test_401_triggers_one_refresh_then_succeeds(gate: tuple[Gate, str]) -> None:
    g, base = gate
    tokens = StaticTokens(initial="stale", refreshed="fresh")
    pool = _pool(base, tokens)
    try:
        await pool.list_tools(user(), SwiggyServer.FOOD)
    finally:
        await pool.aclose()
    assert tokens.force_refresh_calls == 1
    assert ("initialize", "Bearer fresh") in g.seen


async def test_429_on_safe_tool_is_retried_on_the_same_session(gate: tuple[Gate, str]) -> None:
    g, base = gate
    g.inject["tools/call"] = [429]
    pool = _pool(base, StaticTokens(initial="fresh"))
    try:
        result = await pool.call_tool(
            user(), SwiggyServer.FOOD, "get_food_cart", {"addressId": "a"}
        )
    finally:
        await pool.aclose()
    assert result.structured is not None
    assert g.count("tools/call") == 2


async def test_429_surfaces_as_rate_limited_when_retries_run_out(gate: tuple[Gate, str]) -> None:
    g, base = gate
    g.inject["tools/call"] = [429] * 4
    g.retry_after = "0"
    pool = _pool(base, StaticTokens(initial="fresh"))
    try:
        with pytest.raises(RateLimited):
            await pool.call_tool(user(), SwiggyServer.FOOD, "get_food_cart", {"addressId": "a"})
    finally:
        await pool.aclose()
    assert g.count("tools/call") == 4


async def test_unsafe_tool_is_never_retried_and_reports_unknown_outcome(
    gate: tuple[Gate, str],
) -> None:
    g, base = gate
    g.inject["tools/call"] = [500, 500]
    pool = _pool(base, StaticTokens(initial="fresh"))
    try:
        with pytest.raises(OutcomeUnknown):
            await pool.call_tool(user(), SwiggyServer.FOOD, "place_food_order", {"addressId": "a"})
    finally:
        await pool.aclose()
    assert g.count("tools/call") == 1


async def test_missing_login_fails_before_any_request(gate: tuple[Gate, str]) -> None:
    g, base = gate
    tokens = StaticTokens()
    tokens.raise_reauth = True
    pool = _pool(base, tokens)
    try:
        with pytest.raises(ReauthRequired):
            await pool.list_tools(user(), SwiggyServer.FOOD)
    finally:
        await pool.aclose()
    assert g.seen == []
