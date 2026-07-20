from __future__ import annotations

import pytest

from app.autonomy import evaluate_gate
from app.models import GateDecision

# Table-driven matrix over (level, kind, writes_so_far) -> expected GateDecision shape.
# (level, kind, writes_so_far, max_auto_writes, expected)
MATRIX = [
    # reads always allowed at every level
    ("shadow", "read", 0, 2, GateDecision(allow=True, dry_run=False, requires_input=False)),
    ("supervised", "read", 0, 2, GateDecision(allow=True, dry_run=False, requires_input=False)),
    ("autonomous", "read", 0, 2, GateDecision(allow=True, dry_run=False, requires_input=False)),
    ("autonomous", "read", 99, 2, GateDecision(allow=True, dry_run=False, requires_input=False)),
    # shadow writes: simulated
    ("shadow", "write", 0, 2, GateDecision(allow=True, dry_run=True, requires_input=False)),
    ("shadow", "write", 5, 2, GateDecision(allow=True, dry_run=True, requires_input=False)),
    # supervised writes: always require input
    ("supervised", "write", 0, 2, GateDecision(allow=False, dry_run=False, requires_input=True)),
    ("supervised", "write", 5, 2, GateDecision(allow=False, dry_run=False, requires_input=True)),
    # autonomous writes: within budget -> allow; at/over budget -> require input
    ("autonomous", "write", 0, 2, GateDecision(allow=True, dry_run=False, requires_input=False)),
    ("autonomous", "write", 1, 2, GateDecision(allow=True, dry_run=False, requires_input=False)),
    ("autonomous", "write", 2, 2, GateDecision(allow=False, dry_run=False, requires_input=True)),
    ("autonomous", "write", 3, 2, GateDecision(allow=False, dry_run=False, requires_input=True)),
]


@pytest.mark.parametrize("level,kind,writes,budget,expected", MATRIX)
def test_gate_matrix(level, kind, writes, budget, expected):
    got = evaluate_gate(level, kind, writes, max_auto_writes=budget)
    assert got.allow == expected.allow
    assert got.dry_run == expected.dry_run
    assert got.requires_input == expected.requires_input


def test_budget_boundary_allows_at_budget_minus_one():
    got = evaluate_gate("autonomous", "write", writes_so_far=1, max_auto_writes=2)
    assert got.allow is True
    assert got.requires_input is False


def test_budget_boundary_gates_at_budget():
    got = evaluate_gate("autonomous", "write", writes_so_far=2, max_auto_writes=2)
    assert got.allow is False
    assert got.requires_input is True


def test_every_decision_has_a_reason():
    for level in ("shadow", "supervised", "autonomous"):
        for kind in ("read", "write"):
            for writes in (0, 5):
                got = evaluate_gate(level, kind, writes, max_auto_writes=2)
                assert isinstance(got.reason, str) and got.reason
