from __future__ import annotations

import asyncio

import pytest

from app.config import Settings
from app.model_client import (
    FatalError,
    MockModelClient,
    ThrottleError,
    complete_with_retry,
)

SETTINGS = Settings(model_max_retries=3, model_backoff_base_seconds=0.001)


async def test_success_on_first_call_no_retry():
    model = MockModelClient(["ok"])
    out = await complete_with_retry(model, [], SETTINGS)
    assert out == "ok"
    assert model.calls == 1


async def test_throttle_retries_then_succeeds_exact_call_count():
    # per A1: model_max_retries = retries AFTER the first attempt -> total = max_retries + 1
    model = MockModelClient([ThrottleError("429"), ThrottleError("429"), "ok"])
    out = await complete_with_retry(model, [], SETTINGS)
    assert out == "ok"
    assert model.calls == 3  # 2 throttles + 1 success


async def test_fatal_not_retried():
    model = MockModelClient([FatalError("bad request")])
    with pytest.raises(FatalError):
        await complete_with_retry(model, [], SETTINGS)
    assert model.calls == 1


async def test_non_model_error_propagates_immediately():
    class Boom(Exception):
        pass

    model = MockModelClient([Boom("nope")])
    with pytest.raises(Boom):
        await complete_with_retry(model, [], SETTINGS)
    assert model.calls == 1


async def test_throttle_exhausts_retries_raises():
    # 4 throttles > max_retries+1 attempts -> raises ThrottleError
    model = MockModelClient([ThrottleError("429"), ThrottleError("429"), ThrottleError("429"), ThrottleError("429")])
    with pytest.raises(ThrottleError):
        await complete_with_retry(model, [], SETTINGS)
    assert model.calls == SETTINGS.model_max_retries + 1  # total attempts


async def test_backoff_uses_exponential_sleep(monkeypatch):
    sleeps: list[float] = []
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda d: (sleeps.append(d), real_sleep(0))[1])
    model = MockModelClient([ThrottleError("429"), ThrottleError("429"), "ok"])
    await complete_with_retry(model, [], SETTINGS)
    # backoff after attempt 0 -> base*2^0 ; after attempt 1 -> base*2^1
    assert sleeps == [SETTINGS.model_backoff_base_seconds * 1, SETTINGS.model_backoff_base_seconds * 2]
