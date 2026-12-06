"""Contract tests against real Swiggy MCP. Read-only: OAuth metadata and ``tools/list``.

Run them on purpose (they are excluded by default):

    SWIGGY_CONTRACT=1 uv run pytest -m contract

The tools/list checks need a saved login (``swiggy-agent login``). In CI they run nightly against
staging once access is granted.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from swiggy_agent.application.services import tool_contract
from swiggy_agent.bootstrap import AppContext
from swiggy_agent.config import Settings
from swiggy_agent.domain.servers import SwiggyServer

pytestmark = [
    pytest.mark.contract,
    pytest.mark.skipif(os.environ.get("SWIGGY_CONTRACT") != "1", reason="set SWIGGY_CONTRACT=1"),
]
CONTRACTS = Path(__file__).resolve().parents[2] / "contracts" / "swiggy"


async def test_oauth_metadata_still_matches_our_assumptions() -> None:
    base = Settings().mcp_base_url
    async with httpx.AsyncClient(timeout=15) as http:
        meta: dict[str, Any] = (
            await http.get(f"{base}/.well-known/oauth-authorization-server")
        ).json()
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert "none" in meta["token_endpoint_auth_methods_supported"]
    assert meta["registration_endpoint"].endswith("/auth/register")
    assert meta["token_endpoint"].endswith("/auth/token")
    assert "refresh_token" in meta["grant_types_supported"]


@pytest.mark.parametrize("server", list(SwiggyServer))
async def test_live_tools_match_committed_snapshot(server: SwiggyServer) -> None:
    path = CONTRACTS / f"{server.value}.tools.json"
    if not path.exists():
        pytest.skip(f"no snapshot yet; run `swiggy-agent snapshot-tools --servers {server.value}`")
    async with AppContext(Settings()) as app:
        tools = await app.mcp.list_tools(app.user_for("default"), server)
    drift = tool_contract.diff(
        json.loads(path.read_text("utf-8")), tool_contract.to_snapshot(server, tools)
    )
    assert not drift.has_drift, drift.summary()
