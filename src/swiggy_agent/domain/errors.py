"""Typed error hierarchy shared by every layer.

Callers branch on the error *type* (retry it, re-authenticate, or surface it to the user)
rather than on status codes or message strings, so the transport details stay inside adapters.
"""

from __future__ import annotations


class SwiggyAgentError(Exception):
    """Root of every error raised by this package."""


class DomainError(SwiggyAgentError):
    """A business rule was broken (e.g. an illegal state transition)."""


class PolicyViolation(DomainError):
    """A safety policy blocked an action (cap exceeded, missing approval, ...)."""


class ConfigurationError(SwiggyAgentError):
    """The application is misconfigured (missing key, bad URL, ...)."""


class UpstreamError(SwiggyAgentError):
    """Something outside our process (Swiggy MCP, OAuth server, LLM) failed."""


class TransientUpstreamError(UpstreamError):
    """A failure that is safe to retry for idempotent operations (timeouts, 5xx)."""


class RateLimited(TransientUpstreamError):
    """HTTP 429 / JSON-RPC -32000. Wait for ``retry_after_s`` instead of normal backoff."""

    def __init__(self, message: str, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class AuthError(UpstreamError):
    """Base for authentication and authorisation failures."""


class ReauthRequired(AuthError):
    """The user must log in again with phone + OTP (no token, invalid_grant, 419, ...)."""


class ScopeInsufficient(AuthError):
    """HTTP 403: the granted scope does not cover the request."""


class OAuthProtocolError(AuthError):
    """The OAuth server rejected a malformed request. Bug on our side, do not retry."""


class OutcomeUnknown(UpstreamError):
    """A call that is unsafe to retry failed in flight, so we cannot tell whether it took effect.

    Never retry. Reconcile by checking order status (e.g. ``get_food_orders``).
    """

    def __init__(self, tool: str, message: str) -> None:
        super().__init__(f"{tool}: outcome unknown ({message})")
        self.tool = tool


class ToolCallFailed(UpstreamError):
    """An MCP tool returned an error result. Not retried automatically."""

    def __init__(self, tool: str, message: str) -> None:
        super().__init__(f"{tool}: {message}")
        self.tool = tool
