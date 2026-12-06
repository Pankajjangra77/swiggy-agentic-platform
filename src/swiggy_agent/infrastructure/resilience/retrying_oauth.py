"""Decorator that adds the retry policy to any ``OAuthProvider``.

Retries live here rather than in the HTTP adapter, so the adapter stays a thin translation layer
and the policy can be configured, or switched off in tests, from the composition root.
Registration and code exchange are not retried: a code is single-use, so replaying one would
only produce an ``invalid_grant`` error.
"""

from __future__ import annotations

from swiggy_agent.application.ports.auth import ClientRegistration, OAuthProvider, TokenSet
from swiggy_agent.infrastructure.resilience.retry import Retrier


class RetryingOAuthProvider:
    def __init__(self, inner: OAuthProvider, retrier: Retrier) -> None:
        self._inner = inner
        self._retrier = retrier

    async def register_client(self, redirect_uri: str) -> ClientRegistration:
        return await self._inner.register_client(redirect_uri)

    def authorization_url(
        self, registration: ClientRegistration, code_challenge: str, state: str
    ) -> str:
        return self._inner.authorization_url(registration, code_challenge, state)

    async def exchange_code(
        self, registration: ClientRegistration, code: str, code_verifier: str
    ) -> TokenSet:
        return await self._inner.exchange_code(registration, code, code_verifier)

    async def refresh(self, registration: ClientRegistration, refresh_token: str) -> TokenSet:
        return await self._retrier.run(lambda: self._inner.refresh(registration, refresh_token))
