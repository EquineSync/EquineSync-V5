"""Founder decision, 28 Oct 2026: when an owner's last horse leaves a barn and
the owner does not work there, their membership of that barn ends. They are
told, the barn's member list no longer shows them, switching back into it is
refused, and the barn can invite them again. An owner with a horse still there,
or who works there, keeps it (FD-2026-10-05-48/50)."""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from test_horse_moves_fd49 import FACILITY, MGR_B, OLIVE, _client, _db, _quiet, _u, _user  # noqa: F401
from core import active_barn
from core import horse_moves as hm
from core import tack_loans as tl


def _membership(user_id, barn_id, role="horse_owner", source="invite", status="active", mid=None):
    return {"id": mid or f"m-{user_id}-{barn_id}-{role}", "user_id": user_id, "barn_id": barn_id, "account_id": barn_id,
            "account_type": "facility", "source": source, "role": role, "membership_status": status}


def _move(db, mover=OLIVE):
    mid = _client(db, mover).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    return _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve").json()


def _rows(db, user_id, barn_id):
    return [m for m in db.account_memberships.rows if m["user_id"] == user_id and m.get("barn_id") == barn_id]


def _notices(db, user_id):
    return [n for n in db.notifications.rows if n["user_id"] == user_id and n["event_type"] == "barn_membership_ended"]


def test_the_last_horse_leaving_ends_the_owners_membership_and_they_are_told():
    db = _db()
    db.account_memberships.rows.append(_membership("olive", "barn-a"))  # the accepted invite (routes/invites.py)
    done = _move(db)
    assert done["owner_account_outcome"] == "moved_with_horse"
    assert done["owner_source_memberships_ended"] == ["m-olive-barn-a-horse_owner"]
    row = _rows(db, "olive", "barn-a")[0]
    assert row["membership_status"] == "ended" and row["ended_reason"] == "last_horse_moved_away"
    assert row["ended_by_move_id"] == done["id"]
    assert _user(db, "olive")["barn_id"] == "barn-b"  # home falls to a barn they still belong to
    [notice] = _notices(db, "olive")
    assert "Alder Farm" in notice["title"] and "invite you again" in notice["summary"]
    # the old barn's member list no longer has them, and switching back is refused
    assert "olive" not in asyncio.run(tl.barn_members(db, "barn-a"))
    with pytest.raises(HTTPException) as refused:
        asyncio.run(active_barn.apply_active_barn(db, dict(_user(db, "olive")), "barn-a"))
    assert refused.value.status_code == 403


def test_an_owner_with_a_horse_still_there_keeps_the_membership():
    db = _db()
    db.horses.rows.append({"id": "h-2", "barn_id": "barn-a", "name": "Duke", "owner_id": "olive", "primary_owner_id": "olive"})
    db.account_memberships.rows.append(_membership("olive", "barn-a"))
    done = _move(db)
    assert done["owner_account_outcome"] == "stays_other_horses" and done["owner_source_memberships_ended"] == []
    assert _rows(db, "olive", "barn-a")[0]["membership_status"] == "active"
    assert _user(db, "olive")["barn_id"] == "barn-a" and not _notices(db, "olive")


def test_an_owner_who_works_at_the_old_barn_keeps_it_and_their_account_stays():
    # A trainer at the old barn who owns the horse: staff by home role.
    db = _db()
    db.users.rows.append(_u("tess", "trainer", "barn-a"))
    next(h for h in db.horses.rows if h["id"] == "h-1").update({"owner_id": "tess", "primary_owner_id": "tess"})
    done = _move(db, mover=_u("tess", "trainer", "barn-a"))
    assert done["owner_account_outcome"] == "stays_staff" and done["owner_source_memberships_ended"] == []
    assert _user(db, "tess")["barn_id"] == "barn-a" and _user(db, "tess")["role"] == "trainer"
    assert [(m["barn_id"], m["role"]) for m in db.account_memberships.rows if m["user_id"] == "tess"] == [("barn-b", "horse_owner")]
    assert not _notices(db, "tess")
    # Staff by an active membership there, with a home elsewhere: the owner membership stays too.
    db = _db()
    _user(db, "olive")["barn_id"] = "barn-c"
    db.account_memberships.rows += [_membership("olive", "barn-a"), _membership("olive", "barn-a", role="groom")]
    done = _move(db)
    assert done["owner_account_outcome"] == "account_elsewhere" and done["owner_source_memberships_ended"] == []
    assert {m["membership_status"] for m in _rows(db, "olive", "barn-a")} == {"active"}


