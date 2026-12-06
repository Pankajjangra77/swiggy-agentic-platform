# ADR 0003: One owner task per MCP session

- Status: accepted (2026-12-06)

## Context
Swiggy asks clients to keep one persistent session per user, to initialize servers sequentially, and never to call `initialize` per request. The MCP SDK's streamable-HTTP transport is an anyio async context manager with an internal task group, and anyio requires it to be exited **by the task that entered it**. A pool shared by many request handlers cannot satisfy that if handlers open and close sessions themselves.

## Decision
- Each `(user, server)` session lives in a dedicated `_SessionHandle` task that enters the transport and the `ClientSession`, signals readiness, and waits for a stop event. Other tasks share the open `ClientSession`. Shutdown sets the event, so the owner exits its own contexts.
- Sessions open lazily under a pool-level lock, so initialization is sequential.
- After a connection or auth failure the session is dropped and reopened on the next call. A 429 keeps the session.
- Retries follow `domain.servers.is_retry_safe`. Order-placing tools are never retried, and an in-flight failure becomes `OutcomeUnknown`, to be reconciled through order status.
- HTTP status codes are captured by a `ResponseObserver` in the auth flow. The SDK hides them (it reports an HTTP 500 as JSON-RPC `-32603`, which the integration tests caught).

## Consequences
- Verified against a real in-process MCP 2.x server in stateless JSON mode (`tests/integration/test_mcp_pool.py`): one `initialize` across calls, refresh on 401, retry on 429 without reconnecting, no retry for `place_food_order`.
- Multi-worker deployments will need a session per worker, which is acceptable.
