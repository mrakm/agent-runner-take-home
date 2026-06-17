from __future__ import annotations

import pytest

from app.store import store as global_store


@pytest.fixture(autouse=True)
def reset_global_store():
    """The ASGI app uses a module-global store; reset it around each test for isolation."""
    global_store.tasks.clear()
    global_store.runs.clear()
    global_store._subscribers.clear()
    global_store._done.clear()
    global_store._gates.clear()
    yield
    global_store.tasks.clear()
    global_store.runs.clear()
    global_store._subscribers.clear()
    global_store._done.clear()
    global_store._gates.clear()
