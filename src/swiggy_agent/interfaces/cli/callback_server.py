"""A one-shot loopback HTTP listener that catches the OAuth redirect (``/callback?code=&state=``).

It binds 127.0.0.1 only and answers a single GET on the expected path.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

_PAGE = (
    b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nConnection: close\r\n\r\n"
    b"<!doctype html><title>Login complete</title>"
    b"<p>Swiggy login received. You can close this tab and return to the terminal.</p>"
)
_NOT_FOUND = b"HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n"


@dataclass(frozen=True, slots=True)
class OAuthRedirect:
    code: str | None
    state: str | None
    error: str | None


async def wait_for_redirect(port: int, path: str, timeout_s: float = 300.0) -> OAuthRedirect:
    loop = asyncio.get_running_loop()
    result: asyncio.Future[OAuthRedirect] = loop.create_future()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = (await reader.readline()).decode("latin-1")
            parts = request_line.split(" ")
            target = urlsplit(parts[1]) if len(parts) >= 2 and parts[0] == "GET" else None
            if target is None or target.path != path:
                writer.write(_NOT_FOUND)
                return
            query = parse_qs(target.query)
            writer.write(_PAGE)
            if not result.done():
                result.set_result(
                    OAuthRedirect(
                        code=query.get("code", [None])[0],
                        state=query.get("state", [None])[0],
                        error=query.get("error", [None])[0],
                    )
                )
        finally:
            await writer.drain()
            writer.close()

    server = await asyncio.start_server(handle, host="127.0.0.1", port=port)
    async with server:
        return await asyncio.wait_for(result, timeout=timeout_s)
