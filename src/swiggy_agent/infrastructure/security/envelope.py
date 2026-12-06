"""Envelope encryption: each record gets its own random data key, wrapped by the master key.

The master key never encrypts data directly. Rotating it only re-wraps data keys, and
``MultiFernet`` lets old master keys keep decrypting during a rotation (list newest first).
"""

from __future__ import annotations

import base64
import json
from collections.abc import Sequence
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from swiggy_agent.domain.errors import ConfigurationError

ENVELOPE_VERSION = 1


class DecryptionError(Exception):
    """The ciphertext was tampered with, or no configured master key can open it."""


class EnvelopeCipher:
    def __init__(self, master_keys: Sequence[str]) -> None:
        if not master_keys:
            raise ConfigurationError("at least one vault master key is required")
        try:
            self._master = MultiFernet([Fernet(k.encode("ascii")) for k in master_keys])
        except (ValueError, TypeError) as exc:
            raise ConfigurationError("vault master key must be a Fernet key") from exc

    @staticmethod
    def generate_key() -> str:
        return Fernet.generate_key().decode("ascii")

    def seal(self, payload: dict[str, Any]) -> dict[str, Any]:
        data_key = Fernet.generate_key()
        ciphertext = Fernet(data_key).encrypt(json.dumps(payload).encode("utf-8"))
        return {
            "v": ENVELOPE_VERSION,
            "edk": base64.b64encode(self._master.encrypt(data_key)).decode("ascii"),
            "ct": ciphertext.decode("ascii"),
        }

    def open(self, envelope: dict[str, Any]) -> dict[str, Any]:
        if envelope.get("v") != ENVELOPE_VERSION:
            raise DecryptionError(f"unsupported envelope version {envelope.get('v')!r}")
        try:
            data_key = self._master.decrypt(base64.b64decode(envelope["edk"]))
            plain = Fernet(data_key).decrypt(envelope["ct"].encode("ascii"))
        except (InvalidToken, KeyError, ValueError) as exc:
            raise DecryptionError("cannot decrypt record") from exc
        result: dict[str, Any] = json.loads(plain)
        return result
