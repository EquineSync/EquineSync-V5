"""My Documents keeps each request in the context that issued it (FF-30-R004).

Dormant behind ``COMMS_FEATURES=owner_document_contexts``: off, a request carries no purpose or due date (a create that
names one is refused) and My Documents reads the active barn only, as before.

On:

* A barn manager may give a request a short purpose ("why we need this") and a due date, which is not its expiry: the
  date the barn wants it back by. A due date after the expiry is refused, since the request would lapse first.
* My Documents lists the person's requests from every barn where they are an owner, parent or rider, grouped by the
  barn that issued them, with its name, the purpose, who asked, the due date and the expiry. Each barn is read on its
  own, under that barn's id and the person's role there (core/active_barn.barns_for, the same list the barn switcher
  offers). A barn the facility gate would refuse this person after a switch into it (disabled, or dunning-restricted
  for their role there: core/tenancy.make_require_active_facility, asked rather than copied) is left out, and the page
  says how many were, without naming them. So the combined view shows nothing a switch of barn wouldn't. Rows are
  never merged or reused across barns.
* Opening something on a card from another barn names that barn (``?barn_id=``), and the read is scoped to it only
  after the same membership check (:func:`read_barn`).
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Tuple

FEATURE = "owner_document_contexts"
PURPOSE_MAX = 200
_YMD = re.compile(r"\d{4}-\d{2}-\d{2}")


class ContextError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def enabled() -> bool:
    from core import comms_features
    return comms_features.enabled(FEATURE)


def _day(value: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def clean(*, purpose: Optional[str], due_at: Optional[str], expires_at: Optional[str]) -> Dict[str, Any]:
    """The context fields a new request stores: {} when none is given. Refuses rather than dropping what was sent."""
    purpose = " ".join(str(purpose or "").split())
    due_at = str(due_at or "").strip()
    if not purpose and not due_at:
        return {}
    if not enabled():
        raise ContextError("contexts_unavailable", "A purpose or due date can't be added to a request here yet.")
    if len(purpose) > PURPOSE_MAX:
        raise ContextError("purpose_too_long", f"Keep the purpose to {PURPOSE_MAX} characters or fewer.")
    out: Dict[str, Any] = {}
    if purpose:
        out["purpose"] = purpose
    if due_at:
        due = _day(due_at) if _YMD.fullmatch(due_at) else None
        if not due:
            raise ContextError("due_date_invalid", "Give the due date as a date (YYYY-MM-DD).")
        expiry = _day(expires_at) if expires_at else None
        if expires_at and not expiry:
            raise ContextError("expiry_invalid", "Give the expiry as a date so the due date can be checked.")
        if expiry and due > expiry:
            raise ContextError("due_after_expiry", "The due date can't be after the request expires.")
        out["due_at"] = due.isoformat()
    return out


async def _gate_refuses(db, user: Dict[str, Any], barn_id: str, role: Optional[str]) -> bool:
    """Whether the facility gate would refuse this person a read in ``barn_id``, as it would after a switch into it
    (core/active_barn.apply_active_barn: that barn's id, their role there). No request: the gate's answer for a read.
    Only a refusal counts; any other error (a barn that cannot be read) is raised."""
    from fastapi import HTTPException
    from core.tenancy import make_require_active_facility
    gate = make_require_active_facility(db, lambda: None)
    try:
        await gate(user={**user, "barn_id": barn_id, "role": role or user.get("role")}, request=None)
    except HTTPException:
        return True
    return False


async def owner_barns(db, user: Dict[str, Any], roles: Iterable[str]) -> List[Dict[str, Any]]:
    """The barns of :func:`owner_barn_list` that may be read."""
    return (await owner_barn_list(db, user, roles))[0]


async def owner_barn_list(db, user: Dict[str, Any], roles: Iterable[str]) -> Tuple[List[Dict[str, Any]], int]:
    """([{barn_id, name, active}], withheld): each barn where this person holds one of ``roles``, the active barn
    first, and how many other such barns the facility gate would refuse them (left out of the list).

    The active barn is always included: the route and its gate have already checked it. A failed read of the other
    memberships, or of another barn's status, is raised, not narrowed: each caller decides what a failure means."""
    from core.active_barn import barns_for
    from core.tenancy import find_barn_doc, resolve_barn_id
    roles = set(roles)
    active = resolve_barn_id(user)
    entries = await barns_for(db, user, strict=True)
    out: Dict[str, Dict[str, Any]] = {}
    withheld = 0
    for entry in entries:
        barn_id = entry.get("barn_id")
        if not barn_id or barn_id == active or entry.get("role") not in roles or barn_id in out:
            continue
        if await _gate_refuses(db, user, barn_id, entry.get("role")):
            withheld += 1
            continue
        out[barn_id] = {"barn_id": barn_id, "name": entry.get("name"), "active": False}
    try:
        active_name = (await find_barn_doc(db, active, {"_id": 0, "name": 1}) or {}).get("name")
    except Exception:
        active_name = None
    return [{"barn_id": active, "name": active_name, "active": True}, *out.values()], withheld


async def read_barn(db, user: Dict[str, Any], requested: Optional[str], roles: Iterable[str]) -> Optional[str]:
    """The barn a single-document read is scoped to: the active barn when none (or it) is named; another barn only
    with contexts on, only where the person holds one of ``roles`` and only where the facility gate would let them
    in; else None (the caller answers not found)."""
    from core.tenancy import resolve_barn_id
    active = resolve_barn_id(user)
    requested = str(requested or "").strip()
    if not requested or requested == active:
        return active
    if not enabled():
        return None
    try:
        barns = await owner_barns(db, user, roles)
    except Exception:
        return None  # a membership check that cannot be read refuses
    return requested if any(b["barn_id"] == requested for b in barns) else None


async def requester_names(db, rows: Iterable[Dict[str, Any]]) -> Dict[str, str]:
    """{user id: name} for the people who asked for these requests."""
    ids = sorted({str(r.get("requested_by_user_id")) for r in rows if r.get("requested_by_user_id")})
    if not ids:
        return {}
    people = await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1, "name": 1}).to_list(len(ids))
    names = {p["id"]: str(p.get("full_name") or "").strip() or str(p.get("name") or "").strip() for p in people}
    return {uid: name for uid, name in names.items() if name}


def annotate(doc: Dict[str, Any], *, barn: Dict[str, Any], row: Optional[Dict[str, Any]] = None,
             names: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Add the issuing barn, and for a request its purpose, due date and who asked, to a My Documents row."""
    doc["barn_id"] = barn["barn_id"]
    doc["barn_name"] = barn.get("name")
    if row is not None:
        doc["purpose"] = row.get("purpose") or None
        doc["due_at"] = row.get("due_at") or None
        doc["requested_by_name"] = (names or {}).get(str(row.get("requested_by_user_id") or "")) or None
    return doc
