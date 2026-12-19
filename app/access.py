"""Authorization: who is asking (Principal) and which documents they may touch.

Every data path (listing, upload de-duplication, deletion, vector retrieval, RAG context) takes a
Principal and applies these SQL filters in the same query that reads the data. Nothing relies on
frontend filtering or on document IDs being unguessable.

- admin: owner_type = 'admin' (all pre-existing data). Guest and demo documents stay out of the
  admin's workspace and retrieval.
- guest: its own documents (owner_type = 'guest' AND guest_session_id = <own id>), plus the
  shared read-only demo document once the guest has opted in. Never admin data, never another
  guest's data.
"""

from dataclasses import dataclass
from typing import Literal

from fastapi import Depends, Request
from sqlalchemy import ColumnElement, and_, false, or_
from sqlalchemy.orm import Session

from app import guest as guest_mod
from app.db import get_session
from app.models import OWNER_ADMIN, OWNER_DEMO, OWNER_GUEST, Document, GuestSession
from app.security import NotAuthenticated, is_authenticated


@dataclass(frozen=True)
class Principal:
    kind: Literal["admin", "guest", "demo"]
    guest_id: str | None = None
    demo_enabled: bool = False

    @property
    def is_guest(self) -> bool:
        return self.kind == "guest"

    @classmethod
    def for_guest(cls, guest: GuestSession) -> "Principal":
        return cls(kind="guest", guest_id=guest.id, demo_enabled=guest.demo_enabled)


ADMIN = Principal(kind="admin")
DEMO = Principal(kind="demo")  # internal: only used to create the shared demo document


def readable(principal: Principal) -> ColumnElement[bool]:
    """Documents the principal may list, search and use as RAG context."""
    if principal.kind == "demo":
        return Document.owner_type == OWNER_DEMO
    if not principal.is_guest:
        return Document.owner_type == OWNER_ADMIN
    own = and_(Document.owner_type == OWNER_GUEST, Document.guest_session_id == principal.guest_id)
    demo = Document.owner_type == OWNER_DEMO if principal.demo_enabled else false()
    return or_(own, demo)


def writable(principal: Principal) -> ColumnElement[bool]:
    """Documents the principal may delete. The shared demo document is never writable."""
    if principal.kind == "demo":
        return false()
    if not principal.is_guest:
        return Document.owner_type == OWNER_ADMIN
    return and_(Document.owner_type == OWNER_GUEST, Document.guest_session_id == principal.guest_id)


def owner_fields(principal: Principal) -> dict:
    """Column values for a document created by this principal."""
    if principal.is_guest:
        return {"owner_type": OWNER_GUEST, "guest_session_id": principal.guest_id}
    if principal.kind == "demo":
        return {"owner_type": OWNER_DEMO, "guest_session_id": None}
    return {"owner_type": OWNER_ADMIN, "guest_session_id": None}


def ui_principal(request: Request, db: Session = Depends(get_session)) -> Principal:
    """UI dependency: the admin, or a live guest session. Anything else goes to /login."""
    if is_authenticated(request):
        return ADMIN
    token = request.session.get(guest_mod.SESSION_KEY)
    guest = guest_mod.active_session(db, token)
    if guest is not None:
        return Principal.for_guest(guest)
    if token:
        request.session.pop(guest_mod.SESSION_KEY, None)
        raise NotAuthenticated(ui=True, expired=True)
    raise NotAuthenticated(ui=True)
