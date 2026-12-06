"""MCP client adapter: one persistent session per (user, server), opened lazily and in sequence.

Rules from the Swiggy docs that this file enforces:

* reuse one session per user and never run ``initialize`` per call;
* initialize the servers sequentially, not in parallel;
* retry only the tools that are safe to retry. The place tools fail with ``OutcomeUnknown``.

Design: the MCP SDK's transport is an anyio context manager that must be exited by the task
that entered it. Each session therefore lives in its own owner task (``_SessionHandle``). Other
tasks share the open ``ClientSession`` and ask the owner to close it on shutdown.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast

import anyio
import httpx2
import mcp.types as mcp_types
from mcp import ClientSession, MCPError
from mcp.client.streamable_http import streamable_http_client

from swiggy_agent.application.ports.auth import AccessTokenProvider
from swiggy_agent.application.ports.mcp import JsonObject, ToolDescriptor, ToolResult
from swiggy_agent.domain.errors import (
    OutcomeUnknown,
    RateLimited,
    ReauthRequired,
    ScopeInsufficient,
    SwiggyAgentError,
    ToolCallFailed,
    TransientUpstreamError,
    UpstreamError,
)
from swiggy_agent.domain.ids import UserHash
from swiggy_agent.domain.servers import SwiggyServer, is_retry_safe
from swiggy_agent.infrastructure.resilience.retry import NO_RETRY, Retrier, RetryPolicy
from swiggy_agent.infrastructure.swiggy.bearer_auth import BearerTokenAuth, ResponseObserver

JSONRPC_RATE_LIMITED = -32000
JSONRPC_AUTH = -32001
_CONNECTION_ERRORS = (
    httpx2.TransportError,
    anyio.ClosedResourceError,
    anyio.BrokenResourceError,
    TimeoutError,
)

SessionKey = tuple[str, SwiggyServer]


class _SessionHandle:
    """Owns one MCP session inside a dedicated task (see module docstring)."""

    def __init__(self, url: str, http_client: httpx2.AsyncClient, client_info: str) -> None:
        self._url = url
        self._http = http_client
        self._client_info = mcp_types.Implementation(name=client_info, version="0.1.0")
        self._ready: asyncio.Future[ClientSession] = asyncio.get_running_loop().create_future()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def open(self) -> ClientSession:
        self._task = asyncio.create_task(self._own(), name=f"mcp-session:{self._url}")
        return await self._ready

    @property
    def alive(self) -> bool:
        return self._task is not None and not self._task.done()

    async def close(self) -> None:
        self._stop.set()
        if self._task is not None:
            with contextlib.suppress(Exception):
                await self._task

    async def _own(self) -> None:
        try:
            async with (
                self._http,
                streamable_http_client(self._url, http_client=self._http) as (read, write),
                ClientSession(read, write, client_info=self._client_info) as session,
            ):
                await session.initialize()
                self._ready.set_result(session)
                await self._stop.wait()
        except BaseException as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)
            if not isinstance(exc, Exception):
                raise


class McpSessionPool:
    """Implements the ``McpToolClient`` port on the official MCP SDK (2.x)."""

    def __init__(
        self,
        *,
        base_url: str,
        tokens: AccessTokenProvider,
        retry_policy: RetryPolicy,
        timeout_s: float = 30.0,
        client_info: str = "swiggy-agent",
        retrier_factory: Callable[[RetryPolicy], Retrier] = Retrier,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._tokens = tokens
        self._policy = retry_policy
        self._timeout_s = timeout_s
        self._client_info = client_info
        self._retrier_factory = retrier_factory
        self._handles: dict[SessionKey, tuple[_SessionHandle, ClientSession, ResponseObserver]] = {}
        self._init_lock = asyncio.Lock()

    def server_url(self, server: SwiggyServer) -> str:
        return f"{self._base_url}/{server.value}"

    async def list_tools(self, user: UserHash, server: SwiggyServer) -> list[ToolDescriptor]:
        async def page_all() -> list[ToolDescriptor]:
            session, observer = await self._session(user, server)
            tools: list[ToolDescriptor] = []
            cursor: str | None = None
            while True:
                params = mcp_types.PaginatedRequestParams(cursor=cursor) if cursor else None
                result = await self._guard(
                    user, server, "tools/list", observer, session.list_tools(params=params)
                )
                tools.extend(_to_descriptor(t) for t in result.tools)
                cursor = result.next_cursor
                if not cursor:
                    return tools

        return await self._retrier_factory(self._policy).run(page_all)

    async def call_tool(
        self, user: UserHash, server: SwiggyServer, name: str, arguments: JsonObject
    ) -> ToolResult:
        safe = is_retry_safe(name)

        async def once() -> ToolResult:
            session, observer = await self._session(user, server)
            raw = await self._guard(
                user, server, name, observer, session.call_tool(name, dict(arguments))
            )
            return _to_result(name, raw)

        try:
            return await self._retrier_factory(self._policy if safe else NO_RETRY).run(once)
        except (RateLimited, ReauthRequired, ScopeInsufficient):
            raise  # rejected before the tool ran, so the outcome is known: nothing happened
        except TransientUpstreamError as exc:
            if not safe:
                raise OutcomeUnknown(name, str(exc)) from exc
            raise

    async def aclose(self) -> None:
        handles = list(self._handles.values())
        self._handles.clear()
        for handle, _, _ in handles:
            await handle.close()

    async def _session(
        self, user: UserHash, server: SwiggyServer
    ) -> tuple[ClientSession, ResponseObserver]:
        key: SessionKey = (user.value, server)
        async with self._init_lock:  # sequential initialization across servers
            existing = self._handles.get(key)
            if existing is not None and existing[0].alive:
                return existing[1], existing[2]
            await self._tokens.access_token(user)  # fail fast with ReauthRequired, before the SDK
            observer = ResponseObserver()
            http = httpx2.AsyncClient(
                # read timeout must outlive check_payment_status's ~19 s long-poll
                timeout=httpx2.Timeout(self._timeout_s, read=max(self._timeout_s, 60.0)),
                auth=BearerTokenAuth(user=user, tokens=self._tokens, observer=observer),
            )
            handle = _SessionHandle(self.server_url(server), http, self._client_info)
            try:
                session = await handle.open()
            except BaseException as exc:
                await handle.close()
                raise _translate(exc, observer, f"{server.value}/initialize") from exc
            self._handles[key] = (handle, session, observer)
            return session, observer

    async def _guard[T](
        self,
        user: UserHash,
        server: SwiggyServer,
        label: str,
        observer: ResponseObserver,
        call: Awaitable[T],
    ) -> T:
        observer.reset()
        try:
            result: T = await call
        except Exception as exc:
            translated = _translate(exc, observer, label)
            if _breaks_session(translated):
                await self._drop(user, server)
            raise translated from exc
        return result

    async def _drop(self, user: UserHash, server: SwiggyServer) -> None:
        async with self._init_lock:
            entry = self._handles.pop((user.value, server), None)
        if entry is not None:
            await entry[0].close()


def _breaks_session(error: SwiggyAgentError) -> bool:
    """Reconnect after auth or connection failures. A 429 leaves the session healthy."""
    if isinstance(error, RateLimited):
        return False
    return isinstance(error, TransientUpstreamError | ReauthRequired)


def _translate(exc: BaseException, observer: ResponseObserver, label: str) -> SwiggyAgentError:
    """Anti-corruption step: SDK, HTTP and JSON-RPC failures become typed domain errors."""
    if isinstance(exc, SwiggyAgentError):
        return exc
    status = observer.last_status
    if status == 429:
        return RateLimited(f"{label}: rate limited", observer.retry_after_s)
    if status in (401, 419):
        return ReauthRequired(f"{label}: session rejected (HTTP {status}); log in again")
    if status == 403:
        return ScopeInsufficient(f"{label}: scope too narrow")
    if status is not None and status >= 500:  # before MCPError: the SDK wraps 5xx as -32603
        return TransientUpstreamError(f"{label}: server error {status}")
    if isinstance(exc, MCPError):
        if exc.code == JSONRPC_RATE_LIMITED:
            return RateLimited(f"{label}: rate limited", observer.retry_after_s)
        if exc.code == JSONRPC_AUTH:
            return ReauthRequired(f"{label}: auth error {exc.message}")
        return ToolCallFailed(label, f"JSON-RPC {exc.code}: {exc.message}")
    if isinstance(exc, _CONNECTION_ERRORS):
        return TransientUpstreamError(f"{label}: connection failed ({type(exc).__name__})")
    if isinstance(exc, BaseExceptionGroup):
        inner = exc.exceptions[0]  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        return _translate(inner, observer, label)  # pyright: ignore[reportUnknownArgumentType]
    return UpstreamError(f"{label}: {type(exc).__name__}: {exc}")


def _to_descriptor(tool: mcp_types.Tool) -> ToolDescriptor:
    annotations = tool.annotations.model_dump(exclude_none=True) if tool.annotations else None
    return ToolDescriptor(
        name=tool.name,
        description=tool.description or "",
        input_schema=dict(tool.input_schema),
        output_schema=dict(tool.output_schema) if tool.output_schema else None,
        annotations=annotations,
    )


def _to_result(name: str, raw: object) -> ToolResult:
    if not isinstance(raw, mcp_types.CallToolResult):
        raise ToolCallFailed(name, f"unexpected result type {type(raw).__name__}")
    text = "\n".join(c.text for c in raw.content if isinstance(c, mcp_types.TextContent))
    content: object = raw.structured_content
    structured = cast("Mapping[str, Any]", content) if isinstance(content, Mapping) else None
    return ToolResult(tool=name, structured=structured, text=text, is_error=raw.is_error)
