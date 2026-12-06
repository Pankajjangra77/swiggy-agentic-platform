# Zoya

Zoya is a personal agent for everyday tasks, by chat and Hinglish voice. Every irreversible action needs your tap.

**First capability: ordering through Swiggy.** Zoya works over Swiggy's official MCP servers. The focus is group ordering on Food, plus Hinglish voice reorder ("wahi jo last Friday mangaya tha, bas extra raita"). Dineout and event tickets come next. Later capabilities (reminders, calendar, email) will plug into the same core: approval gate, tool gateway, consent-based memory, voice and evals. See [ADR 0004](docs/adr/0004-zoya-capability-architecture.md).

Orders are placed through Swiggy. Prices, availability and ETAs always come from Swiggy's own tools.

- Plan: [PLAN.md](PLAN.md)
- Engineering rules: [docs/engineering-guidelines.md](docs/engineering-guidelines.md)

> Status: **Day 1 of 10.** Foundations are in place: OAuth, the token vault, the MCP client and CI. The conversational agent is not built yet.

## Quick start

```bash
uv sync
uv run swiggy-agent keygen            # paste both lines into a new .env (see .env.example)
uv run swiggy-agent login             # browser: enter phone + OTP on Swiggy's page
uv run swiggy-agent token-info        # token facts (never prints token values)
uv run swiggy-agent snapshot-tools    # tools/list for all 4 servers -> contracts/swiggy/*.json
```

Every command so far is read-only. Nothing here can place an order.

## Checks

```bash
uv run ruff check src tests && uv run pyright && uv run lint-imports && uv run pytest
SWIGGY_CONTRACT=1 uv run pytest -m contract   # live, read-only checks against Swiggy
```

## Architecture
Hexagonal layers, enforced by import-linter: `domain` (pure) ← `application` (use cases, ports) ← `infrastructure` (adapters) ← `bootstrap` (composition root) ← `interfaces`. See [docs/adr](docs/adr).
