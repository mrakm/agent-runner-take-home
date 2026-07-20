from __future__ import annotations

from app.models import ExpectedEffect, Task, Run, Verdict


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
    remaining = list(run.effects)  # copy of actuals; we consume from this
    matched: list[ExpectedEffect] = []
    missing: list[ExpectedEffect] = []

    for expected in task.expected_effects:
        idx = None
        for i, eff in enumerate(remaining):
            if eff.tool != expected.tool:
                continue
            if all(eff.args.get(k) == v for k, v in expected.match.items()):
                idx = i
                break  # first-match (A5)
        if idx is None:
            missing.append(expected)
        else:
            matched.append(expected)
            remaining.pop(idx)  # consume each actual at most once

    unexpected = remaining  # actuals not accounted for
    passed = (not missing) and (not unexpected)
    detail = "ok" if passed else f"missing {len(missing)}, unexpected {len(unexpected)}"
    return Verdict(
        passed=passed,
        matched=matched,
        missing=missing,
        unexpected=unexpected,
        mode=task.autonomy,
        detail=detail,
    )
