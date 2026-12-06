"""Port for talking to an MCP server, independent of the MCP SDK.

Results are plain value objects (an anti-corruption boundary), so SDK upgrades such as the
mcp 1.x to 2.x rename stay inside the adapter.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from swiggy_agent.domain.ids import UserHash
from swiggy_agent.domain.servers import SwiggyServer

JsonObject = Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ToolDescriptor:
    name: str
    description: str
    input_schema: JsonObject
    output_schema: JsonObject | None = None
    annotations: JsonObject | None = None


@dataclass(frozen=True, slots=True)
class ToolResult:
    """``structured`` is the MCP ``structuredContent`` (the docs say to read data from here)."""

    tool: str
    structured: JsonObject | None
    text: str = ""
    is_error: bool = False
    meta: JsonObject = field(default_factory=lambda: dict[str, Any]())


class McpToolClient(Protocol):
    async def list_tools(self, user: UserHash, server: SwiggyServer) -> list[ToolDescriptor]: ...

    async def call_tool(
        self, user: UserHash, server: SwiggyServer, name: str, arguments: JsonObject
    ) -> ToolResult: ...

    async def aclose(self) -> None: ...
