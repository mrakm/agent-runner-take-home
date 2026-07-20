---
title: Agent Runner — Implementation Design
date: 2026-07-20
status: approved
---

# Agent Runner — Implementation Design

> Implementation design for the governed agent-runner take-home. Consolidates the binding
> implementation decisions for the take-home exercise, building on `PRD.md` (what) and
> `TECHNICAL_DESIGN.md` (the full design surface). This spec records the **decisions we are
> committing to** so implementation can proceed without re-deriving them.

## 1. Scope

Implement the five `TODO(candidate)` components in the provided scaffold, ship the test suite
specified in `TECHNICAL_DESIGN.md` §7, and document the design in the README. The PRD + technical
design are already complete and approved by the user; this spec records the binding decisions
made during brainstorming:

- **D-key** Content-addressed idempotency key (A3) — recommended by TECHNICAL_DESIGN §4.3.1, user-approved.
- **D-order** Strict TDD, bottom-up — pure functions first, then async wrapper, then loop, then integration.
- **D-stretch** Ship S3 (structured per-step logging) only if core is solid by the time the loop is green.

## 2. Decisions

### 2.1 Architecture (already in TECHNICAL_DESIGN §2)

- Pure functions (`evaluate_gate`, `verify`) are I/O-free and table-testable.
- All I/O (model call, approval future, `store.publish`) lives in `run_agent`.
- `AgentDeps` is the injection seam; tests use `make_run` from `tests/helpers.py`.
- The model is mocked via `ModelClient` Protocol; a real adapter would satisfy the same interface.

### 2.2 Implementation order (TDD bottom-up)

Each step = tests first → impl → green → commit.

1. `tests/test_autonomy.py` + `app/autonomy.py::evaluate_gate` (pure)
2. `tests/test_verifier.py` + `app/verifier.py::verify` (pure)
3. `tests/test_tools.py` + `app/tools.py::Workspace.send_message` (idempotent)
4. `tests/test_model_client.py` + `app/model_client.py::complete_with_retry` (async)
5. `tests/test_agent.py` + `app/agent.py::run_agent` (loop, the centrepiece)
6. `tests/test_api.py` (`@pytest.mark.integration`)
7. `README.md` — A1–A6 + design decisions + edge-case table + next steps

If S3 ships: one extra commit between 5 and 6 for structured per-step logging.

### 2.3 Key design decisions (binding)

- **D1 — Pure gate, pure verifier, I/O in the loop.** Per TECHNICAL_DESIGN §2.3 / D1 in §9.
- **D2 — Budget counts only real writes.** Shadow/rejected writes do not consume the autonomous budget. Counter lives in the loop, not the gate.
- **D3 — Retry only `ThrottleError`.** `FatalError` and unknowns propagate immediately. Exponential `base * 2**attempt` backoff. A1: `model_max_retries` = retries *after* the first attempt (total = `+1`).
- **D4 — Idempotency: content-addressed key (A3, user-approved).** In `run_agent`, just before gate/execute for a write:
  ```python
  if tool.kind == "write" and "idempotency_key" not in intent.args:
      intent.args["idempotency_key"] = (
          f"{run.id}:{tool.name}"
          f":{intent.args.get('contact_id','')}"
          f":{hashlib.sha256(intent.args.get('body','').encode()).hexdigest()[:8]}"
      )
  ```
  `send_message` returns copies at both branches so callers can't mutate the cached record.
- **D5 — Rejected gate is a failed observation, not a terminal `rejected` status** (A6). The loop continues; the model may retry or emit `final`.
- **D6 — Shadow = equivalence proof.** Shadow effects are ordinary `Effect`s with `simulated=True`. Verifier does not branch on `simulated`.
- **D7 — Bounded loop + always `mark_done`.** `max_steps` exhaustion → `failed`. `finally: store.mark_done(run.id)` unblocks SSE consumers.
- **D8 — Approval gate as asyncio Future with timeout.** `_await_approval` uses `asyncio.wait_for`; timeout → rejected → failed observation → loop continues.

