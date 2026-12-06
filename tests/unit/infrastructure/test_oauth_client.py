import json
from collections.abc import AsyncIterator
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx

from swiggy_agent.application.ports.auth import ClientRegistration
from swiggy_agent.domain.errors import (
    OAuthProtocolError,
    RateLimited,
    ReauthRequired,
    TransientUpstreamError,
)
from swiggy_agent.infrastructure.swiggy.oauth import SwiggyOAuthClient, TokenEncoding
from tests.fakes import T0, FakeClock

BASE = "https://mcp.test/auth"
REG = ClientRegistration("cid-1", "http://localhost:8765/callback")
TOKEN_OK = {
    "access_token": "acc",
    "refresh_token": "ref",
    "expires_in": 432000,
    "token_type": "Bearer",
    "scope": "mcp:tools mcp:resources",
}


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as client:
        yield client


def _client(http: httpx.AsyncClient, encoding: TokenEncoding = "json") -> SwiggyOAuthClient:
    return SwiggyOAuthClient(
        http=http,
        auth_base_url=BASE,
        scope="mcp:tools",
        client_name="test",
        clock=FakeClock(),
        token_encoding=encoding,
    )


@respx.mock
async def test_register_sends_public_client_metadata(http: httpx.AsyncClient) -> None:
    route = respx.post(f"{BASE}/register").respond(201, json={"client_id": "cid-9"})
    reg = await _client(http).register_client("http://localhost:8765/callback")
    assert reg == ClientRegistration("cid-9", "http://localhost:8765/callback")
    sent = json.loads(route.calls[0].request.content)
    assert sent["token_endpoint_auth_method"] == "none"
    assert sent["redirect_uris"] == ["http://localhost:8765/callback"]


async def test_authorization_url_has_pkce_s256_and_state(http: httpx.AsyncClient) -> None:
    q = parse_qs(urlsplit(_client(http).authorization_url(REG, "chal", "st8")).query)
    assert q["code_challenge_method"] == ["S256"]
    assert q["code_challenge"] == ["chal"]
    assert q["state"] == ["st8"]
    assert q["scope"] == ["mcp:tools"]
    assert q["client_id"] == ["cid-1"]


@respx.mock
async def test_exchange_posts_json_by_default(http: httpx.AsyncClient) -> None:
    route = respx.post(f"{BASE}/token").respond(200, json=TOKEN_OK)
    tokens = await _client(http).exchange_code(REG, "code-1", "verifier-1")
    body = json.loads(route.calls[0].request.content)
    assert body["grant_type"] == "authorization_code"
    assert body["code_verifier"] == "verifier-1"
    assert tokens.access_token == "acc"
    assert (tokens.expires_at - T0).total_seconds() == 432000
    assert tokens.scope == ("mcp:tools", "mcp:resources")


@respx.mock
async def test_form_encoding_strategy(http: httpx.AsyncClient) -> None:
    route = respx.post(f"{BASE}/token").respond(200, json=TOKEN_OK)
    await _client(http, "form").refresh(REG, "ref-0")
    request = route.calls[0].request
    assert request.headers["content-type"].startswith("application/x-www-form-urlencoded")
    assert parse_qs(request.content.decode())["grant_type"] == ["refresh_token"]


@pytest.mark.parametrize(
    ("status", "body", "headers", "error"),
    [
        (400, {"error": "invalid_grant"}, {}, ReauthRequired),
        (419, {}, {}, ReauthRequired),
        (400, {"error": "invalid_request"}, {}, OAuthProtocolError),
        (500, {"error": "server_error"}, {}, TransientUpstreamError),
        (429, {}, {"Retry-After": "12"}, RateLimited),
        (200, {"token_type": "Bearer"}, {}, OAuthProtocolError),
    ],
)
@respx.mock
async def test_refresh_error_mapping(
    http: httpx.AsyncClient,
    status: int,
    body: dict[str, str],
    headers: dict[str, str],
    error: type[Exception],
) -> None:
    respx.post(f"{BASE}/token").respond(status, json=body, headers=headers)
    with pytest.raises(error) as info:
        await _client(http).refresh(REG, "ref-0")
    if isinstance(info.value, RateLimited):
        assert info.value.retry_after_s == 12


@respx.mock
async def test_network_failure_is_transient(http: httpx.AsyncClient) -> None:
    respx.post(f"{BASE}/token").mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(TransientUpstreamError):
        await _client(http).refresh(REG, "ref-0")
