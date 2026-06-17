from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    """Runtime knobs. All overridable via env so behavior is configurable per deployment."""

    # Agent loop
    max_steps: int = 12  # hard cap on agent iterations (prevents runaway loops)

    # Model retry (throttle handling)
    model_max_retries: int = 3
    model_backoff_base_seconds: float = 0.05  # small so tests are fast; bump in prod

    # Structured-output parse-retry
    parse_max_retries: int = 1

    # Autonomy thresholds
    max_auto_writes: int = 2  # autonomous mode auto-approves this many writes, then gates

    # Approval gate
    gate_timeout_seconds: float = 300.0

    @classmethod
    def from_env(cls) -> "Settings":
        def _int(name: str, default: int) -> int:
            return int(os.environ.get(name, default))

        def _float(name: str, default: float) -> float:
            return float(os.environ.get(name, default))

        return cls(
            max_steps=_int("AGENT_MAX_STEPS", cls.max_steps),
            model_max_retries=_int("MODEL_MAX_RETRIES", cls.model_max_retries),
            model_backoff_base_seconds=_float(
                "MODEL_BACKOFF_BASE_SECONDS", cls.model_backoff_base_seconds
            ),
            parse_max_retries=_int("PARSE_MAX_RETRIES", cls.parse_max_retries),
            max_auto_writes=_int("MAX_AUTO_WRITES", cls.max_auto_writes),
            gate_timeout_seconds=_float("GATE_TIMEOUT_SECONDS", cls.gate_timeout_seconds),
        )


SETTINGS = Settings.from_env()
