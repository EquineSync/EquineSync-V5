"""FF-07-R004 gap 3: grants issued under a horse's previous owner wait for the new owner.

With HLC_FEATURES=transfer_grant_review, accepting a transfer (single-step or staged) holds every
active or pending grant on the horse as held_for_new_owner_review: a held grant gives nothing, the
new owner and each grantee are told, and the new owner keeps (restored as it was) or ends each one.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_horse_ledger_grants as fd27  # noqa: E402
import test_leasee_grants as fd08t  # noqa: E402
import test_ff07_r008_notices as r008  # noqa: E402
from core import hlc_notices  # noqa: E402
from core import minor_communication as mc  # noqa: E402
from core import horse_ledger_grants as hlg  # noqa: E402
from core import leasee_grants as lg  # noqa: E402
from core import transfer_grant_review as tgr  # noqa: E402
from core.provider_lessee_reads import is_active_lessee  # noqa: E402

_quiet_audit = fd08t._quiet_audit
NEW_OWNER = {"id": "new-owner", "role": "horse_owner", "barn_id": "barn-1", "email": "n@x.test", "full_name": "Nia"}


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setenv("HLC_FEATURES", "transfer_grant_review")


def _transfer_to_new_owner(db, horse_id="h-bella", transfer_id="t-1"):
    db.horse_transfer_requests.rows.append({"id": transfer_id, "to_owner_user_id": "new-owner", "status": "accepted"})
    horse = next(h for h in db.horses.rows if h["id"] == horse_id)
    horse.update({"owner_id": "new-owner", "primary_owner_id": "new-owner", "owner_user_ids": ["new-owner"]})
    if not any(u["id"] == "new-owner" for u in db.users.rows):
        db.users.rows.append(dict(NEW_OWNER))
    return asyncio.run(tgr.hold_prior_owner_grants(db, horse=horse, transfer_id=transfer_id, new_owner_id="new-owner"))


def test_a_lease_given_by_the_previous_owner_is_held_and_gives_nothing():
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    assert asyncio.run(lg.leased_horse_ids(db, fd08t.LESSEE)) == ["h-bella"]
    assert _transfer_to_new_owner(db) == 1
    row = fd08t._grant_row(db, gid)
    assert (row["status"], row["held_from_status"], row["held_by_transfer_id"]) == ("held_for_new_owner_review", "active", "t-1")
    assert row["history"][-1]["event"] == "held_for_new_owner_review"
    assert asyncio.run(lg.leased_horse_ids(db, fd08t.LESSEE)) == []
    assert asyncio.run(is_active_lessee(db, fd08t.LESSEE, fd08t._horse(db))) is False
    told = {(n["user_id"], n["event_type"]) for n in db.notifications.rows}
    assert ("new-owner", "horse_access.review_needed") in told and ("lessee-1", "horse_access.held_for_new_owner") in told


def test_keeping_a_held_lease_restores_it_and_ending_it_revokes_it():
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    _transfer_to_new_owner(db)
    kept = asyncio.run(tgr.confirm(db, row=fd08t._grant_row(db, gid), actor=NEW_OWNER))
    assert kept["status"] == "active" and kept.get("held_from_status") is None
    assert asyncio.run(lg.leased_horse_ids(db, fd08t.LESSEE)) == ["h-bella"]
    # Held again by a second transfer, then ended.
    _transfer_to_new_owner(db, transfer_id="t-1b")
    ended = asyncio.run(tgr.end(db, row=fd08t._grant_row(db, gid), actor=NEW_OWNER))
    assert ended["status"] == "revoked" and ended["revoke_reason"] == tgr.END_REASON
    assert "lessee-1" not in (fd08t._horse(db).get("lessee_user_ids") or [])


def test_switched_off_nothing_is_held(monkeypatch):
    monkeypatch.setenv("HLC_FEATURES", "")
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    assert _transfer_to_new_owner(db) == 0
    assert fd08t._grant_row(db, gid)["status"] == "active"


def test_a_second_hold_changes_nothing():
    db = fd08t._db()
    fd08t._grant(db, fd08t.OWNER, user_id="lessee-1")
    assert _transfer_to_new_owner(db) == 1
    assert _transfer_to_new_owner(db) == 0


def test_ledger_grants_are_held_and_the_new_owner_reviews_them_through_the_routes():
    db = fd27._db()
    gid = fd27._grant(db, fd27.OWNER, category="provider", user_id="vet-1").json()["grant"]["id"]
    vet = fd27._client(db, fd27.VET)
    assert vet.get("/api/horses/h-bella/ledger-view").status_code == 200
    db.users.rows.append(dict(NEW_OWNER))
    horse = fd27._horse(db)
    horse.update({"owner_id": "new-owner", "primary_owner_id": "new-owner", "owner_user_ids": ["new-owner"]})
    db.horse_transfer_requests.rows.append({"id": "t-2", "to_owner_user_id": "new-owner", "status": "accepted"})
    assert asyncio.run(tgr.hold_prior_owner_grants(db, horse=horse, transfer_id="t-2", new_owner_id="new-owner")) == 1
    assert vet.get("/api/horses/h-bella/ledger-view").status_code == 404  # held gives nothing
    owner = fd27._client(db, NEW_OWNER)
    assert fd27._client(db, fd27.OWNER).get("/api/horses/h-bella/held-grants").status_code == 403  # the old owner
    listed = owner.get("/api/horses/h-bella/held-grants").json()
    assert [i["id"] for i in listed["items"]] == [gid] and listed["items"][0]["held_from_status"] == "active"
    assert owner.post(f"/api/horses/h-bella/held-grants/{gid}/keep").json()["grant"]["status"] == "active"
    assert vet.get("/api/horses/h-bella/ledger-view").status_code == 200
    assert owner.post(f"/api/horses/h-bella/held-grants/{gid}/keep").status_code == 404  # no longer held


def test_ending_a_held_ledger_grant_through_the_route():
    db = fd27._db()
    gid = fd27._grant(db, fd27.OWNER, category="provider", user_id="vet-1").json()["grant"]["id"]
    db.users.rows.append(dict(NEW_OWNER))
    horse = fd27._horse(db)
    horse.update({"owner_id": "new-owner", "primary_owner_id": "new-owner", "owner_user_ids": ["new-owner"]})
    db.horse_transfer_requests.rows.append({"id": "t-3", "to_owner_user_id": "new-owner", "status": "accepted"})
    asyncio.run(tgr.hold_prior_owner_grants(db, horse=horse, transfer_id="t-3", new_owner_id="new-owner"))
    out = fd27._client(db, NEW_OWNER).post(f"/api/horses/h-bella/held-grants/{gid}/end").json()
    assert out["grant"]["status"] == "revoked"
    assert fd27._client(db, fd27.VET).get("/api/horses/h-bella/ledger-view").status_code == 404


def test_both_acceptance_paths_hold_and_a_retry_finishes_the_hold():
    src = (BACKEND / "routes" / "horse_transfers.py").read_text(encoding="utf-8")
    single = src.split("async def accept_transfer(", 1)[1].split("async def _finish_grant_hold(", 1)[0]
    staged = src.split("async def _accept_staged(", 1)[1].split("async def _staged_transfer(", 1)[0]
    for body in (single, staged):
        assert "transfer_grant_review.hold_prior_owner_grants(" in body and "issued_before=" in body
        assert "await _finish_grant_hold(transfer, user)" in body
    # The single-step hold comes after the equipment move and the audit row (in _acceptance_effects since #1560).
    assert single.index("hold_prior_owner_grants(") > single.index("await _acceptance_effects(")
    helper = src.split("async def _acceptance_effects(", 1)[1].split("async def _finish_acceptance_effects(", 1)[0]
    assert 'action="horse_transfer.accepted"' in helper
    # The staged retry with the same request finishes the hold before returning.
    early = staged.split("accepted.get(\"request_id\") == request_id:", 1)[1].split("return await _view(user, transfer)", 1)[0]
    assert "await _finish_grant_hold(transfer, user)" in early



def test_the_new_owners_own_grant_and_grants_issued_after_acceptance_are_not_held():
    db = fd08t._db()
    db.users.rows.append(dict(NEW_OWNER))
    mine = fd08t._grant(db, fd08t.OWNER, user_id="new-owner")
    assert mine.status_code == 200, mine.text
    mine = mine.json()
    theirs = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    horse = fd08t._horse(db)
    held = asyncio.run(tgr.hold_prior_owner_grants(db, horse=horse, transfer_id="t-9", new_owner_id="new-owner",
                                                    issued_before="2000-01-01T00:00:00+00:00"))
    assert held == 0  # every grant here was issued after that acceptance time
    assert fd08t._grant_row(db, theirs)["status"] == "active"
    assert asyncio.run(tgr.hold_prior_owner_grants(db, horse=horse, transfer_id="t-9", new_owner_id="new-owner")) == 1
    assert fd08t._grant_row(db, mine["grant"]["id"])["status"] == "active"  # their own grant is not held
    assert fd08t._grant_row(db, theirs)["status"] == "held_for_new_owner_review"


def test_reconcile_keeps_a_held_lessee_and_keep_restores_the_list_entry():
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    _transfer_to_new_owner(db)
    # Reconcile's repair finds a held lease still supports its id and leaves it.
    assert asyncio.run(lg.repair_lessee_entry(db, "h-bella", "lessee-1")) is False
    assert "lessee-1" in fd08t._horse(db)["lessee_user_ids"]
    fd08t._horse(db)["lessee_user_ids"] = []  # removed some other way meanwhile
    asyncio.run(tgr.confirm(db, row=fd08t._grant_row(db, gid), actor=NEW_OWNER))
    assert "lessee-1" in fd08t._horse(db)["lessee_user_ids"]
    assert asyncio.run(lg.leased_horse_ids(db, fd08t.LESSEE)) == ["h-bella"]


def test_keeping_a_lease_that_ended_during_the_hold_records_it_expired():
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1", ends_at="2030-01-01T00:00:00+00:00").json()["grant"]["id"]
    _transfer_to_new_owner(db)
    fd08t._grant_row(db, gid)["ends_at"] = "2020-01-01T00:00:00+00:00"
    kept = asyncio.run(tgr.confirm(db, row=fd08t._grant_row(db, gid), actor=NEW_OWNER))
    assert kept["status"] == "expired"
    assert not [n for n in db.notifications.rows if n["event_type"] == "horse_access.kept_by_new_owner"]


def test_a_grant_whose_grantee_account_ended_cannot_be_kept():
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    _transfer_to_new_owner(db)
    next(u for u in db.users.rows if u["id"] == "lessee-1")["account_status"] = "deleted"
    with pytest.raises(tgr.ReviewRefused):
        asyncio.run(tgr.confirm(db, row=fd08t._grant_row(db, gid), actor=NEW_OWNER))
    assert fd08t._grant_row(db, gid)["status"] == "held_for_new_owner_review"


def test_only_the_transfers_new_owner_reviews_even_if_a_legacy_field_still_names_the_old_owner():
    db = fd27._db()
    gid = fd27._grant(db, fd27.OWNER, category="provider", user_id="vet-1").json()["grant"]["id"]
    db.users.rows.append(dict(NEW_OWNER))
    horse = fd27._horse(db)
    # A single-step transfer leaves owner_user_ids alone: the old owner is still named there.
    horse.update({"owner_id": "new-owner", "primary_owner_id": "new-owner", "owner_user_ids": ["owner-1"]})
    db.horse_transfer_requests.rows.append({"id": "t-5", "to_owner_user_id": "new-owner", "status": "accepted"})
    asyncio.run(tgr.hold_prior_owner_grants(db, horse=horse, transfer_id="t-5", new_owner_id="new-owner"))
    old = fd27._client(db, fd27.OWNER)
    assert old.get("/api/horses/h-bella/held-grants").json()["items"] == []
    assert old.post(f"/api/horses/h-bella/held-grants/{gid}/keep").status_code == 404
    assert fd27._client(db, fd27.MANAGER).get("/api/horses/h-bella/held-grants").status_code == 403
    assert [i["id"] for i in fd27._client(db, NEW_OWNER).get("/api/horses/h-bella/held-grants").json()["items"]] == [gid]


def test_a_held_pending_lease_is_not_activated_by_signup_and_keeping_it_activates_it_once_they_exist():
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, email="new.lessee@x.test").json()["grant"]["id"]
    _transfer_to_new_owner(db)
    newbie = {"id": "newbie", "role": "horse_owner", "barn_id": "barn-1", "email": "new.lessee@x.test"}
    db.users.rows.append(dict(newbie))
    assert asyncio.run(lg.activate_pending_grants(db, newbie)) == 0  # held: signup does not activate it
    assert fd08t._grant_row(db, gid)["status"] == "held_for_new_owner_review"
    asyncio.run(tgr.confirm(db, row=fd08t._grant_row(db, gid), actor=NEW_OWNER))
    row = fd08t._grant_row(db, gid)
    assert (row["status"], row["grantee_user_id"]) == ("active", "newbie")


def test_a_replayed_accept_never_undoes_a_kept_grant():
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    _transfer_to_new_owner(db, transfer_id="t-r")
    asyncio.run(tgr.confirm(db, row=fd08t._grant_row(db, gid), actor=NEW_OWNER))
    # The same transfer's hold runs again (a replayed accept): the kept grant stays kept.
    assert asyncio.run(tgr.hold_prior_owner_grants(db, horse=fd08t._horse(db), transfer_id="t-r",
                                                    new_owner_id="new-owner")) == 0
    assert fd08t._grant_row(db, gid)["status"] == "active"


def test_keeping_a_lapsed_grant_takes_it_off_the_list():
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1", ends_at="2030-01-01T00:00:00+00:00").json()["grant"]["id"]
    _transfer_to_new_owner(db)
    fd08t._grant_row(db, gid)["ends_at"] = "2020-01-01T00:00:00+00:00"
    asyncio.run(tgr.confirm(db, row=fd08t._grant_row(db, gid), actor=NEW_OWNER))
    assert "lessee-1" not in (fd08t._horse(db).get("lessee_user_ids") or [])


def test_a_grant_still_held_when_the_horse_moves_on_passes_to_the_next_new_owner():
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    _transfer_to_new_owner(db, transfer_id="t-ab")
    db.horse_transfer_requests.rows.append({"id": "t-bc", "to_owner_user_id": "owner-c", "status": "accepted"})
    passed = asyncio.run(tgr.hold_prior_owner_grants(db, horse=fd08t._horse(db), transfer_id="t-bc", new_owner_id="owner-c"))
    row = fd08t._grant_row(db, gid)
    assert passed == 1 and (row["status"], row["held_by_transfer_id"]) == ("held_for_new_owner_review", "t-bc")
    assert ("owner-c", "horse_access.review_needed") in {(n["user_id"], n["event_type"]) for n in db.notifications.rows}


def test_a_retry_finishes_the_hold_only_while_its_transfer_is_the_horses_latest():
    src = (BACKEND / "routes" / "horse_transfers.py").read_text(encoding="utf-8")
    finish = src.split("async def _finish_grant_hold(", 1)[1].split("async def _accept_staged(", 1)[0]
    assert 'horse.get("ownership_transfer_last_id") == transfer["id"]' in finish


def test_a_keep_that_lost_a_race_takes_back_its_list_entry():
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    _transfer_to_new_owner(db)
    stale = dict(fd08t._grant_row(db, gid))
    fd08t._horse(db)["lessee_user_ids"] = []
    fd08t._grant_row(db, gid)["status"] = "revoked"  # ended by someone else after the route read it
    from types import SimpleNamespace
    grants = db.horse_access_grants
    real_update = grants.update_one

    async def as_mongo(query, update, upsert=False):  # Mongo matches nothing here; the fake would raise
        if query.get("status") == "held_for_new_owner_review":
            return SimpleNamespace(matched_count=0)
        return await real_update(query, update, upsert)
    grants.update_one = as_mongo
    assert asyncio.run(tgr.confirm(db, row=stale, actor=NEW_OWNER)) is None
    assert "lessee-1" not in (fd08t._horse(db).get("lessee_user_ids") or [])


def test_a_held_grant_to_the_next_owner_passes_to_them_too():
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    _transfer_to_new_owner(db, transfer_id="t-x")
    db.horse_transfer_requests.rows.append({"id": "t-y", "to_owner_user_id": "lessee-1", "status": "accepted"})
    assert asyncio.run(tgr.hold_prior_owner_grants(db, horse=fd08t._horse(db), transfer_id="t-y", new_owner_id="lessee-1")) == 1
    assert fd08t._grant_row(db, gid)["held_by_transfer_id"] == "t-y"


# FF-07-R008: the paused, kept and ended notices follow the minor rules.
def _minor_grantee(monkeypatch, db, uid, rule, guardian, **link_changes):
    db.users.rows.append({"id": uid, "role": "rider", "barn_id": "barn-1", "email": f"{uid}@x.test"})
    r008._rules(monkeypatch, db, {uid: {"rule": rule, "guardian_user_ids": [guardian]}}, **link_changes)
    return fd08t._grant(db, fd08t.OWNER, user_id=uid).json()["grant"]["id"]


def _access_notices(db):
    return [n for n in db.notifications.rows if n["event_type"].startswith("horse_access.")]


def test_an_under_13_grantee_is_never_told_and_their_standing_guardian_is_told_instead(monkeypatch):
    db = fd08t._db()
    gid = _minor_grantee(monkeypatch, db, "kid-1", mc.RULE_GUARDIAN_ONLY, "dad-1")
    assert _transfer_to_new_owner(db) == 1
    asyncio.run(tgr.confirm(db, row=fd08t._grant_row(db, gid), actor=NEW_OWNER))
    _transfer_to_new_owner(db, transfer_id="t-1b")
    asyncio.run(tgr.end(db, row=fd08t._grant_row(db, gid), actor=NEW_OWNER))
    notes = _access_notices(db)
    assert not [n for n in notes if n["user_id"] == "kid-1"]
    to_dad = [n for n in notes if n["user_id"] == "dad-1"]
    assert sorted(n["event_type"] for n in to_dad) == ["horse_access.ended_by_new_owner", "horse_access.held_for_new_owner",
                                                       "horse_access.held_for_new_owner", "horse_access.kept_by_new_owner"]
    assert all((n["title"], n["summary"]) == (hlc_notices.GUARDIAN_TITLE, hlc_notices.GUARDIAN_SUMMARY) for n in to_dad)
    assert ("new-owner", "horse_access.review_needed") in {(n["user_id"], n["event_type"]) for n in notes}


def test_a_guardian_whose_link_does_not_stand_is_told_nothing_and_the_hold_still_happens(monkeypatch):
    db = fd08t._db()
    gid = _minor_grantee(monkeypatch, db, "kid-1", mc.RULE_GUARDIAN_ONLY, "dad-1", disputed=True)
    assert _transfer_to_new_owner(db) == 1
    assert fd08t._grant_row(db, gid)["status"] == "held_for_new_owner_review"
    assert {n["user_id"] for n in _access_notices(db)} == {"new-owner"}


def test_a_13_to_17_grantee_is_told_and_their_guardian_copied(monkeypatch):
    db = fd08t._db()
    _minor_grantee(monkeypatch, db, "teen-1", mc.RULE_GUARDIAN_COPY, "mom-1")
    _transfer_to_new_owner(db)
    held = {n["user_id"]: n for n in _access_notices(db) if n["event_type"] == "horse_access.held_for_new_owner"}
    assert sorted(held) == ["mom-1", "teen-1"]
    assert held["teen-1"]["title"].startswith("Access to") and held["mom-1"]["title"] == hlc_notices.GUARDIAN_TITLE


def test_a_notice_failure_never_undoes_a_keep(monkeypatch):
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    _transfer_to_new_owner(db)

    async def down(*_a, **_k):
        raise RuntimeError("routing down")
    monkeypatch.setattr(hlc_notices, "routed", down)
    kept = asyncio.run(tgr.confirm(db, row=fd08t._grant_row(db, gid), actor=NEW_OWNER))
    assert kept["status"] == "active"
    _transfer_to_new_owner(db, transfer_id="t-1b")  # the hold's own notices fail too; the hold stands
    assert fd08t._grant_row(db, gid)["status"] == "held_for_new_owner_review"
    ended = asyncio.run(tgr.end(db, row=fd08t._grant_row(db, gid), actor=NEW_OWNER))
    assert ended["status"] == "revoked"


def test_a_new_owner_who_is_the_minor_grantees_guardian_is_not_told_of_their_own_decision(monkeypatch):
    db = fd08t._db()
    gid = _minor_grantee(monkeypatch, db, "kid-1", mc.RULE_GUARDIAN_ONLY, "new-owner")
    _transfer_to_new_owner(db)
    asyncio.run(tgr.confirm(db, row=fd08t._grant_row(db, gid), actor=NEW_OWNER))
    events = {n["event_type"] for n in _access_notices(db)}
    assert "horse_access.held_for_new_owner" in events          # told as the guardian when it was paused
    assert "horse_access.kept_by_new_owner" not in events       # not of the keep they made themselves
