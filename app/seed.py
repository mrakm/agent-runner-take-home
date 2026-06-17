from __future__ import annotations

from typing import Union

# Toy workspace data the tools operate on. Generic CRM-ish contacts.
CONTACTS = [
    {"id": "c_1", "name": "Acme Corp", "email": "billing@acme.test", "stage": "renewal"},
    {"id": "c_2", "name": "Globex", "email": "ops@globex.test", "stage": "active"},
    {"id": "c_3", "name": "Initech", "email": "it@initech.test", "stage": "churn-risk"},
]

# Deterministic model scripts keyed by scenario. Each entry is the raw text the (mock) model
# returns on successive turns. A real provider would generate these from the prompt; scripting them
# keeps the running server and the tests fully deterministic.
SCENARIOS: dict[str, list[Union[str, Exception]]] = {
    "default": [
        '{"intent": "final", "thought": "nothing to do", "answer": "No action needed."}',
    ],
    "send_followup": [
        '{"intent": "tool_use", "thought": "find Acme", "tool": "search_contacts",'
        ' "args": {"query": "acme"}}',
        '{"intent": "tool_use", "thought": "send the follow-up", "tool": "send_message",'
        ' "args": {"contact_id": "c_1", "body": "Following up on your renewal."}}',
        '{"intent": "final", "thought": "done", "answer": "Sent the renewal follow-up to Acme."}',
    ],
    "update_stage": [
        '{"intent": "tool_use", "thought": "find Initech", "tool": "search_contacts",'
        ' "args": {"query": "initech"}}',
        '{"intent": "tool_use", "thought": "mark renewed", "tool": "update_contact",'
        ' "args": {"contact_id": "c_3", "fields": {"stage": "renewed"}}}',
        '{"intent": "final", "thought": "done", "answer": "Updated Initech stage to renewed."}',
    ],
}


def script_for(scenario: str) -> list[Union[str, Exception]]:
    return list(SCENARIOS.get(scenario, SCENARIOS["default"]))
