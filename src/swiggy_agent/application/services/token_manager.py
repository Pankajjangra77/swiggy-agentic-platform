"""Supplies valid access tokens and refreshes them safely.

Swiggy rotates the refresh token on every refresh. If two coroutines refreshed at the same time,
the second would present an already-rotated token and could lock the user out. Refreshes are
therefore single-flight per user: one refresh runs under a per-user lock, and waiters re-read
the store and reuse its result.
"""

from __future__ import annotations

from swiggy_agent.application.ports.auth import (
    OAuthProvider,
    RegistrationStore,
    TokenSet,
    TokenStore,
)
from swiggy_agent.application.ports.system import Clock, KeyedLock
from swiggy_agent.domain.errors import ReauthRequired
from swiggy_agent.domain.ids import UserHash

DEFAULT_REFRESH_MARGIN_S = 60.0  # docs: refresh when 60 s or less remain


class TokenManager:
    """Implements ``AccessTokenProvider`` on top of the OAuth and storage ports."""

    def __init__(
        self,
        *,
        provider: OAuthProvider,
        tokens: TokenStore,
        registrations: RegistrationStore,
        redirect_uri: str,
        clock: Clock,
        locks: KeyedLock,
        refresh_margin_s: float = DEFAULT_REFRESH_MARGIN_S,
    ) -> None:
        self._provider = provider
        self._tokens = tokens
        self._registrations = registrations
        self._redirect_uri = redirect_uri
        self._clock = clock
        self._locks = locks
        self._margin = refresh_margin_s

    async def access_token(self, user: UserHash) -> str:
        tokens = await self._load_or_raise(user)
        if self._is_fresh(tokens):
            return tokens.access_token
        return (await self._refresh_once(user, stale_access=tokens.access_token)).access_token

    async def force_refresh(self, user: UserHash, rejected_access_token: str) -> str:
        """Called after a 401: replace ``rejected_access_token`` unless someone already did."""
        return (await self._refresh_once(user, stale_access=rejected_access_token)).access_token

    async def current(self, user: UserHash) -> TokenSet | None:
        return await self._tokens.load(user)

    async def _refresh_once(self, user: UserHash, *, stale_access: str) -> TokenSet:
        async with self._locks.hold(f"token-refresh:{user.value}"):
            latest = await self._load_or_raise(user)
            if latest.access_token != stale_access and self._is_fresh(latest):
                return latest  # another coroutine refreshed while we waited
            if not latest.refresh_token:
                raise ReauthRequired("no refresh token stored; log in again")
            registration = await self._registrations.load(self._redirect_uri)
            if registration is None:
                raise ReauthRequired("no OAuth client registration; log in again")
            try:
                fresh = await self._provider.refresh(registration, latest.refresh_token)
            except ReauthRequired:
                await self._tokens.delete(user)  # rotated or revoked: the stored token is dead
                raise
            fresh = fresh.with_refresh_fallback(latest)
            await self._tokens.save(user, fresh)
            return fresh

    async def _load_or_raise(self, user: UserHash) -> TokenSet:
        tokens = await self._tokens.load(user)
        if tokens is None:
            raise ReauthRequired(f"no stored login for user {user}")
        return tokens

    def _is_fresh(self, tokens: TokenSet) -> bool:
        return tokens.seconds_left(self._clock.now()) > self._margin
