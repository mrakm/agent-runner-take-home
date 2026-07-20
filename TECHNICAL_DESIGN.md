# Technical Design — Agent Runner (Governed Agent Runner)

> Technical design for implementing the five `TODO(candidate)` components in the provided scaffold.
> This describes **how** the product specified in `PRD.md` is built, grounded in the existing
> scaffold (`app/`, `tests/`). No code is changed by this document; it is the implementation plan and
> the reasoning behind it.
>
> Status: **Design baseline.** Every section maps to a requirement (`FR-x.y`) in `PRD.md`.

---

## 1. Document control

| Field | Value |
|---|---|
| System | Agent Runner — governed agent runner |
| Document type | Technical Design Document (TDD) |
| Stack | Python 3.11+, `asyncio`, FastAPI, Pydantic v2, pytest |
| State model | In-process; single event loop; dicts + asyncio primitives |
| Traceability | Each component maps to `PRD.md` functional requirements (`FR-x.y`) |

Conventions: pseudocode is Python-flavoured and illustrative, not final code. `must`/`shall` mirror
the PRD. Edge cases are called out inline and consolidated in §10.

---

## 2. System architecture

### 2.1 Component map

```
┌──────────────────────────── FastAPI app (app/main.py, app/api.py) ────────────────────────────┐
│ POST /tasks  GET /tasks/{id}  POST /runs  GET /runs/{id}  POST /runs/{id}/decision  GET /runs/{id}/events(SSE)│
└──────────┬─────────────────────────────────────────────────────────────────────────────────────┘
           │ asyncio.create_task(run_agent(run, deps))   (fire-and-forget background task)
           ▼
┌───────────────────────────── run_agent(run, deps)  (app/agent.py) ────────────────────────────┐
│  bounded loop (max_steps):                                                                    │
│    _decide ──► complete_with_retry(model) ──► AgentIntent (parse + parse-retry)               │
│    intent==final?  ──► emit final, status=completed, verify(task,run), stop                   │
│    else: tool=registry[intent.tool]; unknown? ──► feed observation, continue                  │
│          gate = evaluate_gate(autonomy, tool.kind, writes_done, max_auto_writes)             │
│          requires_input? ──► _await_approval (store.open_gate future, timeout)               │
│             approved? ──► execute; rejected? ──► feed failed observation, continue           │
│          dry_run?  ──► _execute(simulated) ──► record Effect(simulated=True)                 │
│          allowed?   ──► _execute(real) ──► on write: record Effect, writes_done++            │
│    append observation to messages ──► loop                                                   │
│  finally: store.mark_done(run.id)   (always — unblocks SSE)                                  │
└──────┬───────────────────┬──────────────────────────────┬─────────────────────────┬──────────┘
       │                   │                              │                         │
       ▼                   ▼                              ▼                         ▼
app/model_client.py   app/autonomy.py (pure)        app/verifier.py (pure)    app/store.py
complete_with_retry   evaluate_gate                 verify                     publish/mark_done/
(throttle vs fatal)   (4 behaviours + budget)       (expected vs actual)       open_gate/resolve_gate
       │                   │                              │                         │
       ▼                   ▼                              ▼                         ▼
app/tools.py          app/config.py (Settings)      app/models.py (contract)   app/seed.py (scripts)
Workspace.send_message                                                          CONTACTS/SCENARIOS
(idempotent exactly-once)
```

### 2.2 Key seam: dependency injection
`AgentDeps` (`app/agent.py`) injects `model`, `workspace`, `registry`, `store`, `settings`. This is
what makes the loop testable: tests supply a scripted `MockModelClient`, an isolated `Store`, and a
fresh `Workspace`. `make_run` (`tests/helpers.py`) is the canonical constructor used by every test.

### 2.3 Why this shape
- **Pure vs. I/O split:** `evaluate_gate` and `verify` are pure (no I/O) → exhaustively unit-testable.
  All I/O (model calls, approval future, SSE publishing) lives in `run_agent`, where it belongs.
- **Protocol not vendor:** the agent depends on `ModelClient` Protocol, not a SDK → the mock is a
  drop-in, and a real adapter would satisfy the same interface.
- **Single-event-loop store:** `app/store.py` uses plain dicts + `asyncio.Queue`/`Future`. Publishing
  is synchronous (`put_nowait`) so a subscriber can atomically snapshot existing steps and register
  for future ones without missing or double-counting a step.

---

## 3. Data model (provided — `app/models.py`)

| Type | Role | Fields of note |
|---|---|---|
| `AgentIntent` | Structured model output | `intent` (tool_use\|final), `thought`, `tool`, `args`, `answer`; self-validates: tool_use needs `tool`, final needs `answer`. |
| `ExpectedEffect` | Side effect the task expects | `tool`, `match` (subset of args that must match). |
| `Effect` | Side effect that actually occurred | `tool`, `args`, `simulated`. |
| `Task` / `TaskSpec` | Task definition | `goal`, `scenario`, `autonomy`, `expected_effects`; `Task` adds `id`. |
| `Step` | One observable event | `index`, `type`, `message`, `tool`, `args`, `result`, `ok`, `gate_id`. |
| `Verdict` | Verification result | `passed`, `matched`, `missing`, `unexpected`, `mode`, `detail`. |
| `Run` | One execution of a task | `id`, `task_id`, `autonomy`, `status`, `steps`, `effects`, `verdict`, `error`. |
| `GateDecision` | Policy output for one tool call | `allow`, `dry_run`, `requires_input`, `reason`. |

