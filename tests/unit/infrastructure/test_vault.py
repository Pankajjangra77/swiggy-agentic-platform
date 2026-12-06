import json
import stat
from pathlib import Path

import pytest

from swiggy_agent.application.ports.auth import ClientRegistration
from swiggy_agent.domain.errors import ConfigurationError
from swiggy_agent.infrastructure.security.envelope import DecryptionError, EnvelopeCipher
from swiggy_agent.infrastructure.security.file_stores import (
    EncryptedFileTokenStore,
    JsonFileRegistrationStore,
)
from tests.fakes import tokens, user

KEY_A, KEY_B = EnvelopeCipher.generate_key(), EnvelopeCipher.generate_key()


def test_seal_open_roundtrip_and_fresh_data_key_per_record() -> None:
    cipher = EnvelopeCipher([KEY_A])
    one, two = cipher.seal({"x": 1}), cipher.seal({"x": 1})
    assert cipher.open(one) == {"x": 1}
    assert one["edk"] != two["edk"]


def test_tampered_ciphertext_is_rejected() -> None:
    cipher = EnvelopeCipher([KEY_A])
    env = cipher.seal({"x": 1})
    env["ct"] = env["ct"][:-4] + "AAAA"
    with pytest.raises(DecryptionError):
        cipher.open(env)


def test_wrong_master_key_cannot_open() -> None:
    env = EnvelopeCipher([KEY_A]).seal({"x": 1})
    with pytest.raises(DecryptionError):
        EnvelopeCipher([KEY_B]).open(env)


def test_rotation_new_key_first_still_opens_old_records() -> None:
    old = EnvelopeCipher([KEY_A]).seal({"x": 1})
    assert EnvelopeCipher([KEY_B, KEY_A]).open(old) == {"x": 1}


@pytest.mark.parametrize("keys", [[], ["not-a-fernet-key"]])
def test_bad_master_key_config_fails_fast(keys: list[str]) -> None:
    with pytest.raises(ConfigurationError):
        EnvelopeCipher(keys)


async def test_token_store_roundtrip_is_encrypted_and_owner_only(tmp_path: Path) -> None:
    store = EncryptedFileTokenStore(tmp_path / "tokens", EnvelopeCipher([KEY_A]))
    original = tokens("secret-access-value", "secret-refresh-value")
    await store.save(user(), original)
    assert await store.load(user()) == original
    file = tmp_path / "tokens" / f"{user().value}.json"
    raw = file.read_text()
    assert "secret-access-value" not in raw
    assert "secret-refresh-value" not in raw
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert not list((tmp_path / "tokens").glob(".tmp-*"))


async def test_token_store_delete_and_missing(tmp_path: Path) -> None:
    store = EncryptedFileTokenStore(tmp_path, EnvelopeCipher([KEY_A]))
    assert await store.load(user()) is None
    await store.save(user(), tokens())
    await store.delete(user())
    await store.delete(user())  # idempotent
    assert await store.load(user()) is None


async def test_token_repr_never_contains_secrets() -> None:
    assert "secret" not in repr(tokens("secret-a", "secret-r"))


async def test_registration_store_keyed_by_redirect_uri(tmp_path: Path) -> None:
    store = JsonFileRegistrationStore(tmp_path / "client.json")
    await store.save(ClientRegistration("c1", "http://localhost:1/cb"))
    await store.save(ClientRegistration("c2", "http://localhost:2/cb"))
    assert await store.load("http://localhost:1/cb") == ClientRegistration(
        "c1", "http://localhost:1/cb"
    )
    assert await store.load("http://other/cb") is None
    assert json.loads((tmp_path / "client.json").read_text()) == {
        "http://localhost:1/cb": "c1",
        "http://localhost:2/cb": "c2",
    }
