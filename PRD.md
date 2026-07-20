# PRD — Agent Runner (Governed Agent Runner)

> Product Requirements Document for the governed agent-runner take-home exercise.
> This document describes **what** the product is, who it is for, the problems it solves, and the
> complete set of requirements it must satisfy. It is derived from `BRIEF.md` and the provided
> scaffold (`app/`, `tests/`). The companion `TECHNICAL_DESIGN.md` describes **how** it is built.
>
> Status: **Requirements baseline.** Implementation has not started; this is the specification the
> implementation is verified against.

---

## 1. Document control

| Field | Value |
|---|---|
| Product | Agent Runner — governed agent runner |
| Document type | Product Requirements Document (PRD) |
| Audience | Implementer (senior backend / agent-systems engineer), evaluation committee |
| Source of truth | `BRIEF.md` (exercise brief) + provided scaffold |
| Stack | Python 3.11+, `asyncio`, FastAPI, pytest |
| Level / time | Senior IC (4–7 yrs) · ~8–12 focused hours, up to 4 calendar days |
| Out of scope | Real model provider, DB, broker, Temporal/Celery, auth, Docker/K8s, frontend |

Throughout this document, **must** / **shall** denote hard requirements; **should** denotes a strong
recommendation; **may** denotes optional behaviour. Every requirement is tagged `FR-x.y` for
traceability into `TECHNICAL_DESIGN.md` and the test plan.

---

## 2. Purpose & problem statement

### 2.1 Purpose
Build a small **governed agent runner**: a backend service that drives an LLM agent through a
**tool-use loop** to accomplish a task, under **governance controls** (it can run in simulation,
ask a human before acting, or act autonomously within a budget), **streams** its progress live, and
then **verifies** that the agent actually produced the side effects the task expected.

### 2.2 Problem
Shipping agents as a product is not just "call the model in a loop." Production agents must:
- **Call models and tools reliably** — structured output that can be validated, recoverable tool
  failures, bounded execution so a confused model cannot run forever.
- **Run under governed autonomy** — not every action should fire automatically. Some need simulation,
  some need a human, some need a budget cap. The governance policy must be inspectable and
  testable in isolation.
- **Integrate LLM APIs resiliently** — distinguish transient (throttle/5xx) from permanent (auth/bad
  request) failures and retry only the former.
- **Ship with behaviour verification as a first-class deliverable** — assert the side effects the
  task expected actually happened, and flag regressions (unexpected effects).

This take-home is a microcosm of exactly that, small enough to finish but deep enough to show senior
judgment in async Python, distributed-systems fundamentals (state machines, retries, idempotency),
and test-driven development.

### 2.3 Why the domain is trivial
The agent operates over a tiny, generic toolset (a toy contacts "workspace" with read tools and
side-effecting write tools). The *domain* is deliberately trivial — the engineering around the agent
is the point: the loop, the governance, the resilience, and the verification.

### 2.4 Why the model is mocked
The foundation model is a deterministic mock (implement against a `ModelClient` Protocol, not a
vendor SDK). This makes the agent logic fully testable offline with **no keys, no network, no cost**,
and makes the running server and the tests fully deterministic. A real provider would implement the
same Protocol.

---

## 3. Stakeholders & context

| Stakeholder | Interest |
|---|---|
| **Implementer** | Builds the five `TODO(candidate)` components + tests; owns every line; must explain/extend live. |
| **Evaluation committee** | Reads commits and README; runs `pip install -r requirements.txt && pytest`; conducts follow-up interview. |
| **Operator (surrogate user)** | Creates tasks, starts runs, watches SSE streams, resolves approval gates, inspects verdicts. |
| **Reviewer (human-in-the-loop)** | Approves or rejects writes at supervised / budget-exhausted gates. |
| **Downstream consumer** | Reads the `Verdict` to decide whether a run's behaviour is equivalent to expectation (e.g. before promoting a shadow run to live). |

**Follow-up interview context:** the implementer will walk through their code and extend it live. The
design must therefore be explainable and buildable-on — clarity and sound judgment matter more than
volume.

---

## 4. Goals & non-goals

### 4.1 Goals
1. **G1 — Bounded agent loop:** a loop capped by `max_steps` that calls the model, validates
   structured output, calls tools, and feeds observations back — without crashing on recoverable
   errors.
