"""One sign-in, several barns (FD-2026-10-05-50).

An account has a home barn (``users.barn_id``) and may also be a member of
other barns: an owner whose horse moved while another stayed, a trainer
invited into a second facility. The memberships have been recorded since
Build-Next-4, but nothing let a person work in the second barn.

Every route scopes by ``user["barn_id"]``, and that value is set in one place,
``core.auth.get_current_user``. So the active barn is chosen there: the client
names it in the ``X-Active-Barn`` header, the membership is checked on every
request, and for that request the user acts in that barn with the role that
membership gives them. No route needs to know.

The header is a request to act somewhere the server already knows the person
belongs. It grants nothing by itself: an unknown or inactive membership is
refused, and with no header the person is in their home barn as before.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

HEADER = "X-Active-Barn"
NOT_A_MEMBER = "You are not a member of that barn"
_MEMBERSHIPS = "account_memberships"
_STRICT_READS = ContextVar("strict_active_barn_membership_reads", default=False)


@contextmanager
def strict_membership_reads():
    """An automated admission must distinguish a guest who left from an unavailable membership store."""
    token = _STRICT_READS.set(True)
    try:
        yield
    finally:
        _STRICT_READS.reset(token)


def _oldest_first(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rows in _id order (an ObjectId's hex sorts as MongoDB sorts _id), stable for rows without one, and without the
    _id itself. The oldest row for a barn decides, as core.barn_members.first_rows reads it."""
    ordered = sorted(rows, key=lambda r: str(r.get("_id") or ""))
    return [{k: v for k, v in r.items() if k != "_id"} for r in ordered]


def _role_of(row: Dict[str, Any]) -> str:
    role = row.get("role")
    return role.strip() if isinstance(role, str) else ""


async def _other_memberships(db, user: Dict[str, Any], *, strict: bool = False) -> List[Dict[str, Any]]:
    """Active facility memberships outside the home barn, one per barn. ``strict`` raises a failed read instead of
    answering none, for a caller that must not present a partial list as complete."""
    home = user.get("barn_id")
    try:
        rows = await db[_MEMBERSHIPS].find(
            {"user_id": user.get("id"), "membership_status": "active", "account_type": "facility"}, None,
        ).sort("_id", 1).to_list(100)   # sorted before the cap, so the cap never drops a barn's oldest row
    except Exception:  # a store that cannot answer offers no second barn
        if strict or _STRICT_READS.get():
            raise
        return []
    out: Dict[str, Dict[str, Any]] = {}
    for row in _oldest_first(rows):
        barn_id = row.get("barn_id") or row.get("account_id")
        # The mirror row is the home barn itself; a row for the home barn adds nothing.
        if not barn_id or barn_id == home or row.get("source") == "users_mirror":
            continue
        # A pending, rejected or otherwise not-current role is not membership (missing reads active).
        if str(row.get("role_status") or "active").strip().lower() != "active":
            continue
        out.setdefault(barn_id, row)
    # A membership with no role is not one the person can act in (lead, 13 Nov 2026): no fallback to the home role,
    # which would carry home powers (management, say) into this barn. The oldest current row decides, as
    # barn_members.first_rows and facility_maintenance.barn_principal read it, so a later row with a role does not
    # rescue a role-less first one. No writer on main makes such a row.
    return [{**row, "barn_id": barn_id} for barn_id, row in out.items() if _role_of(row)]


async def apply_active_barn(db, user: Dict[str, Any], requested: Optional[str]) -> None:
    """Put the request in the barn the client named, if the person belongs
    there. Mutates ``user`` for this request only; nothing is stored."""
    requested = (requested or "").strip()
    home = user.get("barn_id")
    user["home_barn_id"] = home
    user["home_role"] = user.get("role")
    user["home_workspace"] = user.get("workspace")
    if not requested or requested == home:
        return
    membership = next((m for m in await _other_memberships(db, user) if m["barn_id"] == requested), None)
    if not membership:
        raise HTTPException(status_code=403, detail=NOT_A_MEMBER)
    user["barn_id"] = requested
    user["role"] = _role_of(membership)   # never the home role: a row with none is not a membership (above)
    user["workspace"] = "barn"
    user["active_membership_id"] = membership.get("id")


async def barns_for(db, user: Dict[str, Any], *, strict: bool = False) -> List[Dict[str, Any]]:
    """The barns this person can work in, home first, for the switcher. ``strict``: see _other_memberships."""
    from core.tenancy import find_barn_doc
    home = user.get("home_barn_id") or user.get("barn_id")
    entries = [{"barn_id": home, "role": user.get("home_role") or user.get("role"), "home": True}]
    probe = {**user, "barn_id": home}
    entries += [{"barn_id": m["barn_id"], "role": m.get("role"), "home": False}
                for m in await _other_memberships(db, probe, strict=strict)]
    out = []
    for entry in entries:
        try:
            barn = await find_barn_doc(db, entry["barn_id"], {"_id": 0, "name": 1})
        except Exception:
            barn = None
        out.append({**entry, "name": (barn or {}).get("name"), "active": entry["barn_id"] == user.get("barn_id")})
    return out
