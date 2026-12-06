"""THROWAWAY spike (Day 1): check the LangGraph behaviours the design depends on.

Run:  uv run python spikes/langgraph_spike.py

Questions:
  Q1. Does a node that calls interrupt() re-run from the top on resume? (design assumes yes)
  Q2. Does a side-effect node placed after the gate run exactly once?
  Q3. Does a rejected approval skip the side effect via a deterministic conditional edge?
  Q4. Can a compiled subgraph be a node of a parent graph, sharing state keys?
  Q5. Can EncryptedSerializer use our own Fernet cipher (no pycryptodome), keeping PII out of
      the stored checkpoint bytes?
"""

from __future__ import annotations

from typing import Any, TypedDict

from cryptography.fernet import Fernet
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.encrypted import EncryptedSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

COUNTS = {"gate_entries": 0, "place_calls": 0, "subgraph_calls": 0}


class State(TypedDict, total=False):
    address: str
    cart_total: int
    approved: bool
    order_id: str


class FernetCipher:
    """CipherProtocol adapter on top of `cryptography` (already a dependency)."""

    def __init__(self, key: bytes) -> None:
        self._f = Fernet(key)

    def encrypt(self, plaintext: bytes) -> tuple[str, bytes]:
        return "fernet", self._f.encrypt(plaintext)

    def decrypt(self, ciphername: str, ciphertext: bytes) -> bytes:
        assert ciphername == "fernet"
        return self._f.decrypt(ciphertext)


def build_cart_subgraph() -> Any:
    def price(state: State) -> State:
        COUNTS["subgraph_calls"] += 1
        return {"cart_total": 499}

    g = StateGraph(State)
    g.add_node("price", price)
    g.add_edge(START, "price")
    g.add_edge("price", END)
    return g.compile()


def approval_gate(state: State) -> State:
    COUNTS["gate_entries"] += 1  # anything here re-runs on resume (Q1)
    decision = interrupt({"card": {"total": state["cart_total"], "address": state["address"]}})
    return {"approved": bool(decision.get("approved"))}


def place_order(state: State) -> State:
    COUNTS["place_calls"] += 1  # the side effect (Q2)
    return {"order_id": "o-123"}


def route_after_gate(state: State) -> str:
    return "place_order" if state.get("approved") else END


def build(checkpointer: InMemorySaver) -> Any:
    g = StateGraph(State)
    g.add_node("cart", build_cart_subgraph())  # Q4
    g.add_node("approval_gate", approval_gate)
    g.add_node("place_order", place_order)
    g.add_edge(START, "cart")
    g.add_edge("cart", "approval_gate")
    g.add_conditional_edges("approval_gate", route_after_gate, ["place_order", END])
    g.add_edge("place_order", END)
    return g.compile(checkpointer=checkpointer)


def run(approved: bool, thread: str, saver: InMemorySaver) -> dict[str, Any]:
    graph = build(saver)
    cfg = {"configurable": {"thread_id": thread}}
    first = graph.invoke({"address": "SECRET-ADDRESS-42 Koramangala"}, cfg)
    paused = "__interrupt__" in first
    final = graph.invoke(Command(resume={"approved": approved}), cfg)
    return {
        "paused_on_interrupt": paused,
        "final": {k: final.get(k) for k in ("approved", "order_id")},
    }


def main() -> None:
    saver = InMemorySaver(serde=EncryptedSerializer(FernetCipher(Fernet.generate_key())))
    for k in COUNTS:
        COUNTS[k] = 0
    approved = run(True, "t-approve", saver)
    print("approve run:", approved, dict(COUNTS))
    print("Q1 gate re-ran on resume:", COUNTS["gate_entries"] == 2)
    print("Q2 side effect ran once:", COUNTS["place_calls"] == 1)
    print("Q4 subgraph ran once:", COUNTS["subgraph_calls"] == 1)

    for k in COUNTS:
        COUNTS[k] = 0
    rejected = run(False, "t-reject", saver)
    print("reject run:", rejected, dict(COUNTS))
    print("Q3 rejection skipped side effect:", COUNTS["place_calls"] == 0)

    blob = repr(saver.storage) + repr(getattr(saver, "writes", ""))
    print("Q5 plaintext address absent from stored checkpoints:", "SECRET-ADDRESS" not in blob)


if __name__ == "__main__":
    main()
