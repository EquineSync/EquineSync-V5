"""Lead ruling, 7 Nov 2026: whoever filed a horse document never accepts or declines it. The refusal is fixed text that
names no one, keyed on the uploader stored on the row, on every path (REST decline, the editor's decline, the review
accept, the queue), and the screen offers neither control to the filer. Anyone else who may review still can, and a
document the owner uploaded is reviewed exactly as before."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import _place, _signup, _upload, world  # noqa: E402,F401
from test_care_document_review import ACCEPT, accept_body, actor_of, run  # noqa: E402

from core import care_document_review as review  # noqa: E402
from core import horse_documents as hdocs  # noqa: E402

ISSUED = (datetime.now(timezone.utc) - timedelta(days=30)).date().isoformat()
EXPIRES = (datetime.now(timezone.utc) + timedelta(days=300)).date().isoformat()
REFUSAL = "Someone other than the person who filed this document must review it."
DECLINE = "/api/editor-commands/document_editor_reason/decline"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(review.ENV, "1")
    monkeypatch.setenv(hdocs.STAFF_FILING_ENV, "true")
    from core import care_health_review_grant as grants
    from core import care_review_delegation as delegation

    async def standing(*_args):
        return True
    monkeypatch.setattr(delegation, "stands", standing)   # who reviews is test_care_document_review_rule.py
    monkeypatch.setattr(grants, "in_force", standing)


@pytest.fixture
def colleague(client, world):
    """A second barn manager in the same barn."""
    signed = _signup(client)
    _place(world["db"], signed["user"]["id"], world["bid"], "barn_manager", full_name="Second Manager")
    row = world["db"].users.find_one({"id": signed["user"]["id"]})
    return {"headers": {"Authorization": f"Bearer {signed['token']}"},
            "actor": {"id": row["id"], "role": "barn_manager", "barn_id": world["bid"], "full_name": "Second Manager"}}


def _reason_body(hid, doc, key):
    return {"request_id": key, "base_version": "current", "data": {"document_id": doc["id"], "reason": "Illegible scan"},
            "context": {"subject_id": hid, "source_version": "everyday-editor:v1"}}


def _listed(client, headers, hid):
    return {d["id"]: d for d in client.get(f"/api/horses/{hid}/documents", headers=headers).json()["items"]}


def test_the_filer_neither_accepts_nor_declines_and_another_staff_member_does(client, world, on, colleague):
    db, hid = world["db"], world["hid"]
    filed = _upload(client, world["mgr"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    to_decline = _upload(client, world["mgr"], hid, kind="cvi", issued_at=ISSUED, expires_at=EXPIRES)
    mgr = actor_of(db, world, "mgr")

    # REST decline and the editor's decline: refused in fixed text naming no one
    rest = client.post(f"/api/horses/{hid}/documents/{to_decline['id']}/decline", headers=world["mgr"], json={"reason": "Illegible scan"})
    assert rest.status_code == 403 and rest.json()["detail"] == {"code": "document_filer_review", "message": REFUSAL}
    edited = client.post(DECLINE, headers=world["mgr"], json=_reason_body(hid, to_decline, "filer-decline-1"))
    assert edited.status_code == 403 and REFUSAL in edited.text, edited.text
    assert mgr["full_name"] not in rest.text + edited.text

    # the screen offers the filer neither control; everyone else's list is as before
    assert _listed(client, world["mgr"], hid)[filed["id"]]["filed_by_viewer"] is True
    assert "filed_by_viewer" not in _listed(client, colleague["headers"], hid)[filed["id"]]
    assert "filed_by_viewer" not in _listed(client, world["owner"], hid)[filed["id"]]

    async def steps(as_, _db):
        out = {"filer": await as_(mgr, "post", ACCEPT, json=accept_body(hid, filed, "filer-accept-1"))}
        out["filer_queue"] = [d["id"] for d in (await as_(mgr, "get", "/api/documents/review-queue")).json()["items"]]
        out["colleague_queue"] = [d["id"] for d in (await as_(colleague["actor"], "get", "/api/documents/review-queue")).json()["items"]]
        out["colleague"] = await as_(colleague["actor"], "post", ACCEPT, json=accept_body(hid, filed, "colleague-accept-1"))
        return out
    out = run(db, steps)
    assert out["filer"].status_code == 403 and REFUSAL in out["filer"].text
    assert filed["id"] not in out["filer_queue"] and filed["id"] in out["colleague_queue"]
    assert out["colleague"].status_code == 200, out["colleague"].text
    stored = db.horse_documents.find_one({"id": filed["id"]})
    assert stored["review"]["state"] == "accepted" and stored["review"]["reviewed_by_user_id"] == colleague["actor"]["id"]
    # another staff member declines what the filer could not
    done = client.post(f"/api/horses/{hid}/documents/{to_decline['id']}/decline", headers=colleague["headers"], json={"reason": "Illegible scan"})
    assert done.status_code == 200 and done.json()["status"] == "declined"


def test_a_replay_of_the_refused_request_is_refused_again_and_writes_nothing(client, world, on, colleague):
    db, hid = world["db"], world["hid"]
    filed = _upload(client, world["mgr"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    mgr = actor_of(db, world, "mgr")
    for _ in range(2):
        again = client.post(DECLINE, headers=world["mgr"], json=_reason_body(hid, filed, "filer-decline-replay"))
        assert again.status_code == 403 and REFUSAL in again.text

    async def steps(as_, _db):
        first = await as_(mgr, "post", ACCEPT, json=accept_body(hid, filed, "filer-accept-replay"))
        second = await as_(mgr, "post", ACCEPT, json=accept_body(hid, filed, "filer-accept-replay"))
        receipt = await as_(mgr, "get", ACCEPT + "/filer-accept-replay")
        return first.status_code, second.status_code, receipt.status_code, (receipt.json() if receipt.status_code == 200 else {}).get("state")
    first, second, receipt, state = run(db, steps)
    assert (first, second) == (403, 403) and receipt == 404, (receipt, state)   # refused in preflight: no receipt at all
    stored = db.horse_documents.find_one({"id": filed["id"]})
    assert stored["status"] == "uploaded" and stored["review"]["state"] == "awaiting"
    assert not stored.get("document_editor_effects"), "a refused request leaves nothing pending on the document"
    assert db.audit_log.count_documents({"action": "horse.document.reviewed", "resource_id": filed["id"]}) == 0


def test_a_document_the_owner_uploaded_is_reviewed_as_before(client, world, on):
    db, hid = world["db"], world["hid"]
    theirs = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    other = _upload(client, world["owner"], hid, kind="cvi", issued_at=ISSUED, expires_at=EXPIRES)
    mgr = actor_of(db, world, "mgr")
    assert "filed_by_viewer" not in _listed(client, world["mgr"], hid)[theirs["id"]]
    assert "filed_by_viewer" not in _listed(client, world["owner"], hid)[theirs["id"]]

    async def steps(as_, _db):
        queued = [d["id"] for d in (await as_(mgr, "get", "/api/documents/review-queue")).json()["items"]]
        return queued, await as_(mgr, "post", ACCEPT, json=accept_body(hid, theirs, "owner-doc-accept"))
    queued, accepted = run(db, steps)
    assert theirs["id"] in queued and accepted.status_code == 200, accepted.text
    declined = client.post(DECLINE, headers=world["mgr"], json=_reason_body(hid, other, "owner-doc-decline"))
    assert declined.status_code == 200 and declined.json()["state"] == "completed", declined.text
    # the owner, who uploaded both, still revokes as before (revoking is not a review)
    revoked = client.post(f"/api/horses/{hid}/documents/{theirs['id']}/revoke", headers=world["owner"], json={"reason": "Replaced"})
    assert revoked.status_code == 200


def test_the_rule_reads_the_stored_uploader(monkeypatch):
    row = {"uploaded_by_user_id": "u1"}
    assert hdocs.filed_by({"id": "u1"}, row) and not hdocs.filed_by({"id": "u2"}, row)
    assert not hdocs.filed_by({"id": None}, {}) and not hdocs.filed_by({}, {"uploaded_by_user_id": None})
    with pytest.raises(hdocs.HTTPException) as refused:
        hdocs.refuse_filer_review({"id": "u1"}, row)
    assert refused.value.status_code == 403 and refused.value.detail["message"] == REFUSAL
    hdocs.refuse_filer_review({"id": "u2"}, row)
