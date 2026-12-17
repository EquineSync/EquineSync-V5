"""FF-31-R006 (revocation across previews): a care request names some of the horse's documents, and the request stored
their titles when it was made. Read back, a title shows only while the document is still listed (uploaded or declined,
not archived) and the reader may list the horse's documents; otherwise the request keeps the id with no title.

Care requests: fake DB, no Mongo (as test_care_owner_requests), behind CARE_OWNER_REQUESTS_ENABLED.
Temporary requests (real app, test DB) are in test_ff31_r006_superseded_not_served.py.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core import care_owner_requests as cor

from .test_care_owner_requests import URL, _client, _db, _post
from .test_community_help import MANAGER, OWNER, TRAINER, _capture_audit, _user

# A barn owner manages the barn's requests (reads_all) but holds no health:read, so cannot list the horse's documents.
BARN_OWNER = _user("barn-owner-1", "barn_owner")
SHOWN = [{"document_id": "doc-1", "title": "Vet note"}]
HIDDEN = [{"document_id": "doc-1", "title": None, "available": False}]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(cor.ENV, "1")
    _capture_audit(monkeypatch)


def _day(offset):
    return (datetime.now(timezone.utc) + timedelta(days=offset)).date().isoformat()


def _ask(db, rid="req-doc-0001", **extra):
    r = _post(db, OWNER, request_id=rid, category="care_change", details="See the vet note",
              attachment_document_ids=["doc-1"], **extra)
    assert r.status_code == 200, r.text
    return r.json()["request"]


def _listed(db, user):
    r = _client(db, user).get(URL)
    assert r.status_code == 200, r.text
    return r.json()["items"][0]["attachments"]


def _set_doc(db, **fields):
    for row in db.horse_documents.rows:
        if row["id"] == "doc-1":
            row.update(fields)


def test_a_reader_who_may_list_the_documents_sees_the_title(on):
    db = _db()
    assert _ask(db)["attachments"] == SHOWN
    for reader in (OWNER, MANAGER):
        assert _listed(db, reader) == SHOWN, reader["id"]


def test_a_reader_who_may_not_list_the_horses_documents_sees_no_title(on):
    db = _db()
    _ask(db)
    assert _listed(db, BARN_OWNER) == HIDDEN
    assert "Vet note" not in _client(db, BARN_OWNER).get(URL).text


@pytest.mark.parametrize("change", [
    {"status": "revoked"},
    {"status": "superseded"},
    {"archived_at": "2026-11-01T00:00:00+00:00"},
], ids=["revoked", "superseded", "archived"])
def test_once_the_document_is_no_longer_listed_nobody_reads_its_title(on, change):
    db = _db()
    _ask(db)
    _set_doc(db, **change)
    for reader in (OWNER, MANAGER, BARN_OWNER):
        assert _listed(db, reader) == HIDDEN, reader["id"]


def test_a_declined_document_is_still_listed_so_its_title_still_shows(on):
    db = _db()
    _ask(db)
    _set_doc(db, status="declined")
    assert _listed(db, OWNER) == SHOWN


def test_every_answer_that_carries_the_request_rechecks_the_title(on):
    """Submit (a resend), the receipt, withdraw, cancel and the review queue each return the request: none of them
    hands back a title the document list would no longer show."""
    db = _db()
    _ask(db)
    _ask(db, rid="req-doc-0002")
    _ask(db, rid="req-doc-0003", duration="temporary",
         temporary={"start_date": _day(-10), "end_date": _day(-1), "timezone": "UTC", "afterward": "review"})
    _set_doc(db, status="revoked")
    owner = _client(db, OWNER)
    resend = owner.post(URL, json={"request_id": "req-doc-0001", "category": "care_change",
                                   "details": "See the vet note", "attachment_document_ids": ["doc-1"]})
    assert resend.status_code == 200 and resend.json()["replayed"] is True, resend.text
    assert resend.json()["request"]["attachments"] == HIDDEN
    receipt = owner.get(f"{URL}/receipts/req-doc-0001").json()
    assert receipt["state"] == "recorded" and receipt["request"]["attachments"] == HIDDEN
    rid_1 = receipt["request"]["id"]
    withdrawn = owner.post(f"{URL}/{rid_1}/withdraw")
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["request"]["attachments"] == HIDDEN
    rid_2 = owner.get(f"{URL}/receipts/req-doc-0002").json()["request"]["id"]
    cancelled = _client(db, MANAGER).post(f"{URL}/{rid_2}/cancel", json={"reason": "Handled by phone"})
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["request"]["attachments"] == HIDDEN
    queue = _client(db, MANAGER).get("/api/care-requests/review-required").json()["items"]
    assert [q["attachments"] for q in queue] == [HIDDEN]
    rid_3 = queue[0]["id"]
    reviewed = _client(db, MANAGER).post(f"{URL}/{rid_3}/end-review", json={"outcome": "no_change",
                                                                            "note": "Back to normal"})
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["request"]["attachments"] == HIDDEN


def test_the_stored_request_keeps_what_was_attached(on):
    """Only the answer changes: the request row keeps the id and the title it was made with."""
    db = _db()
    _ask(db)
    _set_doc(db, status="revoked")
    assert _listed(db, OWNER) == HIDDEN
    [row] = db[cor.COLLECTION].rows
    assert row["attachments"] == SHOWN


def test_the_trainer_of_the_horse_reads_titles_like_other_health_staff(on):
    db = _db()
    db.horses.rows[1]["trainer_id"] = TRAINER["id"]   # Bella, so reads_all admits her trainer
    _ask(db)
    assert _listed(db, TRAINER) == SHOWN
