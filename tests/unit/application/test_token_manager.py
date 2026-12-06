import asyncio

import pytest

from swiggy_agent.application.ports.auth import ClientRegistration
from swiggy_agent.application.services.token_manager import TokenManager
from swiggy_agent.domain.errors import ReauthRequired
from swiggy_agent.infrastructure.system import InMemoryKeyedLock
from tests.fakes import (
    FakeClock,
    FakeOAuth,
    MemoryRegistrationStore,
    MemoryTokenStore,
    tokens,
    user,
)

REDIRECT = "http://localhost:8765/callback"


def _manager(oauth: FakeOAuth, store: MemoryTokenStore, clock: FakeClock) -> TokenManager:
    return TokenManager(
        provider=oauth,
        tokens=store,
        registrations=MemoryRegistrationStore(ClientRegistration("cid", REDIRECT)),
        redirect_uri=REDIRECT,
        clock=clock,
        locks=InMemoryKeyedLock(),
    )


async def test_fresh_token_is_returned_without_refresh() -> None:
    oauth, store, clock = FakeOAuth(), MemoryTokenStore(), FakeClock()
    store.data[user().value] = tokens(ttl_s=3600)
    assert await _manager(oauth, store, clock).access_token(user()) == "a1"
    assert oauth.refresh_calls == 0


@pytest.mark.parametrize("ttl", [60, 30, 0, -100])
async def test_refreshes_at_or_below_60s_margin_and_persists_rotation(ttl: float) -> None:
    oauth, store, clock = FakeOAuth(), MemoryTokenStore(), FakeClock()
    store.data[user().value] = tokens(ttl_s=ttl)
    token = await _manager(oauth, store, clock).access_token(user())
    assert (token, oauth.refresh_calls) == ("a2", 1)
    assert store.data[user().value].refresh_token == "r2"


async def test_concurrent_callers_trigger_exactly_one_refresh() -> None:
    oauth, store, clock = FakeOAuth(refresh_delay_s=0.05), MemoryTokenStore(), FakeClock()
    store.data[user().value] = tokens(ttl_s=10)
    mgr = _manager(oauth, store, clock)
    results = await asyncio.gather(*(mgr.access_token(user()) for _ in range(20)))
    assert set(results) == {"a2"}
    assert oauth.refresh_calls == 1


async def test_force_refresh_after_someone_else_refreshed_does_not_refresh_again() -> None:
    oauth, store, clock = FakeOAuth(), MemoryTokenStore(), FakeClock()
    store.data[user().value] = tokens(ttl_s=3600)
    mgr = _manager(oauth, store, clock)
    assert await mgr.force_refresh(user(), rejected_access_token="a1") == "a2"
    assert await mgr.force_refresh(user(), rejected_access_token="a1") == "a2"
    assert oauth.refresh_calls == 1


async def test_invalid_grant_deletes_dead_tokens_and_requires_login() -> None:
    oauth = FakeOAuth(fail_with=ReauthRequired("invalid_grant"))
    store, clock = MemoryTokenStore(), FakeClock()
    store.data[user().value] = tokens(ttl_s=0)
    with pytest.raises(ReauthRequired):
        await _manager(oauth, store, clock).access_token(user())
    assert user().value not in store.data


async def test_keeps_previous_refresh_token_when_server_omits_it() -> None:
    oauth, store, clock = FakeOAuth(), MemoryTokenStore(), FakeClock()
    oauth.omit_refresh_token = True
    store.data[user().value] = tokens(ttl_s=0)
    await _manager(oauth, store, clock).access_token(user())
    assert store.data[user().value].refresh_token == "r1"


async def test_no_stored_login_requires_login() -> None:
    with pytest.raises(ReauthRequired):
        await _manager(FakeOAuth(), MemoryTokenStore(), FakeClock()).access_token(user())


async def test_missing_refresh_token_requires_login() -> None:
    store = MemoryTokenStore()
    store.data[user().value] = tokens(refresh=None, ttl_s=0)
    with pytest.raises(ReauthRequired):
        await _manager(FakeOAuth(), store, FakeClock()).access_token(user())


async def test_users_refresh_independently() -> None:
    oauth, store, clock = FakeOAuth(), MemoryTokenStore(), FakeClock()
    store.data[user("a").value] = tokens(ttl_s=0)
    store.data[user("b").value] = tokens(ttl_s=3600)
    mgr = _manager(oauth, store, clock)
    await mgr.access_token(user("a"))
    assert await mgr.access_token(user("b")) == "a1"
    assert oauth.refresh_calls == 1
