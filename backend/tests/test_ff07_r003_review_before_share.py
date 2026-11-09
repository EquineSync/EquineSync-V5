"""FF-07-R003: review before issuing a ledger share.

- POST /horses/{id}/ledger-access/review shows, before anything is issued, the
  named recipient, the purpose, the redactions and what they hide, the
  resolved duration ("open-ended" when no end date), the material limitations
  (the no-hide rule, that the view is live, that ending access cannot recall
  what was seen) and the exact projection, with a version and the moment it
  was composed. It writes nothing.
- Issuing needs a purpose and that version; if the terms or the records changed
  since the review, the grant is refused (409) and nothing is written.
- The grant keeps the purpose and the reviewed version.
"""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_horse_ledger_grants as fd27  # noqa: E402
from core import horse_ledger_grants as hlg  # noqa: E402

_quiet_audit = fd27._quiet_audit

SHARE = {"category": "provider", "user_id": "vet-1", "purpose": "Pre-purchase exam with Dr Vic"}


def _review(db, by=fd27.OWNER, **body):
    return fd27._client(db, by).post("/api/horses/h-bella/ledger-access/review", json={**SHARE, **body})


def _issue(db, version, by=fd27.OWNER, **body):
    return fd27._client(db, by).post("/api/horses/h-bella/ledger-access",
                                     json={**SHARE, **body, "projection_version": version})


def test_the_review_shows_everything_the_grant_would_issue_and_writes_nothing(_quiet_audit):
    db = fd27._db()
    db.medications.rows.append({"id": "med-1", "barn_id": "barn-1", "horse_id": "h-bella", "name": "Bute"})
    r = _review(db, redactions=["owner_identity"])
    assert r.status_code == 200, r.text
    review = r.json()
    # Vic's account is in another barn: named only by what the grantor typed.
    assert review["recipient"] == {"user_id": "vet-1", "email": None, "has_account": True}
    assert review["category"] == "provider" and review["purpose"] == SHARE["purpose"]
    assert review["redactions"] == ["owner_identity"] and review["redacted_fields"]
    assert review["ends_at"] is None and review["duration"] == "open-ended"
    assert hlg.NO_HIDE_RULE in review["limitations"] and hlg.REVOCATION_LIMIT in review["limitations"]
    assert hlg.LIVE_VIEW_NOTE in review["limitations"]
    projection = review["projection"]
    assert [m["id"] for m in projection["health"]["medications"]] == ["med-1"]
    assert projection["sections"]["medications"] == {"shown": 1, "truncated": False, "cap": 200}
    assert not any(f in projection["identity"] for f in review["redacted_fields"])
    assert review["projection_version"].startswith("lpv1:") and review["generated_at"] == projection["generated_at"]
    # Nothing issued, nobody told; the review itself is audited by shape only.
    assert db.horse_access_grants.rows == [] and db.notifications.rows == []
    assert [a["action"] for a in _quiet_audit] == ["ledger_grant.reviewed"]
    meta = _quiet_audit[0]["metadata"]
    assert meta["grantee_user_id"] == "vet-1" and meta["projection_version"] == review["projection_version"]
    assert "Bute" not in str(_quiet_audit) and SHARE["purpose"] not in str(_quiet_audit)
    assert "vet-1" not in (fd27._horse(db).get(hlg.HORSE_FIELD) or [])


def test_the_same_terms_over_the_same_records_review_to_the_same_version():
    db = fd27._db()
    first, second = _review(db).json(), _review(db).json()
    assert first["projection_version"] == second["projection_version"]
    # Any term the grantor sees is part of the version.
    for change in ({"purpose": "Second opinion"}, {"redactions": ["billing_identity"]},
                   {"ends_at": (hlg.now_utc() + timedelta(days=30)).isoformat()}):
        assert _review(db, **change).json()["projection_version"] != first["projection_version"], change


