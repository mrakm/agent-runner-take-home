from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from app.models import ToolKind


class ToolError(Exception):
    """A domain-level tool failure. Caught by the agent and fed back as an observation so the
    model can recover, rather than crashing the run."""


class Workspace:
    """In-memory state the tools operate on (a stand-in for whatever a real tool would call).

    `send_message` is the interesting one: it is **idempotent** by `idempotency_key`, so a retried
    or duplicated call never sends twice — the canonical exactly-once side-effect pattern.
    """

    def __init__(self, contacts: list[dict[str, Any]] | None = None):
        self.contacts: dict[str, dict[str, Any]] = {c["id"]: dict(c) for c in (contacts or [])}
        self.messages: list[dict[str, Any]] = []
        self._idem: dict[str, dict[str, Any]] = {}  # idempotency_key -> prior result

    # --- read tools ---
    def search_contacts(self, query: str = "", **_: Any) -> list[dict[str, Any]]:
        q = (query or "").lower()
        return [
            {k: c[k] for k in ("id", "name", "email", "stage")}
            for c in self.contacts.values()
            if q in c["name"].lower() or q in c.get("email", "").lower()
        ]

    def get_contact(self, contact_id: str = "", **_: Any) -> dict[str, Any]:
        contact = self.contacts.get(contact_id)
        if contact is None:
            raise ToolError(f"contact {contact_id!r} not found")
        return dict(contact)

    # --- write tools ---
    def update_contact(self, contact_id: str = "", fields: dict | None = None, **_: Any) -> dict:
        contact = self.contacts.get(contact_id)
        if contact is None:
            raise ToolError(f"contact {contact_id!r} not found")
        contact.update(fields or {})
        return dict(contact)

    def send_message(
        self, contact_id: str = "", body: str = "", idempotency_key: str = "", **_: Any
    ) -> dict[str, Any]:
        # Idempotent, exactly-once side effect keyed by `idempotency_key`.
        if not contact_id or not idempotency_key:
            raise ToolError("contact_id and idempotency_key are required")
        if contact_id not in self.contacts:
            raise ToolError(f"contact {contact_id!r} not found")

        if idempotency_key in self._idem:
            prior = dict(self._idem[idempotency_key])  # return a copy
            prior["deduped"] = True
            return prior

        message_id = f"msg_{len(self.messages) + 1}"
        record = {"id": message_id, "contact_id": contact_id, "body": body, "key": idempotency_key}
        self.messages.append(record)
        result = {"message_id": message_id, "contact_id": contact_id, "deduped": False}
        self._idem[idempotency_key] = dict(result)  # cache a copy
        return dict(result)  # return a copy


@dataclass(frozen=True)
class ToolDef:
    name: str
    kind: ToolKind
    func: Callable[..., Any]
    description: str = ""


def build_registry(ws: Workspace) -> dict[str, ToolDef]:
    return {
        "search_contacts": ToolDef(
            "search_contacts", "read", ws.search_contacts, "Find contacts by name or email."
        ),
        "get_contact": ToolDef("get_contact", "read", ws.get_contact, "Fetch one contact by id."),
        "update_contact": ToolDef(
            "update_contact", "write", ws.update_contact, "Update fields on a contact."
        ),
        "send_message": ToolDef(
            "send_message", "write", ws.send_message, "Send a message to a contact (idempotent)."
        ),
    }
