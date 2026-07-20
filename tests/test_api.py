from __future__ import annotations

import asyncio
import json

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app

pytestmark = pytest.mark.integration


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def _await_terminal(client: AsyncClient, run_id: str, timeout: float = 2.0) -> dict:
    """Poll GET /runs/{id} until status is terminal; return the run dict."""
    elapsed = 0.0
    while elapsed < timeout:
        r = await client.get(f"/api/v1/runs/{run_id}")
        assert r.status_code == 200
        body = r.json()
        if body["status"] in ("completed", "failed", "rejected"):
            return body
        await asyncio.sleep(0.01)
        elapsed += 0.01
    raise AssertionError(f"run {run_id} did not terminate within {timeout}s")


async def test_create_task_start_run_poll_verdict(client):
    # create a task using the send_followup scenario
    task = {
        "goal": "Send a renewal follow-up to Acme.",
        "scenario": "send_followup",
        "autonomy": "autonomous",
        "expected_effects": [{"tool": "send_message", "match": {"contact_id": "c_1"}}],
    }
    r = await client.post("/api/v1/tasks", json=task)
    assert r.status_code == 200
    task_id = r.json()["id"]

    r = await client.post("/api/v1/runs", json={"task_id": task_id})
    assert r.status_code == 201
    run_id = r.json()["id"]

    run = await _await_terminal(client, run_id)
    assert run["status"] == "completed"
    assert run["verdict"] is not None and run["verdict"]["passed"] is True


async def test_sse_replay_tail_done_sentinel(client):
    r = await client.post(
        "/api/v1/tasks",
        json={"goal": "g", "scenario": "send_followup", "autonomy": "autonomous"},
    )
    task_id = r.json()["id"]
    r = await client.post("/api/v1/runs", json={"task_id": task_id})
    run_id = r.json()["id"]

    # subscribe to the event stream and collect until the done event
    async with client.stream("GET", f"/api/v1/runs/{run_id}/events") as resp:
        assert resp.status_code == 200
        events = []
        payload = None
        found_done = False
        async for line in resp.aiter_lines():
            if not line:
                continue
            if not found_done and line.startswith("event: done"):
                found_done = True
            elif found_done and line.startswith("data: "):
                payload = json.loads(line[len("data: "):])
                break
            elif line.startswith("data: "):
                events.append(json.loads(line[len("data: "):]))

    # at least the final step should be present; the done event carried the terminal status
    assert payload is not None
    assert payload["type"] == "done"
    assert payload["status"] == "completed"

    # replay must have delivered at least the final step before the done sentinel
    assert len(events) > 0
    assert any(e.get("type") == "final" for e in events)


async def test_decision_with_no_open_gate_returns_409(client):
    r = await client.post(
        "/api/v1/tasks",
        json={"goal": "g", "scenario": "default", "autonomy": "autonomous"},
    )
    task_id = r.json()["id"]
    r = await client.post("/api/v1/runs", json={"task_id": task_id})
    run_id = r.json()["id"]
    await _await_terminal(client, run_id)  # let it finish (no gate opened)

    r = await client.post(f"/api/v1/runs/{run_id}/decision", json={"approved": True})
    assert r.status_code == 409


async def test_supervised_run_approve_path(client):
    r = await client.post(
        "/api/v1/tasks",
        json={"goal": "g", "scenario": "send_followup", "autonomy": "supervised"},
    )
    task_id = r.json()["id"]
    r = await client.post("/api/v1/runs", json={"task_id": task_id})
    run_id = r.json()["id"]

    # wait for the run to open a gate, then approve it
    for _ in range(200):
        body = (await client.get(f"/api/v1/runs/{run_id}")).json()
        if body["status"] == "awaiting_approval":
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("run never reached awaiting_approval")

    r = await client.post(f"/api/v1/runs/{run_id}/decision", json={"approved": True})
    assert r.status_code == 200
    assert r.json()["ok"] is True

    run = await _await_terminal(client, run_id)
    assert run["status"] == "completed"