2. **G2 — Governed autonomy:** a pure, exhaustively testable policy with four correct behaviours
   (read-always, shadow, supervised, autonomous-with-budget) enforced end-to-end through the loop.
3. **G3 — Resilient model invocation:** distinguish **transient** (throttle) from **permanent**
   (fatal) failures; retry only the former, with exponential backoff.
4. **G4 — Exactly-once side effect:** an idempotent `send_message` keyed by a stable idempotency
   key, so retries/duplicates never send twice.
5. **G5 — Behaviour-equivalence verification:** diff expected vs. actual side effects; works
   identically for shadow (simulated) runs so a shadow stage yields an equivalence proof with zero
   real-world impact.
6. **G6 — Observable runs:** every observable event is emitted as a `Step` and streamed over SSE;
   run state is queryable.
7. **G7 — Tests as a first-class deliverable:** meaningful, deterministic tests across the loop,
   gates, retries, idempotency, and verifier; TDD discipline visible.

### 4.2 Non-goals (out of scope — `BRIEF.md` §5)
- A real model provider, real database, message broker, Temporal/Celery, auth, Docker/K8s, a frontend.
- State persists in-process only; no cross-process coordination.
- No agent framework (LangChain/etc.) that hides the loop, the gating, or the retries — implementing
  those **is** the exercise.

### 4.3 Anti-goals (explicitly avoid)
- A loop that can hang (e.g. waiting forever on an approval gate, or recursing past `max_steps`).
- Crashing the run on recoverable errors (unknown tool, `ToolError`, malformed model output on the
  first attempt).
- Retrying permanent errors (wastes time and quota).
- Sending a message twice on a retry (the canonical exactly-once failure).
- A verifier that ignores unexpected effects (silent regressions).

---

## 5. User stories & journeys

### 5.1 Operator: create and observe a run
1. Operator creates a task: `goal`, `scenario`, `autonomy`, `expected_effects`.
2. Operator starts a run; the agent begins in the background.
3. Operator opens the SSE stream; existing steps replay, then live steps tail.
4. Operator watches thoughts, tool calls, tool results, gates, and the final step.
5. Operator fetches the run: `completed` with a `Verdict`, or `failed` with an `error`.

### 5.2 Reviewer: human-in-the-loop gate
1. A supervised or budget-exhausted autonomous write pauses the run (`awaiting_approval`).
2. The SSE stream emits a `gate` step with a `gate_id`.
3. Reviewer posts a decision: `approved: true|false`.
4. On approval, the write executes and the loop continues. On rejection, a failed observation is fed
   back and the loop continues (the model may retry differently or finish).

### 5.3 Operator: shadow equivalence proof
1. Operator runs a task in **shadow** autonomy.
2. Writes are simulated — no real side effects — but `Effect`s are still recorded (`simulated=True`).
3. The verifier diffs expected vs. actual exactly as for a live run.
4. A passing verdict is an **equivalence proof** with zero real-world impact, suitable for promoting
   the task to `supervised` or `autonomous`.

### 5.4 Operator: autonomous with budget
1. Operator runs a task in **autonomous** autonomy.
2. The first `max_auto_writes` writes auto-approve and execute.
3. The next write pauses for approval (budget exhausted) — the run cannot run away unbounded.

---

## 6. Functional requirements

### 6.1 Agent loop — `app/agent.py::run_agent` (the centrepiece)

- **FR-1.1** The loop **shall** be bounded by `deps.settings.max_steps`. Each turn asks the model for
  a structured decision via `_decide` (model call + `AgentIntent` validation + parse-retry).
- **FR-1.2** Model output **shall** be JSON validated into an `AgentIntent`. Malformed output triggers
  a parse-retry (up to `parse_max_retries`); if still invalid, the run **shall** be marked `failed`
  with a clear error.
- **FR-1.3** On `intent == "final"`: the agent **shall** emit a `final` step, mark the run
  `completed`, and stop the loop.
- **FR-1.4** Unknown tools and `ToolError`s **shall** be fed back as observations (appended to
  `messages`) so the model can recover; they **must not** crash the run.
