from __future__ import annotations

from typing import Union

from app.agent import AgentDeps
from app.config import SETTINGS, Settings
from app.model_client import MockModelClient
from app.models import AutonomyLevel, ExpectedEffect, Run, Task
from app.seed import CONTACTS
from app.store import Store
from app.tools import Workspace, build_registry


def make_run(
    script: list[Union[str, Exception]],
    *,
    autonomy: AutonomyLevel = "autonomous",
    expected: list[ExpectedEffect] | None = None,
    goal: str = "do the thing",
    settings: Settings = SETTINGS,
) -> tuple[Run, AgentDeps]:
    """Build an isolated run + deps backed by a fresh Store/Workspace and a scripted mock model."""
    store = Store()
    task = Task(
        id="t_test",
        goal=goal,
        scenario="test",
        autonomy=autonomy,
        expected_effects=expected or [],
    )
    store.add_task(task)
    run = Run(id="r_test", task_id=task.id, autonomy=autonomy)
    store.add_run(run)

    ws = Workspace(CONTACTS)
    deps = AgentDeps(
        model=MockModelClient(script),
        workspace=ws,
        registry=build_registry(ws),
        store=store,
        settings=settings,
    )
    return run, deps
