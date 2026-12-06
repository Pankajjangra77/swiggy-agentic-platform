"""File-backed TokenStore and RegistrationStore for local development.

* Tokens are envelope-encrypted, written atomically (temp file + rename), and readable only by
  the owner (0600).
* A Postgres-backed adapter replaces these once the database exists, with no change to callers.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from swiggy_agent.application.ports.auth import ClientRegistration, TokenSet
from swiggy_agent.domain.ids import UserHash
from swiggy_agent.infrastructure.security.envelope import EnvelopeCipher

_FILE_MODE = 0o600
_DIR_MODE = 0o700


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=_DIR_MODE)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, _FILE_MODE)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _token_to_dict(tokens: TokenSet) -> dict[str, Any]:
    return {
        "access_token": tokens.access_token,
        "refresh_token": tokens.refresh_token,
        "expires_at": tokens.expires_at.isoformat(),
        "scope": list(tokens.scope),
    }


def _token_from_dict(raw: dict[str, Any]) -> TokenSet:
    return TokenSet(
        access_token=raw["access_token"],
        refresh_token=raw.get("refresh_token"),
        expires_at=datetime.fromisoformat(raw["expires_at"]),
        scope=tuple(raw.get("scope", ())),
    )


class EncryptedFileTokenStore:
    def __init__(self, directory: Path, cipher: EnvelopeCipher) -> None:
        self._dir = directory
        self._cipher = cipher

    def _path(self, user: UserHash) -> Path:
        return self._dir / f"{user.value}.json"

    async def load(self, user: UserHash) -> TokenSet | None:
        path = self._path(user)
        if not path.exists():
            return None
        envelope = json.loads(await asyncio.to_thread(path.read_text, "utf-8"))
        return _token_from_dict(self._cipher.open(envelope))

    async def save(self, user: UserHash, tokens: TokenSet) -> None:
        envelope = self._cipher.seal(_token_to_dict(tokens))
        await asyncio.to_thread(_atomic_write, self._path(user), json.dumps(envelope))

    async def delete(self, user: UserHash) -> None:
        await asyncio.to_thread(self._path(user).unlink, True)


class JsonFileRegistrationStore:
    """The client_id of a public client is not secret, so this file is plain JSON."""

    def __init__(self, path: Path) -> None:
        self._path = path

    async def load(self, redirect_uri: str) -> ClientRegistration | None:
        if not self._path.exists():
            return None
        raw: dict[str, str] = json.loads(await asyncio.to_thread(self._path.read_text, "utf-8"))
        entry = raw.get(redirect_uri)
        return ClientRegistration(client_id=entry, redirect_uri=redirect_uri) if entry else None

    async def save(self, registration: ClientRegistration) -> None:
        raw: dict[str, str] = {}
        if self._path.exists():
            raw = json.loads(await asyncio.to_thread(self._path.read_text, "utf-8"))
        raw[registration.redirect_uri] = registration.client_id
        await asyncio.to_thread(_atomic_write, self._path, json.dumps(raw, indent=2))