def test_an_owner_living_elsewhere_loses_only_their_owner_membership_of_the_old_barn():
    db = _db()
    _user(db, "olive")["barn_id"] = "barn-c"
    db.account_memberships.rows += [_membership("olive", "barn-a"), _membership("olive", "barn-a", role="parent"),
                                    _membership("olive", "barn-c", source="users_mirror", mid="mirror-olive")]
    done = _move(db)
    assert done["owner_account_outcome"] == "account_elsewhere"
    assert done["owner_source_memberships_ended"] == ["m-olive-barn-a-horse_owner"]
    by_role = {m["role"]: m["membership_status"] for m in _rows(db, "olive", "barn-a")}
    assert by_role == {"horse_owner": "ended", "parent": "active"}  # a parent membership is not an owner membership
    assert next(m for m in db.account_memberships.rows if m["id"] == "mirror-olive")["membership_status"] == "active"
    assert _user(db, "olive")["barn_id"] == "barn-c"
    [told] = _notices(db, "olive")  # still a parent there: told only that the owner membership ended
    assert told["title"] == "You are no longer an owner at Alder Farm" and "still a member of Alder Farm" in told["summary"]
    assert "olive" in asyncio.run(tl.barn_members(db, "barn-a"))


def test_ending_is_safe_to_repeat_and_an_answered_move_cannot_be_replayed():
    db = _db()
    db.account_memberships.rows.append(_membership("olive", "barn-a"))
    before = dict(_user(db, "olive"))  # a retried acceptance holds the owner as they were before the move
    done = _move(db)
    row = next(r for r in db.horse_move_requests.rows if r["id"] == done["id"])
    again = asyncio.run(hm._end_owner_memberships(db, before, "barn-a", row, "2026-10-28T20:00:00+00:00"))
    assert again == [] and len(_notices(db, "olive")) == 1
    assert _rows(db, "olive", "barn-a")[0]["ended_at"] != "2026-10-28T20:00:00+00:00"  # the first ending stands
    assert _client(db, MGR_B).post(f"/api/horse-moves/{done['id']}/approve").status_code in (403, 409)
    assert len(_notices(db, "olive")) == 1 and _rows(db, "olive", "barn-a")[0]["membership_status"] == "ended"


def test_the_home_barn_mirror_row_is_never_ended_it_follows_the_account():
    # The users_mirror row is rewritten by the backfill when users.barn_id
    # changes; ending only ever touches explicit owner memberships.
    db = _db()
    db.account_memberships.rows += [_membership("olive", "barn-a"),
                                    _membership("olive", "barn-a", source="users_mirror", mid="mirror-olive")]
    row = {"id": "hmv_direct", "horse_id": "h-1"}
    ended = asyncio.run(hm._end_owner_memberships(db, dict(_user(db, "olive")), "barn-a", row, "2026-10-28T20:00:00+00:00"))
    assert ended == ["m-olive-barn-a-horse_owner"]
    assert next(m for m in db.account_memberships.rows if m["id"] == "mirror-olive")["membership_status"] == "active"


def test_a_co_owner_whose_only_horse_there_left_stops_being_a_member_too():
    db = _db()
    db.users.rows.append(_u("pat", "horse_owner", "barn-c"))
    next(h for h in db.horses.rows if h["id"] == "h-1")["secondary_owner_ids"] = ["pat"]
    db.account_memberships.rows += [_membership("olive", "barn-a"), _membership("pat", "barn-a")]
    done = _move(db)
    assert done["owner_account_outcome"] == "moved_with_horse"
    assert done["owner_account_outcomes"] == {"olive": "moved_with_horse", "pat": "account_elsewhere"}
    assert sorted(done["owner_source_memberships_ended"]) == ["m-olive-barn-a-horse_owner", "m-pat-barn-a-horse_owner"]
    assert "pat" not in asyncio.run(tl.barn_members(db, "barn-a")) and len(_notices(db, "pat")) == 1
    # a co-owner with another horse at the old barn keeps theirs
    db = _db()
    db.users.rows.append(_u("pat", "horse_owner", "barn-c"))
    next(h for h in db.horses.rows if h["id"] == "h-1")["secondary_owner_ids"] = ["pat"]
    db.horses.rows.append({"id": "h-3", "barn_id": "barn-a", "name": "Rex", "owner_user_ids": ["pat"]})  # linked by owner_user_ids only
    db.account_memberships.rows.append(_membership("pat", "barn-a"))
    done = _move(db)
    assert done["owner_account_outcomes"]["pat"] == "account_elsewhere" and done["owner_source_memberships_ended"] == []
    assert _rows(db, "pat", "barn-a")[0]["membership_status"] == "active" and not _notices(db, "pat")


def test_an_owner_already_at_the_new_barn_loses_the_old_barns_owner_membership():
    db = _db()
    _user(db, "olive")["barn_id"] = "barn-b"
    db.account_memberships.rows.append(_membership("olive", "barn-a"))
    done = _move(db)
    assert done["owner_account_outcome"] == "already_at_destination"
    assert done["owner_source_memberships_ended"] == ["m-olive-barn-a-horse_owner"] and len(_notices(db, "olive")) == 1


def test_staff_by_membership_at_their_home_barn_keeps_their_account_there():
    db = _db()
    db.account_memberships.rows += [_membership("olive", "barn-a"), _membership("olive", "barn-a", role="working_student")]
    done = _move(db)
    assert done["owner_account_outcome"] == "stays_staff" and done["owner_source_memberships_ended"] == []
    assert _user(db, "olive")["barn_id"] == "barn-a"
    assert {(m["barn_id"], m["role"], m["membership_status"]) for m in db.account_memberships.rows if m["user_id"] == "olive"} == {
        ("barn-a", "horse_owner", "active"), ("barn-a", "working_student", "active"), ("barn-b", "horse_owner", "active")}


