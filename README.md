# Agent Runner — Governed Agent Runner

A small service that drives an LLM agent through a tool-use loop under governance controls
(autonomy levels, approval gates, write budgets), streams its progress over SSE, and verifies
that it actually did what it was supposed to (a behaviour-equivalence check against expected side
effects). The foundation model is a deterministic in-process mock, so the whole thing is
testable offline with no keys, network, or external services.

## Run it

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest -q                                    # full suite
pytest -q -m "not integration"               # fast unit suite only
uvicorn app.main:app --reload                # http://127.0.0.1:8000  (docs at /docs)
```

Requires Python 3.11+. Zero manual setup: `pip install -r requirements.txt && pytest` is green
out of the box.

## Deploy on Render

A `render.yaml` blueprint is included. It defines a single-instance Python web service that
runs `uvicorn app.main:app --host 0.0.0.0 --port $PORT` (no `--reload` in production).

1. Push this repo to GitHub/GitLab.
2. In Render, **New → Blueprint**, select the repo. Render reads `render.yaml` and provisions
   the `agent-runner` web service.
3. Deploy. The mock model needs no API keys or secrets — `PORT` is the only env var and Render
   injects it automatically. Interactive docs land at `https://<your-service>.onrender.com/docs`.
4. `GET /healthz` is the health check.

**Single-instance constraint (important):** all run state lives in an in-process dict
(`app/store.py`) — tasks, runs, SSE subscribers, and approval-gate futures. Render must run
**exactly one instance / one worker**. Scaling to multiple instances would split runs across
processes (`GET /runs/{id}` 404s on the wrong instance; SSE streams and approval gates break).
The blueprint pins one instance. State is also wiped on every deploy, restart, or free-tier
sleep — acceptable for a demo; for production, externalize the store (see "Next steps" S2).

## What it does

- **Create a task** (`POST /api/v1/tasks`) with a goal, a deterministic model `scenario`, an
  `autonomy` level (`shadow` / `supervised` / `autonomous`), and a list of `expected_effects`.
- **Start a run** (`POST /api/v1/runs`): the agent loop runs in the background, bounded by
  `max_steps`.
- **Stream progress** (`GET /api/v1/runs/{id}/events`): SSE — snapshots existing steps, then tails
  live, then emits a `done` sentinel with the terminal status.
- **Human-in-the-loop** (`POST /api/v1/runs/{id}/decision`): approve/reject a paused write.
  409 if no gate is open.
- **Fetch the run** (`GET /api/v1/runs/{id}`): status, steps, effects, and the verifier's `Verdict`.

## Architecture

```
evaluate_gate (pure)  ─┐
verify        (pure)  ─┤   run_agent (the loop) ── store (SSE + gates) ── FastAPI
complete_with_retry    ─┤        ▲
send_message (idem.)   ─┘        └── AgentDeps (model, workspace, registry, store, settings)
```

- **Pure functions** (`evaluate_gate`, `verify`) are I/O-free and table-testable.
- **All I/O** (model call, approval future, `store.publish`) lives in `run_agent`.
- **`AgentDeps`** is the injection seam; tests use `make_run` (`tests/helpers.py`) to supply a
  scripted `MockModelClient`, fresh `Workspace`, and isolated `Store`.
- The model is mocked via the `ModelClient` Protocol; a real provider adapter would satisfy the
  same interface.

## Key design decisions

**D1 — Pure gate, pure verifier, I/O in the loop.** The autonomy policy and the verifier are pure
functions; the loop owns all I/O. This makes the policy exhaustively table-testable and the
verifier a plain diff.

**D2 — Budget counts only real writes.** Shadow (simulated) and rejected writes do not consume the
autonomous write budget. The counter lives in the loop, not the gate — the gate only reads it.

**D3 — Retry only `ThrottleError`.** `FatalError` and unknown exceptions propagate immediately
(retrying a permanent error wastes time and quota). Exponential backoff
`base * 2**attempt`. **A1:** `model_max_retries` = retries *after* the first attempt, so total
attempts = `model_max_retries + 1`. The test asserts the exact call count.

