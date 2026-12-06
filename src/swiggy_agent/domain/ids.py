"""Identity value objects.

Raw user identifiers never travel past the edge of the system. Everything inside works with a
peppered HMAC (``UserHash``), which Swiggy's data rules require for data at rest.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class UserHash:
    """Stable, non-reversible identifier for a user (HMAC-SHA256 of the subject)."""

    value: str

    def __post_init__(self) -> None:
        if not _HEX64.match(self.value):
            raise ValueError("UserHash must be 64 lowercase hex characters")

    @classmethod
    def from_subject(cls, subject: str, pepper: bytes) -> UserHash:
        if not subject:
            raise ValueError("subject must be non-empty")
        if len(pepper) < 16:
            raise ValueError("pepper must be at least 16 bytes")
        digest = hmac.new(pepper, subject.encode("utf-8"), hashlib.sha256).hexdigest()
        return cls(digest)

    @property
    def short(self) -> str:
        """First 12 hex chars, safe for logs and file names."""
        return self.value[:12]

    def __str__(self) -> str:
        return self.short
