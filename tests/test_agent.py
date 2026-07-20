from __future__ import annotations

import asyncio

import pytest

from app.config import SETTINGS, Settings
from app.model_client import FatalError, MockModelClient
from app.models import ExpectedEffect
from app.seed import CONTACTS
from app.tools import Workspace
from tests.helpers import make_run

FINAL_OK = '{"intent": "final", "thought": "done", "answer": "all done"}'


def _script(*items):
    return list(items)


async def run_agent_proxy(run, deps):
    from app.agent import run_agent
    return await run_agent(run, deps)


# --- happy path ---

async def test_happy_path_autonomous_send_followup():
    run, deps = make_run(
        _script(
            '{"intent": "tool_use", "thought": "find acme", "tool": "search_contacts", "args": {"query": "acme"}}',
            '{"intent": "tool_use", "thought": "send", "tool": "send_message", "args": {"contact_id": "c_1", "body": "Following up on your renewal."}}',
            FINAL_OK,
        ),
        autonomy="autonomous",
        expected=[ExpectedEffect(tool="send_message", match={"contact_id": "c_1"})],
    )
    run = await run_agent_proxy(run, deps)
    assert run.status == "completed"
    assert run.verdict is not None and run.verdict.passed is True
    assert any(e.tool == "send_message" and not e.simulated for e in run.effects)
    assert deps.workspace.messages  # a real message was sent


async def test_unknown_tool_fed_back_loop_continues():
    run, deps = make_run(
        _script(
            '{"intent": "tool_use", "thought": "x", "tool": "nope", "args": {}}',
            FINAL_OK,
        )
    )
    run = await run_agent_proxy(run, deps)
    assert run.status == "completed"
    assert any(s.type == "error" for s in run.steps)


async def test_tool_error_fed_back_loop_continues():
    run, deps = make_run(
        _script(
            '{"intent": "tool_use", "thought": "x", "tool": "get_contact", "args": {"contact_id": "missing"}}',
            FINAL_OK,
        )
    )
    run = await run_agent_proxy(run, deps)
    assert run.status == "completed"
    # the failed tool_result step exists with ok=False
    assert any(s.type == "tool_result" and not s.ok for s in run.steps)


async def test_max_steps_exhausted_fails():
    # never emits final; loop bounded by a tiny max_steps
    never_final = '{"intent": "tool_use", "thought": "loop", "tool": "search_contacts", "args": {"query": "acme"}}'
    settings = Settings(max_steps=2, parse_max_retries=1)
    run, deps = make_run(_script(never_final, never_final, never_final), settings=settings)
    run = await run_agent_proxy(run, deps)
    assert run.status == "failed"
    assert "max_steps" in (run.error or "")


async def test_final_stops_loop_no_further_model_calls():
    run, deps = make_run(_script(FINAL_OK))
    run = await run_agent_proxy(run, deps)
    assert run.status == "completed"
    assert deps.model.calls == 1  # only one model call


# --- shadow ---

async def test_shadow_effects_simulated_no_real_send():
    run, deps = make_run(
        _script(
            '{"intent": "tool_use", "thought": "send", "tool": "send_message", "args": {"contact_id": "c_1", "body": "hi"}}',
            FINAL_OK,
        ),
        autonomy="shadow",
        expected=[ExpectedEffect(tool="send_message", match={"contact_id": "c_1"})],
    )
    run = await run_agent_proxy(run, deps)
    assert run.status == "completed"
    assert run.effects and all(e.simulated for e in run.effects)
    assert deps.workspace.messages == []  # no real send
    assert run.verdict is not None and run.verdict.passed is True


# --- supervised approval ---

async def test_supervised_write_approved_executes():
    run, deps = make_run(
        _script(
            '{"intent": "tool_use", "thought": "send", "tool": "send_message", "args": {"contact_id": "c_1", "body": "hi"}}',
            FINAL_OK,
        ),
        autonomy="supervised",
    )
    task = asyncio.create_task(run_agent_proxy(run, deps))
    # wait for the gate to open, then approve
    while not deps.store.has_open_gate(run.id):
        await asyncio.sleep(0)
    assert run.status == "awaiting_approval"
    deps.store.resolve_gate(run.id, True)
    run = await task
    assert run.status == "completed"
    assert deps.workspace.messages  # real send happened
    assert any(e.tool == "send_message" and not e.simulated for e in run.effects)


