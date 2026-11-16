"""FF-07-R001 (C27, lead 2 Nov 2026): what a reader who does not act sees.

A paying-account link, a guardian or a minor owner reads a horse's access as its owner side but does not act. On
the access list (/ledger-access) they see what access exists and its state, never who holds it; on the
relationships read they see current owners and custodians by name and kind, with no account or record ids.
Whoever acts as the owner, and the grantor roles of the horse's barn, see the people.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_ff07_r001_owner_authority as r001  # noqa: E402
import test_ff07_r001_relationships as relt  # noqa: E402
import test_horse_ledger_grants as fd27  # noqa: E402
import test_leasee_grants as fd08t  # noqa: E402
from core import horse_ledger_grants as hlg  # noqa: E402
from core import horse_relationships as rel  # noqa: E402

_quiet_audit = fd08t._quiet_audit
ACCESS = "/api/horses/h-bella/ledger-access"
PEOPLE_KEYS = {"grantee", "grantee_email", "grantee_user_id", "granted_by_user_id", "history", "revoke_reason",
               "note", "purpose", "revoked_by_user_id"}


def _guardian_elsewhere(db):
    r001._minor_owned(db, authority_scopes=["COMMUNICATION"])
    elsewhere = {**r001.DAD, "role": "barn_manager", "barn_id": "barn-9"}
    next(u for u in db.users.rows if u["id"] == "dad-1").update(elsewhere)
    return elsewhere


def _payer(db):
    r001._record_owned(db)
    db.users.rows.append({"id": "payer-1", "role": "horse_owner", "barn_id": "barn-7", "email": "p@x.test"})
    next(r for r in db.owners.rows if r["id"] == "rec-1")["account_user_id"] = "payer-1"
    return {"id": "payer-1", "role": "horse_owner", "barn_id": "barn-7"}


def test_the_access_list_shows_a_reader_who_does_not_act_the_access_but_not_who_holds_it():
    for make in (_guardian_elsewhere, _payer):
        db = relt._world()
        reader = make(db)
        grantor = fd27.MANAGER
        fd27._grant(db, grantor, category="provider", user_id="vet-1")
        db.custodian_removal_requests.rows.append({
            "id": "cr-1", "horse_id": "h-bella", "status": "approved", "target_user_id": "trainer-2",
            "target_role": "trainer", "reason": "Moving on", "successor_user_id": "mgr-1",
            "effective_at": "2026-07-01T00:00:00+00:00"})
        body = fd27._client(db, reader).get(ACCESS).json()
        assert body["people_shown"] is False and body["owner_controls"] is False
        (item,) = body["items"]
        assert item["category"] == "provider" and item["status"] == "active" and item["grantee_withheld"] is True
        assert not PEOPLE_KEYS & set(item), make.__name__
        assert "active_viewer_user_ids" not in body and body["removed_custodian_user_ids"] == []
        (removal,) = body["custodian_removals"]
        assert set(removal) <= {"id", "horse_id", "status", "target_role", "created_at", "effective_at"}
        full = fd27._client(db, grantor).get(ACCESS).json()                  # a grantor role here sees the people
        assert full["people_shown"] is True and full["items"][0]["grantee"]["full_name"] == "Vic"


def test_the_owner_who_acts_sees_the_people():
    db = relt._world()
    fd27._grant(db, fd27.OWNER, category="provider", user_id="vet-1")
    body = fd27._client(db, fd27.OWNER).get(ACCESS).json()
    # by name: the list carries no account ids (the lead, 11 Nov 2026)
    assert body["people_shown"] is True and body["items"][0]["grantee"]["full_name"] == "Vic"
    assert "grantee_user_id" not in body["items"][0]


def test_relationships_give_a_reader_who_does_not_act_the_kind_of_record_only():
    db = relt._world()
    reader = _payer(db)
    items = relt._read(db, reader).json()["items"]
    assert items and all(":" not in i["source_record"] for i in items)
    assert {i["source_record"] for i in items} <= {"owner_record", "barn", "horse"}
    full = relt._read(db, r001.REC_PERSON).json()["items"]
    assert "owner_record:rec-1" in {i["source_record"] for i in full}


# --- each past-owner rule on its own -------------------------------------------------------------------------------

def test_the_limited_view_drops_past_entries_by_itself():
    # A past custodian is not a past owner, so only the limited view's own filter keeps it from this reader.
    db = relt._world()
    reader = _guardian_elsewhere(db)
    db.custodian_removal_requests.rows.append({"id": "cr-1", "horse_id": "h-bella", "status": "approved",
                                               "target_user_id": "trainer-2", "target_role": "trainer",
                                               "effective_at": "2026-07-01T00:00:00+00:00"})
    items = relt._read(db, reader).json()["items"]
    assert not [i for i in items if i["status"] == "historical"]


def test_past_owners_are_never_gathered_for_a_reader_who_does_not_act(monkeypatch):
    # With the limited view's filter taken away, past owners still do not appear: they are not gathered at all.
    monkeypatch.setattr(rel, "_limited_view", lambda entries: [rel._limited(e) for e in entries])
    db = relt._world()
    reader = _guardian_elsewhere(db)
    relt._accepted_transfer(db)
    items = relt._read(db, reader).json()["items"]
    assert not [i for i in items if i["type"] == "owner" and i["status"] == "historical"]


# --- review of 5549fec9 ----------------------------------------------------------------------------------------------

def test_the_lease_list_shows_a_reader_who_does_not_act_each_lease_but_not_who_holds_it():
    db = fd08t._db()
    r001._minor_owned(db)                                     # the minor owner reads; the manager grants
    made = fd08t._grant(db, fd08t.MANAGER, user_id="lessee-1")
    assert made.status_code == 200, made.text
    body = fd08t._client(db, r001.KID).get("/api/horses/h-bella/leasee-grants").json()
    assert body["people_shown"] is False and body["active_lessee_user_ids"] == []
    (item,) = body["items"]
    assert item["status"] == "active" and item["grantee_withheld"] is True
    assert set(item) <= {"id", "horse_id", "grant_type", "status", "starts_at", "ends_at", "created_at",
                         "grantee_withheld"}
    full = fd08t._client(db, fd08t.MANAGER).get("/api/horses/h-bella/leasee-grants").json()
    assert full["people_shown"] is True and full["items"][0]["grantee_user_id"] == "lessee-1"


def test_the_access_list_gives_a_reader_who_does_not_act_no_listing_author_or_removed_ids():
    db = relt._world()
    reader = _payer(db)
    horse = next(h for h in db.horses.rows if h["id"] == "h-bella")
    horse["listing"] = {"state": "for_sale", "set_by_user_id": "mgr-1", "set_by_role": "barn_manager",
                               "set_at": "2026-10-01T00:00:00+00:00"}
    horse["removed_custodian_user_ids"] = ["trainer-2"]
    body = fd27._client(db, reader).get(ACCESS).json()
    assert body["listing"]["state"] == "for_sale" and set(body["listing"]) <= {"state", "set_at"}
    assert body["removed_custodian_user_ids"] == []
    # The move gap (the lead, 15 Nov 2026): a full reader who does not act as the owner is told who is fenced only
    # by a removal written here; with none behind it, the fence reads as removed elsewhere, a count and no name.
    full = fd27._client(db, fd27.MANAGER).get(ACCESS).json()
    assert full["removed_custodian_user_ids"] == [] and full["removed_elsewhere"] == {"count": 1, "dates": []}
    db[hlg.REMOVAL_COLLECTION].rows.append({"id": "cr-here", "horse_id": "h-bella", "barn_id": "barn-1",
                                            "target_user_id": "trainer-2", "target_role": "trainer",
                                            "status": "approved", "effective_at": "2026-10-02T00:00:00+00:00"})
    full = fd27._client(db, fd27.MANAGER).get(ACCESS).json()
    assert full["listing"]["set_by_user_id"] == "mgr-1" and full["removed_custodian_user_ids"] == ["trainer-2"]
    assert full["removed_elsewhere"] == {"count": 0, "dates": []}


def test_a_guardian_who_trains_the_horse_from_another_barn_gets_no_custodian_candidates():
    db = relt._world()
    r001._minor_owned(db, authority_scopes=["COMMUNICATION"])
    trainer_elsewhere = {**r001.DAD, "role": "trainer", "barn_id": "barn-9"}
    next(u for u in db.users.rows if u["id"] == "dad-1").update(trainer_elsewhere)
    next(h for h in db.horses.rows if h["id"] == "h-bella")["trainer_id"] = "dad-1"
    body = fd27._client(db, trainer_elsewhere).get(ACCESS).json()
    assert body["people_shown"] is False and body["custodian_candidates"] is None



def test_a_reader_in_the_horses_own_barn_who_does_not_act_still_sees_no_people():
    # The minor owner is in the horse's barn; being here does not make them a grantor role.
    db = relt._world()
    r001._minor_owned(db)
    fd27._grant(db, fd27.MANAGER, category="provider", user_id="vet-1")
    body = fd27._client(db, r001.KID).get(ACCESS).json()
    assert r001.KID["barn_id"] == "barn-1" and body["people_shown"] is False
    (item,) = body["items"]
    assert item["grantee_withheld"] is True and not PEOPLE_KEYS & set(item)
    assert "active_viewer_user_ids" not in body and body["custodian_candidates"] is None
