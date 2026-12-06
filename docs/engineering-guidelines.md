# Zoya: engineering guidelines

Zoya is a personal agent (chat and Hinglish voice) for everyday tasks. Her first capability is ordering through Swiggy's official MCP servers: group ordering on Food, plus a thin voice-reorder slice. Other capabilities (reminders, calendar, email, ...) plug in later through the capability registry (ADR 0004). The full plan is in `PLAN.md`. Read the relevant section before starting work.

These rules apply to every change, whoever or whatever writes it.

## Locked stack decisions (change only via a new ADR in docs/adr/)
- Python 3.12 everywhere except the React web client. Tooling: uv, ruff, pyright strict, import-linter, pytest, Hypothesis.
- Agent core: LangGraph (StateGraph, subgraphs, `interrupt()`, PostgresSaver with EncryptedSerializer).
- Models: LangChain chat models behind our own `ChatModelFactory` port, configured by role in `config/models.yaml`. Gemini is the default; Groq, DeepSeek and others are added through the registry and a ProviderProfile. Never import a vendor SDK outside `infrastructure/llm/`.
- Voice: LiveKit Agents, wrapping the same compiled graph with `livekit.plugins.langchain.LLMAdapter` in custom stream mode.
- Observability: Langfuse (CallbackHandler, `@observe`, datasets, scores, a masking function).
- Storage: Postgres plus Redis, through Repository and Unit of Work.

## Design patterns and code quality (MUST)
The code must be high quality, modular, extensible and maintainable. Apply proper design patterns wherever they are needed. This is non-negotiable.
- Architecture: hexagonal (ports and adapters) with layers `domain` → `application` → `infrastructure` and `interfaces`, and one composition root, `bootstrap.py`. Dependencies point inward only. import-linter enforces this in CI.
- `domain/` is pure. It does no I/O and imports none of langchain, langgraph, mcp, sqlalchemy, redis, fastapi or livekit.
- Use the pattern map in PLAN.md §2.2 as the reference. Examples:
  - Strategy: provider profiles, solver, fee allocation, retention, graders.
  - Chain of Responsibility: the tool gateway handlers and the LLM fallback chain.
  - Decorator: retry, caching and tracing.
  - State: order and room FSMs.
  - Specification: diet, allergen and budget rules.
  - Anti-Corruption Layer: Swiggy DTOs mapped to domain objects.
  - Abstract Factory and Registry: models, speech, channels.
  - Repository and Unit of Work: persistence.
  - Saga and intent ledger: placement.
  - Command: tool calls.
  - Observer: domain events.
  - Builder: context.
  - Template Method: renderers.
- A pattern is used only when it serves a real variation point or invariant. Name that variation point in a docstring or ADR. Do not add speculative abstraction.
- Rules: inject dependencies through constructors; no global singletons. Use frozen value objects (`Money` in integer paise, never float). Use a typed error hierarchy and no bare `except`. Keep functions short and single-purpose, and avoid god classes. No `Any` in domain or application code.
- Every new module comes with tests at its layer: unit or property tests for domain, fake ports for application, contract tests for infrastructure.

## Safety invariants (enforced in code, never only in prompts)
1. The model has no handle on place, confirm, payment or address-mutation tools. Placement needs a human-minted, single-use approval token bound to the cart hash, and the cart is re-fetched before placing.
2. The ₹1000 cap is checked on `pricing.to_pay` from a fresh `get_food_cart`.
3. Every user-facing number traces to a tool `Fact`. The number verifier runs on chat and voice output.
4. Tool output is untrusted. Use structured fields only, run the quarantine extractor on free text, and render escaped.
5. Place calls run at most once, after an intent is written to the ledger. An unknown outcome is reconciled through order status, never blindly retried.
6. LangGraph side effects go in nodes after a dedicated `interrupt()` node, because nodes re-run from the top on resume.
7. Never claim the agent can cancel or refund. Never ask for a UPI ID. Never send personal data to free-tier LLMs.

## Data handling
- Every stored record carries a `DataClass` tag:
  - `SYNTHETIC`: store and analyse freely.
  - `STAGING`: local only, never committed.
  - `PERSONAL`: consent, minimal retention, deletable, never committed.
- Eval fixtures are synthetic. Never commit real Swiggy responses, tokens or personal data.

## Working conventions
- Each feature needs its eval or test written before it (PLAN.md §13).
- Each significant decision gets an ADR in `docs/adr/`.
- Never run anything that can place a real order outside the explicit manual demo script.
