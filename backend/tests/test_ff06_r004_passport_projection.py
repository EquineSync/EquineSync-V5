"""FF-06-R004: the horse's passport as one read projection.

GET /horses/{id}/passport?purpose=owner_view|grant_review|transfer_review, behind
HLC_FEATURES=passport_projection:

- every identity field is value-or-unknown, with its source, as-of and a
  disputed marker (a same-name or same-microchip horse in the barn, or a
  passport record that disagrees with the profile); plus the passport
  record, life status, generated_at, the purpose and the notice that profile
  edits are not ownership or medical clearance;
- the owner side and the barn's management read owner_view; an in-effect
  ledger grant reads grant_review: the identity fields only, which the granted
  view already shares (no passport record, life status or merge link);
  everyone else gets 404, any other purpose 422; nothing is written. A
  transfer's new owner before acceptance is Family 07's share, not this read's.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_horse_ledger_grants as fd27  # noqa: E402
from core import hlc_features  # noqa: E402
from routes.horses import build_router as build_horses_router  # noqa: E402

_quiet_audit = fd27._quiet_audit


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "passport_projection")


def _client(db, user: Dict[str, Any]) -> TestClient:
    async def current():
        return dict(user)
    app = FastAPI()
    app.include_router(build_horses_router(db=db, get_current_user=current, list_collection=None,
                                           clean=lambda row: {k: v for k, v in row.items() if k != "_id"},
                                           new_id=lambda: "id-x"), prefix="/api")
    return TestClient(app)


def _read(db, user, purpose="owner_view", horse="h-bella"):
    return _client(db, user).get(f"/api/horses/{horse}/passport", params={"purpose": purpose})


def _seeded():
    db = fd27._db()
    bella = fd27._horse(db)
    bella.update({"breed": "Hanoverian", "microchip_number": "985000111", "color": "", "updated_at": "2026-10-01T00:00:00+00:00"})
    db.horse_passports.rows.append({"id": "pp-1", "horse_id": "h-bella", "barn_id": "barn-1", "passport_number": "P-77",
                                    "issued_by": "BHS", "microchip_number": "985000222", "document_url": "s3://private/pp.pdf",
                                    "notes": "barn note", "updated_at": "2026-10-02T00:00:00+00:00"})
    db.horse_corrections.rows.append({"id": "c-1", "horse_id": "h-bella", "barn_id": "barn-1", "status": "applied",
                                      "updates": {"breed": "Hanoverian"}, "created_at": "2026-10-05T00:00:00+00:00"})
    # Another horse in the barn with the same name: Bella's name is disputed, never the other horse named.
    db.horses.rows.append({"id": "h-bella-2", "barn_id": "barn-1", "name": "Bella"})
    return db


def test_the_owner_reads_every_field_as_value_or_unknown_with_source_as_of_and_disputes():
    db = _seeded()
    r = _read(db, fd27.OWNER)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["purpose"] == "owner_view" and body["generated_at"]
    f = body["fields"]
    # Still the value the reasoned correction set: credited to it, with its time.
    assert f["breed"] == {"value": "Hanoverian", "state": "known", "source": "correction",
                          "as_of": "2026-10-05T00:00:00+00:00", "disputed": False, "disputed_reason": None}
    # Profile values carry no per-field time: none is invented.
    assert f["name"]["source"] == "profile" and f["name"]["as_of"] is None
    assert f["color"]["state"] == "unknown" and f["color"]["value"] is None
    assert f["tattoo_number"]["state"] == "unknown"
    assert f["name"]["disputed"] is True and "h-bella-2" not in str(body)
    assert f["microchip_number"]["disputed"] is True and "different microchip" in f["microchip_number"]["disputed_reason"]
    assert body["passport_recorded"] is True and body["passport_record"]["passport_number"] == "P-77"
    assert body["passport_record"]["document_url"] == "s3://private/pp.pdf"  # the owner side keeps it
    assert body["life"]["available"] is False
    assert "does not transfer ownership" in body["notice"] and "medical clearance" in body["notice"]
    assert db.written == set()  # a read writes nothing


def test_a_plain_profile_edit_after_a_correction_is_not_credited_to_it():
    db = _seeded()
    fd27._horse(db)["breed"] = "Warmblood"  # PATCH /horses/{id} writes no correction row
    f = _read(db, fd27.OWNER).json()["fields"]["breed"]
    assert f["value"] == "Warmblood" and f["source"] == "profile" and f["as_of"] is None


def test_other_sources_aliases_and_a_shared_microchip():
    db = _seeded()
    bella = fd27._horse(db)
    bella.pop("microchip_number")
    bella["dob"] = "2015-04-02"
    chip = _read(db, fd27.OWNER).json()["fields"]
    assert chip["microchip_number"]["value"] == "985000222" and chip["microchip_number"]["source"] == "passport"
    assert chip["date_of_birth"]["value"] == "2015-04-02"
    bella["microchip_number"] = "985000222"
    db.horses.rows.append({"id": "h-other", "barn_id": "barn-1", "name": "Duchess", "microchip_number": "985000222"})
    f = _read(db, fd27.OWNER).json()["fields"]["microchip_number"]
    assert f["disputed"] is True and "same microchip" in f["disputed_reason"]


def test_management_reads_owner_view_and_others_do_not():
    db = _seeded()
    managed = _read(db, fd27.MANAGER)
    assert managed.status_code == 200 and managed.json()["passport_record"]["document_url"]
    lessee = {"id": "lessee-9", "role": "horse_owner", "barn_id": "barn-1"}
    fd27._horse(db)["lessee_user_ids"] = ["lessee-9"]
    for who in (fd27.GROOM, fd27.TRAINER, fd27.VET, fd27.BUYER, lessee,
                {**fd27.MANAGER, "id": "mgr-9", "barn_id": "barn-9"}):
        assert _read(db, who).status_code == 404, who["id"]
    fd27._horse(db)["removed_custodian_user_ids"] = [fd27.MANAGER["id"]]
    assert _read(db, fd27.MANAGER).status_code == 404


def test_an_owner_records_person_reads_owner_view():
    db = _seeded()
    db.owners.rows.append({"id": "rec-1", "barn_id": "barn-1", "user_id": "lee-1"})
    fd27._horse(db)["secondary_owner_ids"] = ["rec-1"]
    lee = {"id": "lee-1", "role": "horse_owner", "barn_id": "barn-1"}
    db.users.rows.append(dict(lee))
    assert _read(db, lee).status_code == 200


def _vet_grant(db, **over):
    db.horse_access_grants.rows.append({"id": "g-1", "horse_id": "h-bella", "barn_id": "barn-1", "grant_type": "ledger_view",
                                        "category": "provider", "grantee_user_id": "vet-1", "status": "active",
                                        "redactions": ["owner_identity"], **over})


def test_a_grantee_reads_the_identity_fields_only():
    db = _seeded()
    assert _read(db, fd27.VET, "grant_review").status_code == 404
    _vet_grant(db)
    r = _read(db, fd27.VET, "grant_review")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["fields"]["breed"]["value"] == "Hanoverian"
    for private in ("passport_record", "passport_recorded", "life", "merged_into_horse_id", "corrections_count"):
        assert private not in body, private
    assert "P-77" not in str(body) and "s3://" not in str(body)
    # Nothing beyond the granted view: no source, correction time or dispute
    # (Bella's name and microchip are disputed on the owner side).
    assert all(f["source"] is None and f["as_of"] is None and f["disputed"] is False and f["disputed_reason"] is None
               for f in body["fields"].values())
    assert "barn" not in str(body["fields"]) and "passport record" not in str(body)
    # The grant reads grant_review only, never the owner's view.
    assert _read(db, fd27.VET, "owner_view").status_code == 404


@pytest.mark.parametrize("over", [{"status": "revoked"}, {"ends_at": "2020-01-01T00:00:00+00:00"},
                                  {"horse_id": "h-duke"}])
def test_an_ended_expired_or_other_horse_grant_reads_nothing(over):
    db = _seeded()
    _vet_grant(db, **over)
    assert _read(db, fd27.VET, "grant_review").status_code == 404


def test_a_removed_custodian_reads_no_purpose():
    db = _seeded()
    _vet_grant(db)
    fd27._horse(db)["removed_custodian_user_ids"] = ["vet-1"]
    assert _read(db, fd27.VET, "grant_review").status_code == 404


def test_a_prospective_grant_reads_nothing_once_the_listing_no_longer_admits_it():
    db = _seeded()
    db.horse_access_grants.rows.append({"id": "g-2", "horse_id": "h-bella", "barn_id": "barn-1", "grant_type": "ledger_view",
                                        "category": "prospective_buyer", "grantee_user_id": "buyer-1", "status": "active",
                                        "redactions": []})
    fd27._horse(db)["listing"] = {"state": "for_sale"}
    assert _read(db, fd27.BUYER, "grant_review").status_code == 200
    fd27._horse(db)["listing"] = {"state": "not_listed"}
    assert _read(db, fd27.BUYER, "grant_review").status_code == 404


def test_a_transfers_new_owner_gets_no_passport_before_acceptance():
    """Family 07 governs what a transfer's recipient sees before acceptance;
    this read opens no path for it."""
    db = _seeded()
    db.horse_transfer_requests.rows.append({"id": "t-1", "horse_id": "h-bella", "to_owner_user_id": "buyer-1",
                                            "status": "pending_acceptance"})
    assert _read(db, fd27.BUYER, "transfer_review").status_code == 422
    assert _read(db, fd27.BUYER, "owner_view").status_code == 404


def test_life_status_comes_from_life_facts_when_they_are_on(monkeypatch):
    db = _seeded()
    monkeypatch.setenv(hlc_features.ENV_VAR, "passport_projection,lifecycle_facts")
    assert _read(db, fd27.OWNER).json()["life"] == {"available": True, "life_status": "unknown", "as_of": None,
                                                     "meaning": "No life events recorded. Nothing is assumed from age or activity."}
    db.horse_life_facts.rows.append({"id": "lf-1", "horse_id": "h-bella", "event": "retirement", "asserted_date": "2026-09",
                                     "recorded_at": "2026-10-10T00:00:00+00:00", "superseded_by": None})
    life = _read(db, fd27.OWNER).json()["life"]
    assert life["life_status"] == "retired" and life["as_of"] == "2026-10-10T00:00:00+00:00"


def test_off_by_default_and_purposes_are_closed(monkeypatch):
    db = _seeded()
    assert _read(db, fd27.OWNER, "anything").status_code == 422
    monkeypatch.setenv(hlc_features.ENV_VAR, "")
    assert _read(db, fd27.OWNER).status_code == 404
    assert _read(db, fd27.OWNER, horse="nope").status_code == 404


def test_a_grantee_never_gets_a_value_only_the_passport_or_a_correction_carries():
    db = _seeded()
    _vet_grant(db)
    bella = fd27._horse(db)
    bella.pop("microchip_number")           # only the passport record carries a chip now
    bella["date_of_birth"] = "2014-01-01"   # the granted view shares dob, not date_of_birth
    bella["dob"] = "2015-04-02"
    f = _read(db, fd27.VET, "grant_review").json()["fields"]
    assert f["microchip_number"] == {"value": None, "state": "unknown", "source": None, "as_of": None,
                                     "disputed": False, "disputed_reason": None}
    assert f["date_of_birth"]["value"] == "2015-04-02"


def test_a_passport_only_microchip_is_checked_and_a_cleared_one_stays_cleared():
    db = _seeded()
    bella = fd27._horse(db)
    bella.pop("microchip_number")
    db.horses.rows.append({"id": "h-other", "barn_id": "barn-1", "name": "Duchess", "microchip_number": " 985000222 "})
    f = _read(db, fd27.OWNER).json()["fields"]["microchip_number"]
    assert f["value"] == "985000222" and f["source"] == "passport" and f["disputed"] is True
    # A correction that cleared the chip on purpose is not undone by the old passport record.
    db.horse_corrections.rows.append({"id": "c-2", "horse_id": "h-bella", "barn_id": "barn-1", "status": "applied",
                                      "updates": {"microchip_number": ""}, "created_at": "2026-10-20T00:00:00+00:00"})
    f = _read(db, fd27.OWNER).json()["fields"]["microchip_number"]
    assert f["state"] == "unknown" and f["source"] == "correction" and f["as_of"] == "2026-10-20T00:00:00+00:00"
    assert f["disputed"] is True and "correction cleared" in f["disputed_reason"]
    # A passport recorded after that correction is the newer statement: it is shown.
    db.horse_passports.rows[0]["updated_at"] = "2026-10-25T00:00:00+00:00"
    f = _read(db, fd27.OWNER).json()["fields"]["microchip_number"]
    assert f["value"] == "985000222" and f["source"] == "passport" and f["as_of"] == "2026-10-25T00:00:00+00:00"