def test_a_dated_end_is_shown_resolved_and_an_email_without_account_is_named():
    db = fd27._db()
    ends = (hlg.now_utc() + timedelta(days=10)).isoformat()
    dated = _review(db, ends_at=ends).json()
    assert dated["duration"] == dated["ends_at"] == hlg.iso(hlg.parse_iso(ends))
    pending = _review(db, user_id=None, email="New@Clinic.test").json()
    assert pending["recipient"]["has_account"] is False and pending["recipient"]["email"] == "new@clinic.test"
    assert "joins the barn" in pending["recipient"]["note"]


def test_issuing_needs_a_purpose_and_the_reviewed_version(_quiet_audit):
    db = fd27._db()
    no_purpose = _review(db, purpose="  ")
    assert no_purpose.status_code == 422 and "what this access is for" in no_purpose.text
    unreviewed = fd27._client(db, fd27.OWNER).post("/api/horses/h-bella/ledger-access", json=SHARE)
    assert unreviewed.status_code == 422 and unreviewed.json()["detail"]["code"] == "ledger_share_review_required"
    assert db.horse_access_grants.rows == []

    version = _review(db).json()["projection_version"]
    issued = _issue(db, version)
    assert issued.status_code == 200, issued.text
    grant = issued.json()["grant"]
    assert grant["purpose"] == SHARE["purpose"] and grant["projection_version"] == version
    assert grant["reviewed_generated_at"]
    row = next(r for r in db.horse_access_grants.rows if r["id"] == grant["id"])
    assert row["purpose"] == SHARE["purpose"] and row["projection_version"] == version
    created = next(a for a in _quiet_audit if a["action"] == "ledger_grant.created")
    assert created["metadata"]["reviewed"] is True and created["metadata"]["projection_version"] == version
    # The granted view is the reviewed projection (the route adds only its own
    # "preview" flag for the reader).
    view = fd27._client(db, fd27.VET).get("/api/horses/h-bella/ledger-view").json()
    projection = {k: v for k, v in view.items() if k != "preview"}
    terms = hlg.share_terms({"category": "provider", "grantee": {"id": "vet-1"}, "email": None,
                             "purpose": SHARE["purpose"], "redactions": [], "ends_at": None})
    assert hlg.projection_version(terms, projection) == version


def test_a_change_after_the_review_is_refused_until_reviewed_again(_quiet_audit):
    db = fd27._db()
    version = _review(db).json()["projection_version"]
    # The records changed: a vet record lands after the review.
    db.vet_records.rows.append({"id": "vr-1", "barn_id": "barn-1", "horse_id": "h-bella", "date": "2026-10-30", "summary": "Lame RF"})
    stale = _issue(db, version)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "ledger_share_review_changed"
    assert db.horse_access_grants.rows == [] and db.notifications.rows == []
    # The terms changed: the same version with another purpose is refused too.
    fresh = _review(db).json()["projection_version"]
    assert _issue(db, fresh, purpose="Something else").status_code == 409
    assert _issue(db, fresh, redactions=["owner_identity"]).status_code == 409
    assert _issue(db, fresh).status_code == 200


@pytest.mark.parametrize("who,body,status", [
    (fd27.GROOM, {}, 403),
    (fd27.OWNER, {"category": "prospective_buyer", "user_id": "buyer-1"}, 409),
    (fd27.OWNER, {"redactions": ["vet_records"]}, 422),
    (fd27.OWNER, {"user_id": "nobody"}, 404),
])
def test_the_review_refuses_what_the_grant_would_refuse(who, body, status):
    db = fd27._db()
    reviewed = _review(db, by=who, **body)
    assert reviewed.status_code == status, reviewed.text
    issued = fd27._client(db, who).post("/api/horses/h-bella/ledger-access",
                                        json={**SHARE, **body, "projection_version": "lpv1:any"})
    assert issued.status_code == status, issued.text
    assert db.horse_access_grants.rows == []


