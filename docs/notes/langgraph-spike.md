# LangGraph spike (Day 1): results

Script: `spikes/langgraph_spike.py`, using langgraph 1.2.25 with InMemorySaver.

| Question | Result | Design impact |
|---|---|---|
| Q1: Does a node that calls `interrupt()` re-run from the top on resume? | **Yes.** The gate ran twice for one approval. | `approval_gate` must have no side effects before `interrupt()`. Keep it a pure "show card and wait" node. |
| Q2: Does a side-effect node after the gate run once? | **Yes,** `place_order` ran exactly once. | Placement goes in its own node after the gate, and is still guarded by the intent ledger in case of crash or resume. |
| Q3: Does a rejection skip the side effect through a deterministic edge? | **Yes.** | Safety routing is plain-Python conditional edges, not LLM choices. |
| Q4: Can a compiled subgraph be a node sharing state keys? | **Yes.** | FoodOrder, GroupOrder and Reorder ship as separately testable subgraphs. |
| Q5: Can `EncryptedSerializer` use our own Fernet cipher? | **Yes.** It implements `CipherProtocol` with `cryptography`, so no pycryptodome is needed, and the plaintext address was absent from stored checkpoints. | Day 5: PostgresSaver gets `EncryptedSerializer(FernetCipher(vault key))`, plus our own retention job. |

Not tested yet: PostgresSaver, because Docker wasn't running, so it moves to Day 4–5.
