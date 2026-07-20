from __future__ import annotations

from app.config import SETTINGS
from app.models import AutonomyLevel, GateDecision, ToolKind


def evaluate_gate(
    level: AutonomyLevel,
    tool_kind: ToolKind,
    writes_so_far: int,
    max_auto_writes: int = SETTINGS.max_auto_writes,
) -> GateDecision:
    """Decide how a single tool call should proceed under the run's autonomy level. Pure (no I/O).

      - read tools  : always allowed, at every level.
      - shadow      : write tools are SIMULATED (dry_run=True) — full behaviour, no real side effects.
      - supervised  : write tools always pause for human approval (requires_input=True, allow=False).
      - autonomous  : write tools auto-approve up to `max_auto_writes`, then pause for approval.
    """
    if tool_kind == "read":
        return GateDecision(allow=True, reason="read tools always allowed")

    # tool_kind == "write"
    if level == "shadow":
        return GateDecision(
            allow=True, dry_run=True, reason="shadow: simulate write, no real side effect"
        )
    if level == "supervised":
        return GateDecision(
            allow=False, requires_input=True, reason="supervised: human approval required"
        )
    if level == "autonomous":
        if writes_so_far < max_auto_writes:
            return GateDecision(
                allow=True,
                reason=f"autonomous: within budget ({writes_so_far}/{max_auto_writes})",
            )
        return GateDecision(
            allow=False,
            requires_input=True,
            reason=f"autonomous: budget exhausted ({writes_so_far}/{max_auto_writes}), approval required",
        )
    # unreachable: AutonomyLevel is a Literal; defensive default
    return GateDecision(
        allow=False, requires_input=True, reason=f"unknown autonomy level: {level}"
    )
