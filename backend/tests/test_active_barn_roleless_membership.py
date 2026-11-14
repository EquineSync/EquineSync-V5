"""Lead's ruling, 13 Nov 2026: a membership with no role is not a membership the person can act in.

core/active_barn.py used to give such a row the person's HOME role (``membership.get("role") or user.get("role")``),
so a manager at home would have been management in the other barn. Now a role-less row (no key, null, empty or only
spaces) is refused with the same answer as no membership at all and is left out of the barn switcher; a row with a
role still switches with that role, never the home one; and the home barn still needs no membership row.
No writer on main creates a role-less row (the PR lists the writers traced); this closes the door on any older one.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from test_owner_sees_everything import _RichDB
from core import active_barn as ab

MISSING = object()


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _manager():
    """Management at home (barn-a)."""
    return {"id": "mia", "role": "barn_manager", "barn_id": "barn-a", "workspace": "barn"}


def _db(*memberships):
    db = _RichDB()
    db.barns.rows += [{"id": "barn-a", "name": "Alder Farm"}, {"id": "barn-b", "name": "Birch Stables"}]
    db.account_memberships.rows += [dict(m) for m in memberships]
    return db


def _membership(role=MISSING, **over):
    row = {"id": "am-b", "user_id": "mia", "source": "invite", "account_type": "facility", "barn_id": "barn-b",
           "account_id": "barn-b", "membership_status": "active", **over}
    if role is not MISSING:
        row["role"] = role
    return row


def _refusal(db):
    user = _manager()
    with pytest.raises(HTTPException) as exc:
        _run(ab.apply_active_barn(db, user, "barn-b"))
    return exc.value, user


@pytest.mark.parametrize("role", [MISSING, None, "", "   "], ids=["no_key", "null", "empty", "spaces"])
def test_a_membership_with_no_role_is_refused_like_no_membership_at_all(role):
    roleless, user = _refusal(_db(_membership(role)))
    none, _ = _refusal(_db())
    assert (roleless.status_code, roleless.detail) == (none.status_code, none.detail) == (403, ab.NOT_A_MEMBER)
    assert (user["barn_id"], user["role"]) == ("barn-a", "barn_manager")      # nothing about the request moved


@pytest.mark.parametrize("role", [MISSING, None, "", "   "], ids=["no_key", "null", "empty", "spaces"])
def test_a_membership_with_no_role_is_not_offered_in_the_barn_switcher(role):
    barns = _run(ab.barns_for(_db(_membership(role)), _manager()))
    assert [b["barn_id"] for b in barns] == ["barn-a"]


def test_a_membership_with_a_role_switches_with_that_role_never_the_home_one():
    db = _db(_membership("rider"))
    user = _manager()
    _run(ab.apply_active_barn(db, user, "barn-b"))
    assert (user["barn_id"], user["role"], user["home_role"], user["active_membership_id"]) == ("barn-b", "rider", "barn_manager", "am-b")
    listed = {b["barn_id"]: b["role"] for b in _run(ab.barns_for(db, _manager()))}
    assert listed == {"barn-a": "barn_manager", "barn-b": "rider"}


def test_the_home_barn_needs_no_membership_row():
    for requested in (None, "", "barn-a"):
        user = _manager()
        _run(ab.apply_active_barn(_db(), user, requested))
        assert (user["barn_id"], user["role"]) == ("barn-a", "barn_manager")


# ---------------------------------------------------------------- the same rule where messages are addressed

def _messaging_db(role):
    db = _db(_membership(role))
    db.users.rows += [{"id": "mia", "role": "barn_manager", "barn_id": "barn-a", "account_status": "active",
                       "role_status": "active"}]
    return db


@pytest.mark.parametrize("role", [MISSING, None, "", "   "], ids=["no_key", "null", "empty", "spaces"])
def test_a_membership_with_no_role_does_not_make_someone_reachable_by_messages_in_that_barn(role):
    """core/provider_messaging.members_of_barn decides who a message named in a barn may reach. A row with no role is
    not a membership there, as core.active_barn says (lead, 13 Nov 2026)."""
    from core import provider_messaging as pm
    assert _run(pm.members_of_barn(_messaging_db(role), ["mia"], "barn-b")) == set()


def test_a_membership_with_a_role_still_makes_someone_reachable_in_that_barn():
    from core import provider_messaging as pm
    assert _run(pm.members_of_barn(_messaging_db("rider"), ["mia"], "barn-b")) == {"mia"}
    assert _run(pm.members_of_barn(_messaging_db("rider"), ["mia"], "barn-a")) == {"mia"}   # home barn, no row needed


@pytest.mark.parametrize("role", [MISSING, None, "", "   "], ids=["no_key", "null", "empty", "spaces"])
def test_the_oldest_row_decides_so_a_later_row_with_a_role_does_not_rescue_a_role_less_one(role):
    """The rule core.barn_members.first_rows and facility_maintenance.barn_principal read by: a person's oldest current
    row for a barn decides. A role-less first row is no membership even when a later row holds a role, so the switch,
    the switcher and message reach all agree with barn_principal (review of #1465)."""
    from core import provider_messaging as pm
    rows = (_membership(role, id="am-old"), _membership("groom", id="am-new"))
    exc, _ = _refusal(_db(*rows))
    assert (exc.status_code, exc.detail) == (403, ab.NOT_A_MEMBER)
    assert [b["barn_id"] for b in _run(ab.barns_for(_db(*rows), _manager()))] == ["barn-a"]
    db = _db(*rows)
    db.users.rows += [{"id": "mia", "role": "barn_manager", "barn_id": "barn-a", "account_status": "active",
                       "role_status": "active"}]
    assert _run(pm.members_of_barn(db, ["mia"], "barn-b")) == set()


def test_the_oldest_row_is_the_lowest_id_not_the_first_one_stored():
    """Review of #1465: rows are put in _id order before the oldest decides, so a role-less row with the lower _id
    decides even when a later-written row with a role comes back from the store first."""
    from core import provider_messaging as pm
    rows = (_membership("groom", id="am-new", _id="b"), _membership(None, id="am-old", _id="a"))
    exc, _ = _refusal(_db(*rows))
    assert (exc.status_code, exc.detail) == (403, ab.NOT_A_MEMBER)
    assert [b["barn_id"] for b in _run(ab.barns_for(_db(*rows), _manager()))] == ["barn-a"]
    db = _db(*rows)
    db.users.rows += [{"id": "mia", "role": "barn_manager", "barn_id": "barn-a", "account_status": "active",
                       "role_status": "active"}]
    assert _run(pm.members_of_barn(db, ["mia"], "barn-b")) == set()
