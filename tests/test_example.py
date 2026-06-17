from __future__ import annotations

from app.models import AgentIntent
from app.seed import CONTACTS
from app.tools import Workspace


# A couple of trivial tests over the PROVIDED pieces, so `pytest` is green on a fresh checkout.
# Replace/extend these — writing meaningful tests for the parts you build is part of the exercise.


def test_intent_parses_valid_json():
    intent = AgentIntent.model_validate_json('{"intent":"final","answer":"hi"}')
    assert intent.intent == "final" and intent.answer == "hi"


def test_read_tool_works_out_of_the_box():
    ws = Workspace(CONTACTS)
    found = ws.search_contacts(query="acme")
    assert found and found[0]["id"] == "c_1"
