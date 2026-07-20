from __future__ import annotations

import asyncio
import hashlib
from typing import Any, Optional

from pydantic import ValidationError

from app.autonomy import evaluate_gate
from app.config import SETTINGS, Settings
from app.model_client import FatalError, ModelClient, complete_with_retry
from app.models import AgentIntent, Effect, Run, Step
from app.store import Store
from app.tools import ToolDef, ToolError, Workspace
from app.verifier import verify

SYSTEM_PROMPT = (
    "You are an automation agent. On each turn reply with ONLY a JSON object matching this schema:\n"
    '{"intent": "tool_use"|"final", "thought": str, "tool": str|null, '
    '"args": object, "answer": str|null}.\n'
    "Use tool_use to call a tool, or final with an answer when the task is done."
)


class AgentDeps:
    """Everything a run needs, injected so tests can supply mocks/fakes."""

    def __init__(
        self,
        model: ModelClient,
        workspace: Workspace,
        registry: dict[str, ToolDef],
        store: Store,
        settings: Settings = SETTINGS,
    ):
        self.model = model
        self.workspace = workspace
        self.registry = registry
        self.store = store
        self.settings = settings


async def run_agent(run: Run, deps: AgentDeps) -> Run:
    """TODO(candidate): drive one run to a terminal state — the centrepiece of the exercise.

    Implement the agent loop, bounded by `deps.settings.max_steps`. On each turn:
      1. ask the model for a decision and validate it into an AgentIntent (use `_decide` below);
         if it can't be parsed, fail the run.
      2. if intent is "final": emit a final step, mark the run completed, stop.
      3. otherwise look up the tool. Unknown tool / ToolError → feed the error back as an
         observation (append to `messages`) instead of crashing, so the model can recover.
      4. run the tool through the autonomy gate (`evaluate_gate`):
           - requires_input  → pause for human approval (use `_await_approval`); on rejection,
                               feed that back as a failed observation and continue.
           - dry_run         → simulate (no real side effect) but still record an Effect.
           - allowed         → execute; on a successful WRITE, append an Effect and bump the
                               write counter (the gate's budget depends on it).
      5. append the observation to `messages` and loop.

    Emit a Step for every observable event (thought / tool_call / tool_result / gate / final /
    error) via `store.publish` so the SSE endpoint can stream them. On completion, run `verify`
    and attach the Verdict to the run. On any exception (model FatalError, gate timeout, …) mark
    the run failed with the message. Always `store.mark_done(run.id)` at the end.

    The helpers below (`_decide`, `_await_approval`, `_execute`, `_observation`) are provided —
    use them, or replace them. `make_run` in tests/helpers.py shows how a run/deps are constructed.
    """
    task = deps.store.get_task(run.task_id)
    run.status = "running"
    messages: list[dict] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": task.goal if task else "do the task"},
    ]
    writes_done = 0

    def emit(type_: str, **fields: Any) -> None:
        step = Step(index=len(run.steps), type=type_, **fields)
        deps.store.publish(run.id, step)

    try:
        if task is None:
            run.status = "failed"
            run.error = f"task {run.task_id!r} not found"
            return run

        for _ in range(deps.settings.max_steps):
            intent = await _decide(deps, messages)

            if intent is None:
                emit("error", message="model produced unparseable output")
                run.status = "failed"
                run.error = "unparseable model output"
                return run

            emit("thought", message=intent.thought)

            if intent.intent == "final":
                emit("final", message=intent.answer or "")
                run.status = "completed"
                run.verdict = verify(task, run)
                return run

            tool = deps.registry.get(intent.tool)
            if tool is None:
                msg = f"unknown tool: {intent.tool!r}"
                emit("tool_call", tool=intent.tool, args=intent.args, ok=False)
                emit("error", message=msg)
                messages.append({"role": "user", "content": f"Observation: {msg}"})
                continue

            if tool.kind == "write" and "idempotency_key" not in intent.args:
                body = intent.args.get("body", "")
                body_hash = hashlib.sha256(str(body).encode()).hexdigest()[:8]
                intent.args["idempotency_key"] = (
                    f"{run.id}:{tool.name}:{intent.args.get('contact_id', '')}:{body_hash}"
                )

            emit("tool_call", tool=tool.name, args=intent.args)

            gate = evaluate_gate(
                run.autonomy, tool.kind, writes_done, deps.settings.max_auto_writes
            )

            if gate.requires_input:
                approved = await _await_approval(run, deps, emit)
                if not approved:
                    obs = {"error": "gate rejected by reviewer"}
                    emit("tool_result", tool=tool.name, result=obs, ok=False)
                    messages.append({"role": "user", "content": _observation(obs)})
                    continue

            result, ok = _execute(tool, intent.args, run, gate.dry_run, writes_done)
            emit("tool_result", tool=tool.name, result=result, ok=ok)

            if ok and tool.kind == "write":
                run.effects.append(
                    Effect(tool=tool.name, args=intent.args, simulated=gate.dry_run)
                )
                if not gate.dry_run:
                    writes_done += 1

            messages.append({"role": "user", "content": _observation(result)})

        run.status = "failed"
        run.error = f"max_steps ({deps.settings.max_steps}) reached without completion"

    except FatalError as exc:
        run.status = "failed"
        run.error = f"model fatal: {exc}"
    except Exception as exc:
        run.status = "failed"
        run.error = str(exc)
    finally:
        if run.status == "completed" and task is not None:
            run.verdict = run.verdict or verify(task, run)
        deps.store.mark_done(run.id)

    return run