### 3.1 Run status machine (`FR-6.7`)
```
pending ──► running ──┬──► completed   (final intent; verdict attached)
                      │
                      ├──► awaiting_approval ──┐
                      │                        │ approve → running (execute, continue)
                      │                        │ reject  → running (failed observation, continue)
                      │                        │ timeout → running (treated as reject)
                      │
                      ├──► failed   (FatalError / unparseable output / max_steps / exception)
                      └──► rejected (per status literal; see §10.4)
```

---

## 4. Component designs

### 4.1 `complete_with_retry` — `app/model_client.py`  (`FR-4.1`–`FR-4.4`)

**Goal:** retry transient failures with exponential backoff; fail fast on permanent ones.

```python
async def complete_with_retry(model, messages, settings=SETTINGS) -> str:
    last_exc = None
    for attempt in range(settings.model_max_retries + 1):   # +1 = first try + retries (A1)
        try:
            return await model.complete(messages)
        except ThrottleError as exc:
            last_exc = exc
            if attempt >= settings.model_max_retries:
                break
            await asyncio.sleep(settings.model_backoff_base_seconds * (2 ** attempt))
        # FatalError and any other exception: do NOT catch → propagates immediately
    raise last_exc  # ThrottleError after exhausting retries
```

**Design notes:**
- Only `ThrottleError` is caught. `FatalError` and unknown exceptions propagate unchanged → permanent
  errors are never retried (`FR-4.2`).
- Backoff sequence: `base*2^0, base*2^1, …` — exponential, with a tiny base (`0.05s`) so tests are
  fast; bump in prod (`FR-4.1`).
- **A1 (assumption):** `model_max_retries` = number of *retries after the first attempt*, so total
  attempts = `model_max_retries + 1`. Documented in README; test asserts the exact call count.

**Edge cases:**
- *Exhausted throttle retries:* re-raise the last `ThrottleError` (do not swallow).
- *Fatal mid-retry-sequence:* propagates immediately — no further attempts.
- *Success on first call:* zero sleeps, one `complete()` call.

---

### 4.2 `evaluate_gate` — `app/autonomy.py` (pure)  (`FR-2.1`–`FR-2.6`)

**Goal:** decide how one tool call proceeds, given level, tool kind, and write budget. No I/O.

```python
def evaluate_gate(level, tool_kind, writes_so_far, max_auto_writes=SETTINGS.max_auto_writes) -> GateDecision:
    if tool_kind == "read":
        return GateDecision(allow=True, reason="read tools always allowed")

    # tool_kind == "write"
    if level == "shadow":
        return GateDecision(allow=True, dry_run=True, reason="shadow: simulate write, no real side effect")
    if level == "supervised":
        return GateDecision(allow=False, requires_input=True, reason="supervised: human approval required")
    if level == "autonomous":
        if writes_so_far < max_auto_writes:
            return GateDecision(allow=True, reason=f"autonomous: within budget ({writes_so_far}/{max_auto_writes})")
        return GateDecision(allow=False, requires_input=True,
                            reason=f"autonomous: budget exhausted ({writes_so_far}/{max_auto_writes}), approval required")
    # unreachable: AutonomyLevel is a Literal; defensive default
    return GateDecision(allow=False, requires_input=True, reason=f"unknown autonomy level: {level}")
```

**Decision matrix (table-testable):**

| level \ kind | read | write |
|---|---|---|
| shadow | allow, dry_run=F | allow, **dry_run=T** |
| supervised | allow, dry_run=F | allow=F, **requires_input=T** |
| autonomous (writes < budget) | allow, dry_run=F | **allow=T** |
| autonomous (writes ≥ budget) | allow, dry_run=F | allow=F, **requires_input=T** |

**Design notes:**
- Budget checked **before** execution; the agent bumps `writes_so_far` only on a successful real
  write, so simulated/rejected writes never consume budget (`FR-1.10`, `FR-2.4`).
- Pure and total: every `(level, kind, writes_so_far, max_auto_writes)` maps to one decision →
  table/property-testable (`FR-2.5`).
- Every decision carries a `reason` (`FR-2.6`).

---

### 4.3 `send_message` — `app/tools.py::Workspace` (idempotent)  (`FR-5.1`–`FR-5.5`)

**Goal:** exactly-once on `idempotency_key`.

