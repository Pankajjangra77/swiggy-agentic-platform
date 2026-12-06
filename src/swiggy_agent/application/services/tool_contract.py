"""Tool-schema snapshots and drift detection.

The mock server and the tool cards are built from these snapshots. A nightly job re-lists the
live tools and fails loudly when Swiggy adds, removes, or changes a tool. Snapshots hold schema
metadata only (no user or catalogue data), so they are safe to commit.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from swiggy_agent.application.ports.mcp import ToolDescriptor
from swiggy_agent.domain.servers import SwiggyServer

SNAPSHOT_VERSION = 1


def to_snapshot(server: SwiggyServer, tools: Sequence[ToolDescriptor]) -> dict[str, Any]:
    """Deterministic, diff-friendly representation (tools sorted by name)."""
    return {
        "snapshot_version": SNAPSHOT_VERSION,
        "server": server.value,
        "tool_count": len(tools),
        "tools": [
            {
                "name": t.name,
                "description": t.description,
                "input_schema": t.input_schema,
                "output_schema": t.output_schema,
                "annotations": t.annotations,
            }
            for t in sorted(tools, key=lambda t: t.name)
        ],
    }


def dumps(snapshot: Mapping[str, Any]) -> str:
    return json.dumps(snapshot, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


@dataclass(frozen=True, slots=True)
class SchemaDrift:
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed_input: tuple[str, ...]
    changed_output: tuple[str, ...]

    @property
    def has_drift(self) -> bool:
        return bool(self.added or self.removed or self.changed_input or self.changed_output)

    def summary(self) -> str:
        if not self.has_drift:
            return "no drift"
        parts = [
            f"{label}: {', '.join(names)}"
            for label, names in (
                ("added", self.added),
                ("removed", self.removed),
                ("input schema changed", self.changed_input),
                ("output schema changed", self.changed_output),
            )
            if names
        ]
        return "; ".join(parts)


def diff(old: Mapping[str, Any], new: Mapping[str, Any]) -> SchemaDrift:
    """Compare two snapshots. Description wording changes are ignored on purpose."""
    old_tools = _by_name(old)
    new_tools = _by_name(new)
    common = old_tools.keys() & new_tools.keys()
    return SchemaDrift(
        added=tuple(sorted(new_tools.keys() - old_tools.keys())),
        removed=tuple(sorted(old_tools.keys() - new_tools.keys())),
        changed_input=tuple(
            sorted(
                n for n in common if old_tools[n]["input_schema"] != new_tools[n]["input_schema"]
            )
        ),
        changed_output=tuple(
            sorted(
                n for n in common if old_tools[n]["output_schema"] != new_tools[n]["output_schema"]
            )
        ),
    )


def _by_name(snapshot: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    tools: list[Mapping[str, Any]] = snapshot["tools"]
    return {t["name"]: t for t in tools}
