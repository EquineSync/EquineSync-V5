"""The rider-health consent ledger is a seven-year legal record (lead, 9 Nov 2026; consent draft section 7.4).

docs/SERVICE_PROVIDER_REGISTER.md section 2 puts "consent and attestation records" in the legal class: seven years,
then irreversible deletion unless a legal hold applies. rider_health_consent_events (grants, revokes and deletion
records; ids and text versions, no readings) joins core/retention.LEGAL_RECORD_COLLECTIONS, measured from each
event's created_at, and a hold on the person matches the ledger's subject_user_id. Synthetic rows only.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import timedelta
from pathlib import Path

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_community_help import _DB, _capture_audit  # noqa: E402
from test_retention_job import NOW, SUPER, SUPPORT, storage  # noqa: E402,F401

from core import retention  # noqa: E402
from core import rider_health as rh  # noqa: E402


def _event(eid, subject, days_old):
    return {"id": eid, "kind": "consent", "subject_user_id": subject, "request_id": "r-" + eid,
            "data_type": "heart_rate", "purpose": rh.PURPOSE, "action": "grant",
            "consent_text_version": "rider-health-placeholder-v0", "seq": 1,
            "created_at": (NOW - timedelta(days=days_old)).isoformat()}


def _db():
    db = _DB()
    db.seed(rh.CONSENT_EVENTS, [
        _event("ev-ancient-a", "rider-a", 8 * 365),   # past seven years
        _event("ev-ancient-b", "rider-b", 8 * 365),   # past seven years, but rider-b is under a hold
        _event("ev-recent", "rider-a", 30),
    ])
    return db


def _ids(db):
    return sorted(r["id"] for r in db[rh.CONSENT_EVENTS].rows)


def test_the_consent_ledger_is_a_seven_year_legal_record_named_by_the_module():
    assert retention.LEGAL_RECORD_COLLECTIONS[rh.CONSENT_EVENTS] == "created_at"
    assert rh.CONSENT_EVENTS not in retention.SOFT_DELETE_COLLECTIONS
    assert rh.CONSENT_EVENTS not in retention.DELETED_ACCOUNT_COLLECTIONS
    assert "subject_user_id" in retention._USER_FIELDS


def test_an_expired_event_goes_and_a_held_persons_events_stay(monkeypatch, storage):
    db = _db()
    _capture_audit(monkeypatch)
    asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-40", reason="Regulator request about one rider",
                                           scope={"user_id": "rider-b"}, placed_by=SUPPORT))
    dry = asyncio.run(retention.run_retention_job(db, now=NOW, apply=False, actor=SUPER))
    ledger = dry["phases"]["legal_records_expired"]["collections"][rh.CONSENT_EVENTS]
    assert (ledger["candidates"], ledger["held"], ledger["purged"]) == (2, 1, 1)
    assert _ids(db) == ["ev-ancient-a", "ev-ancient-b", "ev-recent"], "a dry run removes nothing"

    asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    assert _ids(db) == ["ev-ancient-b", "ev-recent"], "the expired event goes; the held and the recent ones stay"
