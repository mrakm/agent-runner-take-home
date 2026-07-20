from __future__ import annotations

from app.models import Effect, ExpectedEffect, Run, Task
from app.verifier import verify


def _task(expected: list[ExpectedEffect], autonomy: str = "autonomous") -> Task:
    return Task(id="t", goal="g", scenario="s", autonomy=autonomy, expected_effects=expected)


def _run(effects: list[Effect]) -> Run:
    return Run(id="r", task_id="t", autonomy="autonomous", effects=effects)


def test_pass_exact_match():
    task = _task([ExpectedEffect(tool="send_message", match={"contact_id": "c_1"})])
    run = _run([Effect(tool="send_message", args={"contact_id": "c_1", "body": "hi"})])
    v = verify(task, run)
    assert v.passed is True
    assert len(v.matched) == 1
    assert v.missing == []
    assert v.unexpected == []


def test_pass_subset_match_actual_has_extra_args():
    task = _task([ExpectedEffect(tool="update_contact", match={"contact_id": "c_3"})])
    run = _run([Effect(tool="update_contact", args={"contact_id": "c_3", "fields": {"stage": "renewed"}})])
    assert verify(task, run).passed is True


def test_missing_expected_fails():
    task = _task([ExpectedEffect(tool="send_message", match={"contact_id": "c_1"})])
    run = _run([])
    v = verify(task, run)
    assert v.passed is False
    assert len(v.missing) == 1
    assert v.unexpected == []


def test_unexpected_actual_fails():
    task = _task([])
    run = _run([Effect(tool="send_message", args={"contact_id": "c_1"})])
    v = verify(task, run)
    assert v.passed is False
    assert v.missing == []
    assert len(v.unexpected) == 1


def test_multi_match_consumes_each_actual_once():
    # two expected for the same tool, only one actual -> one matched, one missing
    task = _task(
        [
            ExpectedEffect(tool="send_message", match={"contact_id": "c_1"}),
            ExpectedEffect(tool="send_message", match={"contact_id": "c_2"}),
        ]
    )
    run = _run([Effect(tool="send_message", args={"contact_id": "c_1"})])
    v = verify(task, run)
    assert v.passed is False
    assert len(v.matched) == 1
    assert len(v.missing) == 1


def test_shadow_effects_treated_identically():
    task = _task([ExpectedEffect(tool="send_message", match={"contact_id": "c_1"})])
    run = _run([Effect(tool="send_message", args={"contact_id": "c_1"}, simulated=True)])
    v = verify(task, run)
    assert v.passed is True  # verifier does not branch on simulated
    assert len(v.matched) == 1
    assert v.missing == []
    assert v.unexpected == []


def test_empty_expected_empty_actual_passes():
    v = verify(_task([]), _run([]))
    assert v.passed is True


def test_empty_expected_nonempty_actual_fails():
    v = verify(_task([]), _run([Effect(tool="send_message", args={"contact_id": "c_1"})]))
    assert v.passed is False
    assert len(v.unexpected) == 1


def test_verdict_mode_reflects_task_autonomy():
    v = verify(_task([], autonomy="shadow"), _run([]))
    assert v.mode == "shadow"
