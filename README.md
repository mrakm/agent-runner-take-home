# Agent Runner — Senior Backend / Agent-Systems Take-Home

Thanks for taking the time. You'll build a small **governed agent runner**: a service that drives an
LLM agent through a tool-use loop under governance controls, streams its progress, and verifies that
it actually did what it was supposed to.

The full brief — requirements, what we evaluate, and the follow-up interview — is in **`BRIEF.md`**.
Read it first; this README only covers running the scaffold.

## Run it

```bash
python -m venv .venv && source .venv/bin/activate    # or: uv venv && source .venv/bin/activate
pip install -r requirements.txt                       # or: uv pip install -r requirements.txt
pytest -q                                             # the two example tests pass on a fresh checkout
uvicorn app.main:app --reload                          # http://127.0.0.1:8000  (interactive docs at /docs)
```

Requires **Python 3.11+**. There are **no external services, API keys, or network calls** — the
foundation model is a deterministic mock (`app/model_client.py`, scripted in `app/seed.py`) so the
agent logic is fully testable offline. You implement against the `ModelClient` Protocol, not a vendor.

On a fresh checkout the app imports and the example tests pass, but the core functions raise
`NotImplementedError` / `ToolError`. Your job is to fill in the `TODO(candidate)` markers.

## What's provided vs. what you build

**Provided (so you don't fight setup):**
- FastAPI app + routes (`app/api.py`, `app/main.py`): create task, start run, fetch run, post a
  decision, and the **SSE** event stream — all wired.
- The Pydantic contract (`app/models.py`): `AgentIntent`, `Task`, `Run`, `Step`, `Effect`,
  `Verdict`, `GateDecision`.
- `ModelClient` Protocol + deterministic `MockModelClient` (`app/model_client.py`).
- The in-memory `Store` with SSE fan-out and approval-gate futures (`app/store.py`).
- The tool registry + `Workspace` read tools, and toy seed data (`app/tools.py`, `app/seed.py`).
- Agent-loop helpers (`_decide`, `_await_approval`, `_execute`) and `tests/helpers.py::make_run`.

**You implement (search for `TODO(candidate)`):**
- `app/agent.py` — `run_agent()`: the agent loop (the centrepiece).
- `app/autonomy.py` — `evaluate_gate()`: the governed-autonomy policy (pure function).
- `app/verifier.py` — `verify()`: the behaviour-equivalence check.
- `app/model_client.py` — `complete_with_retry()`: throttle-aware retry with backoff.
- `app/tools.py` — `Workspace.send_message()`: an idempotent, exactly-once side effect.

…and **tests** for the parts you build — tests are a first-class deliverable here (see `BRIEF.md`).

## Ground rules (short version — full rules in BRIEF.md)
- TDD is expected: we want to see tests written for the agent loop, the gates, retries, idempotency,
  and the verifier — not just the happy path.
- AI tools are allowed, but you own every line; there's a follow-up interview where you'll explain and
  extend your own code.
- If something's ambiguous, make a reasonable call, note it here, and move on.

When done, update this README with your assumptions, key design decisions (especially around the
autonomy gates, idempotency, and throttle-vs-fatal retry), and what you'd do next with more time.
