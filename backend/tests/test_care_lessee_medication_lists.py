"""Founder answer 11, 9 Nov 2026 07:56Z: "Yes, an active leasee may see medication list and the medication given list".

Lead's reading: any active lessee, not only a lease with care rights; read-only, no new switch; it ends when the lease
ends, and a pending or ended lease reads nothing. The given list is GET /horse-ledger/{id}/medications-given (behind
CARE_OWNER_DOSE_LIST_ENABLED, as for the owner). The medication list is GET /horse-ledger/{id}/lessee-medications, a
lessee-only read (no switch: the medication list has none). The lead, 9 Nov: the two lists only, so a rider-role lessee
still doesn't read the owner summary; both lists show on the rider's home (LeasedHorseMedications).
Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import pytest

from core import care_dose_list, care_note_release, leasee_grants
from test_care_owner_dose_list import PATH, VISITOR, _dose, _items, _world
from test_owner_sees_everything import MANAGER, OWNER, _client
from test_owner_side_lessee import LAPSED, LESSEE

SUMMARY = "/api/horse-ledger/h-bella/owner-summary"
MEDS = "/api/horse-ledger/h-bella/lessee-medications"
# The lessee fixtures elsewhere hold the rider role; a lessee may hold any of leasee_grants.LESSEE_ROLES.
OWNER_ROLE_LESSEE = {"id": "lessee-2", "role": "horse_owner", "barn_id": "barn-1", "email": "lou@x.test",
                     "full_name": "Lou Lessee"}
PARENT_LESSEE = {"id": "lessee-3", "role": "parent", "barn_id": "barn-1", "email": "pat@x.test", "full_name": "Pat Lessee"}
LESSEES = pytest.mark.parametrize("lessee", [LESSEE, OWNER_ROLE_LESSEE, PARENT_LESSEE],
                                  ids=["rider", "horse_owner", "parent"])
NOT_ACTIVE = pytest.mark.parametrize("lease", [{"status": "pending"}, *LAPSED],
                                     ids=["pending", "expired", "revoked", "past_its_end"])
STRANGERS = pytest.mark.parametrize("stranger", [
    {"id": "rider-9", "role": "rider", "barn_id": "barn-1", "full_name": "Rae"},           # rides here, no lease
    {"id": "owner-9", "role": "horse_owner", "barn_id": "barn-1", "full_name": "Otto"},   # owns another horse
    VISITOR,                                                                               # another barn's owner
], ids=["rider_without_a_lease", "another_owner", "another_barn"])


def _leased_to(db, person, status="active", horse_id="h-bella", **extra):
    horse = next(h for h in db.horses.rows if h["id"] == horse_id)
    horse[leasee_grants.HORSE_FIELD] = [*(horse.get(leasee_grants.HORSE_FIELD) or []), person["id"]]
    if not any(u.get("id") == person["id"] for u in db.users.rows):
        db.users.rows.append(dict(person))
    db[leasee_grants.COLLECTION].rows.append({
        "id": f"lease-{person['id']}-{horse_id}", "horse_id": horse_id, "barn_id": "barn-1",
        "grant_type": leasee_grants.GRANT_TYPE, "grantee_user_id": person["id"], "status": status, **extra})
    return db


def _lease_on_another_horse(db, lessee):
    db.horses.rows.append({"id": "h-other", "barn_id": "barn-1", "name": "Other"})
    return _leased_to(db, lessee, horse_id="h-other"), lessee


def _suspended(db, lessee):
    _leased_to(db, lessee)
    next(u for u in db.users.rows if u["id"] == lessee["id"])["account_status"] = "suspended"
    return db, lessee


def _removed_custodian(db, lessee):
    _leased_to(db, lessee)
    next(h for h in db.horses.rows if h["id"] == "h-bella")["removed_custodian_user_ids"].append(lessee["id"])
    return db, lessee


def _signed_into_another_barn(db, lessee):
    _leased_to(db, lessee)
    return db, {**lessee, "barn_id": "barn-2"}


# Each holds or held a lease, and none reads the lists: the lease is on another horse, the account is suspended, the
# owner removed them from the horse (FD-27), or they're signed into another barn.
NOT_THIS_LEASE = pytest.mark.parametrize("setup", [_lease_on_another_horse, _suspended, _removed_custodian,
                                                   _signed_into_another_barn],
                                         ids=["lease_on_another_horse", "suspended", "removed_custodian",
                                              "signed_into_another_barn"])


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setenv(care_dose_list.ENV, "1")
    monkeypatch.delenv("CARE_NOTES_RELEASE_FROM", raising=False)
    monkeypatch.delenv(care_note_release.REVIEW_ENV, raising=False)


def _doses(db):
    _dose(db, "c1", notes="Took it in a carrot")
    _dose(db, "c2", outcome="refused", reason="PRIVATE reason")
    return db


# ---- The medication given list ----

@LESSEES
def test_an_active_lessee_reads_the_given_list_as_the_owner_does(lessee):
    # A lease that grants only riding: the answer covers any active lessee, whatever the lease's terms.
    db = _doses(_leased_to(_world(), lessee, permitted_uses=["riding"]))
    seen = _items(db, lessee)
    assert seen == _items(db, OWNER) and set(seen) == {"c1", "c2"}
    assert seen["c1"]["outcome"] == "done" and "Took it in a carrot" in str(seen["c1"])
    assert "PRIVATE" not in str(seen)  # a refusal's reason stays the barn's, as for the owner


@LESSEES
@NOT_ACTIVE
def test_a_lease_that_is_not_active_reads_no_given_list(lessee, lease):
    db = _doses(_leased_to(_world(), lessee, **lease))
    r = _client(db, lessee).get(PATH)
    assert r.status_code in (403, 404), r.text
    assert "Bute" not in r.text and "carrot" not in r.text


@NOT_THIS_LEASE
def test_a_lessee_without_this_active_lease_reads_no_given_list(setup):
    db, reader = setup(_doses(_world()), LESSEE)
    r = _client(db, reader).get(PATH)
    assert r.status_code in (403, 404), r.text
    assert "Bute" not in r.text and "carrot" not in r.text


@STRANGERS
def test_a_stranger_reads_no_given_list(stranger):
    db = _doses(_world())
    db.users.rows.append(dict(stranger))
    r = _client(db, stranger).get(PATH)
    assert r.status_code in (403, 404), r.text
    assert "Bute" not in r.text and "carrot" not in r.text


def test_the_given_list_stays_off_for_a_lessee_while_its_switch_is_off(monkeypatch):
    monkeypatch.delenv(care_dose_list.ENV, raising=False)
    db = _doses(_leased_to(_world(), LESSEE))
    assert _client(db, LESSEE).get(PATH).status_code == 404


# ---- The medication list (a lessee-only read; the lead, 9 Nov: these two lists, not the owner summary) ----

def _with_author(db):
    med = next(m for m in db.medications.rows if m["id"] == "med-1")
    med.update({"created_by_user_id": "mgr-1", "created_by_name": "Mona Manager", "created_by": "mgr-1",
                "created_at": "2026-09-01T08:00:00+00:00"})
    return db


@LESSEES
def test_an_active_lessee_reads_the_medication_list(lessee):
    db = _with_author(_leased_to(_world(), lessee, permitted_uses=["riding"]))
    r = _client(db, lessee).get(MEDS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["horse_id"] == "h-bella" and body["horse_name"] == "Bella"
    assert body["items"] == [{"id": "med-1", "horse_id": "h-bella", "name": "Bute", "dosage": "1g", "frequency": "pm",
                              "route": "oral", "prescribing_vet": "Vic"}]
    assert "Mona" not in r.text and "mgr-1" not in r.text  # who entered it stays with the barn


def test_the_medication_list_is_the_horses_current_barn_only():
    db = _leased_to(_world(), LESSEE)
    db.medications.rows.append({"id": "med-old", "horse_id": "h-bella", "barn_id": "barn-old", "name": "Old barn's"})
    r = _client(db, LESSEE).get(MEDS)
    assert r.status_code == 200 and [m["id"] for m in r.json()["items"]] == ["med-1"]


@LESSEES
@NOT_ACTIVE
def test_a_lease_that_is_not_active_reads_no_medication_list(lessee, lease):
    db = _leased_to(_world(), lessee, **lease)
    r = _client(db, lessee).get(MEDS)
    assert r.status_code == 404 and "Bute" not in r.text


@NOT_THIS_LEASE
def test_a_lessee_without_this_active_lease_reads_no_medication_list(setup):
    db, reader = setup(_world(), OWNER_ROLE_LESSEE)
    r = _client(db, reader).get(MEDS)
    assert r.status_code == 404 and "Bute" not in r.text


@STRANGERS
def test_a_stranger_reads_no_medication_list(stranger):
    db = _world()
    db.users.rows.append(dict(stranger))
    r = _client(db, stranger).get(MEDS)
    assert r.status_code == 404 and "Bute" not in r.text


def test_the_lessee_read_is_for_lessees_only():
    # The owner and the barn read the list where they already do (the owner summary, the ledger).
    for person in (OWNER, MANAGER):
        assert _client(_world(), person).get(MEDS).status_code == 404, person["role"]


def test_a_rider_role_lessee_still_does_not_read_the_owner_summary():
    # The lead, 9 Nov: the two lists only. Whether a lessee reads the whole summary whatever their role is the
    # founder's question; until then a rider-role lessee reads it as before.
    db = _leased_to(_world(), LESSEE)
    assert _client(db, LESSEE).get(SUMMARY).status_code == 404
