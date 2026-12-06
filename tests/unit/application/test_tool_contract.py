import json

from swiggy_agent.application.ports.mcp import ToolDescriptor
from swiggy_agent.application.services.tool_contract import diff, dumps, to_snapshot
from swiggy_agent.domain.servers import SwiggyServer


def _tool(name: str, props: dict[str, object] | None = None, desc: str = "d") -> ToolDescriptor:
    return ToolDescriptor(name, desc, {"type": "object", "properties": props or {}})


def test_snapshot_is_sorted_and_deterministic() -> None:
    a = to_snapshot(SwiggyServer.FOOD, [_tool("b"), _tool("a")])
    b = to_snapshot(SwiggyServer.FOOD, [_tool("a"), _tool("b")])
    assert dumps(a) == dumps(b)
    assert [t["name"] for t in json.loads(dumps(a))["tools"]] == ["a", "b"]
    assert a["tool_count"] == 2


def test_diff_detects_added_removed_and_changed_inputs() -> None:
    old = to_snapshot(SwiggyServer.FOOD, [_tool("keep"), _tool("gone"), _tool("chg")])
    new = to_snapshot(
        SwiggyServer.FOOD,
        [_tool("keep"), _tool("chg", {"addressId": {"type": "string"}}), _tool("new")],
    )
    drift = diff(old, new)
    assert drift.added == ("new",)
    assert drift.removed == ("gone",)
    assert drift.changed_input == ("chg",)
    assert drift.has_drift
    assert "added: new" in drift.summary()


def test_description_only_changes_are_not_drift() -> None:
    old = to_snapshot(SwiggyServer.FOOD, [_tool("t", desc="old words")])
    new = to_snapshot(SwiggyServer.FOOD, [_tool("t", desc="new words")])
    assert not diff(old, new).has_drift
    assert diff(old, new).summary() == "no drift"
