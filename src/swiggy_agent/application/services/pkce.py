"""PKCE (RFC 7636), S256 only. Swiggy's metadata advertises S256 as the sole method."""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass, field

_MIN_LEN, _MAX_LEN = 43, 128


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def s256_challenge(verifier: str) -> str:
    if not _MIN_LEN <= len(verifier) <= _MAX_LEN:
        raise ValueError("code_verifier must be 43-128 characters (RFC 7636 section 4.1)")
    return _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


@dataclass(frozen=True, slots=True)
class PkcePair:
    verifier: str = field(repr=False)
    challenge: str

    @classmethod
    def generate(cls) -> PkcePair:
        verifier = _b64url(secrets.token_bytes(64))  # 86 chars, within RFC bounds
        return cls(verifier=verifier, challenge=s256_challenge(verifier))


def new_state() -> str:
    """Unguessable OAuth ``state`` for CSRF protection on the redirect."""
    return secrets.token_urlsafe(32)
