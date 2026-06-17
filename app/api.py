from __future__ import annotations

import asyncio
import json
import uuid
from typing import AsyncIterator

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.agent import AgentDeps, run_agent
from app.config import SETTINGS
from app.model_client import MockModelClient
from app.models import Run, Task, TaskSpec
from app.seed import CONTACTS, script_for
from app.store import store
from app.tools import Workspace, build_registry

router = APIRouter()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


@router.post("/tasks", response_model=Task)
async def create_task(spec: TaskSpec) -> Task:
    task = Task(id=_new_id("t"), **spec.model_dump())
    store.add_task(task)
    return task


@router.get("/tasks/{task_id}", response_model=Task)
async def get_task(task_id: str) -> Task:
    task = store.get_task(task_id)
    if task is None:
        raise HTTPException(404, "task not found")
    return task


class StartRunBody(BaseModel):
    task_id: str


@router.post("/runs", response_model=Run, status_code=201)
async def start_run(body: StartRunBody) -> Run:
    task = store.get_task(body.task_id)
    if task is None:
        raise HTTPException(404, "task not found")

    run = Run(id=_new_id("r"), task_id=task.id, autonomy=task.autonomy)
    store.add_run(run)

    # Each run gets its own workspace + scripted model — isolated, deterministic.
    ws = Workspace(CONTACTS)
    deps = AgentDeps(
        model=MockModelClient(script_for(task.scenario)),
        workspace=ws,
        registry=build_registry(ws),
        store=store,
        settings=SETTINGS,
    )
    asyncio.create_task(run_agent(run, deps))
    return run


@router.get("/runs/{run_id}", response_model=Run)
async def get_run(run_id: str) -> Run:
    run = store.get_run(run_id)
    if run is None:
        raise HTTPException(404, "run not found")
    return run


class DecisionBody(BaseModel):
    approved: bool


@router.post("/runs/{run_id}/decision")
async def decide(run_id: str, body: DecisionBody) -> dict:
    if store.get_run(run_id) is None:
        raise HTTPException(404, "run not found")
    if not store.has_open_gate(run_id):
        raise HTTPException(409, "run is not awaiting a decision")
    store.resolve_gate(run_id, body.approved)
    return {"ok": True, "approved": body.approved}


@router.get("/runs/{run_id}/events")
async def stream_events(run_id: str) -> StreamingResponse:
    if store.get_run(run_id) is None:
        raise HTTPException(404, "run not found")

    snapshot, queue = store.subscribe(run_id)

    async def gen() -> AsyncIterator[bytes]:
        try:
            for step in snapshot:
                yield _sse(step.model_dump())
            while True:
                step = await queue.get()
                if step is None:  # done sentinel
                    break
                yield _sse(step.model_dump())
            run = store.get_run(run_id)
            if run is not None:
                yield _sse({"type": "done", "status": run.status}, event="done")
        finally:
            store.unsubscribe(run_id, queue)

    return StreamingResponse(gen(), media_type="text/event-stream")


def _sse(payload: dict, event: str | None = None) -> bytes:
    prefix = f"event: {event}\n" if event else ""
    return f"{prefix}data: {json.dumps(payload, default=str)}\n\n".encode()
