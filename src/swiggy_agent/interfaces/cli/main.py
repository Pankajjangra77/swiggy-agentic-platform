"""Developer CLI (Command pattern: one handler per subcommand).

    swiggy-agent keygen            # print a vault master key and a pepper for .env
    swiggy-agent login             # browser login (you enter phone + OTP on Swiggy's page)
    swiggy-agent token-info        # expiry and token-shape facts, never the token values
    swiggy-agent refresh           # force one refresh and report what rotated
    swiggy-agent snapshot-tools    # write contracts/swiggy/<server>.tools.json, report drift
    swiggy-agent logout

Nothing here calls a tool that writes data. ``snapshot-tools`` only runs ``tools/list``.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import secrets
import sys
import webbrowser
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from swiggy_agent.application.services import tool_contract
from swiggy_agent.bootstrap import AppContext, Container
from swiggy_agent.config import Settings
from swiggy_agent.domain.errors import SwiggyAgentError
from swiggy_agent.domain.servers import SwiggyServer
from swiggy_agent.infrastructure.security.envelope import EnvelopeCipher
from swiggy_agent.interfaces.cli.callback_server import wait_for_redirect

CONTRACTS_DIR = Path("contracts/swiggy")
Handler = Callable[[Container, argparse.Namespace], Awaitable[int]]


def _jwt_claims(token: str) -> dict[str, Any]:
    """Decode JWT claims WITHOUT verifying them. For inspection only, never for auth decisions."""
    try:
        payload = token.split(".")[1]
        decoded: dict[str, Any] = json.loads(
            base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        )
    except (IndexError, ValueError):
        return {}
    return decoded


async def _login(app: Container, args: argparse.Namespace) -> int:
    attempt = await app.login.start()
    redirect = urlsplit(app.settings.redirect_uri)
    print(f"Environment: {app.settings.swiggy_env.value}  ({app.settings.mcp_base_url})")
    print("Opening Swiggy login. Enter your phone number and OTP on Swiggy's page.")
    print(f"If no browser opens, visit:\n  {attempt.authorization_url}\n")
    webbrowser.open(attempt.authorization_url)
    result = await wait_for_redirect(redirect.port or 80, redirect.path or "/")
    if result.error or not result.code or not result.state:
        print(f"Login failed: {result.error or 'no code returned'}", file=sys.stderr)
        return 1
    user = app.user_for(args.profile)
    tokens = await app.login.complete(
        attempt, user=user, code=result.code, returned_state=result.state
    )
    expiry = f"{tokens.expires_at:%Y-%m-%d %H:%M %Z}"
    print(f"Logged in as profile '{args.profile}' (user {user}). Expires {expiry}.")
    return 0


async def _token_info(app: Container, args: argparse.Namespace) -> int:
    tokens = await app.tokens.current(app.user_for(args.profile))
    if tokens is None:
        print("No stored login. Run `swiggy-agent login`.")
        return 1
    claims = _jwt_claims(tokens.access_token)
    print(
        json.dumps(
            {
                "expires_at": tokens.expires_at.isoformat(),
                "scope": list(tokens.scope),
                "has_refresh_token": tokens.refresh_token is not None,
                "refresh_equals_access": tokens.refresh_token == tokens.access_token,
                "jwt_claim_names": sorted(claims),
                "jwt_exp": claims.get("exp"),
                "jwt_iat": claims.get("iat"),
            },
            indent=2,
        )
    )
    return 0


async def _refresh(app: Container, args: argparse.Namespace) -> int:
    user = app.user_for(args.profile)
    before = await app.tokens.current(user)
    if before is None:
        print("No stored login. Run `swiggy-agent login`.")
        return 1
    await app.tokens.force_refresh(user, rejected_access_token=before.access_token)
    after = await app.tokens.current(user)
    if after is None:  # deleted mid-refresh (invalid_grant): already reported as an error
        return 1
    print(
        json.dumps(
            {
                "expires_before": before.expires_at.isoformat(),
                "expires_after": after.expires_at.isoformat(),
                "access_rotated": before.access_token != after.access_token,
                "refresh_rotated": before.refresh_token != after.refresh_token,
                "refresh_equals_access_after": after.refresh_token == after.access_token,
            },
            indent=2,
        )
    )
    return 0


def _record_snapshot(
    path: Path, snapshot: dict[str, Any], *, check: bool
) -> tool_contract.SchemaDrift | None:
    """Sync file I/O, run in a worker thread. Returns drift against the previous snapshot."""
    drift = None
    if path.exists():
        drift = tool_contract.diff(json.loads(path.read_text("utf-8")), snapshot)
    if not check:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(tool_contract.dumps(snapshot), "utf-8")
    return drift


async def _snapshot(app: Container, args: argparse.Namespace) -> int:
    user = app.user_for(args.profile)
    servers = [SwiggyServer(s) for s in args.servers.split(",")]
    drifted = False
    for server in servers:  # sequential on purpose: docs say initialize servers one by one
        tools = await app.mcp.list_tools(user, server)
        snapshot = tool_contract.to_snapshot(server, tools)
        path = CONTRACTS_DIR / f"{server.value}.tools.json"
        drift = await asyncio.to_thread(_record_snapshot, path, snapshot, check=args.check)
        drifted |= bool(drift and drift.has_drift)
        status = drift.summary() if drift else "new snapshot"
        print(f"{server.value}: {len(tools)} tools; {status}")
    return 2 if (args.check and drifted) else 0


async def _logout(app: Container, args: argparse.Namespace) -> int:
    await app.login.logout(app.user_for(args.profile))
    print("Local tokens deleted.")
    return 0


def _keygen() -> int:
    print("# Add to .env (never commit it):")
    print(f"SWIGGY_AGENT_VAULT_MASTER_KEYS={EnvelopeCipher.generate_key()}")
    print(f"SWIGGY_AGENT_USER_HASH_PEPPER={secrets.token_urlsafe(32)}")
    return 0


COMMANDS: dict[str, Handler] = {
    "login": _login,
    "token-info": _token_info,
    "refresh": _refresh,
    "snapshot-tools": _snapshot,
    "logout": _logout,
}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="swiggy-agent")
    parser.add_argument("--profile", default="default", help="local identity for stored tokens")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("keygen")
    for name in COMMANDS:
        cmd = sub.add_parser(name)
        if name == "snapshot-tools":
            cmd.add_argument("--servers", default="food,im,dineout,scenes")
            cmd.add_argument("--check", action="store_true", help="exit 2 on drift, write nothing")
    return parser


async def _run(args: argparse.Namespace) -> int:
    async with AppContext(Settings()) as app:
        return await COMMANDS[args.command](app, args)


def main() -> None:
    args = _parser().parse_args()
    if args.command == "keygen":
        raise SystemExit(_keygen())
    try:
        raise SystemExit(asyncio.run(_run(args)))
    except SwiggyAgentError as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
