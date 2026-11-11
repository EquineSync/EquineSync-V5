"""Owner care requests: state notices, messages about a request, withdrawal and
cancellation (FF-11-R007/R008), behind CARE_OWNER_REQUESTS_ENABLED.
Fake DB, no network, no Mongo. The shared message path is Communications'
(tested there); here it is stubbed to show what a request hands it.
"""
from __future__ import annotations

import pytest

from core import care_owner_requests as cor

from .test_care_owner_requests import URL, _client, _db, _post
from .test_community_help import ADMIN, GROOM, MANAGER, OWNER, TRAINER, _capture_audit, _user


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(cor.ENV, "1")
    return _capture_audit(monkeypatch)


def _submit(db):
    r = _post(db, OWNER, category="service", details="Private: before the sale", service={"custom": "Mane plait"})
    assert r.status_code == 200, r.text
    return r.json()["request"]["id"]


def _notices(db, event=None):
    return [n for n in db.notifications.rows if event is None or n["event_type"] == f"care_owner_request.{event}"]


def test_a_submitted_request_leaves_a_receipt_and_a_notice_for_barn_management(on):
    db = _db()
    rid = _submit(db)
    got = {n["user_id"]: n for n in _notices(db, "submitted")}
    assert set(got) == {"owner-1", "manager-1", "admin-1"}  # not the trainer, groom or another barn's admin
    assert got["owner-1"]["title"] == "Care request sent" and got["owner-1"]["link"] == "/owner/horses/horse-2"
    assert got["manager-1"]["title"] == "New care request for Bella" and got["manager-1"]["link"] == "/horses/horse-2"
    assert all(n["event_id"] == rid and n["category"] == "care_owner_request" for n in got.values())
    assert not any("Private" in n["summary"] or "Private" in n["title"] for n in got.values())  # never the details
    _post(db, OWNER, category="service", details="Private: before the sale", service={"custom": "Mane plait"})
    assert len(_notices(db)) == 3  # a replay tells nobody again


def test_the_requester_withdraws_and_every_state_is_kept(on):
    audit = on
    db = _db()
    rid = _submit(db)
    path = f"{URL}/{rid}/withdraw"
    assert _client(db, MANAGER).post(path).status_code == 403  # staff cancel, they do not withdraw
    assert _client(db, _user("owner-9", "horse_owner")).post(path).status_code == 404
    r = _client(db, OWNER).post(path)
    assert r.status_code == 200, r.text
    req = r.json()["request"]
    assert req["status"] == "withdrawn" and req["closed"]["by"]["user_id"] == "owner-1"
    assert [h["status"] for h in req["status_history"]] == ["submitted", "withdrawn"]
    assert _client(db, OWNER).post(path).json()["replayed"] is True
    assert {n["user_id"] for n in _notices(db, "withdrawn")} == {"owner-1", "manager-1", "admin-1"}
    assert [a["action"] for a in audit].count("care.owner_request.withdrawn") == 1
    closed = _client(db, MANAGER).post(f"{URL}/{rid}/cancel", json={"reason": "Too late"})
    assert closed.status_code == 409 and closed.json()["detail"]["code"] == "care_request_closed"
    listed = _client(db, OWNER).get(URL).json()["items"][0]
    assert listed["status"] == "withdrawn" and len(listed["status_history"]) == 2


def _assign_trainer(db, horse_id="horse-2", trainer="trainer-1"):
    next(h for h in db.horses.rows if h["id"] == horse_id)["trainer_id"] = trainer


def test_barn_management_or_the_horses_trainer_cancels_with_a_reason_the_requester_sees(on):
    db = _db()
    rid = _submit(db)
    _assign_trainer(db)
    path = f"{URL}/{rid}/cancel"
    assert _client(db, TRAINER).post(path, json={}).status_code == 422  # a reason is required
    assert _client(db, TRAINER).post(path, json={"reason": "x", "status": "approved"}).status_code == 422
    assert _client(db, OWNER).post(path, json={"reason": "x"}).status_code == 403
    assert _client(db, GROOM).post(path, json={"reason": "x"}).status_code == 404
    assert _client(db, _user("manager-b2", "barn_manager", barn_id="barn-2")).post(path, json={"reason": "x"}).status_code == 404
    r = _client(db, TRAINER).post(path, json={"reason": "We don't plait in winter"})
    assert r.status_code == 200, r.text
    assert r.json()["request"]["closed"]["reason"] == "We don't plait in winter"
    told = {n["user_id"]: n for n in _notices(db, "cancelled")}
    assert set(told) == {"owner-1", "manager-1", "admin-1"}  # the trainer who acted is not told
    assert told["owner-1"]["summary"].endswith("Reason: We don't plait in winter")
    assert _client(db, TRAINER).post(path, json={"reason": "again"}).json()["replayed"] is True
    other = _client(db, MANAGER).post(path, json={"reason": "Mine"})
    assert other.status_code == 409  # closed once, by whoever was first
    assert [h["status"] for h in db[cor.COLLECTION].rows[0]["status_history"]] == ["submitted", "cancelled"]


