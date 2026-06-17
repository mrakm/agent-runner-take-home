from __future__ import annotations

from app.config import SETTINGS
from app.models import AutonomyLevel, GateDecision, ToolKind


def evaluate_gate(
    level: AutonomyLevel,
    tool_kind: ToolKind,
    writes_so_far: int,
    max_auto_writes: int = SETTINGS.max_auto_writes,
) -> GateDecision:
    """TODO(candidate): decide how a single tool call should proceed under the run's autonomy level.

    Keep this a PURE function (no I/O) so it's trivial to unit-test exhaustively. Expected policy:

      - read tools  : always allowed, at every level.
      - shadow      : write tools are SIMULATED (GateDecision.dry_run=True) — full behaviour, no
                      real side effects.
      - supervised  : write tools always pause for human approval (requires_input=True, allow=False).
      - autonomous  : write tools auto-approve up to `max_auto_writes`, then pause for approval
                      (a budget/threshold gate so an autonomous run can't run away unbounded).

    See app/models.py::GateDecision for the fields to set.
    """
    raise NotImplementedError("evaluate_gate")
