# ADR 0001: Hexagonal architecture with enforced layers

- Status: accepted (2026-12-06)

## Context
Several parts of this project must be swappable: the LLM provider (Gemini now, Groq or DeepSeek later), the Swiggy backend (prod, staging, or the mock for evals), storage (files now, Postgres later) and speech providers. Safety rules also have to hold no matter which adapter is plugged in. Code quality is part of what the portfolio is judged on.

## Decision
- Use the layers `domain` → `application` (use cases, ports, LangGraph graphs) → `infrastructure` (adapters) → `bootstrap` (composition root) → `interfaces` (CLI, API, channels). Dependencies point inward only.
- `domain` is pure: no I/O and no framework imports. `application` depends on Protocols (ports), never on vendor SDKs.
- import-linter enforces both rules in CI (`.importlinter`), and pyright runs in strict mode.
- A pattern is used only where it serves a named variation point. The full map is in PLAN.md §2.2. Day 1 uses:
  - Ports and Adapters: `OAuthProvider`, `TokenStore`, `McpToolClient`, `Clock`, `KeyedLock`.
  - Strategy: `RetryPolicy`, and the token request encoding.
  - Decorator: `RetryingOAuthProvider`.
  - Anti-Corruption Layer: SDK, HTTP and JSON-RPC errors become a typed error hierarchy, and SDK objects become `ToolDescriptor`/`ToolResult`.
  - Command: one CLI handler per subcommand.
  - Composition Root: `bootstrap.AppContext`.

## Consequences
- Moving to MCP SDK 2.x touched only `infrastructure/swiggy/mcp_pool.py`. The mcp 1.x → 2.x rename is exactly the kind of change this boundary is for.
- Each layer needs a little more code, but tests need no network: 72 tests run in about 3 s.