```python
def send_message(self, contact_id="", body="", idempotency_key="", **_):
    if not contact_id or not idempotency_key:
        raise ToolError("contact_id and idempotency_key are required")
    if contact_id not in self.contacts:
        raise ToolError(f"contact {contact_id!r} not found")

    if idempotency_key in self._idem:
        prior = dict(self._idem[idempotency_key])     # return a copy
        prior["deduped"] = True
        return prior

    message_id = f"msg_{len(self.messages) + 1}"
    record = {"id": message_id, "contact_id": contact_id, "body": body, "key": idempotency_key}
    self.messages.append(record)
    result = {"message_id": message_id, "contact_id": contact_id, "deduped": False}
    self._idem[idempotency_key] = dict(result)        # cache a copy
    return dict(result)                               # return a copy
```

**Design notes:**
- First call: appends to `self.messages`, caches the result under the key, returns `deduped=False`
  with `message_id` + `contact_id` (`FR-5.3`, `FR-5.4`).
- Repeat call (same key): returns the **prior** result with `deduped=True`, **without** appending →
  exactly-once (`FR-5.2`).
- Returns copies at both branches so callers cannot mutate the cached record (`FR-5.2`).
- `_execute` injects `idempotency_key = f"{run.id}:{len(run.steps)}"` when missing → a retried or
  duplicated call within the same step dedupes (`FR-5.5`). See §4.3.1 for the stability mechanic.

#### 4.3.1 Idempotency-key stability across retries within one turn (`FR-5.5`, A3)

The hazard: `_execute` derives the key from `f"{run.id}:{len(run.steps)}"`, and `store.publish`
**appends** to `run.steps` on every `emit`. So `len(run.steps)` grows *during* a turn (a `thought`
and a `tool_call` are published before the tool runs). If the agent re-attempts the *same* logical
send later in the run, naively re-deriving the key from the current `len(run.steps)` would produce a
**different** key and send twice — breaking exactly-once.

**The rule (mechanic):** the key is derived **once per logical tool call, at the moment `_execute`
runs**, and the same logical send reuses that key on any re-attempt. Concretely:

1. Within a single turn, `_execute` is called exactly once per tool invocation; `len(run.steps)` at
   that instant is the stable index for that send. (The `thought` and `tool_call` steps were already
   published, so the index reflects this turn's call uniquely.)
2. There is no in-turn retry of `_execute` itself — the loop calls `_execute` once per turn. A
   "retry" of the same logical send happens on a **later turn**, where the model re-emits the same
   `tool_use`. To dedupe across turns, the agent must pass a **stable key tied to the logical send,
   not the turn**.

**Recommended implementation — derive the key from the run + the call identity, not `len(steps)`:**
The provided `_execute` uses `len(run.steps)`, which is *turn-unique* but not *send-unique* across
turns. To make a cross-turn re-send dedupe, override the key with a content-derived identity before
calling `_execute`, e.g.:

```python
# In run_agent, before invoking the gate/execute for a write, set a stable key:
if tool.kind == "write" and "idempotency_key" not in intent.args:
    # Stable per logical send: same (run, tool, contact_id, body) → same key → dedupes across turns.
    intent.args["idempotency_key"] = f"{run.id}:{tool.name}:{intent.args.get('contact_id','')}:{_hash(intent.args.get('body',''))}"
```

Where `_hash` is a short deterministic hash (e.g. `hashlib.sha256(...).hexdigest()[:8]`). This makes
the key **content-addressed**: the model re-emitting the identical send on a later turn produces the
same key, so `send_message` returns the cached result with `deduped=True` and does not send again.

**Minimal implementation (acceptable, matches the scaffold as-is):** keep `_execute`'s
`f"{run.id}:{len(run.steps)}"` and rely on the fact that the loop calls `_execute` once per turn —
i.e. accept that a *cross-turn* duplicate send is **not** deduped (it is a different key). This
satisfies the BRIEF's literal requirement ("a retried or duplicated call must never send twice"
*within the same step*) but not cross-turn duplicates. **Document which semantics you ship** (A3).

**Decision matrix:**

| Re-send scenario | `f"{run.id}:{len(steps)}` (scaffold) | content-addressed key (recommended) |
|---|---|---|
| Same step, `_execute` called twice (in-turn) | ✅ dedupes (same `len(steps)`) | ✅ dedupes |
| Later turn, model re-emits identical send | ❌ sends twice (different `len(steps)`) | ✅ dedupes |
| Later turn, model emits a *different* body | n/a — different send | ❌ (correctly) sends — different key |

**Recommendation:** ship the content-addressed key. It costs one hash and makes the exactly-once
guarantee robust across the only realistic duplicate path (a confused model re-issuing the same
write). Note the choice in the README under A3.

**Edge cases:**
- Missing `contact_id` or `idempotency_key` → `ToolError` (`FR-5.1`).
- Unknown `contact_id` → `ToolError` (`FR-5.1`).
- Distinct keys for the same contact → both send (two messages, two cache entries).
- Same key, different body → returns the **original** result (idempotency ignores the new body; this
  is the correct exactly-once semantic — a retry is not a new message).

---

### 4.4 `verify` — `app/verifier.py` (pure)  (`FR-3.1`–`FR-3.6`)

**Goal:** diff expected vs. actual; pass/fail.