async def test_supervised_write_rejected_continues_no_effect():
    run, deps = make_run(
        _script(
            '{"intent": "tool_use", "thought": "send", "tool": "send_message", "args": {"contact_id": "c_1", "body": "hi"}}',
            FINAL_OK,
        ),
        autonomy="supervised",
    )
    task = asyncio.create_task(run_agent_proxy(run, deps))
    while not deps.store.has_open_gate(run.id):
        await asyncio.sleep(0)
    deps.store.resolve_gate(run.id, False)
    run = await task
    assert run.status == "completed"
    assert run.effects == []  # no effect recorded on rejection
    assert deps.workspace.messages == []


async def test_supervised_write_timeout_treated_as_rejected():
    settings = Settings(gate_timeout_seconds=0.05, parse_max_retries=1)
    run, deps = make_run(
        _script(
            '{"intent": "tool_use", "thought": "send", "tool": "send_message", "args": {"contact_id": "c_1", "body": "hi"}}',
            FINAL_OK,
        ),
        autonomy="supervised",
        settings=settings,
    )
    run = await run_agent_proxy(run, deps)
    assert run.status == "completed"  # loop continued after timeout-as-reject
    assert run.effects == []


# --- autonomous budget ---

async def test_autonomous_budget_gates_after_max_auto_writes():
    def send(body: str) -> str:
        return (
            '{"intent": "tool_use", "thought": "send", "tool": "send_message", '
            f'"args": {{"contact_id": "c_1", "body": "{body}"}}}}'
        )

    run, deps = make_run(
        _script(send("b1"), send("b2"), send("b3"), FINAL_OK),
        autonomy="autonomous",
    )
    task = asyncio.create_task(run_agent_proxy(run, deps))
    # first two writes auto-approve; the third opens a gate
    while not deps.store.has_open_gate(run.id):
        await asyncio.sleep(0)
    assert run.status == "awaiting_approval"
    deps.store.resolve_gate(run.id, True)
    run = await task
    assert run.status == "completed"
    # two auto + one approved = three real effects
    assert len([e for e in run.effects if e.tool == "send_message"]) == 3


# --- failure modes ---

async def test_fatal_error_fails_run():
    run, deps = make_run(_script(FatalError("boom")))
    run = await run_agent_proxy(run, deps)
    assert run.status == "failed"
    assert "model fatal" in (run.error or "")


async def test_unparseable_output_fails_after_parse_retries():
    bad = "{not json"
    run, deps = make_run(_script(bad, bad, bad))  # parse_max_retries=1 -> 2 attempts then fail
    run = await run_agent_proxy(run, deps)
    assert run.status == "failed"
    assert "unparseable" in (run.error or "")


async def test_mark_done_always_fires_even_on_failure():
    run, deps = make_run(_script(FatalError("boom")))
    await run_agent_proxy(run, deps)
    assert deps.store.is_done(run.id) is True


async def test_task_missing_fails():
    run, deps = make_run(_script(FINAL_OK))
    deps.store.tasks.pop(run.task_id)  # simulate missing task
    run = await run_agent_proxy(run, deps)
    assert run.status == "failed"
    assert "not found" in (run.error or "")
    assert deps.store.is_done(run.id)


# --- idempotency across turns (A3) ---

async def test_content_addressed_idempotency_dedupes_across_turns():
    send = '{"intent": "tool_use", "thought": "send", "tool": "send_message", "args": {"contact_id": "c_1", "body": "dup"}}'
    run, deps = make_run(
        _script(
            send,                # turn 1: real send
            send,                # turn 2: identical re-send -> should dedupe
            FINAL_OK,
        ),
        autonomy="autonomous",
    )
    run = await run_agent_proxy(run, deps)
    # exactly one real message despite two identical send intents
    assert len(deps.workspace.messages) == 1
