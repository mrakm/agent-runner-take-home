from __future__ import annotations

import asyncio
from typing import Optional, Protocol, Union, runtime_checkable

from app.config import SETTINGS, Settings


class ModelError(Exception):
    """Base for model-invocation errors."""


class ThrottleError(ModelError):
    """Retryable: the provider is rate-limiting or transiently unavailable (429/5xx)."""


class FatalError(ModelError):
    """Non-retryable: a bad request, auth failure, or other permanent error."""


@runtime_checkable
class ModelClient(Protocol):
    """Minimal seam over a foundation-model provider.

    A real adapter (Anthropic/OpenAI/Bedrock) would implement this; the exercise ships a
    deterministic mock so the agent logic is testable without network/keys/cost.
    """

    async def complete(self, messages: list[dict]) -> str:  # returns raw model text
        ...


class MockModelClient:
    """Deterministic, scripted model.

    `responses` is consumed in order on each `complete()` call. An entry may be a string
    (returned as the model's text) or an Exception instance (raised) — letting a test script
    throttles, fatals, or malformed output inline.
    """

    def __init__(self, responses: list[Union[str, Exception]]):
        self._responses = list(responses)
        self._cursor = 0
        self.calls = 0

    async def complete(self, messages: list[dict]) -> str:
        self.calls += 1
        if self._cursor >= len(self._responses):
            # Script exhausted — emit a safe terminal answer so loops can't hang in tests.
            return '{"intent": "final", "answer": "done"}'
        item = self._responses[self._cursor]
        self._cursor += 1
        if isinstance(item, Exception):
            raise item
        return item


async def complete_with_retry(
    model: ModelClient, messages: list[dict], settings: Settings = SETTINGS
) -> str:
    """Invoke the model, retrying on ThrottleError with exponential backoff.

    - ThrottleError (429/5xx) → retry up to `settings.model_max_retries` (total attempts =
      `model_max_retries + 1`, per A1), sleeping `base * (2 ** attempt)` between attempts.
    - FatalError and any other exception → raise immediately (never retry a permanent error).
    Returns the model's raw text on success.
    """
    last_exc: Optional[ThrottleError] = None
    for attempt in range(settings.model_max_retries + 1):  # +1 = first try + retries (A1)
        try:
            return await model.complete(messages)
        except ThrottleError as exc:
            last_exc = exc
            if attempt >= settings.model_max_retries:
                break
            await asyncio.sleep(settings.model_backoff_base_seconds * (2 ** attempt))
        # FatalError and any other exception: do NOT catch → propagates immediately
    assert last_exc is not None  # only reachable after exhausting retries on ThrottleError
    raise last_exc  # ThrottleError after exhausting retries
