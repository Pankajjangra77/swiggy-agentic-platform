"""Composition root: the only place that knows which concrete adapter backs which port.

Swapping an implementation (Postgres token store, Redis lock, the mock Swiggy server) is a
change here and nowhere else.
"""

from __future__ import annotations

from contextlib import AsyncExitStack
from dataclasses import dataclass
from types import TracebackType

import httpx

from swiggy_agent.application.ports.mcp import McpToolClient
from swiggy_agent.application.services.login import LoginService
from swiggy_agent.application.services.token_manager import TokenManager
from swiggy_agent.config import Settings
from swiggy_agent.domain.errors import ConfigurationError
from swiggy_agent.domain.ids import UserHash
from swiggy_agent.infrastructure.resilience.retry import Retrier, RetryPolicy
from swiggy_agent.infrastructure.resilience.retrying_oauth import RetryingOAuthProvider
from swiggy_agent.infrastructure.security.envelope import EnvelopeCipher
from swiggy_agent.infrastructure.security.file_stores import (
    EncryptedFileTokenStore,
    JsonFileRegistrationStore,
)
from swiggy_agent.infrastructure.swiggy.mcp_pool import McpSessionPool
from swiggy_agent.infrastructure.swiggy.oauth import SwiggyOAuthClient
from swiggy_agent.infrastructure.system import InMemoryKeyedLock, SystemClock


@dataclass(frozen=True, slots=True)
class Container:
    settings: Settings
    login: LoginService
    tokens: TokenManager
    mcp: McpToolClient

    def user_for(self, subject: str) -> UserHash:
        return UserHash.from_subject(subject, self.settings.pepper)


class AppContext:
    """Async context manager that builds the container and closes its resources on exit."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._stack = AsyncExitStack()

    async def __aenter__(self) -> Container:
        _validate(self._settings)
        s = self._settings
        clock = SystemClock()
        policy = RetryPolicy()
        http = await self._stack.enter_async_context(httpx.AsyncClient(timeout=s.http_timeout_s))
        oauth = RetryingOAuthProvider(
            SwiggyOAuthClient(
                http=http,
                auth_base_url=s.auth_base_url,
                scope=s.oauth_scope,
                client_name=s.oauth_client_name,
                clock=clock,
                token_encoding=s.oauth_token_encoding,
            ),
            Retrier(policy),
        )
        env_dir = s.data_dir / s.swiggy_env.value
        token_store = EncryptedFileTokenStore(env_dir / "tokens", EnvelopeCipher(s.master_keys))
        registrations = JsonFileRegistrationStore(env_dir / "oauth_client.json")
        token_manager = TokenManager(
            provider=oauth,
            tokens=token_store,
            registrations=registrations,
            redirect_uri=s.redirect_uri,
            clock=clock,
            locks=InMemoryKeyedLock(),
        )
        pool = McpSessionPool(
            base_url=s.mcp_base_url,
            tokens=token_manager,
            retry_policy=policy,
            timeout_s=s.http_timeout_s,
        )
        self._stack.push_async_callback(pool.aclose)
        login = LoginService(
            provider=oauth,
            tokens=token_store,
            registrations=registrations,
            redirect_uri=s.redirect_uri,
        )
        return Container(settings=s, login=login, tokens=token_manager, mcp=pool)

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self._stack.aclose()


def _validate(settings: Settings) -> None:
    missing = [
        name
        for name, ok in (
            ("SWIGGY_AGENT_VAULT_MASTER_KEYS", bool(settings.master_keys)),
            ("SWIGGY_AGENT_USER_HASH_PEPPER", len(settings.pepper) >= 16),
        )
        if not ok
    ]
    if missing:
        raise ConfigurationError(
            f"missing or too short: {', '.join(missing)}. Run `swiggy-agent keygen` to create them."
        )
