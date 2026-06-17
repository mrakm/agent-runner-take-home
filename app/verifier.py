from __future__ import annotations

from app.models import Task, Run, Verdict


def verify(task: Task, run: Run) -> Verdict:
    """TODO(candidate): behaviour-equivalence check.

    Diff the side effects the task EXPECTED (`task.expected_effects`) against the effects the run
    actually produced (`run.effects`), and return a pass/fail Verdict (see app/models.py).

    Rules:
      - each ExpectedEffect must be matched by at least one actual Effect with the same `tool` and
        whose args contain the expected `match` key/values (subset match). Consume each actual
        effect at most once.
      - any actual effect not accounted for by an expected one is `unexpected` (a regression).
      - passed = no missing AND no unexpected.
      - this must work identically for shadow runs (effects there are simulated) — that's how a
        shadow stage yields an equivalence proof without touching the real world.
    """
    raise NotImplementedError("verify")