```python
def verify(task, run) -> Verdict:
    remaining = list(run.effects)          # copy of actuals; we consume from this
    matched, missing = [], []

    for expected in task.expected_effects:
        idx = None
        for i, eff in enumerate(remaining):
            if eff.tool != expected.tool:
                continue
            if all(eff.args.get(k) == v for k, v in expected.match.items()):
                idx = i
                break                       # first-match (A5)
        if idx is None:
            missing.append(expected)
        else:
            matched.append(expected)
            remaining.pop(idx)              # consume each actual at most once

    unexpected = remaining                  # actuals not accounted for
    passed = (not missing) and (not unexpected)
    detail = "ok" if passed else (
        f"missing {len(missing)}, unexpected {len(unexpected)}"
    )
    return Verdict(
        passed=passed, matched=matched, missing=missing,
        unexpected=unexpected, mode=task.autonomy, detail=detail,
    )
```

**Design notes:**
- Subset match: an actual `Effect` matches an `ExpectedEffect` iff same `tool` and the effect's
  `args` contain every `match` key/value (`FR-3.1`).
- Each actual consumed at most once (`remaining.pop(idx)`) → a single actual cannot satisfy two
  expected effects (`FR-3.1`).
- `unexpected` = leftover actuals = regressions (`FR-3.2`).
- `passed` iff no missing and no unexpected (`FR-3.3`).
- Shadow runs: effects are ordinary `Effect`s with `simulated=True`; the verifier does not branch on
  `simulated` → identical behaviour for shadow (`FR-3.4`). This is what makes a shadow stage an
  equivalence proof.
- First-match tie-breaking (A5): when multiple actuals match one expected, the earliest is consumed.
  Documented in README (`FR-3.5`).

**Worked examples:**

| Expected | Actual | matched | missing | unexpected | passed |
|---|---|---|---|---|---|
| `send_message{contact_id:c_1}` | `send_message{contact_id:c_1}` | 1 | 0 | 0 | ✅ |
| `send_message{contact_id:c_1}` | `send_message{contact_id:c_2}` | 0 | 1 | 1 | ❌ |
| `update_contact{contact_id:c_3}` | `update_contact{contact_id:c_3, fields:{stage:renewed}}` | 1 | 0 | 0 | ✅ (subset) |
| `send_message{contact_id:c_1}` | `send_message{c_1}` + `update_contact{c_3}` | 1 | 0 | 1 | ❌ (unexpected) |
| `send_message{c_1}` + `update_contact{c_3}` | `send_message{c_1}` | 1 | 1 | 0 | ❌ (missing) |
| `send_message{c_1}` (shadow) | `send_message{c_1}` simulated=True | 1 | 0 | 0 | ✅ (shadow identical) |

---

### 4.5 `run_agent` — `app/agent.py` (the centrepiece)  (`FR-1.1`–`FR-1.11`)

**Goal:** drive one run to a terminal state, bounded by `max_steps`.

```python
async def run_agent(run, deps) -> Run:
    task = deps.store.get_task(run.task_id)        # A4: agent is handed a Run, not a Task
    run.status = "running"
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user",   "content": task.goal if task else "do the task"},
    ]
    writes_done = 0

    def emit(type_, **fields):
        step = Step(index=len(run.steps), type=type_, **fields)
        deps.store.publish(run.id, step)            # publish appends to run.steps + fans out to SSE

    try:
        if task is None:
            run.status = "failed"
            run.error = f"task {run.task_id!r} not found"
            return run

        for _ in range(deps.settings.max_steps):
            intent = await _decide(deps, messages)

            # FR-1.2: unparseable output after parse-retries → fail
            if intent is None:
                emit("error", message="model produced unparseable output")
                run.status = "failed"
                run.error = "unparseable model output"
                return run

            emit("thought", message=intent.thought)

            # FR-1.3: terminal
            if intent.intent == "final":
                emit("final", message=intent.answer or "")
                run.status = "completed"
                run.verdict = verify(task, run)
                return run

            # FR-1.4: unknown tool → observation, continue (do NOT crash)
            tool = deps.registry.get(intent.tool)
            if tool is None:
                msg = f"unknown tool: {intent.tool!r}"
                emit("tool_call", tool=intent.tool, args=intent.args, ok=False)
                emit("error", message=msg)
                messages.append({"role": "user", "content": f"Observation: {msg}"})
                continue

            emit("tool_call", tool=tool.name, args=intent.args)

            # FR-1.5: gate
            gate = evaluate_gate(run.autonomy, tool.kind, writes_done, deps.settings.max_auto_writes)

            if gate.requires_input:
                approved = await _await_approval(run, deps, emit)   # sets awaiting_approval; waits on future
                if not approved:
                    obs = {"error": "gate rejected by reviewer"}
                    emit("tool_result", tool=tool.name, result=obs, ok=False)
                    messages.append({"role": "user", "content": _observation(obs)})
                    continue
                # approved → fall through to execute (FR-1.11: do not re-gate)

            result, ok = _execute(tool, intent.args, run, gate.dry_run, writes_done)
            emit("tool_result", tool=tool.name, result=result, ok=ok)

            # FR-1.5 / FR-1.10: record Effect on successful write; bump budget only on real writes
            if ok and tool.kind == "write":
                run.effects.append(Effect(tool=tool.name, args=intent.args, simulated=gate.dry_run))
                if not gate.dry_run:
                    writes_done += 1

            messages.append({"role": "user", "content": _observation(result)})

        # FR-1.9: loop exhausted without a final intent
        run.status = "failed"
        run.error = f"max_steps ({deps.settings.max_steps}) reached without completion"

    except FatalError as exc:
        run.status = "failed"
        run.error = f"model fatal: {exc}"
    except Exception as exc:                         # any other unexpected failure
        run.status = "failed"
        run.error = str(exc)
    finally:
        # FR-1.8: always unblock SSE consumers
        if run.status == "completed" and task is not None:
            run.verdict = run.verdict or verify(task, run)
        deps.store.mark_done(run.id)

    return run
```

