from __future__ import annotations

import asyncio
from typing import Optional

from app.models import Run, Step, Task


class Store:
    """In-memory state + coordination for tasks, runs, the SSE event fan-out, and approval gates.

    Single-process / single event loop, so plain dicts + asyncio primitives are enough. Publishing
    is synchronous (no awaits) so a subscriber can atomically snapshot existing steps and register
    for future ones without missing or double-counting a step.
    """

    def __init__(self) -> None:
        self.tasks: dict[str, Task] = {}
        self.runs: dict[str, Run] = {}
        self._subscribers: dict[str, list[asyncio.Queue]] = {}
        self._done: set[str] = set()
        self._gates: dict[str, asyncio.Future[bool]] = {}

    # --- tasks / runs ---
    def add_task(self, task: Task) -> None:
        self.tasks[task.id] = task

    def get_task(self, task_id: str) -> Optional[Task]:
        return self.tasks.get(task_id)

    def add_run(self, run: Run) -> None:
        self.runs[run.id] = run

    def get_run(self, run_id: str) -> Optional[Run]:
        return self.runs.get(run_id)

    # --- event fan-out (SSE) ---
    def publish(self, run_id: str, step: Step) -> None:
        run = self.runs[run_id]
        run.steps.append(step)
        for q in self._subscribers.get(run_id, []):
            q.put_nowait(step)

    def mark_done(self, run_id: str) -> None:
        self._done.add(run_id)
        for q in self._subscribers.get(run_id, []):
            q.put_nowait(None)  # sentinel → close the stream

    def subscribe(self, run_id: str) -> tuple[list[Step], asyncio.Queue]:
        """Atomically snapshot the steps emitted so far and register for future ones."""
        q: asyncio.Queue = asyncio.Queue()
        self._subscribers.setdefault(run_id, []).append(q)
        snapshot = list(self.runs[run_id].steps) if run_id in self.runs else []
        already_done = run_id in self._done
        if already_done:
            q.put_nowait(None)
        return snapshot, q

    def unsubscribe(self, run_id: str, q: asyncio.Queue) -> None:
        subs = self._subscribers.get(run_id)
        if subs and q in subs:
            subs.remove(q)

    def is_done(self, run_id: str) -> bool:
        return run_id in self._done

    # --- approval gates ---
    def open_gate(self, run_id: str) -> asyncio.Future[bool]:
        fut: asyncio.Future[bool] = asyncio.get_event_loop().create_future()
        self._gates[run_id] = fut
        return fut

    def resolve_gate(self, run_id: str, approved: bool) -> bool:
        fut = self._gates.get(run_id)
        if fut is None or fut.done():
            return False
        fut.set_result(approved)
        del self._gates[run_id]
        return True

    def has_open_gate(self, run_id: str) -> bool:
        fut = self._gates.get(run_id)
        return fut is not None and not fut.done()


store = Store()