**D4 — Content-addressed idempotency key (A3).** For a write, `run_agent` derives the key once per
logical tool call as `f"{run.id}:{tool}:{contact_id}:{sha256(body)[:8]}"` *before* execution. The
same logical send re-emitted on a later turn produces the same key, so `send_message` returns the
cached result with `deduped=True` and does not send again. `send_message` returns copies at both
branches so callers cannot mutate the cached record. This makes exactly-once hold across the
realistic duplicate path (a confused model re-issuing the same write).

**D5 — Rejected gate is a failed observation, not a terminal `rejected` status (A6).** The loop
continues; the model may retry differently or emit `final`. No effect is recorded and the budget is
not consumed on rejection/timeout.

**D6 — Shadow = equivalence proof.** Shadow effects are ordinary `Effect`s with `simulated=True`.
The verifier does not branch on `simulated`, so a shadow run that produces the expected effects is
an equivalence proof without touching the real world.

**D7 — Bounded loop + always `mark_done`.** `max_steps` exhaustion → `failed`. A `finally` block
always calls `store.mark_done(run.id)` so SSE consumers unblock even on failure.

**D8 — Approval gate as an asyncio Future with timeout.** `_await_approval` uses
`asyncio.wait_for`; timeout → rejected → failed observation → loop continues.

## Edge-case handling

| Scenario | Handling |
|---|---|
| Malformed model output (1st attempt) | Parse-retry via `_decide` (re-prompt "reply with ONLY JSON") |
| Malformed after `parse_max_retries` | `failed`: "unparseable model output" |
| Unknown tool | `error` step + observation fed back; loop continues |
| `ToolError` from a tool | `(result={error}, ok=False)`; observation fed back |
| `ThrottleError` | Retry with backoff up to `model_max_retries`, then re-raise → `failed` |
| `FatalError` | Raise immediately → `failed`: "model fatal: …" |
| Approval granted | Execute on the same turn, no re-gate |
| Approval rejected/timeout | Failed observation; loop continues; no effect; budget not consumed |
| `max_steps` exhausted | `failed`: "max_steps (N) reached without completion" |
| Shadow write | Simulated result + `Effect(simulated=True)`; no real send; budget not consumed |
| Autonomous budget hit | Next write → `requires_input` → `awaiting_approval` |
| Duplicate `send_message` (same content-addressed key) | Prior result + `deduped=True`; no second send |
| `send_message` missing key/contact | `ToolError` → fed back as observation |
| Task missing for a run | `failed`: "task … not found" |
| Any uncaught exception | `failed` with `str(exc)`; `mark_done` still fires |
| SSE subscriber joins mid-run | `subscribe` snapshots, tails live, `done` on `mark_done` |
| `POST /decision` with no open gate | 409 |

## Assumptions register

| ID | Assumption |
|---|---|
| A1 | `model_max_retries` = retries after the first attempt (total = `max_retries + 1`). |
| A2 | `max_steps` exhaustion → `failed` (a bounded loop without a terminal intent did not accomplish the task). |
| A3 | Idempotency key is content-addressed: `f"{run.id}:{tool}:{contact_id}:{hash(body)}"`. |
| A4 | `run_agent` fetches the `Task` via `deps.store.get_task(run.task_id)`. |
| A5 | Verifier uses first-match; ties broken by actual-list order. |
| A6 | Rejected gate is a failed observation, not a terminal `rejected` status. |

## Next steps (with more time)

- **S1** A real model provider adapter (Anthropic/OpenAI) satisfying `ModelClient`.
- **S2** Persistent state (DB) + a real message broker instead of the in-process `Store`.
- **S3** Structured per-step logging with `run_id` / `step_index` correlation ids (the `Step.index`
  field already supports this; a logging handler that emits JSON lines per publish is a small add).
- **S4** Property-based tests for `evaluate_gate` (hypothesis): exactly one decision shape holds for
  all inputs.
- **S5** Concurrent-run stress tests + SSE backpressure.
- Auth, Docker/K8s, and a frontend are explicitly out of scope (see `BRIEF.md`).
