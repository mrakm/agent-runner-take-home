from __future__ import annotations

import pytest

from app.seed import CONTACTS
from app.tools import ToolError, Workspace


def _ws() -> Workspace:
    return Workspace(CONTACTS)


def test_send_once_returns_deduped_false_and_grows_messages():
    ws = _ws()
    res = ws.send_message(contact_id="c_1", body="hi", idempotency_key="k1")
    assert res["deduped"] is False
    assert res["message_id"] == "msg_1"
    assert res["contact_id"] == "c_1"
    assert len(ws.messages) == 1


def test_duplicate_key_returns_prior_with_deduped_true_no_second_send():
    ws = _ws()
    first = ws.send_message(contact_id="c_1", body="hi", idempotency_key="k1")
    second = ws.send_message(contact_id="c_1", body="hi", idempotency_key="k1")
    assert second["deduped"] is True
    assert second["message_id"] == first["message_id"]
    assert len(ws.messages) == 1  # no second send


def test_distinct_keys_both_send():
    ws = _ws()
    a = ws.send_message(contact_id="c_1", body="a", idempotency_key="k1")
    b = ws.send_message(contact_id="c_1", body="b", idempotency_key="k2")
    assert a["deduped"] is False and b["deduped"] is False
    assert a["message_id"] != b["message_id"]
    assert len(ws.messages) == 2


def test_missing_contact_id_raises():
    ws = _ws()
    with pytest.raises(ToolError):
        ws.send_message(body="hi", idempotency_key="k1")


def test_missing_idempotency_key_raises():
    ws = _ws()
    with pytest.raises(ToolError):
        ws.send_message(contact_id="c_1", body="hi")


def test_unknown_contact_raises():
    ws = _ws()
    with pytest.raises(ToolError):
        ws.send_message(contact_id="nope", body="hi", idempotency_key="k1")


def test_returned_dict_is_a_copy():
    ws = _ws()
    res = ws.send_message(contact_id="c_1", body="hi", idempotency_key="k1")
    res["message_id"] = "TAMPERED"
    again = ws.send_message(contact_id="c_1", body="hi", idempotency_key="k1")
    # cached record must be unaffected by caller mutation
    assert again["message_id"] == "msg_1"
