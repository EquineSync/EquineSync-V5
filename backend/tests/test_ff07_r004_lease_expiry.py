"""FF-07-R004: material history and expiry.

- An expired lease stops reading at its ``ends_at``, not when the expiry pass next runs: the lessee
  reads go through the lease (``leased_horse_ids`` / ``is_active_lessee``), and the grantor-side list
  shows no lapsed lessee.
- A prospective FD-27 grant (buyer, lessee, trainer, facility) gives nothing while the listing no
  longer admits its category; providers are unaffected.
- The granted view says when it was composed and, per section, how many rows it shows and whether
  the cap cut it short.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_horse_ledger_grants as fd27  # noqa: E402
import test_leasee_grants as fd08t  # noqa: E402
from test_launch_migrations import NOW  # noqa: E402
from core import horse_ledger_grants as hlg  # noqa: E402
from core import leasee_grants as lg  # noqa: E402
from core.provider_lessee_reads import is_active_lessee  # noqa: E402

_quiet_audit = fd08t._quiet_audit


def _leased(db, ends_at=None):
    body = {"user_id": "lessee-1"}
    if ends_at:
        body["ends_at"] = ends_at.isoformat()
    r = fd08t._grant(db, fd08t.OWNER, **body)
    assert r.status_code == 200, r.text
    return r.json()["grant"]["id"]


def test_an_expired_lease_stops_reading_at_its_end_without_the_expiry_pass(monkeypatch):
    db = fd08t._db()
    monkeypatch.setattr("core.leasee_grants.now_utc", lambda: NOW)
    _leased(db, ends_at=NOW + timedelta(days=3))
    lessee, horse = fd08t.LESSEE, fd08t._horse(db)
    assert asyncio.run(lg.leased_horse_ids(db, lessee)) == ["h-bella"]
    assert asyncio.run(is_active_lessee(db, lessee, horse)) is True
    before = fd08t._client(db, fd08t.OWNER).get("/api/horses/h-bella/leasee-grants").json()
    assert before["active_lessee_user_ids"] == ["lessee-1"]
    monkeypatch.setattr("core.leasee_grants.now_utc", lambda: NOW + timedelta(days=4))
    assert fd08t._horse(db)["lessee_user_ids"] == ["lessee-1"]  # the expiry pass has not run
    assert asyncio.run(lg.leased_horse_ids(db, lessee)) == []
    assert asyncio.run(is_active_lessee(db, lessee, horse)) is False
    listed = fd08t._client(db, fd08t.OWNER).get("/api/horses/h-bella/leasee-grants").json()
    assert listed["active_lessee_user_ids"] == []


def test_the_owner_updates_read_ends_with_the_lease_not_with_the_expiry_pass(monkeypatch):
    db = fd08t._db()
    db.owner_updates.rows.append({"id": "ou-1", "barn_id": "barn-1", "horse_id": "h-bella", "body": "Bella",
                                  "status": "published", "visibility": "owner_facing", "kind": "routine",
                                  "created_at": "2026-09-01T00:00:00+00:00",
                                  "audience_user_ids": [fd08t.LESSEE["id"], fd08t.OWNER["id"]]})   # FF-11-R005, FF11-1
    monkeypatch.setattr("core.leasee_grants.now_utc", lambda: NOW)
    _leased(db, ends_at=NOW + timedelta(days=3))
    reads = fd08t._owner_updates_client(db, fd08t.LESSEE)
    assert [u["id"] for u in reads.get("/api/owner-updates").json()] == ["ou-1"]
    monkeypatch.setattr("core.leasee_grants.now_utc", lambda: NOW + timedelta(days=4))
    assert reads.get("/api/owner-updates").json() == []


def test_a_lease_from_the_horses_old_barn_and_a_non_lessee_role_read_nothing():
    db = fd08t._db()
    _leased(db)
    assert asyncio.run(lg.leased_horse_ids(db, fd08t.LESSEE)) == ["h-bella"]
    assert asyncio.run(lg.leased_horse_ids(db, {**fd08t.LESSEE, "role": "groom"})) == []
    fd08t._horse(db)["barn_id"] = "barn-9"  # the horse moved; the lease stays in barn-1
    assert asyncio.run(lg.leased_horse_ids(db, fd08t.LESSEE)) == []


def _buyer_grant(db):
    assert fd27._listing(db, fd27.OWNER, "for_sale").status_code == 200
    r = fd27._grant(db, fd27.OWNER, category="prospective_buyer", user_id="buyer-1")
    assert r.status_code == 200, r.text
    return r.json()["grant"]["id"]


def test_withdrawing_the_listing_ends_prospective_access_at_once():
    db = fd27._db()
    gid = _buyer_grant(db)
    buyer = fd27._client(db, fd27.BUYER)
    assert buyer.get("/api/horses/h-bella/ledger-view").status_code == 200
    assert [i["horse_id"] for i in buyer.get("/api/me/ledger-access").json()["items"]] == ["h-bella"]
    assert fd27._listing(db, fd27.OWNER, "not_listed").status_code == 200
    assert buyer.get("/api/horses/h-bella/ledger-view").status_code == 404
    assert buyer.get(f"/api/horses/h-bella/ledger-view?grant_id={gid}").status_code == 404
    assert buyer.get("/api/me/ledger-access").json()["items"] == []
    owner_list = fd27._client(db, fd27.OWNER).get("/api/horses/h-bella/ledger-access").json()
    # The list carries no account ids (the lead, 11 Nov 2026): the buyer's grant itself says it is not in effect.
    assert "active_viewer_user_ids" not in owner_list
    assert next(i for i in owner_list["items"] if i["id"] == gid)["in_effect"] is False
    # A lease-only listing does not admit a buyer either.
    assert fd27._listing(db, fd27.OWNER, "for_lease").status_code == 200
    assert buyer.get("/api/horses/h-bella/ledger-view").status_code == 404


def test_a_provider_grant_needs_no_listing_and_is_untouched():
    db = fd27._db()
    r = fd27._grant(db, fd27.OWNER, category="provider", user_id="vet-1")
    assert r.status_code == 200, r.text
    row = next(g for g in db.horse_access_grants.rows if g["id"] == r.json()["grant"]["id"])
    assert hlg.in_effect(row, fd27._horse(db)) is True


def test_the_granted_view_says_when_and_whether_a_section_was_cut_short():
    db = fd27._db()
    gid = fd27._grant(db, fd27.OWNER, category="provider", user_id="vet-1").json()["grant"]["id"]
    db.wellness.rows += [{"id": f"w-{n}", "barn_id": "barn-1", "horse_id": "h-bella", "created_at": f"2026-09-{n + 1:02d}T00:00:00+00:00"}
                         for n in range(21)]
    row = next(g for g in db.horse_access_grants.rows if g["id"] == gid)
    view = asyncio.run(hlg.compose_granted_view(db, fd27._horse(db), row))
    assert view["generated_at"]
    assert view["sections"]["wellness"] == {"shown": 20, "truncated": True, "cap": 20}
    assert len(view["health"]["wellness"]) == 20
    assert view["sections"]["vet_records"] == {"shown": 1, "truncated": False, "cap": 100}
    assert set(view["sections"]) >= {"medications", "vet_records", "injuries", "wellness", "farrier_history",
                                     "provider_visit_notes", "daily_checks", "alerts", "equipment",
                                     "service_providers"}


def test_a_service_request_for_the_horse_ends_with_the_lease(monkeypatch):
    import pytest
    from fastapi import HTTPException
    from core.service_editor_commands import authorize_horse
    db = fd08t._db()
    monkeypatch.setattr("core.leasee_grants.now_utc", lambda: NOW)
    _leased(db, ends_at=NOW + timedelta(days=3))
    lessee = {**fd08t.LESSEE}
    assert asyncio.run(authorize_horse(db, lessee, "h-bella"))["id"] == "h-bella"
    monkeypatch.setattr("core.leasee_grants.now_utc", lambda: NOW + timedelta(days=4))
    with pytest.raises(HTTPException) as refused:
        asyncio.run(authorize_horse(db, lessee, "h-bella"))
    assert refused.value.status_code == 404


def test_a_suspended_lessee_is_on_no_list_and_reads_nothing():
    db = fd08t._db()
    _leased(db)
    next(u for u in db.users.rows if u["id"] == "lessee-1")["account_status"] = "suspended"
    assert asyncio.run(lg.leased_horse_ids(db, fd08t.LESSEE)) == []
    assert asyncio.run(lg.active_lessee_ids(db, fd08t._horse(db))) == []


def test_the_owner_update_email_audience_reads_the_lease():
    src = (BACKEND / "core" / "owner_update_email.py").read_text(encoding="utf-8")
    fields = src.split("OWNER_FIELDS = (", 1)[1].split(")", 1)[0]
    assert "lessee_user_ids" not in fields
    assert "await fd08.active_lessee_ids(db, horse)" in src
