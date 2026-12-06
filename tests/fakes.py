"""In-memory fakes for the ports. Shared by the application and integration tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from swiggy_agent.application.ports.auth import ClientRegistration, TokenSet
from swiggy_agent.domain.errors import ReauthRequired
from swiggy_agent.domain.ids import UserHash

PEPPER = b"test-pepper-0123456789"
T0 = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def user(subject: str = "alice") -> UserHash:
    return UserHash.from_subject(subject, PEPPER)


def tokens(access: str = "a1", refresh: str | None = "r1", *, ttl_s: float = 3600) -> TokenSet:
    return TokenSet(access, refresh, T0 + timedelta(seconds=ttl_s), ("mcp:tools",))


class FakeClock:
    def __init__(self, now: datetime = T0) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)


class MemoryTokenStore:
    def __init__(self) -> None:
        self.data: dict[str, TokenSet] = {}

    async def load(self, user: UserHash) -> TokenSet | None:
        return self.data.get(user.value)

    async def save(self, user: UserHash, tokens: TokenSet) -> None:
        self.data[user.value] = tokens

    async def delete(self, user: UserHash) -> None:
        self.data.pop(user.value, None)


class MemoryRegistrationStore:
    def __init__(self, registration: ClientRegistration | None = None) -> None:
        self.data: dict[str, ClientRegistration] = {}
        if registration:
            self.data[registration.redirect_uri] = registration

    async def load(self, redirect_uri: str) -> ClientRegistration | None:
        return self.data.get(redirect_uri)

    async def save(self, registration: ClientRegistration) -> None:
        self.data[registration.redirect_uri] = registration


class FakeOAuth:
    """Rotates tokens on every refresh: r1 -> (a2, r2) -> (a3, r3) ..."""

    def __init__(self, *, refresh_delay_s: float = 0.0, fail_with: Exception | None = None) -> None:
        self.refresh_calls = 0
        self.registrations = 0
        self.exchanged: list[tuple[str, str]] = []
        self._delay = refresh_delay_s
        self._fail = fail_with
        self.omit_refresh_token = False

    async def register_client(self, redirect_uri: str) -> ClientRegistration:
        self.registrations += 1
        return ClientRegistration(
            client_id=f"client-{self.registrations}", redirect_uri=redirect_uri
        )

    def authorization_url(
        self, registration: ClientRegistration, code_challenge: str, state: str
    ) -> str:
        return f"https://auth.test/authorize?client_id={registration.client_id}&state={state}"

    async def exchange_code(
        self, registration: ClientRegistration, code: str, code_verifier: str
    ) -> TokenSet:
        self.exchanged.append((code, code_verifier))
        return tokens("a-login", "r-login", ttl_s=432000)

    async def refresh(self, registration: ClientRegistration, refresh_token: str) -> TokenSet:
        self.refresh_calls += 1
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._fail:
            raise self._fail
        n = self.refresh_calls + 1
        return tokens(f"a{n}", None if self.omit_refresh_token else f"r{n}", ttl_s=432000)


class StaticTokens:
    """AccessTokenProvider fake for transport tests: 'stale' first, 'fresh' after a refresh."""

    def __init__(self, initial: str = "stale", refreshed: str = "fresh") -> None:
        self.current = initial
        self._refreshed = refreshed
        self.force_refresh_calls = 0
        self.raise_reauth = False

    async def access_token(self, user: UserHash) -> str:
        if self.raise_reauth:
            raise ReauthRequired("test: no login")
        return self.current

    async def force_refresh(self, user: UserHash, rejected_access_token: str) -> str:
        self.force_refresh_calls += 1
        self.current = self._refreshed
        return self.current
