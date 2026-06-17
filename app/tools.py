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
        # TODO(candidate): make this an idempotent, exactly-once side effect.
        #  - require contact_id and idempotency_key (raise ToolError if missing); require the
        #    contact to exist.
        #  - if this idempotency_key was already used, return the prior result WITHOUT sending
        #    again (include "deduped": True). Otherwise append to self.messages, remember the
        #    result under the key (self._idem), and return it with "deduped": False.
        #  - the result dict should include "message_id" and "contact_id".
        raise ToolError("send_message not implemented")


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
