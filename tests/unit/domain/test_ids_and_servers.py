import pytest
from hypothesis import given
from hypothesis import strategies as st

from swiggy_agent.domain.ids import UserHash
from swiggy_agent.domain.servers import UNSAFE_TO_RETRY, SwiggyServer, is_retry_safe

PEPPER = b"0123456789abcdef-pepper"


@given(st.text(min_size=1))
def test_user_hash_is_deterministic_and_hides_subject(subject: str) -> None:
    a = UserHash.from_subject(subject, PEPPER)
    assert a == UserHash.from_subject(subject, PEPPER)
    assert a.value != subject
    assert len(a.value) == 64


def test_pepper_changes_hash() -> None:
    assert UserHash.from_subject("u", PEPPER) != UserHash.from_subject("u", PEPPER + b"x")


@pytest.mark.parametrize("bad", ["", "XYZ", "A" * 64, "0" * 63])
def test_user_hash_rejects_invalid_values(bad: str) -> None:
    with pytest.raises(ValueError):
        UserHash(bad)


def test_short_pepper_rejected() -> None:
    with pytest.raises(ValueError):
        UserHash.from_subject("u", b"short")


def test_str_does_not_leak_full_hash() -> None:
    h = UserHash.from_subject("u", PEPPER)
    assert str(h) == h.value[:12]


def test_server_paths_match_docs() -> None:
    assert [s.value for s in SwiggyServer] == ["food", "im", "dineout", "scenes"]


@pytest.mark.parametrize("tool", sorted(UNSAFE_TO_RETRY))
def test_order_placing_tools_are_never_retry_safe(tool: str) -> None:
    assert not is_retry_safe(tool)


def test_read_tools_are_retry_safe() -> None:
    assert is_retry_safe("get_food_cart")
    assert is_retry_safe("update_food_cart")  # absolute-state write, safe per docs
