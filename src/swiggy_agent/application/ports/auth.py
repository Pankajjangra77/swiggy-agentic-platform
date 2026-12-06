"""Ports for authentication: the OAuth server, token storage, and access-token supply.

Small, single-purpose Protocols (interface segregation): the MCP adapter only needs
``AccessTokenProvider``, while login needs ``OAuthProvider`` and the stores.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Protocol

from swiggy_agent.domain.ids import UserHash


@dataclass(frozen=True, slots=True)
class TokenSet:
    """OAuth tokens for one user. Token values are excluded from repr so they never hit logs."""

    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    expires_at: datetime
    scope: tuple[str, ...] = ()

    def seconds_left(self, now: datetime) -> float:
        return (self.expires_at - now).total_seconds()

    def with_refresh_fallback(self, previous: TokenSet) -> TokenSet:
        """Keep the previous refresh token when the server did not send a new one."""
        if self.refresh_token:
            return self
        return replace(self, refresh_token=previous.refresh_token)


@dataclass(frozen=True, slots=True)
class ClientRegistration:
    """Result of Dynamic Client Registration (RFC 7591). Public client: no secret."""

    client_id: str
    redirect_uri: str


class OAuthProvider(Protocol):
    """The authorization server (Swiggy's /auth endpoints)."""

    async def register_client(self, redirect_uri: str) -> ClientRegistration: ...

    def authorization_url(
        self, registration: ClientRegistration, code_challenge: str, state: str
    ) -> str: ...

    async def exchange_code(
        self, registration: ClientRegistration, code: str, code_verifier: str
    ) -> TokenSet: ...

    async def refresh(self, registration: ClientRegistration, refresh_token: str) -> TokenSet: ...


class TokenStore(Protocol):
    """Persists the newest TokenSet per user. Implementations must write atomically."""

    async def load(self, user: UserHash) -> TokenSet | None: ...

    async def save(self, user: UserHash, tokens: TokenSet) -> None: ...

    async def delete(self, user: UserHash) -> None: ...


class RegistrationStore(Protocol):
    """Persists our OAuth client registration so we register once, not on every login."""

    async def load(self, redirect_uri: str) -> ClientRegistration | None: ...

    async def save(self, registration: ClientRegistration) -> None: ...


class AccessTokenProvider(Protocol):
    """What transport adapters need: a valid bearer token, and a way to replace a rejected one."""

    async def access_token(self, user: UserHash) -> str: ...

    async def force_refresh(self, user: UserHash, rejected_access_token: str) -> str: ...
