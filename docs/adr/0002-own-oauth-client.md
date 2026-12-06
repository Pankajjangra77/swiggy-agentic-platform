# ADR 0002: Our own OAuth client instead of the MCP SDK's OAuth provider

- Status: accepted (2026-12-06)

## Context
The MCP Python SDK ships an OAuth client provider that handles discovery, Dynamic Client Registration and PKCE. Swiggy's auth differs from a plain RFC flow in ways that matter here:
- The docs show token requests as **JSON** bodies. RFC 6749 uses form encoding.
- The refresh token **rotates** on every refresh, so a double refresh can lock the user out.
- There are extra status codes: **419** (session revoked, full re-login) and `invalid_grant` (do not retry).
- The docs contradict themselves on token lifetimes, and say the refresh token is "currently the same value as the new access_token".

## Decision
Write a small client (`infrastructure/swiggy/oauth.py`) behind the `OAuthProvider` port:
- Request encoding is a setting (`json`, the default per the docs, or `form`).
- `TokenManager` refreshes single-flight per user through a `KeyedLock` port, re-reads the store inside the lock, and persists the newest token atomically.
- Errors map onto typed exceptions: `invalid_grant`/419 → `ReauthRequired`, 5xx → `TransientUpstreamError`, 429 → `RateLimited`.
- The MCP transport gets tokens through a bearer `httpx2.Auth` flow that refreshes once on a 401.

## Consequences
- We own about 150 lines of OAuth code, all fully unit-tested, including the RFC 7636 PKCE vector.
- The real behaviour (encoding, rotation, lifetimes) still needs confirming with a live login. See `docs/notes/auth-quirks.md`.
