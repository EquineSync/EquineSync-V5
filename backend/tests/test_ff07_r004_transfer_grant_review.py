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
from core import horse_ledger_grants as hlg  # noqa: E402
from core import leasee_grants as lg  # noqa: E402
from core import transfer_grant_review as tgr  # noqa: E402
from core.provider_lessee_reads import is_active_lessee  # noqa: E402

_quiet_audit = fd08t._quiet_audit
NEW_OWNER = {"id": "new-owner", "role": "horse_owner", "barn_id": "barn-1", "email": "n@x.test", "full_name": "Nia"}


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setenv("HLC_FEATURES", "transfer_grant_review")


def _transfer_to_new_owner(db, horse_id="h-bella"):
    horse = next(h for h in db.horses.rows if h["id"] == horse_id)
    horse.update({"owner_id": "new-owner", "primary_owner_id": "new-owner", "owner_user_ids": ["new-owner"]})
    if not any(u["id"] == "new-owner" for u in db.users.rows):
        db.users.rows.append(dict(NEW_OWNER))
    return asyncio.run(tgr.hold_prior_owner_grants(db, horse=horse, transfer_id="t-1", new_owner_id="new-owner"))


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
    _transfer_to_new_owner(db)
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
    asyncio.run(tgr.hold_prior_owner_grants(db, horse=horse, transfer_id="t-3", new_owner_id="new-owner"))
    out = fd27._client(db, NEW_OWNER).post(f"/api/horses/h-bella/held-grants/{gid}/end").json()
    assert out["grant"]["status"] == "revoked"
    assert fd27._client(db, fd27.VET).get("/api/horses/h-bella/ledger-view").status_code == 404


def test_both_acceptance_paths_hold_the_previous_owners_grants():
    src = (BACKEND / "routes" / "horse_transfers.py").read_text(encoding="utf-8")
    single = src.split("async def accept_transfer(", 1)[1].split("async def _accept_staged(", 1)[0]
    staged = src.split("async def _accept_staged(", 1)[1].split("async def _staged_transfer(", 1)[0]
    for body in (single, staged):
        assert "transfer_grant_review.hold_prior_owner_grants(" in body