async def _decide(deps: AgentDeps, messages: list[dict]) -> Optional[AgentIntent]:
    """Call the model and validate its JSON into an AgentIntent, re-prompting on malformed output.

    Provided as a reference for the structured-output + parse-retry pattern. Returns None if the
    model can't produce valid JSON within `parse_max_retries`.
    """
    raw = await complete_with_retry(deps.model, messages, deps.settings)
    for attempt in range(deps.settings.parse_max_retries + 1):
        try:
            return AgentIntent.model_validate_json(raw)
        except ValidationError:
            if attempt >= deps.settings.parse_max_retries:
                return None
            messages.append(
                {
                    "role": "user",
                    "content": "Your last reply was not valid JSON for the schema. "
                    "Reply with ONLY the JSON object.",
                }
            )
            raw = await complete_with_retry(deps.model, messages, deps.settings)
    return None


async def _await_approval(run: Run, deps: AgentDeps, emit) -> bool:
    """Pause the run at a human-in-the-loop gate until a decision arrives (or times out)."""
    gate_id = f"gate-{len(run.steps) + 1}"
    run.status = "awaiting_approval"
    emit("gate", message="awaiting reviewer approval", gate_id=gate_id)
    fut = deps.store.open_gate(run.id)
    try:
        approved = await asyncio.wait_for(fut, timeout=deps.settings.gate_timeout_seconds)
    except asyncio.TimeoutError:
        approved = False
    run.status = "running"
    return approved


def _execute(
    tool: ToolDef, args: dict, run: Run, dry_run: bool, writes_done: int
) -> tuple[Any, bool]:
    """Execute a tool (or simulate it in dry_run). Returns (result, ok)."""
    if dry_run:
        return {"simulated": True, "note": "shadow mode: side effect not executed"}, True
    # Stable idempotency key per (run, step) makes a retried/duplicated send safe.
    if tool.name == "send_message" and "idempotency_key" not in args:
        args["idempotency_key"] = f"{run.id}:{len(run.steps)}"
    try:
        return tool.func(**args), True
    except ToolError as exc:
        return {"error": str(exc)}, False


def _observation(result: Any) -> str:
    import json

    return f"Observation: {json.dumps(result, default=str)}"