**Helper behaviour (provided; reused):**
- `_decide`: calls `complete_with_retry`, validates JSON into `AgentIntent`, re-prompts on
  `ValidationError` up to `parse_max_retries`, returns `None` if still invalid.
- `_await_approval`: sets `run.status = "awaiting_approval"`, emits a `gate` step with a `gate_id`,
  opens a future via `store.open_gate(run.id)`, awaits it with `gate_timeout_seconds`; on timeout
  treats it as rejected; resets status to `running`; returns `bool`.
- `_execute`: in `dry_run` returns a simulated result without calling the tool; otherwise injects the
  idempotency key for `send_message` and calls `tool.func(**args)`, catching `ToolError` into a
  `(result, ok=False)` pair.
- `_observation`: serializes a result into an `"Observation: …"` user message.

**Sequence — happy path (autonomous, `send_followup` scenario):**
```
turn 1: _decide → tool_use(search_contacts, acme)
        gate: read → allow
        _execute → [{id:c_1,...}]
        emit thought, tool_call, tool_result
        messages += Observation
turn 2: _decide → tool_use(send_message, c_1, "...")
        gate: autonomous, writes_done=0 < 2 → allow
        _execute → send_message(deduped=False, message_id=msg_1)   # idempotency key injected
        effects += Effect(send_message, simulated=False); writes_done=1
        emit thought, tool_call, tool_result
turn 3: _decide → final("Sent the renewal follow-up to Acme.")
        emit final; status=completed; verdict=verify(task, run); return
finally: mark_done → SSE done sentinel
```

**Sequence — supervised write, approved:**
```
turn N: tool_use(send_message, c_1)
        gate: supervised → requires_input
        _await_approval: status=awaiting_approval; emit gate; await future
        [reviewer POSTs /decision {approved:true}] → future resolves True
        status=running
        _execute (real) → send_message(deduped=False)
        effects += Effect; writes_done++ (real write)
        continue
```

**Sequence — supervised write, rejected:**
```
turn N: tool_use(send_message, c_1)
        gate: supervised → requires_input
        _await_approval → False (rejection or timeout)
        emit tool_result {error: "gate rejected by reviewer"}, ok=False
        messages += Observation(error)
        continue  (model may retry differently or emit final)
```

**Sequence — shadow run:**
```
turn N: tool_use(send_message, c_1)
        gate: shadow → dry_run=True, allow=True
        _execute(dry_run=True) → {simulated:True, note:"shadow mode: side effect not executed"}
        effects += Effect(send_message, simulated=True); writes_done NOT bumped
        continue
        final → verify treats simulated Effect identically → equivalence proof
```

---

## 5. API surface (already wired — `app/api.py`)  (`FR-6.1`–`FR-6.7`)

| Route | Method | Body / Param | Returns | Notes |
|---|---|---|---|---|
| `/api/v1/tasks` | POST | `TaskSpec` | `Task` | Assigns `id`; stores in `store.tasks`. |
| `/api/v1/tasks/{id}` | GET | — | `Task` | 404 if missing. |
| `/api/v1/runs` | POST | `{task_id}` | `Run` (201) | Creates run with fresh `Workspace` + scripted `MockModelClient`; `asyncio.create_task(run_agent(...))` starts in background; returns run immediately. |
| `/api/v1/runs/{id}` | GET | — | `Run` | 404 if missing. |
| `/api/v1/runs/{id}/decision` | POST | `{approved}` | `{ok}` | 404 if run missing; **409 if no open gate**; else `store.resolve_gate`. |
| `/api/v1/runs/{id}/events` | GET | — | `text/event-stream` | Snapshots existing steps, then tails via queue; emits `done` sentinel on `mark_done`. |

**SSE format** (`_sse`): `event: <name>\ndata: <json>\n\n` per step; a final `event: done` with
`{type:"done", status:<run.status>}`.

**Isolation per run:** `start_run` builds a new `Workspace(CONTACTS)` and a new
`MockModelClient(script_for(task.scenario))`, so concurrent runs do not share mutable workspace state.

---

## 6. Configuration & runtime knobs  (`app/config.py`)