def test_a_row_whose_barn_was_corrected_belongs_to_that_barn_not_its_old_account_id():
    # F-30-10: barn_id corrected, account_id still naming the old barn.
    db = _db()
    _user(db, "olive")["barn_id"] = "barn-c"
    corrected = {**_membership("olive", "barn-c", mid="corrected"), "account_id": "barn-a"}
    db.account_memberships.rows += [corrected, {**_membership("olive", "barn-a", mid="legacy"), "barn_id": None}]
    done = _move(db)
    assert done["owner_source_memberships_ended"] == ["legacy"]
    assert next(m for m in db.account_memberships.rows if m["id"] == "corrected")["membership_status"] == "active"


def test_a_row_with_an_empty_barn_id_ends_by_its_account_id():
    db = _db()
    _user(db, "olive")["barn_id"] = "barn-c"
    db.account_memberships.rows.append({**_membership("olive", "barn-a", mid="blank"), "barn_id": ""})
    assert _move(db)["owner_source_memberships_ended"] == ["blank"]
    assert next(m for m in db.account_memberships.rows if m["id"] == "blank")["membership_status"] == "ended"


def test_a_rider_row_with_an_empty_barn_id_still_reads_as_a_member_there():
    db = _db()
    db.account_memberships.rows += [_membership("olive", "barn-a", source="users_mirror", mid="mirror-olive"),
                                    {**_membership("olive", "barn-a", role="rider"), "barn_id": ""}]
    _move(db)
    [told] = _notices(db, "olive")
    assert "still a member of Alder Farm" in told["summary"]


def test_a_co_owner_living_at_the_old_barn_follows_unless_they_ride_there():
    db = _db()
    db.users.rows += [_u("pat", "horse_owner", "barn-a"), _u("rae", "rider", "barn-a")]
    next(h for h in db.horses.rows if h["id"] == "h-1")["secondary_owner_ids"] = ["pat", "rae"]
    db.account_memberships.rows += [_membership("rae", "barn-a")]
    done = _move(db)
    assert done["owner_account_outcomes"] == {"olive": "moved_with_horse", "pat": "moved_with_horse", "rae": "stays_other_role"}
    assert _user(db, "pat")["barn_id"] == "barn-b"
    # the rider keeps their home and gains an owner membership at the new barn; the old owner row ends
    assert _user(db, "rae")["barn_id"] == "barn-a" and _user(db, "rae")["role"] == "rider"
    rows = {(m["barn_id"], m["membership_status"]) for m in db.account_memberships.rows if m["user_id"] == "rae"}
    assert rows == {("barn-a", "ended"), ("barn-b", "active")}
    [told] = _notices(db, "rae")  # told only what ended: never "no longer a member"
    assert told["title"] == "You are no longer an owner at Alder Farm" and "still a member of Alder Farm" in told["summary"]
    # with no owner row to end, a rider who stays there hears nothing
    db = _db()
    db.users.rows.append(_u("rae", "rider", "barn-a"))
    next(h for h in db.horses.rows if h["id"] == "h-1")["secondary_owner_ids"] = ["rae"]
    done = _move(db)
    assert done["owner_account_outcomes"]["rae"] == "stays_other_role" and not _notices(db, "rae")
    assert "rae" in asyncio.run(tl.barn_members(db, "barn-a"))


def test_a_notice_that_cannot_be_stored_does_not_fail_the_move(monkeypatch):
    async def broken(*_a, **_k):
        raise RuntimeError("notifications down")
    monkeypatch.setattr(hm, "_notify_left_barn", broken)
    db = _db()
    db.account_memberships.rows.append(_membership("olive", "barn-a"))
    done = _move(db)
    assert done["status"] == "completed" and done["owner_source_memberships_ended"] == ["m-olive-barn-a-horse_owner"]


def test_an_invite_accepted_again_reactivates_the_ended_row():
    from core.account_memberships import upsert_invite_membership
    db = _db()
    db.account_memberships.rows.append(_membership("olive", "barn-a"))
    _move(db)
    asyncio.run(upsert_invite_membership(db, dict(_user(db, "olive")), invite={"role": "horse_owner", "id": "inv-2"}, barn_id="barn-a"))
    assert [m["membership_status"] for m in _rows(db, "olive", "barn-a")] == ["active"]  # the same row, not a second one


def test_an_owner_who_moves_with_the_horse_is_told_even_while_still_a_rider_there():
    # Home at the old barn by the mirror row only (joined by request), plus a rider invite there.
    db = _db()
    db.account_memberships.rows += [_membership("olive", "barn-a", source="users_mirror", mid="mirror-olive"),
                                    _membership("olive", "barn-a", role="rider")]
    done = _move(db)
    assert done["owner_account_outcome"] == "moved_with_horse" and done["owner_source_memberships_ended"] == []
    [told] = _notices(db, "olive")
    assert told["title"] == "You are no longer an owner at Alder Farm" and "still a member of Alder Farm" in told["summary"]
