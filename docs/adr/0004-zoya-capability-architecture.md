# ADR 0004: Zoya, a personal agent with Swiggy as her first capability

- Status: accepted (2026-12-07)

## Context
The project started as an agent for Swiggy services. The longer-term goal is **Zoya**, a personal agent for everyday tasks: ordering food, booking tables and show tickets, and later reminders, calendar and email. A general personal assistant is a crowded space. Zoya's edge is reliability, safety and measured behaviour, in a Hinglish-first Indian context, not breadth.

## Decision
- **Identity:** the agent is named Zoya. The persona lives in prompts and voice only. Safety rules never depend on it. Zoya always says she is an AI, and she keeps Swiggy's branding visible on everything she orders through Swiggy, as Swiggy's terms require.
- **Shared core:** these are capability-agnostic:
  - the approval gate ("no irreversible action without a human tap"), which applies equally to placing an order, sending an email or deleting an event;
  - the tool gateway pipeline;
  - consent-based memory and the data-class retention rules;
  - the model provider layer, voice, observability and evals.
- **Capabilities are plugins.** Each one registers through a capability registry (Registry plus Abstract Factory), and brings:
  - its tool connections (for Swiggy: the four MCP servers);
  - its tool cards and policies (allowlists, caps, never-retry lists);
  - its LangGraph subgraphs, registered with the top-level intent router;
  - its eval scenarios.
- **Scope:** v1 (the 10-day plan) builds **only** the Swiggy capability. Nothing for calendar or email is built speculatively. The core just must not hard-code Swiggy where a capability boundary belongs.
- **Code naming:** the Python package stays `swiggy_agent` for now. Moving to a `zoya` core with `zoya/capabilities/swiggy/` happens when the capability registry is introduced, in a separate change.

## Consequences
- New capabilities need no changes to the safety core. They are measured by the same eval harness.
- Email and calendar bring stronger privacy duties, provider OAuth verification, and a larger prompt-injection surface (incoming mail). Each needs its own threat model before it is built.