def test_a_co_owner_who_also_runs_the_barn_cannot_withdraw_someone_elses_request(on):
    db = _db()
    rid = _submit(db)
    next(h for h in db.horses.rows if h["id"] == "horse-2")["secondary_owner_ids"] = ["manager-1"]
    r = _client(db, MANAGER).post(f"{URL}/{rid}/withdraw")
    assert r.status_code == 403 and db[cor.COLLECTION].rows[0]["status"] == "submitted"


def test_a_trainer_sees_and_cancels_only_requests_on_horses_they_train(on):
    """Founder, 31 Oct 13:39Z: "Only horses they train". Barn management still sees them all."""
    db = _db()
    rid = _submit(db)  # Bella (horse-2) has no trainer; trainer-1 trains Comet
    for r in (_client(db, TRAINER).get(URL), _client(db, TRAINER).get(f"{URL}/{rid}/messages"),
              _client(db, TRAINER).get(f"{URL}/{rid}/messages/draft"),
              _client(db, TRAINER).post(f"{URL}/{rid}/cancel", json={"reason": "Not mine to cancel"})):
        assert r.status_code == 404, r.text
    assert db[cor.COLLECTION].rows[0]["status"] == "submitted"
    assert len(_client(db, MANAGER).get(URL).json()["items"]) == 1
    _assign_trainer(db, trainer="trainer-2")  # another trainer's horse
    assert _client(db, TRAINER).post(f"{URL}/{rid}/cancel", json={"reason": "x"}).status_code == 404
    _assign_trainer(db)
    assert _client(db, TRAINER).post(f"{URL}/{rid}/cancel", json={"reason": "Rescheduled"}).status_code == 200


def test_a_withdrawal_that_loses_the_race_changes_nothing(on, monkeypatch):
    db = _db()
    rid = _submit(db)
    coll = db[cor.COLLECTION]
    real = coll.update_one

    async def cancelled_first(query, update, upsert=False):  # the barn's cancel lands between read and write
        if query.get("status") == "submitted":
            await real({"_id": rid}, {"$set": {"status": "cancelled", "closed": {"by": {"user_id": "manager-1"}}}})
        return await real(query, update, upsert)
    monkeypatch.setattr(coll, "update_one", cancelled_first)
    r = _client(db, OWNER).post(f"{URL}/{rid}/withdraw")
    assert r.status_code == 409 and coll.rows[0]["status"] == "cancelled"
    assert _notices(db, "withdrawn") == []


def test_a_notice_that_fails_never_undoes_the_change(on, monkeypatch):
    db = _db()
    rid = _submit(db)

    async def boom(*a, **k):
        raise RuntimeError("members unavailable")
    monkeypatch.setattr("core.message_recipients.members", boom)
    r = _client(db, OWNER).post(f"{URL}/{rid}/withdraw")
    assert r.status_code == 200 and db[cor.COLLECTION].rows[0]["status"] == "withdrawn"


def test_a_requester_who_no_longer_speaks_for_the_horse_gets_no_receipt(on):
    db = _db()
    rid = _submit(db)
    next(h for h in db.horses.rows if h["id"] == "horse-2")["owner_id"] = "owner-new"
    assert _client(db, MANAGER).post(f"{URL}/{rid}/cancel", json={"reason": "Sold"}).status_code == 200
    assert {n["user_id"] for n in _notices(db, "cancelled")} == {"admin-1"}
    assert _client(db, OWNER).get(f"{URL}/{rid}/messages").status_code == 404  # and no longer reads it


def test_a_request_from_before_the_history_starts_with_its_submission(on):
    db = _db()
    db.seed(cor.COLLECTION, [{"_id": "old", "id": "old", "barn_id": "barn-1", "horse_id": "horse-2", "category": "service",
                              "status": "submitted", "requested_by": {"user_id": "owner-1"}, "created_at": "2026-10-31"}])
    r = _client(db, OWNER).post(f"{URL}/old/withdraw").json()["request"]
    assert [(h["status"], h["at"]) for h in r["status_history"]][0] == ("submitted", "2026-10-31")
    assert [h["status"] for h in r["status_history"]] == ["submitted", "withdrawn"]


# ---------------- messages about a request ----------------

