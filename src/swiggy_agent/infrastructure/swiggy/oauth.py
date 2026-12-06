"""Adapter for Swiggy's OAuth 2.1 authorization server.

Endpoints and capabilities were checked against /.well-known/oauth-authorization-server on
2026-12-06: S256 only, public clients allowed (``token_endpoint_auth_methods: none``).
Swiggy's docs show token requests as JSON bodies, while RFC 6749 uses form encoding. The
encoding is a setting, so we can switch if the server disagrees (see ADR 0002).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any, Literal
from urllib.parse import urlencode

import httpx

from swiggy_agent.application.ports.auth import ClientRegistration, TokenSet
from swiggy_agent.application.ports.system import Clock
from swiggy_agent.domain.errors import (
    OAuthProtocolError,
    RateLimited,
    ReauthRequired,
    TransientUpstreamError,
)

TokenEncoding = Literal["json", "form"]


class SwiggyOAuthClient:
    """Implements the ``OAuthProvider`` port with an injected ``httpx.AsyncClient``."""

    def __init__(
        self,
        *,
        http: httpx.AsyncClient,
        auth_base_url: str,
        scope: str,
        client_name: str,
        clock: Clock,
        token_encoding: TokenEncoding = "json",  # noqa: S107 (not a secret)
    ) -> None:
        base = auth_base_url.rstrip("/")
        self._authorize_url = f"{base}/authorize"
        self._token_url = f"{base}/token"
        self._register_url = f"{base}/register"
        self._http = http
        self._scope = scope
        self._client_name = client_name
        self._clock = clock
        self._encoding: TokenEncoding = token_encoding

    async def register_client(self, redirect_uri: str) -> ClientRegistration:
        body = {
            "client_name": self._client_name,
            "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            # Public client: "none" is an auth method name, not a secret.
            "token_endpoint_auth_method": "none",  # nosec B105
            "scope": self._scope,
        }
        data = await self._post(self._register_url, body, encoding="json")
        client_id = data.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise OAuthProtocolError("registration response has no client_id")
        return ClientRegistration(client_id=client_id, redirect_uri=redirect_uri)

    def authorization_url(
        self, registration: ClientRegistration, code_challenge: str, state: str
    ) -> str:
        query = {
            "response_type": "code",
            "client_id": registration.client_id,
            "redirect_uri": registration.redirect_uri,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "state": state,
            "scope": self._scope,
        }
        return f"{self._authorize_url}?{urlencode(query)}"

    async def exchange_code(
        self, registration: ClientRegistration, code: str, code_verifier: str
    ) -> TokenSet:
        body = {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": registration.redirect_uri,
            "client_id": registration.client_id,
        }
        return self._to_tokens(await self._post(self._token_url, body, encoding=self._encoding))

    async def refresh(self, registration: ClientRegistration, refresh_token: str) -> TokenSet:
        body = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": registration.client_id,
        }
        return self._to_tokens(await self._post(self._token_url, body, encoding=self._encoding))

    async def _post(
        self, url: str, body: Mapping[str, Any], *, encoding: TokenEncoding
    ) -> dict[str, Any]:
        try:
            if encoding == "json":
                response = await self._http.post(url, json=dict(body))
            else:
                response = await self._http.post(url, data=dict(body))
        except httpx.TransportError as exc:
            raise TransientUpstreamError(f"OAuth server unreachable: {type(exc).__name__}") from exc
        return _parse_response(response)

    def _to_tokens(self, data: Mapping[str, Any]) -> TokenSet:
        access = data.get("access_token")
        expires_in = data.get("expires_in")
        if not isinstance(access, str) or not isinstance(expires_in, int | float):
            raise OAuthProtocolError("token response missing access_token or expires_in")
        refresh = data.get("refresh_token")
        scope = data.get("scope", "")
        return TokenSet(
            access_token=access,
            refresh_token=refresh if isinstance(refresh, str) else None,
            expires_at=self._clock.now() + timedelta(seconds=float(expires_in)),
            scope=tuple(str(scope).split()),
        )


def _parse_response(response: httpx.Response) -> dict[str, Any]:
    """Map HTTP outcomes onto the typed error hierarchy (the anti-corruption step)."""
    status = response.status_code
    if status == 429:
        raise RateLimited("OAuth server rate limited", _retry_after(response))
    if status >= 500:
        raise TransientUpstreamError(f"OAuth server error {status}")
    payload = _json_or_empty(response)
    if 200 <= status < 300:
        return payload
    error = str(payload.get("error", "")) or f"http_{status}"
    if error == "invalid_grant" or status in (401, 419):
        raise ReauthRequired(f"OAuth rejected the grant ({error}); log in again")
    raise OAuthProtocolError(f"OAuth request rejected: {error}")


def _json_or_empty(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}  # pyright: ignore[reportUnknownVariableType]


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    try:
        return float(raw) if raw is not None else None
    except ValueError:
        return None