| Setting | Default | Env var | Purpose |
|---|---|---|---|
| `max_steps` | 12 | `AGENT_MAX_STEPS` | Hard cap on agent iterations. |
| `model_max_retries` | 3 | `MODEL_MAX_RETRIES` | Throttle retries (see A1). |
| `model_backoff_base_seconds` | 0.05 | `MODEL_BACKOFF_BASE_SECONDS` | Exponential backoff base (small for fast tests). |
| `parse_max_retries` | 1 | `PARSE_MAX_RETRIES` | Structured-output parse retries. |
| `max_auto_writes` | 2 | `MAX_AUTO_WRITES` | Autonomous write budget. |
| `gate_timeout_seconds` | 300.0 | `GATE_TIMEOUT_SECONDS` | Approval gate timeout before auto-reject. |

`Settings` is a frozen dataclass; `SETTINGS = Settings.from_env()`. Tests inject smaller values
(e.g. a short `gate_timeout_seconds`, low `max_steps`) via `make_run(..., settings=...)`.

---

## 7. Test plan (TDD — tests first)  (`FR-7.1`–`FR-7.6`)

All tests use `make_run` (`tests/helpers.py`): fresh `Store`, `Workspace`, scripted
`MockModelClient`. `asyncio_mode = "auto"` (`pyproject.toml`) → `async def test_*` runs without
decoration.

### 7.1 `tests/test_autonomy.py` — `evaluate_gate` (pure, table-driven)
- read always allowed at all 3 levels (parametrized).
- shadow → `dry_run=True`, `allow=True`.
- supervised → `requires_input=True`, `allow=False`.
- autonomous `writes < budget` → `allow=True`.
- autonomous `writes >= budget` → `requires_input=True`, `allow=False`.
- boundary: `writes_so_far == max_auto_writes - 1` allows; `== max_auto_writes` gates.
- table-driven matrix over `(level, kind, writes_so_far)` vs. expected `GateDecision`.
- (stretch S4) property-based: for all inputs, exactly one field shape holds.

### 7.2 `tests/test_model_client.py` — `complete_with_retry`
- success on first call → one `complete()` call, no sleep.
- throttle-retries-then-succeeds → assert exact `model.calls` count (per A1) and that backoff
  occurred (patch `asyncio.sleep` to record durations, or assert call count only with tiny base).
- fatal-not-retried → `FatalError` raised on first call; `model.calls == 1`.
- non-`ModelError` exception propagates immediately, not retried.
- throttle exhausts retries → raises `ThrottleError` after `max_retries+1` attempts.

### 7.3 `tests/test_tools.py` — `send_message` idempotency
- sends once on first call → `deduped=False`, `message_id` + `contact_id` present, `messages` grows.
- duplicate key → returns prior result with `deduped=True`; `messages` does **not** grow.
- distinct keys for same contact → both send; two messages, two cache entries.
- missing `contact_id` or `idempotency_key` → `ToolError`.
- unknown `contact_id` → `ToolError`.
- returned dict is a copy → mutating it does not affect the cached record.

### 7.4 `tests/test_verifier.py` — `verify`
- pass (exact match).
- pass (subset match — actual has extra args).
- missing expected → `passed=False`, `missing` populated.
- unexpected actual → `passed=False`, `unexpected` populated.
- multi-match consumes each actual once (two expected, one actual → one missing).
- shadow (`simulated=True`) effects treated identically to real effects.
- empty expected + empty actual → `passed=True`.
- empty expected + non-empty actual → `passed=False` (all unexpected).

### 7.5 `tests/test_agent.py` — `run_agent` loop
- happy path (`send_followup`, autonomous) → `completed`, verdict attached, effects recorded,
  `writes_done` reflects real writes.
- unknown tool fed back → run continues; an `error` step emitted; does not crash.
- `ToolError` fed back → run continues (e.g. `get_contact` on a bad id).
- `max_steps` (low setting + never-final script) → `failed` with budget-exhausted message.
- `final` intent stops the loop (no further model calls).
- shadow run → effects are `simulated=True`; `messages` in `Workspace` unchanged (no real send);
  verifier still passes for matching expected effects.
- supervised write, **approved** (test resolves the gate) → write executes; effect recorded.
- supervised write, **rejected** (test resolves `False`) → failed observation; loop continues; no
  effect recorded.
- supervised write, **timeout** (short `gate_timeout_seconds`) → treated as rejected.
- autonomous budget: first `max_auto_writes` writes auto-execute; the next gates
  (`awaiting_approval`).
- `FatalError` from model → run `failed` with model-fatal message.
- unparseable output (script returns `"{not json"` repeatedly) → after parse-retries, run `failed`.
- `store.mark_done` always called (even on failure) → SSE `done` sentinel emitted.

### 7.6 `tests/test_api.py` — integration (ASGI, `@pytest.mark.integration`)
- create task → start run → poll `GET /runs/{id}` until terminal → assert `completed` + verdict.
- SSE: connect to `/runs/{id}/events`, collect steps until `done`; assert order and final status.
- `POST /runs/{id}/decision` with no open gate → 409.
- supervised run: start, wait for `awaiting_approval`, post decision, confirm continuation.
- `conftest.py` resets the module-global `store` around each test for isolation.