def test_the_barn_writes_to_the_requester_through_the_shared_path_linked_to_the_request(on):
    """The real recipient scope, revalidation and compose path (no stubs)."""
    db = _db()
    rid = _submit(db)
    db.written.clear()
    draft = _client(db, MANAGER).get(f"{URL}/{rid}/messages/draft")
    assert draft.status_code == 200, draft.text
    d = draft.json()
    assert d["suggested_recipient_ids"] == ["owner-1"] and d["care_owner_request_id"] == rid
    assert d["subject"] == "Care request (service) for Bella"
    assert all("recipient_ids" not in c for c in d["contacts"])
    assert db.written == set()  # a draft stores nothing
    path = f"{URL}/{rid}/messages"
    send = {"request_id": "msg-req-01", "selected_recipient_ids": ["owner-1"],
            "recipient_context_version": d["recipient_context_version"], "body": "Friday works for the plait."}
    for bad in ({**send, "request_id": "has:colon"}, {**send, "body": ""}, {**send, "subject": "Mine"}):
        assert _client(db, MANAGER).post(path, json=bad).status_code == 422, bad
    assert _client(db, GROOM).post(path, json=send).status_code == 404
    stale = _client(db, MANAGER).post(path, json={**send, "request_id": "msg-req-00", "recipient_context_version": "old"})
    assert stale.status_code == 409  # the shared path revalidates the contacts at send time
    r = _client(db, MANAGER).post(path, json=send)
    assert r.status_code == 200, r.text
    linked = [m for m in db.messages.rows if m.get("care_owner_request_id") == rid]
    assert len(linked) == 1 and linked[0]["from_user_id"] == "manager-1" and linked[0]["horse_id"] == "horse-2"
    assert "owner-1" in (linked[0].get("participant_user_ids") or [linked[0].get("to_user_id")])
    # A resend with the same request_id replays through send_message_once's unique claim (Communications'
    # tests; this fake DB has no unique index).
    assert [m["id"] for m in _client(db, OWNER).get(path).json()["items"]] == [linked[0]["id"]]


def test_the_owner_side_starting_a_message_is_held(on):
    """No stubs: the shared path's contacts are staff-only, so the owner side is told plainly, not 403'd by it."""
    db = _db()
    rid = _submit(db)
    for r in (_client(db, OWNER).get(f"{URL}/{rid}/messages/draft"),
              _client(db, OWNER).post(f"{URL}/{rid}/messages", json={
                  "request_id": "msg-own-01", "selected_recipient_ids": ["manager-1"],
                  "recipient_context_version": "v", "body": "Can it be Friday?"})):
        assert r.status_code == 403 and r.json()["detail"]["code"] == "owner_request_messages_held", r.text
    assert db.messages.rows == [] and db.message_send_commands.rows == []  # nothing claimed or sent


def test_the_draft_reaches_a_guardian_who_asked_through_the_minors_contact(on, monkeypatch):
    db = _db()
    db.seed(cor.COLLECTION, [{"_id": "g", "id": "g", "barn_id": "barn-1", "horse_id": "horse-2", "category": "service",
                              "status": "submitted", "requested_by": {"user_id": "parent-1"}, "created_at": "2026-10-31"}])

    async def scope(db_, user, horse_id):  # a minor owner's contact reaches the minor and their guardian
        return {"horse": {"id": horse_id}, "context_version": "v1", "contacts": [
            {"user_id": "minor-1", "name": "Minor", "relation": "owner", "recipient_ids": ["minor-1", "parent-1"]},
            {"user_id": "manager-2", "name": "Other", "relation": "barn_management", "recipient_ids": ["manager-2"]}]}
    monkeypatch.setattr("core.message_recipients.recipient_scope", scope)
    d = _client(db, MANAGER).get(f"{URL}/g/messages/draft").json()
    assert d["suggested_recipient_ids"] == ["minor-1"] and all("recipient_ids" not in c for c in d["contacts"])


def test_the_conversation_is_the_linked_messages_the_reader_can_see(on):
    db = _db()
    rid = _submit(db)
    db.seed("messages", [
        {"id": "m1", "barn_id": "barn-1", "care_owner_request_id": rid, "from_user_id": "owner-1",
         "to_user_id": "manager-1", "participant_user_ids": ["manager-1"], "created_at": "2026-11-01T10:00"},
        {"id": "m2", "barn_id": "barn-1", "care_owner_request_id": rid, "from_user_id": "manager-1",
         "to_user_id": "owner-1", "participant_user_ids": ["owner-1"], "created_at": "2026-11-01T11:00",
         "guardian_user_ids": ["private"]},
        {"id": "m3", "barn_id": "barn-1", "care_owner_request_id": rid, "from_user_id": "manager-1",
         "to_user_id": "trainer-1", "participant_user_ids": ["trainer-1"], "created_at": "2026-11-01T12:00"},
        {"id": "m4", "barn_id": "barn-1", "care_owner_request_id": "another", "from_user_id": "manager-1",
         "to_user_id": "owner-1", "participant_user_ids": ["owner-1"], "created_at": "2026-11-01T13:00"}])
    mine = _client(db, OWNER).get(f"{URL}/{rid}/messages").json()["items"]
    assert [m["id"] for m in mine] == ["m1", "m2"] and "guardian_user_ids" not in mine[1]
    assert [m["id"] for m in _client(db, MANAGER).get(f"{URL}/{rid}/messages").json()["items"]] == ["m1", "m2", "m3"]
    assert _client(db, GROOM).get(f"{URL}/{rid}/messages").status_code == 404