def test_system_grants_need_no_review():
    """A provider grant made by an accepted client request or a succession is
    the owner's own decision elsewhere: core.grant still issues it, unreviewed."""
    import asyncio
    db = fd27._db()
    horse = fd27._horse(db)
    doc = asyncio.run(hlg.grant(db, horse=horse, grantor=fd27.OWNER, grantor_kind="owner", category="provider",
                                grantee={"id": "vet-1", "email": "vet@x.test"}, grantee_email=None, redactions=[],
                                ends_at=None, note=None))
    assert doc["status"] == "active" and doc["purpose"] is None and doc["projection_version"] is None


def test_a_member_of_the_horses_barn_is_named_and_an_outsider_is_not():
    db = fd27._db()
    db.users.rows.append({"id": "vet-home", "role": "veterinarian", "barn_id": "barn-1", "email": "home@x.test",
                          "full_name": "Hana"})
    home = _review(db, user_id="vet-home").json()["recipient"]
    assert home == {"user_id": "vet-home", "full_name": "Hana", "role": "veterinarian", "has_account": True}
    away = _review(db, user_id=None, email="VET@x.test").json()["recipient"]
    assert away == {"user_id": None, "email": "vet@x.test", "has_account": True}


def test_an_emailed_outsiders_account_id_never_reaches_the_audit_log(_quiet_audit):
    db = fd27._db()
    assert _review(db, user_id=None, email="vet@x.test").status_code == 200
    row = _quiet_audit[-1]
    assert row["action"] == "ledger_grant.reviewed" and "vet-1" not in str(row)
    assert row["metadata"]["grantee_has_account"] is True and row["metadata"]["grantee_email_domain"] == "x.test"
    # A typed id, or a member of the barn, is recorded as shown.
    _review(db, user_id="vet-1")
    assert _quiet_audit[-1]["metadata"]["grantee_user_id"] == "vet-1"


def test_a_share_names_its_recipient_one_way():
    db = fd27._db()
    both = _review(db, email="someone@else.test")
    assert both.status_code == 422 and "not both" in both.text
    issued = fd27._client(db, fd27.OWNER).post("/api/horses/h-bella/ledger-access",
                                               json={**SHARE, "email": "someone@else.test", "projection_version": "lpv1:x"})
    assert issued.status_code == 422 and db.horse_access_grants.rows == []


@pytest.mark.parametrize("bad", [
    {"user_id": {"$regex": "^v"}}, {"user_id": {"$ne": None}}, {"email": {"$gt": ""}, "user_id": None},
    {"redactions": [1]}, {"redactions": "owner_identity"}, {"purpose": ["x"]}, {"ends_at": 5},
    {"projection_version": {"$exists": True}}, {"note": "x" * 501},
])
def test_a_wrongly_typed_share_is_refused_before_any_query(bad):
    """The editor command passes the raw body: an operator object must never
    reach a query (no user-id oracle) and a wrong type is a 422, never a 500."""
    import asyncio
    db = fd27._db()
    seen = []
    real = db.users.find_one

    async def watch(query, *a, **k):
        seen.append(query)
        return await real(query, *a, **k)
    db.users.find_one = watch
    with pytest.raises(hlg.ShareRefused) as refused:
        asyncio.run(hlg.check_share(db, horse_id="h-bella", user=fd27.OWNER, body={**SHARE, **bad}))
    assert refused.value.status == 422 and seen == []


def test_an_empty_end_is_open_ended_and_the_email_is_stored_as_reviewed():
    db = fd27._db()
    body = {"user_id": None, "email": "New@Clinic.test", "ends_at": ""}
    review = _review(db, **body).json()
    assert review["ends_at"] is None and review["duration"] == "open-ended"
    issued = _issue(db, review["projection_version"], **body)
    assert issued.status_code == 200, issued.text
    grant = issued.json()["grant"]
    assert grant["ends_at"] is None and grant["grantee_email"] == "new@clinic.test" and grant["status"] == "pending"