### 7.7 Testing techniques (avoid flakiness / slow tests)
- **Backoff:** set `model_backoff_base_seconds` tiny (as scaffold does) and assert `model.calls`
  counts, not wall-clock. Optionally patch `asyncio.sleep` to record/short-circuit.
- **Approval gate:** start `run_agent` as a task, `await` a tick until `store.has_open_gate(run.id)`,
  then `store.resolve_gate(run.id, True/False)`, then `await` the task. Use a short
  `gate_timeout_seconds` for timeout cases.
- **Polling terminal state:** `await asyncio.sleep` small increments or use the SSE queue's done
  sentinel rather than fixed sleeps.

---

## 8. Files touched

| File | Change | Maps to |
|---|---|---|
| `app/model_client.py` | Implement `complete_with_retry`. | FR-4 |
| `app/autonomy.py` | Implement `evaluate_gate`. | FR-2 |
| `app/tools.py` | Implement `Workspace.send_message`. | FR-5 |
| `app/verifier.py` | Implement `verify`. | FR-3 |
| `app/agent.py` | Implement `run_agent` (reuse/adjust helpers as needed). | FR-1 |
| `tests/test_autonomy.py` | New. | FR-7.2 |
| `tests/test_model_client.py` | New. | FR-7.3 |
| `tests/test_tools.py` | New. | FR-7.4 |
| `tests/test_verifier.py` | New. | FR-7.5 |
| `tests/test_agent.py` | New. | FR-7.1 |
| `tests/test_api.py` | New (integration). | FR-7.6 |
| `tests/test_example.py` | Replace/extend with real tests. | FR-7 |
| `README.md` | Document assumptions (A1–A6), design decisions, next steps. | SC-4 |

**Not changed** (unless an assumption forces a minor, documented adjustment): `app/models.py`,
`app/store.py`, `app/api.py`, `app/main.py`, `app/config.py`, `app/seed.py`.

---

## 9. Key design decisions & trade-offs

1. **Pure gate + verifier, I/O in the loop.** `evaluate_gate` and `verify` have no I/O → exhaustively
   unit-testable; the only I/O (model, approval future, publishing) lives in `run_agent`, where it
   belongs. *Trade-off:* the loop is necessarily harder to unit-test in isolation, so it is tested
   end-to-end through `make_run` with scripted models.
2. **Budget counts only real writes.** Shadow writes and rejected writes do not consume the
   autonomous budget, so a shadow stage never gates and a rejected retry can be re-attempted within
   budget. *Trade-off:* the counter is managed in the loop, not the gate — the gate stays pure.
3. **Throttle vs. fatal is the retry skill.** Retry only `ThrottleError`; propagate `FatalError` and
   unknowns immediately. *Trade-off:* a transient-looking error that is actually permanent would be
   retried — acceptable, since the mock scripts errors explicitly and the classification is the
   provider adapter's job in production.
4. **Idempotency by stable key + cached copy.** The agent derives `f"{run.id}:{step}"`; the workspace
   caches the first result and returns a copy with `deduped=True` on repeats. *Trade-off:* the key
   must be stable for the *same* logical send; using `len(run.steps)` at call time means retries
   within a turn must reuse the same key (see A3).
5. **Shadow = equivalence proof.** Shadow effects are ordinary `Effect`s with `simulated=True`; the
   verifier does not branch on `simulated`. *Trade-off:* none — this is the cleanest way to prove
   equivalence with zero real-world impact.
6. **Bounded loop + always-`mark_done`.** `max_steps` exhaustion is a `failed` with a clear message;
   `finally: mark_done` guarantees SSE consumers unblock. *Trade-off:* a long legitimate task could
   hit `max_steps` — acceptable for this exercise; the cap is configurable.
7. **Approval gate as an asyncio Future with timeout.** No deadlock: timeout → treated as rejected →
   loop continues. *Trade-off:* a 300s default is long for tests, so tests inject a short timeout.
8. **First-match verifier tie-breaking (A5).** When multiple actuals match one expected, the earliest
   is consumed. *Trade-off:* order-dependent in pathological cases; documented and deterministic.

---

## 10. Edge cases & failure handling (consolidated)

