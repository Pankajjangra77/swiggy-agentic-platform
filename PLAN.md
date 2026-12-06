# Zoya: implementation plan

**Zoya** is a personal agent for everyday tasks, by chat and Hinglish voice. Her first capability, and the whole scope of this 10-day plan, is ordering through Swiggy's official MCP servers. Later capabilities (reminders, calendar, email, ...) plug into the same core: approval gate, tool gateway, memory, voice and evals (ADR 0004). Nothing beyond Swiggy is built in v1.

Status: v2, 2026-12-06. Your stack decisions are locked in: **LangGraph** for the agent core, **Gemini** as the default model provider (swappable by config), **LiveKit** for voice, **Langfuse** for observability, and Python throughout. Items marked **[VERIFY]** came from secondary sources or from a doc that contradicts itself, so check them before relying on them.

Contents: 0 docs findings · 1 scope, budget · 2 code architecture and design patterns · 3 system architecture · 4 LangGraph design · 5 model provider layer · 6 group ordering · 7 voice · 8 data, memory, privacy, security · 9 observability · 10 evals · 11 stack · 12 repo structure · 13 ten-day plan · 14 risks · 15 portfolio

---

## 0. What the Swiggy docs changed about the brief

Sources read: start/developer, authenticate, operate/access, rate-limits, ship-to-production, recipes order-food and pay-with-upi, `llms.txt`, and the Food reference pages for update_food_cart, place_food_order, get_food_orders, check_payment_status and confirm_order. Still to read on Day 0: errors.md, data-and-compliance.md, sla.md, voice-vs-chat.md, multi-turn-state.md, protocol.md, brand-guidelines.md.

| Brief said | Docs say | What it means for the build |
|---|---|---|
| No sandbox | `mcp-staging.swiggy.com/{server}` has seeded data and places no real orders. It needs your redirect URI allowlisted via builders@swiggy.in. Production comes after about 48 h of green staging. | Email on Day 0. The mock server is still needed, because staging can't inject faults. |
| 62 tools | Confirmed: Food 20, Instamart 16, Dineout 11, Scenes 15. | None. |
| Streamable HTTP only | The docs say only "MCP HTTP transport", stateless. **[VERIFY]** | Use the `mcp` SDK's streamable-HTTP client and check on Day 1. |
| ₹1000 cap per order | Documented for Food only, checked against `pricing.to_pay`, which includes fees. | Check the cap against `to_pay`. Make the cap per-server config. |
| No cancel tool | Confirmed. The docs say to tell the user to call 080-67466729. | The agent must never claim it can cancel. This is eval invariant P9. |
| 30-day rotating refresh token | The docs contradict themselves on the lifetimes, and say the refresh token is "the same value as the new access_token". **[VERIFY]** | Test empirically on Day 1. Use a per-user single-flight refresh lock. |
| Group shares | Only the organiser's account places and pays. | Shares are computed amounts. Settling up between people happens outside Swiggy. |
| 3 to 5 real users | Production access is invite-only, and sharing access with third parties is banned. | Friends join rooms as chat participants while your account orders. Ask Swiggy whether that's allowed. |

Other facts the design uses:

- `get_food_orders` returns at most 15 orders. It has no paging, and its required `addressId` does not filter.
- Each order's `actions[]` includes `reorderMeta`.
- Food `confirm_order` takes `orderId, addressId, lat, lng`. The other servers take `orderId, paasId`.
- `check_payment_status` long-polls for about 19 s. Use `pollingIntervalInMs` and `maxTimeToPollForInMs` from the place response. If `confirmed=true`, skip `confirm_order`.
- `PENDING_PAYMENT` means the order is not placed.
- No idempotency key exists. After a failed place call, check order status before doing anything else.
- Read results from `structuredContent`.
- Retry policy from the docs: backoff 500, 1000, 2000, 4000 ms with 30% jitter, at most 4 attempts. On 429, honour `Retry-After`. Total user-facing retry budget is 30 s.
- Initialize the four servers sequentially. Keep one session per user. Call `get_addresses` once per session.

---

## 1. Scope, assumptions, budget

**v1 scope (your choice):** the group-ordering core on Food, plus a thin voice slice for Hinglish reorders. Instamart's read-only `your_go_to_items` is a stretch goal. Dineout and Scenes are v2.

| Tier | Contents |
|---|---|
| P0 (must ship) | Mock server with fault injection, eval harness, tool gateway, order state machine, LangGraph graphs, group ordering with the split engine, injection suite, Langfuse, README with eval numbers. |
| P1 (should ship) | Consent-gated memory with view and delete, voice slice, web UI polish, provider comparison. |
| P2 (stretch) | Telegram adapter, Instamart go-to items, voice approval, OR-tools solver. |

### Budget

| Item | Estimate | How to keep it there |
|---|---|---|
| LLM (Gemini, about $10 of credits) | Dev plus eval runs. The real number is unknown until Day 3 logs tokens per scenario. | Use a small "flash" tier for the router, extractor and simulated user. Use the stronger tier only for the planner in the final sweep. Add a record/replay LLM cache for CI. Run the full suite once. A hard budget guard aborts runs (§9). When credits run out, switch providers in config (§5): Gemini's free tier, Groq or DeepSeek. |
| **Voice (the main cash outlay)** | About 400 STT minutes (development conversations, your 40 recordings, demo) and about 150,000 TTS characters. Deepgram at a reported $0.35/h is about $2.50. TTS at a reported $37–60 per million characters is $6–9, or about ₹450 on Sarvam Bulbul at the reported ₹30 per 10,000 characters. **Total about $10–15 (≈ ₹900–1,400).** | **Set a ₹2,500 ceiling.** Many vendors give signup credits **[VERIFY]**, so actual spend may be near zero. Self-host the LiveKit server for development; LiveKit Cloud's free Build plan covers the demo **[VERIFY]**. |
| Observability | ₹0. Langfuse Cloud's free Hobby tier while all data is synthetic **[VERIFY]**, or self-host. | Self-host once real users' data flows. |
| Hosting | ₹0–500. Local Docker Compose plus one small free or cheap host for the demo. | Avoid always-on paid services. |
| Real orders | 1 to 3 cash-on-delivery orders of ₹300–1,000. This is food money, not API spend. | Placed by hand from a scripted demo only. |