### 2.4 Non-goals (per BRIEF §5, PRD §4.2, TECHNICAL_DESIGN §12)

- No real model provider / DB / broker / Temporal / Celery / auth / Docker / K8s / frontend.
- State stays in-process.
- No agent framework (LangChain/etc.) that hides the loop, gating, or retries.

### 2.5 Stretch goals (only if core is solid)

- **S3** structured per-step logging with `run_id` / `step_index` correlation id.
- **S1, S2, S4** — listed in README "Next steps" but not implemented unless time permits.

## 3. Test plan

Per `TECHNICAL_DESIGN.md` §7. TDD discipline visible in commit history (§5 below).

- `tests/test_autonomy.py` — table-driven matrix of `evaluate_gate` over `(level, kind, writes_so_far)`.
- `tests/test_verifier.py` — pass (exact), pass (subset), missing → fail, unexpected → fail, multi-match consumes each actual once, shadow treated identically, empty/empty = pass, empty expected + non-empty actual = fail.
- `tests/test_tools.py` — sends once, duplicate key returns prior with `deduped=True`, distinct keys both send, missing key/contact → `ToolError`, unknown contact → `ToolError`, returned dict is a copy.
- `tests/test_model_client.py` — success on first call (no sleep), throttle-retries-then-succeeds (assert exact call count via A1), fatal not retried, non-`ModelError` propagates, throttle exhausts → raises.
- `tests/test_agent.py` — happy path, unknown tool fed back, `ToolError` fed back, `max_steps` → `failed`, `final` stops loop, shadow effects `simulated=True`, supervised approve/reject/timeout, autonomous budget gates after N, `FatalError` → `failed`, unparseable → `failed`, `mark_done` always fires.
- `tests/test_api.py` (`@pytest.mark.integration`) — create-task → start-run → poll → verdict, SSE replay+tails+`done` sentinel, decision with no gate → 409, supervised approve path.

### 3.1 Determinism techniques

- `model_backoff_base_seconds` tiny (scaffold default 0.05s); assert `model.calls` counts, not wall-clock. Patch `asyncio.sleep` in retry tests if needed.
- Approval-gate tests: start `run_agent` as a task, await `store.has_open_gate(run.id)`, call `store.resolve_gate(...)`, then await the task. Short `gate_timeout_seconds` (0.05s) for the timeout test.
- Terminal polling in API integration tests: await the SSE queue's `done` sentinel rather than fixed `sleep`.

### 3.2 Markers & conftest

- `pyproject.toml` already has `asyncio_mode = "auto"` — `async def test_*` runs without decoration.
- `tests/conftest.py::reset_global_store` already resets the module-global `store` between tests.
- `tests/test_api.py` is `@pytest.mark.integration` so the fast unit suite runs without it.

## 4. Edge-case handling (consolidated)

Per `TECHNICAL_DESIGN.md` §10:

| Scenario | Handling | FR |
|---|---|---|
| Malformed model output (1st attempt) | Parse-retry via `_decide` | FR-1.2 |
| Malformed after `parse_max_retries` | `failed`: "unparseable model output" | FR-1.2 |
| Unknown tool | `error` step + observation fed back; loop continues | FR-1.4 |
| `ToolError` from tool | `(result={error}, ok=False)`; observation fed back | FR-1.4 |
| `ThrottleError` | Retry w/ backoff up to `model_max_retries`, then re-raise → `failed` | FR-4.1 |
| `FatalError` | Raise immediately → `failed`: "model fatal: …" | FR-4.2 |
| Approval granted | Execute on same turn, no re-gate | FR-1.11 |
| Approval rejected/timeout | Failed observation; loop continues; no effect; budget not consumed | FR-1.5, FR-1.10 |
| `max_steps` exhausted | `failed`: "max_steps (N) reached without completion" | FR-1.9 |
| Shadow write | Simulated result + `Effect(simulated=True)`; no real send; budget not consumed | FR-2.2, FR-1.10 |
| Autonomous budget hit | Next write → `requires_input` | FR-2.4 |
| Duplicate `send_message` (same content-addressed key) | Prior result + `deduped=True`; no second send | FR-5.2 |
| `send_message` missing key/contact | `ToolError` → fed back as observation | FR-5.1 |
| Task missing for a run | `failed`: "task … not found" | A4 |
| Any uncaught exception | `failed` with `str(exc)`; `mark_done` still fires | FR-1.8 |
| SSE subscriber joins mid-run | `subscribe` snapshots, tails live, `done` on `mark_done` | FR-6.6 |
| `POST /decision` with no open gate | 409 | FR-6.5 |

