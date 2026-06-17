# Agent Runner — Senior Product Engineer (Agent Systems) Take-Home

**Level:** Senior (IC, 4–7 yrs) · **Time budget:** ~8–12 focused hours (please take up to 4 calendar days)
**Stack:** **Python 3.11+**, **async** (`asyncio`), **FastAPI**, **pytest**. No frontend.

A **starter scaffold** is provided — it imports and runs, with the parts you build marked
`TODO(candidate)`. See `README.md` for how to run it.

---

## 1. What you're building

A small **governed agent runner**: a backend service that drives an LLM agent through a **tool-use
loop** to accomplish a task, under **governance controls** (it can run in simulation, ask a human
before acting, or act autonomously within a budget), **streams** its progress, and then **verifies**
that the agent actually produced the side effects the task expected.

The agent operates over a tiny, generic toolset (a toy contacts "workspace" with read tools and
side-effecting write tools). The *domain* is deliberately trivial — the engineering around the agent
is the point: the loop, the governance, the resilience, and the verification.

The foundation model is mocked deterministically (you implement against a `ModelClient` Protocol, not
a vendor SDK), so everything is testable offline with no keys, network, or cost.

---

## 2. Why this exercise

The role is building agents as a product: loops that call models and tools, run under governed
autonomy with human-in-the-loop controls, integrate LLM APIs resiliently, and ship with
behaviour-verification as a first-class deliverable. This take-home is a microcosm of exactly that,
small enough to finish but deep enough to show senior judgment in async Python, distributed-systems
fundamentals (state machines, retries, idempotency), and test-driven development.

---

## 3. What to implement

All five live behind `TODO(candidate)` markers; the contract types, FastAPI routes, SSE plumbing,
store, and mock model are already provided.

### 3.1 The agent loop — `app/agent.py::run_agent` (the centrepiece)
A bounded loop (capped by `max_steps`). Each turn: get a structured decision from the model → either
finish, or call a tool → feed the observation back. Model output is JSON validated into an
`AgentIntent`; malformed output gets a parse-retry, then fails the run. Unknown tools and tool errors
are fed back as observations so the model can recover — they must not crash the run. Emit a `Step` for
every observable event so it can stream. On completion, run the verifier and attach the verdict.

### 3.2 Governed autonomy — `app/autonomy.py::evaluate_gate` (pure function)
Decide how each tool call proceeds, given the run's autonomy level and how many writes have happened:
- **read** tools: always allowed.
- **shadow**: writes are *simulated* — full behaviour, zero real side effects.
- **supervised**: every write pauses for explicit human approval.
- **autonomous**: writes auto-approve up to a configurable budget, then pause for approval.

Keep it pure (no I/O) so it's exhaustively unit-testable.

### 3.3 Behaviour-equivalence verification — `app/verifier.py::verify`
Diff the side effects the task *expected* against the effects the run *actually* produced, and issue a
pass/fail verdict (missing expected effects, and unexpected/extra effects, both fail). It must work
identically for shadow runs — that's how a shadow stage yields an equivalence proof with zero
real-world impact.

### 3.4 Resilient model invocation — `app/model_client.py::complete_with_retry`
Retry `ThrottleError` (429/5xx) with exponential backoff up to a max; raise `FatalError` (and anything
else) immediately. Distinguishing transient from permanent failures is the skill here.

### 3.5 Idempotent side effect — `app/tools.py::Workspace.send_message`
Make `send_message` exactly-once on an `idempotency_key`: a retried or duplicated call must never send
twice. The agent already derives a stable key per `(run, step)`.

### 3.6 Tests (first-class deliverable)
Write meaningful tests for what you build. We expect coverage of: the loop (happy path, unknown-tool
recovery, max-steps), the autonomy gates (all four behaviours, end-to-end through the loop), retries
(throttle-retries-then-succeeds, fatal-not-retried, parse-retry), idempotency, and the verifier
(pass/missing/unexpected). Practising TDD — tests before the code — is something we want to see.

---

## 4. API surface (already wired — you make it pass)

```
POST /api/v1/tasks                 → Task        (body: goal, scenario, autonomy, expected_effects)
GET  /api/v1/tasks/{id}            → Task
POST /api/v1/runs                  → Run         (body: { task_id }) — starts the agent in the background
GET  /api/v1/runs/{id}             → Run         (status, steps, effects, verdict)
POST /api/v1/runs/{id}/decision    → {ok}        (body: { approved }) — resolve an approval gate
GET  /api/v1/runs/{id}/events      → text/event-stream (SSE) — live steps, replays history then tails
```

A run moves through statuses: `pending → running → (awaiting_approval ↔ running) → completed | failed`.

---

## 5. Out of scope (don't build these)
A real model provider, real database, message broker, Temporal/Celery, auth, Docker/K8s, a frontend.
Keep state in-process. Don't pull in an agent framework (LangChain/etc.) that hides the loop, the
gating, or the retries — implementing those *is* the exercise.

---

## 6. What we evaluate

| Dimension | Weight | Strong looks like |
|---|---|---|
| Agent loop correctness | 25% | Clean bounded loop; structured-output parse + retry; tool errors fed back not fatal; every event emitted; terminal handling. |
| Governed autonomy | 20% | Pure, exhaustively-tested gate; all four behaviours correct; budget threshold enforced; human-in-the-loop without deadlocking the loop. |
| Distributed-systems fundamentals | 20% | Idempotent exactly-once side effect; throttle-vs-fatal retry with backoff; safe handling of the async approval gate. |
| Verification | 15% | Correct expected-vs-actual diff incl. unexpected effects; works for shadow runs. |
| Tests / TDD discipline | 15% | Meaningful tests across loop, gates, retries, idempotency, verifier; deterministic; readable. |
| Python craft | 5% | Idiomatic, typed, readable async Python you'd be proud of in a year. |

**Senior bar:** all five pieces working end-to-end with solid tests, and sound judgment on the edge
cases (the write budget, throttle vs fatal, rejection paths, shadow verification). We're less
interested in volume than in correctness, resilience, and tests.

### Optional stretch (only if the core is solid — note in your README)
- A second autonomy nuance (e.g. per-tool overrides, or a `dry_run` "diff preview" before a supervised
  approval).
- A reconnect-friendly SSE consumer, or last-event-id resume.
- Structured logging of each step with a correlation id.
- A property-based or table-driven test for `evaluate_gate`.

---

## 7. Submitting
Send a **git repository** (link or zip with `.git` history — we look at commits; small, sensible ones
beat one dump) whose **README** covers: how to run it and the tests, your key design decisions and
trade-offs (especially the autonomy gates, the idempotency key strategy, and throttle-vs-fatal retry),
any assumptions, and what you'd do next with more time.

It must run with `pip install -r requirements.txt && pytest` on **Python 3.11+** with zero manual setup.

There is a **follow-up interview** where we walk through your code and ask you to extend it live — so
work in a way you can explain and build on.

### Ground rules
- AI tools (Claude, Copilot, etc.) are **allowed and encouraged** — but you own every line and must be
  able to explain and modify any of it live.
- If a requirement is ambiguous, make a reasonable assumption, **document it**, and move on.

*Questions about the brief? Email [HIRING CONTACT].*