| Scenario | Handling | Requirement |
|---|---|---|
| Malformed model output (1st attempt) | Parse-retry (re-prompt "reply with ONLY JSON"). | FR-1.2 |
| Malformed output after `parse_max_retries` | `failed`: "unparseable model output". | FR-1.2 |
| Unknown tool | `error` step + observation fed back; loop continues. | FR-1.4 |
| `ToolError` from a tool | `(result={error}, ok=False)`; observation fed back; loop continues. | FR-1.4 |
| `ThrottleError` (transient) | Retry with exponential backoff up to `model_max_retries`; then re-raise → run `failed`. | FR-4.1 |
| `FatalError` (permanent) | Raise immediately → run `failed`: "model fatal: …". | FR-4.2 |
| Approval granted | Execute the write on the same turn (no re-gate). | FR-1.11 |
| Approval rejected / timeout | Failed observation fed back; loop continues; no effect recorded; budget not consumed. | FR-1.5, FR-1.10 |
| `max_steps` exhausted | `failed`: "max_steps (N) reached without completion". | FR-1.9 |
| Shadow write | Simulated result + `Effect(simulated=True)`; no real send; budget not consumed. | FR-2.2, FR-1.10 |
| Autonomous budget hit | Next write → `requires_input`; `awaiting_approval`. | FR-2.4 |
| Duplicate `send_message` (same key) | Return prior result, `deduped=True`, no second send. | FR-5.2 |
| `send_message` missing key/contact | `ToolError` → fed back as observation. | FR-5.1 |
| Task missing for a run | `failed`: "task … not found" (no verdict). | A4 |
| Any uncaught exception | `failed` with `str(exc)`; `mark_done` still fires. | FR-1.8 |
| SSE subscriber joins mid-run | `store.subscribe` snapshots existing steps, then tails; `done` sentinel on `mark_done`. | FR-6.6 |
| `POST /decision` with no open gate | 409. | FR-6.5 |

### 10.1 Concurrency notes
- `run_agent` runs as a `asyncio.create_task` in the same event loop as the API. The in-process
  `Store` uses `asyncio.Queue`/`Future` — no locks needed within a single loop.
- Each run has its own `Workspace` and `MockModelClient` → no cross-run mutable sharing.
- The module-global `store` is reset between tests by `conftest.py::reset_global_store`.

### 10.2 Determinism guarantees (NFR-1)
- Model scripts are fixed lists consumed in order (`MockModelClient`); script exhaustion returns a
  safe terminal `{"intent":"final","answer":"done"}` so loops cannot hang in tests.
- `evaluate_gate` and `verify` are pure → deterministic by construction.
- Tests assert counts/states, not wall-clock → no timing flakiness.

### 10.3 Why `rejected` exists in the status literal but is not produced by the loop
`RunStatus` includes `"rejected"`, but the loop's contract (BRIEF) treats a rejected gate as a failed
observation and continues — it does not terminate the run as `rejected`. **A6 (assumption):** the
loop never sets `rejected`; a rejected write is a recoverable observation. If a product decision
later wants a rejected gate to terminate the run, that is a one-line change in the rejection branch
(set `run.status="rejected"`, `return run`). Documented in README. (§10.4)

### 10.4 Status `rejected` — explicit non-use
See §10.3. The literal remains available for future use without a schema change.

---

## 11. Assumptions register (cross-referenced from PRD §10.2)

| ID | Assumption | Rationale |
|---|---|---|
| A1 | `model_max_retries` = retries after the first attempt (total attempts = `max_retries + 1`). | "retries" convention; test asserts the exact count. |
| A2 | `max_steps` exhaustion → `failed` (not completed-without-verdict). | A bounded loop without a terminal intent did not accomplish the task. |
| A3 | Idempotency key must be stable across retries of the *same logical send*. Two acceptable semantics — see §4.3.1: (a) scaffold default `f"{run.id}:{len(run.steps)}` dedupes within a turn only; (b) content-addressed `f"{run.id}:{tool}:{contact_id}:{hash(body)}` dedupes across turns too. **Recommended: (b).** Document which you ship. | Exactly-once must hold on the realistic duplicate path (model re-issuing the same write on a later turn). |
| A4 | `run_agent` fetches the `Task` via `deps.store.get_task(run.task_id)`. | The agent is handed a `Run`; `verify` needs the `Task`. |
| A5 | Verifier uses first-match; ties broken by actual-list order. | Deterministic; documented. |
| A6 | A rejected gate is a failed observation, not a terminal `rejected` status; the loop continues. | BRIEF: "feed that back as a failed observation and continue." |

---

## 12. Out of scope (per `BRIEF.md` §5)

Real model provider, real DB, message broker, Temporal/Celery, auth, Docker/K8s, frontend, agent
frameworks that hide the loop/gating/retries. State stays in-process.

---

## 13. Next steps (with more time) — stretch map

| Stretch | Where it plugs in | Notes |
|---|---|---|
| S1 per-tool overrides / `dry_run` diff-preview | `evaluate_gate` + a new "preview" gate outcome | Add per-tool policy map; emit a preview step before approval. |
| S2 reconnect-friendly SSE / `Last-Event-ID` | `app/api.py` + `app/store.py` | Resume from a step index; `subscribe` already snapshots, so add a `from_index` param. |
| S3 structured per-step logging with correlation id | `run_agent` `emit` + logging config | Add `run_id`/`step_index` to every log line. |
| S4 property-based `evaluate_gate` | `tests/test_autonomy.py` | `hypothesis` over the input matrix vs. the decision table. |
| Pluggable real `ModelClient` adapter | new module implementing the Protocol | Same `complete_with_retry` wraps it; classify provider errors into `ThrottleError`/`FatalError`. |
