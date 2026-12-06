# Swiggy auth and tool contract: verified facts

Verified 2026-12-06/07 against production (`mcp.swiggy.com`), using our own account on localhost, read-only.

## OAuth metadata (public, no login)
`GET /.well-known/oauth-authorization-server`:
- issuer `https://mcp.swiggy.com/auth`, with the authorize, token and register endpoints under `/auth/`
- S256 only
- `token_endpoint_auth_methods_supported` includes `none`, so public clients work
- grants `authorization_code` and `refresh_token`

The resource is `https://mcp.swiggy.com`, the bearer goes in the header, and tokens are RS256-signed. An unauthenticated MCP call returns `invalid_token`. The contract test `test_oauth_metadata_still_matches_our_assumptions` re-checks this.

## Login and tokens

| Question | Result | Consequence for our code |
|---|---|---|
| Does the token endpoint accept JSON bodies? | **Yes.** Login and refresh both worked with `OAUTH_TOKEN_ENCODING=json`. | Keep the default. The `form` strategy stays as a fallback. |
| What does DCR return as `client_id`? | **The same fixed value, `swiggy-mcp`,** not a unique client per app. | Harmless. We still store it per redirect URI. |
| Initial lifetime | `expires_in` gives **5 days**, but the JWT's `exp - iat` is **15 days** (1,296,000 s). | Trust `expires_in`, the shorter one. Never compute expiry from JWT claims. |
| Lifetime after a refresh | **30 days.** `expires_in` and the JWT agree (2,592,000 s). | This resolves the docs' 5-vs-30 conflict: 5 days at login, 30 days after each refresh. |
| Is the refresh token equal to the access token? | **Yes**, both at login and after a refresh. | Rotating the access token rotates the refresh token too. Single-flight refresh is required, not optional. |
| Do the tokens rotate on refresh? | **Both rotate.** | Persist the newest token atomically (`EncryptedFileTokenStore`). |
| Is `iat` the issue time? | **Not reliably.** The refreshed token's `iat` was earlier than the login token's. | Never use `iat` in our logic. |
| Is there a `scope` in the token response? | **No.** The stored scope is empty. | Don't gate behaviour on the returned scope. |
| What is in the JWT claims? | `user_id`, `sid`, `session_data`, `meta`, `sub`, `token_type`, `exp`, `iat` | **The token itself is personal data.** It stays encrypted at rest and never appears in logs or traces. `token-info` prints claim names only. |
| Does the old refresh token stop working after rotation? | Not tested on purpose: testing it could log you out. | We assume yes. The single-flight lock covers it within one process. Separate processes (a CLI run plus a server) need the Redis `KeyedLock` before going multi-process. |
| Staging auth host | Pending the staging allowlist. | |

## Tool contract (`tools/list`, snapshots in `contracts/swiggy/`)
- **63 tools, not 62:** Food 20, Instamart **17**, Dineout 11, Scenes 15. The new tool is Instamart `add_gift_pack_to_cart` (it matches Swiggy's Nov 2026 gift-packs blog post). The docs index is stale.
- **No tool publishes an `outputSchema`.** The mock server's response shapes must come from the docs' reference pages and our own read-only calls, kept local.
- Every tool carries the annotations `read_only_hint`, `idempotent_hint`, `destructive_hint` and `open_world_hint`.
- **These annotations contradict our retry list.** Seven non-idempotent write tools are missing from `UNSAFE_TO_RETRY`:
  - `create_address` (Food and Instamart)
  - `update_food_cart`
  - `update_cart` (Instamart, marked destructive)
  - `add_gift_pack_to_cart`
  - `create_cart` (Dineout)
  - `create_event_cart`

  The docs call cart updates "safe", but the server says they are not idempotent. The conservative fix: auto-retry only tools that are read-only or idempotent per the live annotations, and keep the hard never-retry list on top.
- The snapshots contain no personal data (no phone numbers or emails), so they are safe to commit.
