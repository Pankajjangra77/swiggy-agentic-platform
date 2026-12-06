"""OAuth 2.1 authorization-code + PKCE login as a two-step use case.

``start`` returns the URL to open. The user then types their phone number and OTP on Swiggy's
page; we never see or handle the OTP. ``complete`` verifies ``state`` and stores the tokens.
The interface layer (CLI or web) owns the browser and the redirect listener.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass, field

from swiggy_agent.application.ports.auth import (
    ClientRegistration,
    OAuthProvider,
    RegistrationStore,
    TokenSet,
    TokenStore,
)
from swiggy_agent.application.services.pkce import PkcePair, new_state
from swiggy_agent.domain.errors import OAuthProtocolError
from swiggy_agent.domain.ids import UserHash


@dataclass(frozen=True, slots=True)
class LoginAttempt:
    authorization_url: str
    state: str = field(repr=False)
    pkce: PkcePair = field(repr=False)
    registration: ClientRegistration


class LoginService:
    def __init__(
        self,
        *,
        provider: OAuthProvider,
        tokens: TokenStore,
        registrations: RegistrationStore,
        redirect_uri: str,
    ) -> None:
        self._provider = provider
        self._tokens = tokens
        self._registrations = registrations
        self._redirect_uri = redirect_uri

    async def start(self) -> LoginAttempt:
        registration = await self._registration()
        pkce, state = PkcePair.generate(), new_state()
        url = self._provider.authorization_url(registration, pkce.challenge, state)
        return LoginAttempt(url, state, pkce, registration)

    async def complete(
        self, attempt: LoginAttempt, *, user: UserHash, code: str, returned_state: str
    ) -> TokenSet:
        if not hmac.compare_digest(attempt.state, returned_state):
            raise OAuthProtocolError("OAuth state mismatch: possible CSRF, login aborted")
        tokens = await self._provider.exchange_code(
            attempt.registration, code=code, code_verifier=attempt.pkce.verifier
        )
        await self._tokens.save(user, tokens)
        return tokens

    async def logout(self, user: UserHash) -> None:
        await self._tokens.delete(user)

    async def _registration(self) -> ClientRegistration:
        existing = await self._registrations.load(self._redirect_uri)
        if existing is not None:
            return existing
        registration = await self._provider.register_client(self._redirect_uri)
        await self._registrations.save(registration)
        return registration
