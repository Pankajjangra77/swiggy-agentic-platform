"""httpx2 auth flow for the MCP transport: attach a bearer token, refresh once on a 401.

The MCP SDK hides HTTP status codes behind generic errors. ``ResponseObserver`` records the last
status and Retry-After so the pool can turn failures into typed errors (429 to RateLimited,
419 to ReauthRequired, ...).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass

import httpx2

from swiggy_agent.application.ports.auth import AccessTokenProvider
from swiggy_agent.domain.ids import UserHash


@dataclass(slots=True)
class ResponseObserver:
    last_status: int | None = None
    retry_after_s: float | None = None

    def record(self, response: httpx2.Response) -> None:
        self.last_status = response.status_code
        raw = response.headers.get("Retry-After")
        try:
            self.retry_after_s = float(raw) if raw is not None else None
        except ValueError:
            self.retry_after_s = None

    def reset(self) -> None:
        self.last_status = None
        self.retry_after_s = None


class BearerTokenAuth(httpx2.Auth):
    def __init__(
        self, *, user: UserHash, tokens: AccessTokenProvider, observer: ResponseObserver
    ) -> None:
        self._user = user
        self._tokens = tokens
        self._observer = observer

    async def async_auth_flow(
        self, request: httpx2.Request
    ) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        token = await self._tokens.access_token(self._user)
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        self._observer.record(response)
        if response.status_code == 401:
            token = await self._tokens.force_refresh(self._user, rejected_access_token=token)
            request.headers["Authorization"] = f"Bearer {token}"
            response = yield request
            self._observer.record(response)
