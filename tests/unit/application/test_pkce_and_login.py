import pytest

from swiggy_agent.application.services.login import LoginService
from swiggy_agent.application.services.pkce import PkcePair, new_state, s256_challenge
from swiggy_agent.domain.errors import OAuthProtocolError
from tests.fakes import FakeOAuth, MemoryRegistrationStore, MemoryTokenStore, user

REDIRECT = "http://localhost:8765/callback"


def test_s256_matches_rfc7636_appendix_b_vector() -> None:
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert s256_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_generated_pair_is_valid_and_unique() -> None:
    a, b = PkcePair.generate(), PkcePair.generate()
    assert 43 <= len(a.verifier) <= 128
    assert a.challenge == s256_challenge(a.verifier)
    assert a.verifier != b.verifier
    assert a.verifier not in repr(a)


@pytest.mark.parametrize("bad", ["x" * 42, "x" * 129])
def test_verifier_length_enforced(bad: str) -> None:
    with pytest.raises(ValueError):
        s256_challenge(bad)


def test_state_is_unguessable() -> None:
    assert len({new_state() for _ in range(50)}) == 50


def _service() -> tuple[LoginService, FakeOAuth, MemoryTokenStore]:
    oauth, store = FakeOAuth(), MemoryTokenStore()
    svc = LoginService(
        provider=oauth, tokens=store, registrations=MemoryRegistrationStore(), redirect_uri=REDIRECT
    )
    return svc, oauth, store


async def test_registers_client_once_and_reuses_it() -> None:
    svc, oauth, _ = _service()
    first = await svc.start()
    second = await svc.start()
    assert oauth.registrations == 1
    assert first.registration == second.registration
    assert first.state != second.state


async def test_complete_exchanges_code_with_verifier_and_stores_tokens() -> None:
    svc, oauth, store = _service()
    attempt = await svc.start()
    tokens = await svc.complete(attempt, user=user(), code="c1", returned_state=attempt.state)
    assert oauth.exchanged == [("c1", attempt.pkce.verifier)]
    assert store.data[user().value] == tokens


async def test_state_mismatch_aborts_without_exchanging() -> None:
    svc, oauth, store = _service()
    attempt = await svc.start()
    with pytest.raises(OAuthProtocolError):
        await svc.complete(attempt, user=user(), code="c1", returned_state="forged")
    assert oauth.exchanged == []
    assert store.data == {}