- **FR-1.5** Tool calls **shall** pass through the autonomy gate (`evaluate_gate`):
  - `requires_input` → pause for human approval (`_await_approval`); on rejection, feed a failed
    observation back and continue; on approval, proceed to execute.
  - `dry_run` → simulate (no real side effect) but still record an `Effect` with `simulated=True`.
  - `allowed` → execute; on a successful **write**, append an `Effect` and bump the write counter
    (the gate's budget depends on it).
- **FR-1.6** The agent **shall** emit a `Step` for every observable event (thought / tool_call /
  tool_result / gate / final / error) via `store.publish` so the SSE endpoint can stream them.
- **FR-1.7** On completion, the agent **shall** run `verify(task, run)` and attach the `Verdict` to
  the run. (The `Task` is obtained via `deps.store.get_task(run.task_id)`.)
- **FR-1.8** On any exception (model `FatalError`, gate timeout, …) the agent **shall** mark the run
  `failed` with the exception message. The agent **shall always** call `store.mark_done(run.id)` in
  a `finally` block so SSE consumers unblock.
- **FR-1.9** If the loop reaches `max_steps` without a terminal intent, the run **shall** terminate
  cleanly as `failed` with a message indicating the step budget was exhausted (a bounded loop must
  not hang).
- **FR-1.10** The write counter **shall** increment only on a successful, real (non-dry-run) write,
  so simulated writes and rejected writes do not consume the autonomous budget.
- **FR-1.11** After an approval is granted for a `requires_input` gate, the tool **shall** execute
  without being re-gated on the same turn.

### 6.2 Governed autonomy — `app/autonomy.py::evaluate_gate` (pure function)

- **FR-2.1** **read** tools **shall** always be allowed (`allow=True`), at every autonomy level.
- **FR-2.2** **shadow**: write tools **shall** be simulated — `GateDecision(dry_run=True)`. Full
  behaviour, no real side effects.
- **FR-2.3** **supervised**: write tools **shall** always pause for human approval
  (`requires_input=True`, `allow=False`).
- **FR-2.4** **autonomous**: write tools **shall** auto-approve up to `max_auto_writes`; once
  `writes_so_far >= max_auto_writes`, the next write **shall** pause for approval (budget/threshold
  gate). The budget is checked **before** the write executes.
- **FR-2.5** `evaluate_gate` **shall** be a pure function: no I/O, no globals, no side effects, total
  over its inputs — so it is exhaustively unit-testable and table-testable.
- **FR-2.6** Every `GateDecision` **shall** include a human-readable `reason` explaining the decision
  (useful for streaming, logs, and debugging).

### 6.3 Behaviour-equivalence verification — `app/verifier.py::verify`

- **FR-3.1** Each `ExpectedEffect` **shall** be matched by at least one actual `Effect` with the same
  `tool` and whose `args` contain the expected `match` key/values (subset match). Each actual effect
  **shall** be consumed at most once.
- **FR-3.2** Any actual effect not accounted for by an expected one **shall** be reported as
  `unexpected` (a regression).
- **FR-3.3** `Verdict.passed` **shall** be `True` iff there are no `missing` and no `unexpected`
  effects.
- **FR-3.4** The verifier **shall** work identically for shadow runs (effects there are
  `simulated=True`) — that is how a shadow stage yields an equivalence proof without touching the
  real world.
- **FR-3.5** The verifier **shall** be pure (no I/O) and deterministic; ties (multiple actuals
  matching one expected) **may** be broken by list order, documented as an assumption.
- **FR-3.6** The `Verdict` **shall** record `matched`, `missing`, `unexpected`, `mode`
  (the run's autonomy), and a `detail` string.

### 6.4 Resilient model invocation — `app/model_client.py::complete_with_retry`

- **FR-4.1** `complete_with_retry` **shall** retry `ThrottleError` (429/5xx) with exponential
  backoff up to `settings.model_max_retries`, sleeping
  `settings.model_backoff_base_seconds * (2 ** attempt)` between attempts.
- **FR-4.2** `FatalError` (and any other non-throttle exception) **shall** be raised immediately; the
  function **shall not** retry permanent errors.
- **FR-4.3** On success, the function **shall** return the model's raw text.
- **FR-4.4** The semantics of `model_max_retries` (retries-after-first vs. total attempts) **shall**
  be documented as an assumption and kept consistent with the test assertions.

### 6.5 Idempotent side effect — `app/tools.py::Workspace.send_message`

- **FR-5.1** `send_message` **shall** require `contact_id` and `idempotency_key` (raise `ToolError`
  if either is missing) and **shall** require the contact to exist.
- **FR-5.2** If the `idempotency_key` was already used, `send_message` **shall** return the prior
  result **without** sending again (include `"deduped": True`). The returned dict **shall** be a copy
  so callers cannot mutate the cached record.
- **FR-5.3** Otherwise, `send_message` **shall** append to `self.messages`, remember the result under
  the key in `self._idem`, and return it with `"deduped": False`.
- **FR-5.4** The result dict **shall** include `message_id` and `contact_id`.
- **FR-5.5** The agent (`_execute`) derives a stable idempotency key per `(run, step)`
  (`f"{run.id}:{len(run.steps)}"` when not provided); a retried or duplicated call within the same
  step **shall** dedupe.

### 6.6 API surface (already wired — must pass)

- **FR-6.1** `POST /api/v1/tasks` → `Task` (body: `goal`, `scenario`, `autonomy`,
  `expected_effects`).
- **FR-6.2** `GET /api/v1/tasks/{id}` → `Task`.
- **FR-6.3** `POST /api/v1/runs` → `Run` (body: `{ task_id }`); **shall** start the agent in the
  background and return the run immediately.
- **FR-6.4** `GET /api/v1/runs/{id}` → `Run` (`status`, `steps`, `effects`, `verdict`).
- **FR-6.5** `POST /api/v1/runs/{id}/decision` → `{ok}` (body: `{ approved }`); **shall** resolve an
  approval gate; **shall** return 409 when no gate is open.
- **FR-6.6** `GET /api/v1/runs/{id}/events` → `text/event-stream` (SSE); **shall** replay history
  then tail live events, and emit a `done` sentinel when the run finishes.
- **FR-6.7** Run status machine **shall** be:
  `pending → running → (awaiting_approval ↔ running) → completed | failed | rejected`.

### 6.7 Tests (first-class deliverable)

- **FR-7.1** Loop: happy path (completes + verdict attached), unknown-tool recovery, `max_steps` →
  failed, `final` stops the loop, `ToolError` fed back.
- **FR-7.2** Autonomy gates: all four behaviours, end-to-end through the loop (shadow records
  simulated effects only; supervised awaits approval then executes on approve / continues on reject;
  autonomous budget gates after `max_auto_writes`).
- **FR-7.3** Retries: throttle-retries-then-succeeds (assert call count), fatal-not-retried,
  parse-retry then fail.
- **FR-7.4** Idempotency: sends once; duplicate key returns prior result with `deduped=True` and does
  not append; missing key/contact raises.
- **FR-7.5** Verifier: pass (exact), pass (subset), missing → fail, unexpected → fail, multi-match
  consumes each actual once, shadow effects treated identically.
- **FR-7.6** Tests **shall** be deterministic and readable, and **should** be written before the code
  (TDD). Integration tests against the ASGI app **may** be marked `@pytest.mark.integration`.

---

## 7. Non-functional requirements

| ID | Requirement |
|---|---|
| **NFR-1 Determinism** | Given the same task + scenario + model script, a run produces the same steps, effects, and verdict. No wall-clock dependence in assertions. |
| **NFR-2 Offline** | Zero external services, API keys, or network calls. The mock model + in-process store suffice. |
| **NFR-3 Bounded execution** | No run can hang: `max_steps` caps iterations; approval gates have a timeout; `store.mark_done` always fires. |
| **NFR-4 Isolation** | Each run gets its own `Workspace` and scripted `MockModelClient` (see `app/api.py`). Tests use fresh `Store`/`Workspace` via `make_run`. |
| **NFR-5 Zero-setup run** | `pip install -r requirements.txt && pytest` is green on Python 3.11+ with no manual setup. |
| **NFR-6 Type safety** | Idiomatic typed async Python; Pydantic models validate the contract at the boundaries. |
| **NFR-7 Observability** | Every observable event is a `Step`; SSE replays then tails; run state is queryable. |
| **NFR-8 Explainability** | The code is readable and extensible enough to explain and extend in a live interview. |

---

## 8. Evaluation criteria & weights (`BRIEF.md` §6)

| Dimension | Weight | Strong looks like |
|---|---|---|
| Agent loop correctness | 25% | Clean bounded loop; structured-output parse + retry; tool errors fed back not fatal; every event emitted; terminal handling. |
| Governed autonomy | 20% | Pure, exhaustively-tested gate; all four behaviours correct; budget threshold enforced; human-in-the-loop without deadlocking the loop. |
| Distributed-systems fundamentals | 20% | Idempotent exactly-once side effect; throttle-vs-fatal retry with backoff; safe handling of the async approval gate. |
| Verification | 15% | Correct expected-vs-actual diff incl. unexpected effects; works for shadow runs. |
| Tests / TDD discipline | 15% | Meaningful tests across loop, gates, retries, idempotency, verifier; deterministic; readable. |
| Python craft | 5% | Idiomatic, typed, readable async Python you'd be proud of in a year. |

**Senior bar:** all five pieces working end-to-end with solid tests, and sound judgment on edge cases
(the write budget, throttle vs fatal, rejection paths, shadow verification). Less interest in volume
than in correctness, resilience, and tests.

---

## 9. Optional stretch (only if the core is solid — note in README)

- **S1** A second autonomy nuance (e.g. per-tool overrides, or a `dry_run` "diff preview" before a
  supervised approval).
- **S2** A reconnect-friendly SSE consumer, or `last-event-id` resume.
- **S3** Structured logging of each step with a correlation id.
- **S4** A property-based or table-driven test for `evaluate_gate`.

---

## 10. Constraints & assumptions

### 10.1 Constraints
- **Offline & deterministic:** foundation model is a mocked `ModelClient` Protocol; no keys, network,
  or cost. Scripts are keyed by `scenario` in `app/seed.py`.
- **In-process state:** single event loop; plain dicts + asyncio primitives suffice (`app/store.py`).
- **Python 3.11+**; must run with `pip install -r requirements.txt && pytest` with zero manual setup.
- **AI tools allowed** but the implementer owns every line and must explain/extend it live.
- **No agent frameworks** that hide the loop, gating, or retries.

### 10.2 Assumptions to document in the README (decisions for ambiguous points)
- **A1** Semantics of `model_max_retries`: retries-after-first vs. total attempts.
- **A2** Terminal-on-`max_steps`: failed (chosen) vs. completed-without-verdict.
- **A3** Idempotency key stability: which step counter is used so within-turn retries dedupe.
- **A4** `run_agent` obtains the `Task` via `deps.store.get_task(run.task_id)` (it is handed a `Run`).
- **A5** Verifier consumes actuals in expected-order (first-match); ties broken by list order.
- **A6** A rejected gate is a failed observation, not a terminal state — the loop continues.

> If a requirement is ambiguous, make a reasonable assumption, document it, and move on (`BRIEF.md`
> ground rules).

---

## 11. Success criteria & acceptance

- **SC-1** All five `TODO(candidate)` components implemented and working end-to-end through the
  FastAPI app.
- **SC-2** The provided example tests pass, plus meaningful new tests covering FR-7.1–7.5.
- **SC-3** `pip install -r requirements.txt && pytest` is green on Python 3.11+ with zero manual
  setup.
- **SC-4** README documents key design decisions, assumptions (A1–A6), and next steps.
- **SC-5** The code is explainable and extensible in a live follow-up interview.
- **SC-6** Git history shows small, sensible commits (not one dump).

---

## 12. Glossary

| Term | Definition |
|---|---|
| **Agent loop** | The bounded turn-by-turn cycle: model decision → tool call → observation → repeat. |
| **AgentIntent** | The structured decision the model produces each turn (tool_use or final). |
| **Autonomy level** | `shadow` \| `supervised` \| `autonomous` — governs how writes proceed. |
| **Gate** | A human-in-the-loop approval pause for a write (`awaiting_approval`). |
| **GateDecision** | The policy output for one tool call: `allow`, `dry_run`, `requires_input`, `reason`. |
| **Effect** | A side effect that actually occurred (or was simulated in shadow mode). |
| **ExpectedEffect** | A side effect the task expects; matched as a subset against actual effects. |
| **Verdict** | Pass/fail result of diffing expected vs. actual effects. |
| **Idempotency key** | A stable key per `(run, step)` making `send_message` exactly-once. |
| **Shadow run** | A run where writes are simulated — equivalence proof with zero real-world impact. |
| **ThrottleError / FatalError** | Retryable vs. permanent model-invocation errors. |
| **SSE** | Server-Sent Events stream of `Step`s for a run. |
