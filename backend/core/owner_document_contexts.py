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
  after the same membership check (:func:`read_barn`). Answering it there (an acknowledgement decision) also puts
  that barn to the gate with the answer's own request, so its write rules (read-only) apply as they would inside it.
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


def _as_switched_to(user: Dict[str, Any], barn_id: str, role: Optional[str]) -> Dict[str, Any]:
    """The person as core/active_barn.apply_active_barn leaves them after a switch into ``barn_id``: home is home again
    (its own role and workspace, so a private workspace still meets its paywall), any other barn is that barn's id,
    the role held there and workspace "barn"."""
    probe = dict(user)
    probe.pop("active_membership_id", None)
    home = user.get("home_barn_id") or user.get("barn_id")
    if barn_id == home:
        probe.update(barn_id=home, role=user["home_role"] if "home_role" in user else (role or user.get("role")),
                     workspace=user["home_workspace"] if "home_workspace" in user else user.get("workspace"))
    else:
        probe.update(barn_id=barn_id, role=role or user.get("role"), workspace="barn")
    return probe


async def _gate_refuses(db, user: Dict[str, Any], barn_id: str, role: Optional[str]) -> bool:
    """Whether the facility gate would refuse this person a read in ``barn_id``, as it would after a switch into it
    (:func:`_as_switched_to`). No request: the gate's answer for a read. Only the gate's own refusal counts; any other
    error (a barn that cannot be read) is raised."""
    from fastapi import HTTPException
    from core.tenancy import make_require_active_facility
    gate = make_require_active_facility(db, lambda: None)
    try:
        await gate(user=_as_switched_to(user, barn_id, role), request=None)
    except HTTPException:
        return True
    return False


async def _other_entries(db, user: Dict[str, Any], roles: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """{barn_id: barns_for entry} for each barn other than the active one where this person holds one of ``roles``.
    A failed membership read is raised."""
    from core.active_barn import barns_for
    from core.tenancy import resolve_barn_id
    roles = set(roles)
    active = resolve_barn_id(user)
    out: Dict[str, Dict[str, Any]] = {}
    for entry in await barns_for(db, user, strict=True):
        barn_id = entry.get("barn_id")
        if barn_id and barn_id != active and entry.get("role") in roles:
            out.setdefault(barn_id, entry)
    return out


async def owner_barn_list(db, user: Dict[str, Any], roles: Iterable[str]) -> Tuple[List[Dict[str, Any]], int]:
    """([{barn_id, name, active}], withheld): each barn where this person holds one of ``roles``, the active barn
    first, and how many other such barns the facility gate would refuse them (left out of the list).

    The active barn is always included: the route and its gate have already checked it. A failed read of the other
    memberships, or of another barn's status, is raised, not narrowed: each caller decides what a failure means."""
    from core.tenancy import find_barn_doc, resolve_barn_id
    active = resolve_barn_id(user)
    out: List[Dict[str, Any]] = []
    withheld = 0
    for barn_id, entry in (await _other_entries(db, user, roles)).items():
        if await _gate_refuses(db, user, barn_id, entry.get("role")):
            withheld += 1
            continue
        out.append({"barn_id": barn_id, "name": entry.get("name"), "active": False})
    try:
        active_name = (await find_barn_doc(db, active, {"_id": 0, "name": 1}) or {}).get("name")
    except Exception:
        active_name = None
    return [{"barn_id": active, "name": active_name, "active": True}, *out], withheld


async def read_barn(db, user: Dict[str, Any], requested: Optional[str], roles: Iterable[str],
                    write: Optional[Any] = None) -> Optional[str]:
    """:func:`read_barn_and_role`'s barn."""
    return (await read_barn_and_role(db, user, requested, roles, write=write))[0]


async def read_barn_and_role(db, user: Dict[str, Any], requested: Optional[str], roles: Iterable[str],
                             write: Optional[Any] = None) -> Tuple[Optional[str], Optional[str]]:
    """(barn, the role it was admitted by). The barn a single-document read is scoped to: the active barn when none
    (or it) is named; another barn only with contexts on, only where the person holds one of ``roles`` and only where
    the facility gate would let them in; else None (the caller answers not found).

    ``write``: the request of a write made in that barn. The facility gate has judged the write only in the active
    barn, so another barn is put to it once more with the write's own request, as the same write made inside that barn
    would be (its read-only rule). Its refusal is raised as the gate says it; a check inside it that can't be read
    refuses as the read's own check does (None). The role is the one held in that barn: the person's own in the active
    barn, the membership's in another."""
    from core.tenancy import resolve_barn_id
    active = resolve_barn_id(user)
    requested = str(requested or "").strip()
    if not requested or requested == active:
        return active, user.get("role")
    if not enabled():
        return None, None
    try:
        entry = (await _other_entries(db, user, roles)).get(requested)
        if not entry or await _gate_refuses(db, user, requested, entry.get("role")):
            return None, None
    except Exception:
        return None, None  # a membership or barn check that cannot be read refuses
    if write is not None:
        from fastapi import HTTPException
        from core.tenancy import make_require_active_facility
        try:
            await make_require_active_facility(db, lambda: None)(user=_as_switched_to(user, requested, entry.get("role")),
                                                                 request=write)
        except HTTPException:
            raise
        except Exception:
            return None, None
    return requested, entry.get("role")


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