## 5. Commit strategy (TDD-visible)

| # | Commit |
|---|---|
| 1 | `test(autonomy): table-driven tests for evaluate_gate` (red) |
| 2 | `feat(autonomy): implement evaluate_gate` (green) |
| 3 | `test(verifier): expected-vs-actual diff tests` (red) |
| 4 | `feat(verifier): implement verify` (green) |
| 5 | `test(tools): send_message idempotency tests` (red) |
| 6 | `feat(tools): implement send_message exactly-once` (green) |
| 7 | `test(model_client): throttle/fatal retry tests` (red) |
| 8 | `feat(model_client): complete_with_retry with exponential backoff` (green) |
| 9 | `test(agent): run_agent loop tests incl. shadow/supervised/autonomous` (red) |
| 10 | `feat(agent): implement run_agent with content-addressed idempotency` (green) |
| 11 | `test(api): integration tests for tasks/runs/decision/SSE` (red+green) |
| 12 | `docs: README documents A1–A6, design decisions, next steps` |

If S3 ships: one extra commit between 10 and 11.

## 6. Files touched

**Implement (5 files):** `app/model_client.py`, `app/autonomy.py`, `app/tools.py`, `app/verifier.py`, `app/agent.py`.

**New tests (6 files):** `tests/test_autonomy.py`, `tests/test_model_client.py`, `tests/test_tools.py`, `tests/test_verifier.py`, `tests/test_agent.py`, `tests/test_api.py`.

**Replace:** `tests/test_example.py` (delete or repurpose; the real per-component suites supersede it).

**Document:** `README.md`.

**Untouched:** `app/models.py`, `app/store.py`, `app/api.py`, `app/main.py`, `app/config.py`, `app/seed.py`.

## 7. Success criteria

- SC-1: All five `TODO(candidate)` components implemented and working end-to-end through the FastAPI app.
- SC-2: Provided example tests pass + meaningful new tests covering FR-7.1–7.5.
- SC-3: `pip install -r requirements.txt && pytest` is green on Python 3.11+ with zero manual setup.
- SC-4: README documents A1–A6, design decisions, edge cases, and next steps.
- SC-5: Code is explainable and extensible in a live follow-up interview.
- SC-6: Git history shows 12 small commits (or 13 with S3).

## 8. Assumptions register

| ID | Assumption | Rationale |
|---|---|---|
| A1 | `model_max_retries` = retries after the first attempt (total = `max_retries + 1`). | "retries" convention; test asserts the exact count. |
| A2 | `max_steps` exhaustion → `failed` (not completed-without-verdict). | Bounded loop without terminal intent did not accomplish the task. |
| A3 | Idempotency key is content-addressed: `f"{run.id}:{tool}:{contact_id}:{hash(body)}"`. User-approved. | Exactly-once holds across the realistic duplicate path (model re-issues same send on a later turn). |
| A4 | `run_agent` fetches the `Task` via `deps.store.get_task(run.task_id)`. | Agent is handed a `Run`; `verify` needs the `Task`. |
| A5 | Verifier uses first-match; ties broken by actual-list order. | Deterministic; documented. |
| A6 | Rejected gate is a failed observation, not a terminal `rejected` status. | BRIEF: "feed that back as a failed observation and continue." |

## 9. Out of scope (per BRIEF §5)

Real model provider, real DB, message broker, Temporal/Celery, auth, Docker/K8s, frontend. State stays
in-process. No agent frameworks that hide the loop, gating, or retries.