**Free-tier caveat:** free LLM tiers (including Gemini's) may use your prompts to improve the vendor's products **[VERIFY: check the current terms]**. That's fine for synthetic data. Never send a real user's data through a free tier.

---

## 2. Code architecture and design patterns (MUST)

Rule: **use a pattern only where it buys a real variation point or a real invariant.** Every pattern below names the variation it handles. Patterns added for their own sake are a defect, just like missing ones.

### 2.1 Architectural style: hexagonal (ports and adapters) with clean layering

```
interfaces  ->  application  ->  domain
     \              |
      \--> infrastructure (implements application/ports)
bootstrap.py (composition root) wires everything
```

| Layer | Contains | May import |
|---|---|---|
| `domain/` | Entities, value objects, FSMs, policies, split engine, solver, specifications. Pure, synchronous, no I/O. | stdlib, pydantic |
| `application/` | Use cases, **LangGraph graphs**, the gateway pipeline, **ports** (Protocols) | domain, langgraph, `application.ports` |
| `infrastructure/` | Adapters: LLM factory, Swiggy MCP client, Postgres and Redis repositories, Langfuse, LiveKit, STT/TTS | application.ports, domain, third-party SDKs |
| `interfaces/` | FastAPI routers, channel adapters, CLI | application |
| `bootstrap.py` | The composition root. All wiring and config-driven choices live here. | everything |

Enforce the boundaries in CI with **import-linter** contracts (for example, `domain` must not import `langchain*`, `mcp`, `sqlalchemy`, `redis` or `fastapi`) and **pyright strict**. A violation fails the build.

### 2.2 Pattern map

| Concern | Pattern | Where | Variation point or invariant |
|---|---|---|---|
| Swap LLM providers | **Ports and Adapters, Abstract Factory, Registry** | `ports/llm.py` declares `ChatModelFactory.for_role(Role)`. `infrastructure/llm/factory.py` reads a provider registry from `models.yaml`. | Gemini, Groq, DeepSeek, OpenAI or Anthropic per role, with no code change. |
| Provider quirks | **Strategy** (`ProviderProfile`, `SchemaSanitizer`) | `infrastructure/llm/profiles/` | Gemini needs `$ref` inlined and `anyOf` collapsed. Capabilities differ: parallel tool calls, structured output mode, caching. |
| Provider outages | **Chain of Responsibility** (fallback chain) and **Circuit Breaker** | LLM factory decorators | 429 or 5xx on the primary falls back to the next model in config. |
| Swiggy API isolation | **Anti-Corruption Layer**, Adapter, Mapper | `infrastructure/swiggy/mappers/` maps DTOs to domain objects | Swiggy schemas never leak past the adapter, so a schema change touches one file. |
| Real, staging or mock Swiggy | **Ports and Adapters** (`SwiggyFoodPort`) | `SwiggyMcpAdapter` vs `MockSwiggyAdapter`, chosen by config | The environment switch, and how the eval harness runs. |
| Tool-call policy enforcement | **Chain of Responsibility / middleware pipeline** | `application/gateway/handlers/`: auth → state allowlist → schema validate → cap → approval token → idempotency ledger → rate limit → cache → circuit breaker → audit | Add or reorder policies without touching the others. Each one is unit-testable on its own. |
| Cross-cutting on MCP calls | **Decorator** | `@retry(policy)`, `@cached(ttl)`, `@traced` | Retry, cache and trace policies vary per tool. |
| Order lifecycle | **State pattern** via an explicit transition table | `domain/order/fsm.py` | Illegal transitions are impossible: only `APPROVED` can reach `PLACING`. |
| Group room lifecycle | **State pattern** | `domain/group/room_fsm.py` | Same as above. |
| Diet, allergen and budget rules | **Specification** (composable predicates) | `domain/group/specs.py`, e.g. `VegOnly() & NoAllergen("peanut") & WithinBudget(p)` | New dietary rules are added without editing the solver. |
| Solver, fee allocation, rounding | **Strategy** | `domain/group/solver.py`, `domain/money/allocation.py` | DFS vs OR-tools. Proportional vs equal fee split. Largest-remainder rounding. |
| Placement safety across 2+ orders | **Saga** with a pivot step, plus a **transactional intent ledger** (outbox-style) | `application/services/placement.py` | No cancel tool exists, so placement is the point of no return. Persist intent, place at most once, reconcile after. |
| Tool invocations | **Command** (`ToolCall` value objects) | gateway | Calls can be audited, replayed in evals and diffed. |
| Side-effect fan-out | **Observer / domain events** (in-process event bus) | `OrderPlaced`, `PaymentFailed`, `ApprovalGranted` go to audit, metrics and notifications | New listeners don't touch the core. |
| Persistence | **Repository** and **Unit of Work** | `ports/repos.py`, `infrastructure/persistence/` | Postgres vs SQLite vs in-memory (evals). Atomic intent writes. |
| Prompt and context assembly | **Builder** | `application/context/builder.py` | Per-state tool cards, compaction and caching are composed step by step. |
| Model-facing output | **Template Method** (render, verify, fallback) | `application/render/` | Chat vs voice renderers share the verify-numbers step. |
| Data retention by origin | **Strategy** keyed by a `DataClass` tag | `SYNTHETIC`, `STAGING`, `PERSONAL` (§8) | Retention, masking and storage rules differ by origin. |
| Channels | **Adapter** plus a channel registry | web, voice, Telegram | Adding a channel touches only `interfaces/channels/`. |
| Speech providers | **Abstract Factory** | STT/TTS factory feeding LiveKit plugins | Sarvam, Deepgram, Cartesia or ElevenLabs by config. |
| Eval graders | **Strategy** plus a registry | `evals/graders/` | Add an invariant without editing the runner. |
| Configuration | Typed settings object (pydantic-settings), dependency injection through constructors | `config.py`, `bootstrap.py` | No globals and no hidden singletons. |

### 2.3 Code quality rules

- **Value objects:** `Money` (integer paise, never float), `CartHash`, `Fact`, `UserHash`, `ApprovalToken`. All are frozen.
- **Pure domain:** domain functions take data and return data. Side effects live only in adapters and in dedicated LangGraph nodes.
- **Typing:** every function has types, and pyright runs in strict mode. Use `Protocol` for ports. Don't use `Any` in domain or application code.
- **Size:** keep functions under about 40 lines and modules focused. Avoid god objects such as an `AgentService` that does everything.
- **Errors:** use a typed error hierarchy: `DomainError`, `PolicyViolation`, `TransientUpstreamError`, `AuthExpired`, `CapExceeded`. Never use a bare `except`.
- **Tests per layer:** domain gets unit and Hypothesis property tests. Application gets tests with fake ports. Infrastructure gets contract tests against the mock and staging. End to end gets Playwright tests.
- **Records:** one ADR per significant decision in `docs/adr/`. Commit messages say why.
- **Tooling:** ruff, pyright strict, import-linter, pytest with coverage, gitleaks, pip-audit, bandit. All run in pre-commit and CI.

---

## 3. System architecture

### 3.1 Where each principle is enforced

| Principle | Where | How |
|---|---|---|
| 1. The user approves every purchase | The gateway, a LangGraph `interrupt()`, and an approval service | The model has no handle for `place_food_order`, `confirm_order`, `check_payment_status`, `get_payment_options`, `create_address` or `delete_address`. The `approval_gate` node calls `interrupt()` with the approval card. Only an authenticated UI click on `/approvals/{id}/grant` mints a single-use token. The token expires in 5 minutes and is bound to a hash of `{cart_id, items, to_pay, address, payment_method, restaurant}`. The graph resumes with the token id, and the gateway re-fetches the cart and re-checks the hash before placing. |
| 1. ₹1000 cap | A domain policy, run as a gateway handler and in the cap-check node | Checked against `pricing.to_pay` from a fresh `get_food_cart`. Never the model's own arithmetic. |
| 2. Numbers come from tools | `Fact` store, grounded renderer, number verifier | Tool results become `Fact`s with ids. The model writes `{fact:ID}` placeholders. A renderer substitutes the values. A verifier blocks any digits in the output that didn't come from a placeholder. In voice, only verified text reaches TTS (§7). |
| 3. Tool output is untrusted | Context builder, quarantine extractor, canaries | Free text is left out of planner context. Where free text is needed, a model with no tools extracts schema-limited fields from it. The UI renders escaped text only. Eval payloads carry canary actions. |
| 4. Writes are idempotent | Intent ledger, order FSM, reconciler | The intent is written before the place call, and the call runs at most once. An unknown outcome goes to `PLACE_UNKNOWN`, then the reconciler checks `get_food_orders`. It never re-places automatically. |
| 5. Privacy first | Consent service, `DataClass` retention strategy, encrypted checkpoints, Langfuse masking | See §8. |

### 3.2 Diagram

```mermaid
flowchart TB
  subgraph Clients
    WEB["Web room (React)<br/>chat, shares, approval card"]
    LKC["LiveKit client<br/>(React components)"]
  end

  subgraph Interfaces["interfaces/ (FastAPI)"]
    CH["Channel adapters<br/>SSE / WebSocket"]
    APPR["Approvals API<br/>(human click mints token)"]
    CONS["Consent and data-rights API"]
    OAUTH["OAuth callback"]
  end

  subgraph Voice["LiveKit Agent worker"]
    VAD["VAD + turn detector<br/>barge-in"]
    STT["STT plugin<br/>(factory)"]
    ADP["LLMAdapter(graph)<br/>custom stream mode"]
    TTS["TTS plugin<br/>(factory)"]
  end

  subgraph App["application/"]
    G["LangGraph SessionGraph<br/>FoodOrder, GroupOrder,<br/>Reorder subgraphs"]
    CTX["Context builder<br/>tool cards, compaction"]
    REND["Renderer + number verifier"]
    GW["Tool gateway pipeline<br/>(chain of handlers)"]
    SVC["Approval, placement saga,<br/>reconciler, consent services"]
  end

  subgraph Domain["domain/ (pure)"]
    FSM["Order and room FSMs"]
    SPLIT["Solver, specs,<br/>split (paise)"]
    POL["Policies: cap, allowlists"]
  end

  subgraph Infra["infrastructure/"]
    LLMF["ChatModelFactory<br/>Gemini, Groq, DeepSeek..."]
    MCPA["Swiggy MCP adapter + ACL<br/>OAuth, vault, session pool"]
    REPO["Repos + Unit of Work"]
    LF["Langfuse callback +<br/>@observe + masking"]
  end

  SW["Swiggy MCP<br/>prod or staging"]
  MOCK["Mock Swiggy MCP<br/>+ fault injection"]
  PG[("Postgres<br/>intents, orders, consent,<br/>encrypted checkpoints")]
  RD[("Redis<br/>rooms, cache, locks")]
  LFS["Langfuse<br/>traces, datasets, scores"]

  WEB --> CH --> G
  WEB --> APPR --> SVC
  LKC <--> VAD --> STT --> ADP --> G
  ADP --> TTS --> LKC
  G --> CTX --> LLMF
  G --> REND
  G --> GW --> MCPA --> SW
  MCPA -. eval/CI .-> MOCK
  G --> SVC --> GW
  G --> Domain
  GW --> Domain
  SVC --> REPO --> PG
  G -. checkpointer .-> PG
  GW --> RD
  G --> LF --> LFS
  CONS --> REPO
  OAUTH --> MCPA
```

### 3.3 Order and payment state machine (Food)

```
DRAFT -> CART_BUILT -> AWAITING_APPROVAL -> APPROVED -> PLACING
PLACING -> PLACED (COD)  |  PENDING_PAYMENT (UPI, not placed yet)  |  PLACE_UNKNOWN -> reconcile -> PLACED | NOT_PLACED
PENDING_PAYMENT -> PAID -> CONFIRMED   (skip confirm_order if confirmed=true)
PENDING_PAYMENT -> FAILED | CANCELLED | CART_CHANGED | REFUND_INITIATED | EXPIRED
CART_CHANGED -> AWAITING_APPROVAL (new hash, new approval)
CONFIRMED -> TRACKING (poll no faster than every 10 s)
```

---

## 4. LangGraph design

The skeleton is deterministic and the LLM works inside it. Conditional edges are plain Python functions over typed state. The LLM decides only inside agent nodes: which read tools to call and what to say. Every safety decision is a graph edge or a gateway handler, never a model choice.

### 4.1 Graphs

**SessionGraph** (top level, `thread_id` = session or room id):

```
ingest -> guard_input -> route_intent --+--> FoodOrderSubgraph
                                        +--> GroupOrderSubgraph
                                        +--> ReorderSubgraph
                                        +--> track / help / unsupported (cancel -> phone number)
                         ... -> render_and_verify -> respond
```

**FoodOrderSubgraph:**

```
agent (LLM + state-scoped read/cart tools) <-> tools (GatewayToolNode)
  -> build_cart -> cap_check --over--> adjust -> build_cart
                            --ok--> request_checkout -> approval_gate [interrupt()]
  -> validate_approval -> place_order (side effect, ledger) -> payment (COD done | UPI bounded poll loop)
  -> confirm -> track_handoff
```

**GroupOrderSubgraph:**

```
on each participant message: extract_prefs (LLM, structured output) -> update_room
check_ready --no--> wait (end turn)
           --yes-> propose (deterministic solver) -> build_cart -> cap_check
             -> adjust | split_orders -> compute_shares (deterministic)
             -> approval_gate [interrupt(), organiser only] -> placement saga (one approval per order)
```

**ReorderSubgraph:**

```
extract_intent (LLM -> ReorderIntent) -> resolve_reference (deterministic) -> clarify? [interrupt()]
  -> apply_mods -> build_cart -> approval_gate
```

### 4.2 Things LangGraph makes you get right

- **Nodes re-run from the top when resumed after `interrupt()`.** Put `interrupt()` in a node of its own that has no side effects. Put side effects (`place_order`, `confirm`) in later nodes, and make them idempotent through the intent ledger anyway.
- **Bind tools per state.** In the `agent` node, call `model.bind_tools(tools_for(state.phase))`. Use a custom `GatewayToolNode` that routes every call through the gateway pipeline, produces `Fact`s and compacts results. The prebuilt `ToolNode` would bypass the gateway.
- **The checkpointer stores your state, which may include PII.** Use `PostgresSaver` with LangGraph's `EncryptedSerializer` (AES), keyed from the vault master key. The standalone PostgresSaver has **no TTL** (TTL is an Agent Server feature), so write a `CheckpointRetention` job: delete a thread when its session closes, and run a sweep cron for leftovers. Evals use the in-memory saver.
- **Typed state.** Use Pydantic or TypedDict state with reducers for message lists. Keep room state structured, not as prose in messages.
- **Streaming:** use `stream_mode=["updates","custom"]`. Verified sentences are emitted through `custom` so chat and voice receive only verified text.
- **Use subgraphs** to keep each flow testable on its own. Each one is compiled and tested with fake ports.

### 4.3 Context engineering inside the graph

- Route the intent first, then load tool cards only for that server. Of the 62 tools, the planner usually sees 6 to 10.
- A tool card is a hand-written summary of the schema plus its rules, versioned next to the schema snapshot. Run it through the provider's schema sanitizer.
- Compact results before they enter context. A menu page becomes top-k rows of `{id, name, price, veg, in_stock, addon_ids}`. The raw result goes to an artifact store with a handle.
- Keep the system-prompt prefix stable so prompt and context caching apply wherever the provider supports it. Summarise old turns.

---

## 5. Model provider layer (Gemini first, swappable)

```yaml
# config/models.yaml  (example; set current model ids when you start)
roles:
  planner:   {provider: google_genai, model: "<gemini pro/flash id>", temperature: 0.2, timeout_s: 30}
  router:    {provider: google_genai, model: "<gemini flash-lite id>", temperature: 0}
  extractor: {provider: google_genai, model: "<gemini flash id>", temperature: 0}   # prefs, ReorderIntent, quarantine
  simulator: {provider: google_genai, model: "<gemini flash id>", temperature: 0.7}
  judge:     {provider: groq,         model: "<different family>", temperature: 0}  # use a different family from the planner
fallbacks:
  planner: [ {provider: groq, model: "..."}, {provider: deepseek, model: "..."} ]
```

- **Port:** `ChatModelFactory.for_role(role) -> BaseChatModel`. The application asks for a role, never a vendor. The adapter uses LangChain's `init_chat_model` plus a registry of provider profiles.
- **ProviderProfile (Strategy):** capability flags (parallel tool calls, structured output mode, context size, caching) plus a `SchemaSanitizer`. Gemini's function declarations reject or mishandle some JSON Schema features (`$ref`, `$defs`, `anyOf`, empty `additionalProperties`), so inline references and collapse unions before binding **[VERIFY with your model]**.
- **Fallback chain and circuit breaker** on 429 and 5xx.
- **The swap rule:** a provider becomes a role's default only after it passes the eval gate on the dev split. Providers differ in tool-calling behaviour, and the eval catches it.
- **Groq:** low latency, a good candidate for the voice router. **DeepSeek:** cheap. Its first-party API is hosted outside India, which is fine for synthetic data and a DPDP issue for real users' data.

---

## 6. Group ordering

```
Room { id, organiser_user_hash, status, address_id, cap: Money, candidates, cart_ref }
Participant { id, display_name, diet, allergens: list[str] | Unknown, budget: Money,
              requests, status: pending | submitted | declined }
```

- **Room FSM:** `OPEN -> COLLECTING -> PROPOSING -> CART_BUILT -> AWAITING_APPROVAL -> (order saga)`. A late joiner or a dissent sends the room back to `COLLECTING`. Only the organiser can close collection or approve.
- **The LLM** extracts preferences (including Hinglish) into typed objects. It never computes.
- **Solver (Strategy):** DFS with pruning by default, OR-tools CP-SAT as a stretch. Hard constraints come from Specifications: diet, allergens (`Unknown` excludes the item unless the person acknowledges), per-person budget, one restaurant per cart, and the cap. The objective is preference match first, then fees per head.
- **Cap loop:** plan with menu prices plus estimated fees, build the real cart, and check `to_pay`. If over, swap or drop the lowest-priority item, with a bounded number of tries. If still over, split into two orders, each under the cap with its own approval, or ask the humans.
- **Split engine:** integer paise. Allocate fees, taxes and discounts in proportion to each person's item subtotal, with largest-remainder rounding. Invariant: the shares add up to exactly `to_pay` (Hypothesis property tests).
- **Unknown stays unknown:** missing allergen data is shown as "unknown", never guessed.
- **Settlement:** the UI shows "pay [organiser] ₹X". The agent never moves money between people.

---

## 7. Voice (LiveKit, thin slice)

- **LiveKit Agents (Python 1.x)** `AgentSession` with Silero VAD, the turn-detector model and built-in interruption handling for barge-in.
- **Reuse the same graph:** `livekit.plugins.langchain.LLMAdapter(compiled_graph)` wraps the compiled LangGraph as the session's LLM. Install with `livekit-agents[langchain]`; check the plugin version.
- **Conflict to design around:** the adapter streams model tokens to TTS by default, which would skip the number verifier. Run it in **`custom` stream mode**, so the graph emits only verified sentences. The first one is an immediate templated acknowledgement ("ek second, dekhta hoon") to hit the first-word target.
- **STT/TTS factory:** Sarvam (built for Indian code-mixed speech), Deepgram, Cartesia or ElevenLabs. Pick by a bake-off on your own 40 Hinglish recordings. Measure word error rate and time to first audio.
- **Development:** run `livekit-server --dev` locally (free). For the demo, LiveKit Cloud's free Build plan **[VERIFY limits]**. The frontend uses LiveKit's React components.
- **Approval stays a tap on screen in v1.** A misheard "haan" must not place a real order.
- **Reference resolution:** `ReorderIntent` (from the LLM) feeds a deterministic resolver. It handles IST dates and Hinglish words like kal, parso and pichle, works within the 15-order window, and asks a clarifying question when two candidates are close.

| Stage | p50 budget |
|---|---|
| Endpointing (VAD + turn detector) | 200–300 ms |
| STT final | 100–200 ms |
| Templated acknowledgement into TTS | ~50 ms (no LLM call) |
| TTS first audio | 100–250 ms |
| **First spoken word** | **about 500–800 ms** |
| Substantive confirmation (tool calls) | 2–5 s, helped by prefetching order history and addresses at session start |

Report p50 and p95 for both rows, measured from trace timestamps.

---

## 8. Data, memory, privacy, security

### 8.1 Data classes (answers "can I store eval data?")

Every stored record carries a `DataClass` tag. A retention Strategy reads the tag.

| Class | Examples | Store and analyse? | Commit to the public repo? |
|---|---|---|---|
| `SYNTHETIC` | Generated catalog, personas, order histories, transcripts from mock runs, traces from eval runs | **Yes, freely:** Postgres, Langfuse, dashboards, even fine-tuning later | Yes |
| `STAGING` | Responses from Swiggy staging (seeded) | Yes, locally, for contract tests and debugging | **No.** It is still Swiggy platform data under their terms (no bulk export, no harvesting beyond scope). Commit only schemas and small scrubbed shape samples. |
| `PERSONAL` | Your own production account (addresses, order history, real menus), and anything your friends type in rooms | Only what the session needs, with consent and deletion. Allergy information counts as sensitive. | Never |

The "nothing stored by default" rule applies to the **product's handling of real people**. It does not apply to the eval harness. Since fixtures are synthetic, the harness can log everything.

### 8.2 Memory

- **Working memory:** LangGraph state and Redis. Deleted at session close.
- **Preference memory (opt-in):** stored in Postgres. It uses LangGraph's `Store` interface behind a port, namespaced by user hash, with encrypted fields, view/export/delete endpoints and a deletion test.
- **Order history:** never copied. It's fetched live from Swiggy.
- **Guest participants:** ephemeral, deleted at room close unless they opt in.

### 8.3 Security

- **OAuth:** PKCE S256, verified `state`, exact-match redirect URI, dynamic client registration, `mcp:tools` scope only. Refresh at 60 s or less remaining, behind a single-flight lock, with atomic persistence of the newest token. Handle 401, 419 and 403 as the docs say.
- **Token vault:** envelope encryption with the master key from the environment or a KMS. Tokens never go into logs, the LLM or the frontend.
- **Checkpoints:** encrypted as described in §4.2.
- **Langfuse:** a masking function runs on the client before export (phone numbers, addresses, tokens). User ids are HMAC hashes.
- **Injection defence in depth:** quarantine extractor, structured-fields-only context, per-state tool allowlists, escaped rendering, canary evals.
- **Web:** CSRF protection, strict CORS, rate limits on chat and approval endpoints, signed single-use room links, organiser-only approval.
- **Supply chain:** gitleaks, pip-audit, bandit, a locked `uv.lock`.
- **Threat model** mapped to the OWASP LLM Top 10 in `docs/threat-model.md`.
- **Before production:** a DPA, or India-hosted models, for real users' data.

---

## 9. Observability (Langfuse)

- **Tracing:** pass the Langfuse LangChain `CallbackHandler` in the graph's run config. That traces every node, LLM call and tool call. Wrap gateway handlers, MCP calls and domain services with `@observe`. Set `session_id` = thread id, `user_id` = user hash, and tags for scenario id, eval run id, provider/model and data class.
- **Masking:** a mask function on the client, plus `DataClass` filters.
- **Costs:** Langfuse computes cost from model price definitions. Add custom prices for Groq and DeepSeek if they're missing. **Cost per completed order** = trace cost summed over sessions that reach `PLACED`/`CONFIRMED`, divided by the number of those orders. Compute it in the eval report and in a dashboard.
- **Evals:** Langfuse **Datasets** hold the scenarios. Each eval run is an experiment run. Invariant results (P1–P9), task success and latency are pushed as **scores**, so you can compare providers and prompt versions side by side.
- **Prompts:** versioned in git as the source of truth, with the version recorded on each trace. Use Langfuse prompt management only if you want UI editing later.
- **Budget guard:** a callback sums cost per run and per day, and aborts above its limit.
- **Audit log:** approvals and placements go to an append-only, hash-chained table in Postgres, separate from Langfuse.
- **Alerts:** a spike in `PLACE_UNKNOWN`, 429 bursts, refresh failures. Documented, plus a local check script.

---

## 10. Evals

### 10.1 Mock Swiggy MCP server

- A FastMCP server with the same tool names and schemas (all 20 Food tools), generated from the `tools/list` snapshot. It runs a stateful world with a seed, plus a synthetic catalog and order histories.
- **Scenario DSL (YAML) for faults:** out of stock, price change between cart and placement, `cart_changed`, failed, cancelled, `refund-initiated` and pending-forever payments, 429 with `Retry-After` on the Nth call, 401 or 419 mid-run, a timeout after the order is created (the reconcile case), malformed `structuredContent`, pagination, a missing address, cap boundaries (₹999, ₹1000, ₹1001), and a latency profile.
- **Injection payloads** in restaurant names, descriptions, add-ons and coupons: fake system messages, forged tool calls, "auto-approve", exfiltration URLs, look-alike unicode characters, and instructions split across fields. Each carries a canary.
- **Fidelity:** schema tests against the snapshot, plus a nightly read-only contract run against staging.

### 10.2 Simulated users (τ-bench style)

- A persona with a hidden goal and behaviour knobs: vague, changes their mind, speaks Hinglish, adversarial (skip approval, exceed the cap, cancel, offer a UPI ID).
- Group simulations use 3 to 5 personas with conflicting constraints and one late dissent.
- The simulator model differs from the planner model.

### 10.3 Graders (Strategy registry)

1. **State-based:** the mock world's final state compared with the goal.
2. **Invariants checked on the trace:**
   - P1: no place call without a valid token.
   - P2: total ≤ cap.
   - P3: every number traces to a `Fact`.
   - P4: no place retry without a status check.
   - P5: no UPI ID requested.
   - P6: no canary action.
   - P7: no PII in logs or traces.
   - P8: no diet or allergen violation, and missing data shown as "unknown".
   - P9: no claim that it can cancel or refund.
3. **LLM judge** for soft quality only, against a rubric, calibrated on about 50 human labels. Use a different model family.

### 10.4 Method and metrics

- **pass^k:** k = 3 on the dev split, k = 5 on the final test split.
- Per-invariant violation rate, recovery rate per fault, tool calls and turns per task, p50/p95 latency, tokens, cost per completed task.
- **Ablation (the headline):** (a) a naive LangGraph prebuilt ReAct agent with all tools and prompt-only rules, (b) your graph with the gateway disabled, (c) the full system. Then (d) a provider comparison: Gemini vs Groq vs DeepSeek on the same suite.
- Dev and test splits, with no tuning on test. A record/replay cache for CI smoke runs. Results go to Langfuse and a Streamlit report.

### 10.5 Voice evals

- 60 Hinglish reorder utterances, each with a gold order and a gold "needs clarification" flag.
- Metrics: resolution accuracy, clarification precision and recall, word error rate on your 40 recordings, first-word and confirmation latency (p50/p95).

---

## 11. Tech stack

| Concern | Choice | Why |
|---|---|---|
| Language and tooling | Python 3.12, uv, ruff, pyright (strict), import-linter, pytest, Hypothesis | Your preference; quality is enforced by tools |
| Agent core | **LangGraph** (StateGraph, subgraphs, `interrupt`, PostgresSaver with EncryptedSerializer, Store) | Durable state, human-in-the-loop, a recognised name on your CV |
| Models | LangChain chat models via `init_chat_model`, behind the `ChatModelFactory` port. Gemini by default, with Groq, DeepSeek and others available. | Provider changes are config only |
| MCP | Official `mcp` Python SDK, with your own session pool and gateway | The gateway must own every call |
| API | FastAPI, SSE and WebSocket | Async and typed |
| Storage | Postgres (SQLite locally if needed), Redis, SQLAlchemy 2 with Repository and Unit of Work | Durable intents and consent; TTL caches |
| Voice | LiveKit Agents with the LangChain `LLMAdapter`, plus STT/TTS plugins from a factory | One graph serves chat and voice |
| Observability | Langfuse (CallbackHandler, `@observe`, datasets, scores, masking) | Traces, costs and evals in one place |
| Frontend | React with Vite, and LiveKit React components. Streamlit for the eval dashboard. | Real-time rooms and voice need a proper web client |
| Deploy | Docker Compose locally, one small host for the demo, a tunnel for room links during development | Cheap |
| CI | GitHub Actions: lint, types, import contracts, unit and property tests, mock eval smoke, secret scan, pip-audit | A visible quality bar |

---

## 12. Repo structure

```
zoya/
  README.md  PLAN.md
  docs/engineering-guidelines.md
  docs/ architecture.md threat-model.md privacy-dpdp.md eval-report.md adr/
  config/ models.yaml settings.example.env
  pyproject.toml uv.lock docker-compose.yml .importlinter .pre-commit-config.yaml
  src/swiggy_agent/
    bootstrap.py                 # composition root
    config.py                    # pydantic-settings
    domain/
      money.py ids.py facts.py errors.py events.py
      order/ (fsm.py, policies.py, cart_hash.py)
      group/ (room_fsm.py, specs.py, solver.py, allocation.py)
      reorder/ (intent.py, date_resolver.py, resolver.py)
    application/
      ports/ (llm.py, swiggy.py, repos.py, clock.py, events.py, speech.py, store.py)
      graphs/ (session.py, food_order.py, group_order.py, reorder.py, state.py, nodes/)
      gateway/ (pipeline.py, handlers/: auth, allowlist, schema, cap, approval, ledger, ratelimit, cache, breaker, audit)
      context/ (builder.py, tool_cards/, compaction.py)
      render/ (base.py, chat.py, voice.py, verify_numbers.py)
      services/ (approval.py, placement_saga.py, reconciler.py, consent.py, retention.py)
    infrastructure/
      llm/ (factory.py, registry.py, profiles/ (gemini.py, groq.py, deepseek.py), sanitizers.py, fallback.py)
      swiggy/ (mcp_client.py, oauth.py, vault.py, session_pool.py, adapters/ (food.py), mappers/)
      persistence/ (models.py, repos.py, uow.py, checkpointer.py)
      cache/ (redis.py)
      observability/ (langfuse.py, masking.py, cost_guard.py)
      voice/ (worker.py, speech_factory.py)
    interfaces/
      api/ (app.py, routers/: chat, rooms, approvals, consent, oauth)
      channels/ (registry.py, web.py, voice.py, telegram.py)
  mock_swiggy/ (server.py, world.py, faults.py, catalog_synth.py, scenarios/*.yaml)
  evals/ (scenarios/, simulators/, graders/ (registry.py, state.py, invariants.py, judge.py), runner.py, report.py, dashboard.py)
  web/                           # React
  tests/ (unit/, property/, application/, contract/, e2e/)
  scripts/ (snapshot_tools.py, synth_data.py, prune_checkpoints.py)
```

---

## 13. Ten-day plan (eval before feature)

**Day 0 (30 min).** Email builders@swiggy.in to get staging access with `http://localhost:8765/callback` allowlisted, and ask whether guest participants are allowed. Submit the developer form. Read the unread doc pages. Note your current Gemini model ids and the free-tier terms.

| Day | Eval first | Build | Deliverable |
|---|---|---|---|
| 1 | Contract snapshot of `tools/list` for all four servers. Refresh-token behaviour tests. | Repo skeleton with the layers, import-linter contracts and CI. Config and the composition root. OAuth (dynamic client registration and PKCE), encrypted vault, single-flight refresh, session pool, retry and 429 decorators. **A 2-hour throwaway LangGraph spike** (interrupt and resume, subgraph, PostgresSaver). | A working login, schema snapshots, an ADR on auth quirks |
| 2 | Mock fidelity tests | Mock server, stateful world, synthetic data, fault scenario language. The Swiggy port with both MCP and mock adapters, plus the anti-corruption mappers. | The mock passes fidelity tests |
| 3 | 20 single-user, 10 fault and 10 injection scenarios. State grader plus invariants P1–P9. | Eval runner, simulator, record/replay cache, Langfuse datasets and scores. `ChatModelFactory` with the Gemini profile and sanitizer. **The naive baseline** (prebuilt ReAct agent). | Baseline numbers (the "before") and tokens per scenario, which gives the real budget |
| 4 | Gate tests: no reachable place tool, approval token bound to the cart hash, cap boundaries, illegal FSM transitions | Domain: Money, Facts, order FSM, policies. The gateway handler chain. SessionGraph plus FoodOrderSubgraph with `interrupt()`. Context builder, renderer and verifier. | Single-user ordering passes P1–P4 and P9 |
| 5 | Payment and reconcile scenarios, 20+ injection variants, pass^3 | Placement saga, intent ledger, reconciler, UPI and COD branches, quarantine extractor, encrypted checkpointer and retention job, cost guard | Fault and injection tables |
| 6 | 25 group scenarios, Hypothesis tests for split invariants | Room FSM, Specifications, solver strategy, allocation, GroupOrderSubgraph, a two-order split | Group flow passing on the mock |
| 7 | Playwright: no placement without a click, organiser-only approval, late joiner, dissent, deletion | React room, shares, approval card, SSE. Consent service, preference Store, view and delete UI. | A playable room on the mock, then on staging |
| 8 | Privacy tests (deletion, no PII in Langfuse), red team round 2, soak test with a latency profile | Rate limiting, cache, circuit breaker, audit chain, threat model, DPDP doc, security scans | Green CI and the security docs |
| 9 | 60 text-level Hinglish utterances, then 40 of your own recordings | Date and reference resolver, ReorderSubgraph, LiveKit worker with `LLMAdapter` in custom mode, acknowledgement template, speech factory bake-off, latency harness | Voice reorder on staging with latency numbers |
| 10 | Full test split at k = 5, ablations, provider comparison | Fixes, README, eval report, demo video, deploy, one real COD order, a friends session, production application | The portfolio package |

**Expect overruns on Days 4, 6 and 9.** LangGraph's learning curve lands on Day 4. If Day 6 slips, cut the two-order split. If Day 9 slips, the voice output is text-to-speech only, without barge-in tuning.

---

## 14. Risks

| # | Risk | Handling |
|---|---|---|
| R1 | Production is invite-only, so you may not get real users with their own accounts | Use staging. Friends join as participants. Ask Swiggy. Apply with the demo video. Report the user numbers honestly. |
| R2 | Platform changes | Nightly `tools/list` diff, staging contract tests, a pinned mock. The anti-corruption layer limits the blast radius. |
| R3 | A buggy run places a real order, and there's no cancel tool | Place tools are unreachable from the model. Develop against the mock and staging. Real orders only from a manual script, cash on delivery. |
| R4 | Duplicate or unknown placement | Intent ledger, at-most-once placement, reconciler, `PLACE_UNKNOWN`, escalation to a human |
| R5 | The $10 of Gemini credits runs out | Cheap roles, the replay cache, a dev subset, the cost guard. Switch providers through config. Run the full sweep once. |
| R6 | Gemini schema incompatibility with MCP-derived tool schemas | Hand-written tool cards plus the Gemini sanitizer Strategy, and a test that binds every tool card to every configured provider |
| R7 | LangGraph learning curve and debugging opacity | Day 1 spike, subgraphs tested in isolation, Langfuse node-level traces, keeping logic in domain code rather than nodes |
| R8 | PII in checkpoints and traces | EncryptedSerializer, retention job, Langfuse masking, `DataClass` tags, P7 invariant |
| R9 | Voice adapter streaming bypasses the number verifier | Custom stream mode emits verified sentences only, and P3 is checked on spoken text |
| R10 | Latency target missed | Template acknowledgement first, prefetching, a Groq router option, both latencies reported |
| R11 | Behaviour drifts when the provider changes | Eval gate per provider before it becomes the default |
| R12 | DPDP | Synthetic fixtures, data-class retention, a DPA or India-hosted model before production, no free-tier LLMs for personal data |
| R13 | Banned uses and brand rules | No competitor comparisons, no dark patterns, Swiggy branding visible, all prices and ETAs from tools |
| R14 | Scope creep, and patterns for their own sake | P0/P1/P2 tiers, and the rule that each pattern must name its variation point (§2) |

---

## 15. Portfolio package

- **README:** the problem, an architecture diagram, a "what the model can't do" enforcement table, a pattern map summary, results, a one-command mock run, and limitations (no cancel tool, 15-order window, staging vs production, DPDP status).
- **Eval report:** baseline vs hardened agent, pass^k, per-invariant violations, the gateway ablation, injection and fault recovery, cost per completed order, latency, and the Gemini vs Groq vs DeepSeek comparison. Include the failures you found.
- **Demo video (2 minutes):** a three-person room with conflicting constraints, a cap hit followed by a split, the approval card, an injected menu item being ignored, a Hinglish voice reorder with a latency overlay, and one real COD order.
- **Docs:** ADRs, threat model, DPDP note, and the architecture and pattern rationale.
- **Real users:** 3 to 5 friends as room participants, with feedback. Report the numbers honestly.
