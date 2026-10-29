"""Founder B7 (28 Oct): a client's own tack "moves with the client", and after a move the old barn never reads it.

The barn sees client tack kept there only while the owner is a current member (core/owner_tack.kept_here,
through tack_loans.barn_members). An owner's membership of the old barn ends when their last horse leaves it
and they do not work there (HLC #733, core/horse_moves). This pins the two together through the real move
path, so owner_tack's staging switch can rely on it: if the move rule ever stops ending that membership, this
test fails before the old barn can read a moved owner's tack."""
from __future__ import annotations

import asyncio

from test_horse_moves_fd49 import MGR_A, _db, _quiet, _user  # noqa: F401 (_quiet: the harness fixture that patches the fake store)
from test_horse_moves_owner_leaves_barn import _membership, _move
from core import owner_tack as ot


def _keep_at_a(db):
    db.owner_tack_items.rows.append({"id": "otk-olive", "owner_user_id": "olive", "owner_name": "Olive", "name": "Jump saddle",
                                     "category": "saddle", "condition": "good", "notes": "Private", "kept_at_barn_id": "barn-a",
                                     "version": 1, "create_request_id": "seed-otk-olive"})


def _kept_here(db):
    return [r["id"] for r in asyncio.run(ot.kept_here(db, dict(MGR_A)))]


def test_after_the_last_horse_leaves_the_old_barn_never_reads_the_owners_tack():
    db = _db()
    db.account_memberships.rows.append(_membership("olive", "barn-a"))  # the accepted invite
    _keep_at_a(db)
    assert _kept_here(db) == ["otk-olive"]  # while she belongs there, the barn sees what she keeps there
    done = _move(db)
    assert done["owner_source_memberships_ended"] == ["m-olive-barn-a-horse_owner"]
    assert _kept_here(db) == []  # the item still says barn-a; the old barn reads nothing
    assert db.owner_tack_items.rows[0]["kept_at_barn_id"] == "barn-a" and db.owner_tack_items.rows[0]["owner_user_id"] == "olive"


def test_an_invite_member_living_elsewhere_is_not_read_by_the_old_barn_after_the_move():
    # The case the B7 review found: home elsewhere, an invite membership of the old barn that used to survive a move.
    db = _db()
    _user(db, "olive")["barn_id"] = "barn-c"
    db.account_memberships.rows.append(_membership("olive", "barn-a"))
    _keep_at_a(db)
    assert _kept_here(db) == ["otk-olive"]
    _move(db)
    assert _kept_here(db) == []


def test_an_owner_with_a_horse_still_there_is_still_seen():
    db = _db()
    db.horses.rows.append({"id": "h-2", "barn_id": "barn-a", "name": "Duke", "owner_id": "olive", "primary_owner_id": "olive"})
    db.account_memberships.rows.append(_membership("olive", "barn-a"))
    _keep_at_a(db)
    done = _move(db)
    assert done["owner_account_outcome"] == "stays_other_horses" and done["owner_source_memberships_ended"] == []
    assert [m["membership_status"] for m in db.account_memberships.rows
            if m["user_id"] == "olive" and m.get("barn_id") == "barn-a"] == ["active"]
    assert _kept_here(db) == ["otk-olive"]  # she still belongs there (FD-48), so the barn still sees it
