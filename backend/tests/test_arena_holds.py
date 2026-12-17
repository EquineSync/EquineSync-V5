"""FF-19-R001/R004/R006/R008: unknown times and unconfigured shared capacity
are held for review, every arena request names a start time, a decline
without a note says so, and (behind FACILITY_FEATURES=arena_notices) the
requester is told the decision in-app.
"""
from __future__ import annotations

import pytest

from core.auth import create_token
from routes.backlog import _classify_arena_conflicts

BARN = "barn_ah"


def _h(user_id, role):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def block(id_, start, end, **data):
    return {"id": id_, "data": {"arena_name": "Indoor", "date": "2026-11-01", "start_time": start, "end_time": end, **data}}


def proposed(start="09:00", end="10:00", **data):
    return {"arena_name": "Indoor", "date": "2026-11-01", "start_time": start, "end_time": end, **data}


@pytest.fixture
def holds(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_holds")


def test_without_the_switch_classification_is_unchanged():
    assert _classify_arena_conflicts(proposed(start="", end=""), [])["state"] == "clear"
    assert _classify_arena_conflicts(proposed(), [block("b1", "", "")])["state"] == "clear"
    rows = [block("b1", "09:00", "10:00", booking_mode="shared_arena")]
    assert _classify_arena_conflicts(proposed(booking_mode="shared_arena"), rows)["state"] == "allowed_overlap"


def test_unreadable_proposed_times_are_held_not_clear(holds):
    result = _classify_arena_conflicts(proposed(start="", end=""), [])
    assert result["state"] == "review_required" and result["reason"] == "times_unknown"
    assert _classify_arena_conflicts(proposed(start="10:00", end="09:00"), [])["reason"] == "times_unknown"


def test_a_same_day_booking_with_unreadable_times_is_shown_and_held(holds):
    result = _classify_arena_conflicts(proposed(), [block("b1", "", "")])
    assert result["requires_review"] is True and result["reason"] == "times_unknown"
    assert result["overlaps"][0]["times_unknown"] is True
    # Another arena or another day is not affected.
    assert _classify_arena_conflicts(proposed(), [{"id": "b2", "data": {"arena_name": "Outdoor", "date": "2026-11-01"}}])["state"] == "clear"


def test_shared_arena_without_any_capacity_is_held(holds):
    rows = [block("b1", "09:00", "10:00", booking_mode="shared_arena")]
    result = _classify_arena_conflicts(proposed(booking_mode="shared_arena"), rows)
    assert result["state"] == "review_required" and result["reason"] == "capacity_not_configured"
    fits = _classify_arena_conflicts(proposed(booking_mode="shared_arena", capacity_limit=4, capacity_count=2),
                                     [block("b1", "09:00", "10:00", booking_mode="shared_arena", capacity_count=2)])
    assert fits["state"] == "allowed_overlap"
    # Other overlap allowances keep their meaning, and a lone shared booking is clear.
    assert _classify_arena_conflicts(proposed(booking_mode="warm_up"), rows)["state"] == "allowed_overlap"
    assert _classify_arena_conflicts(proposed(booking_mode="shared_arena"), [])["state"] == "clear"


def test_an_override_reason_still_admits_a_held_booking(holds):
    result = _classify_arena_conflicts(proposed(start="", end="", conflict_override_reason="All-day clinic, arena closed"), [])
    assert result["state"] == "override_accepted"


@pytest.fixture
def seeded(isolated_app_database, monkeypatch):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Holds Barn", "status": "active"})
    for uid, role in (("ah_admin", "admin"), ("ah_owner", "horse_owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "horse_ah", "barn_id": BARN, "name": "Comet", "status": "active", "owner_user_id": "ah_owner"})
    return db


REQUEST = {"horse_id": "horse_ah", "type": "arena_use", "details": "Schooling", "arena_name": "Indoor",
           "requested_date": "2026-11-02", "requested_time": "09:00", "rental_duration": "half_day"}


def test_every_arena_request_names_a_start_time(client, seeded):
    owner = _h("ah_owner", "horse_owner")
    for duration in ("half_day", "full_day", "1_hour"):
        r = client.post("/api/service-requests", headers=owner, json={**REQUEST, "rental_duration": duration, "requested_time": None})
        assert r.status_code == 422 and "Start time" in r.text
    assert client.post("/api/service-requests", headers=owner, json=REQUEST).status_code == 200
    for bad in ("9am", "09:00:00", "25:00"):
        assert client.post("/api/service-requests", headers=owner, json={**REQUEST, "requested_time": bad}).status_code == 422
    # A booking may not run past midnight, where its end time would wrap.
    late = client.post("/api/service-requests", headers=owner, json={**REQUEST, "rental_duration": "full_day", "requested_time": "16:00"})
    assert late.status_code == 422 and "same day" in late.text
    assert client.post("/api/service-requests", headers=owner,
                       json={**REQUEST, "rental_duration": "30_min", "requested_time": "23:00"}).status_code == 200


def test_a_decline_without_a_note_records_no_reason(client, seeded):
    sr = client.post("/api/service-requests", headers=_h("ah_owner", "horse_owner"), json=REQUEST).json()
    declined = client.post(f"/api/service-requests/{sr['id']}/decline", headers=_h("ah_admin", "admin"))
    assert declined.status_code == 200 and declined.json()["decline_reason"] is None
    assert seeded.notifications.count_documents({"user_id": "ah_owner"}) == 0  # notices are off by default


def test_with_notices_on_the_requester_is_told_once(client, seeded, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_notices")
    owner, admin = _h("ah_owner", "horse_owner"), _h("ah_admin", "admin")
    first = client.post("/api/service-requests", headers=owner, json=REQUEST).json()
    assert client.post(f"/api/service-requests/{first['id']}/approve", headers=admin).json()["status"] == "approved"
    second = client.post("/api/service-requests", headers=owner, json={**REQUEST, "requested_date": "2026-11-03"}).json()
    client.post(f"/api/service-requests/{second['id']}/decline", headers=admin, json={"reason": "Farrier day"})
    rows = sorted(seeded.notifications.find({"user_id": "ah_owner"}, {"_id": 0}), key=lambda r: r["event_type"])
    assert [r["event_type"] for r in rows] == ["service_request.arena_approved", "service_request.arena_declined"]
    assert "Farrier day" in rows[1]["summary"] and rows[0]["link"] == "/owner-portal"
    assert client.post(f"/api/service-requests/{second['id']}/decline", headers=admin).status_code == 409
    assert seeded.notifications.count_documents({"user_id": "ah_owner"}) == 2


def test_a_suspended_requester_gets_no_notice(client, seeded, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_notices")
    sr = client.post("/api/service-requests", headers=_h("ah_owner", "horse_owner"), json=REQUEST).json()
    seeded.users.update_one({"id": "ah_owner"}, {"$set": {"account_status": "suspended"}})
    assert client.post(f"/api/service-requests/{sr['id']}/decline", headers=_h("ah_admin", "admin")).status_code == 200
    assert seeded.notifications.count_documents({}) == 0


@pytest.mark.parametrize("action,decision", [("approve", "approved"), ("decline", "declined")])
def test_saved_decision_and_one_explicit_notice_retry(client, seeded, monkeypatch, action, decision):
    from pymongo.errors import WriteError
    from core import in_app_notices

    monkeypatch.setenv("FACILITY_FEATURES", "arena_notices")
    monkeypatch.setattr(in_app_notices, "_in_effect", lambda: False)
    admin = _h("ah_admin", "admin")
    owner = _h("ah_owner", "horse_owner")
    sr = client.post("/api/service-requests", headers=owner, json=REQUEST).json()["id"]
    adapter = "service_decision_portal"
    operation = "arena-decision-001"
    source = client.get("/api/editor-sources/" + adapter, params={"subject_id": BARN}, headers=admin)
    command = {"request_id": operation, "base_version": source.json()["source_version"],
               "context": {"subject_id": BARN, "source_version": "everyday-editor:v1"},
               "data": {"target_id": sr}}
    editor = f"/api/editor-commands/{adapter}/{action}"
    receipt = f"/api/arena-decision-notices/{adapter}/{action}/{operation}"
    original_write = in_app_notices.insert_one

    async def refuse_insert(*args, **kwargs):
        raise WriteError("synthetic insert refused", code=121)

    monkeypatch.setattr(in_app_notices, "insert_one", refuse_insert)
    saved = client.post(editor, headers=admin, json=command)
    assert saved.status_code == 200, saved.text
    assert saved.json()["result"]["notice_operation_id"] == operation
    assert saved.json()["result"]["status"] == decision
    stored = seeded.service_requests.find_one({"id": sr})
    assert stored["status"] == decision
    for _ in range(2):
        result = client.get(receipt, headers=admin)
        assert result.json() == {"id": sr, "status": decision, "notice_status": "failed", "retry_available": True}
    assert seeded.notifications.count_documents({}) == 0
    for other_id, barn in (("second_manager", BARN), ("foreign_manager", "another_barn")):
        other = {**seeded.users.find_one({"id": "ah_admin"}, {"_id": 0}),
                 "id": other_id, "email": other_id + "@example.test", "barn_id": barn}
        seeded.users.insert_one(other)
        headers = {"Authorization": f"Bearer {create_token(other_id, 'admin', barn)}"}
        assert client.get(receipt, headers=headers).status_code in (403, 404)
        assert client.post(receipt + "/retry", headers=headers).status_code in (403, 404)
    alternate = "approve" if action == "decline" else "decline"
    assert client.get(receipt.replace("/" + action + "/", "/" + alternate + "/"), headers=admin).status_code == 404
    assert client.get(receipt.replace(adapter, "service_decision_notice"), headers=admin).status_code == 404
    assert client.get(receipt, headers=owner).status_code in (403, 404)
    assert client.post(receipt + "/retry", headers=owner).status_code in (403, 404)
    monkeypatch.setenv("FACILITY_FEATURES", "")
    assert client.post(receipt + "/retry", headers=admin).status_code == 403
    # The decision's own receipt still names the notice operation it completed with; with notices off its read is refused.
    replay = client.get(f"/api/editor-commands/{adapter}/{action}/{operation}", headers=admin).json()
    assert replay["result"]["notice_operation_id"] == operation
    assert client.get(receipt, headers=admin).status_code == 404
    monkeypatch.setenv("FACILITY_FEATURES", "arena_notices")
    seeded.users.update_one({"id": "ah_owner"}, {"$set": {"account_status": "suspended"}})
    assert client.get(receipt, headers=admin).json()["retry_available"] is False
    assert client.post(receipt + "/retry", headers=admin).status_code == 403
    seeded.users.update_one({"id": "ah_owner"}, {"$set": {"account_status": "active"}})
    assert client.get(receipt, headers=admin).json()["retry_available"] is True
    monkeypatch.setattr(in_app_notices, "insert_one", original_write)
    assert client.post(receipt + "/retry", headers=admin).json()["notice_status"] == "delivered"
    assert client.post(receipt + "/retry", headers=admin).status_code == 409
    assert client.get(receipt, headers=admin).json()["notice_status"] == "delivered"
    current = seeded.service_requests.find_one({"id": sr})
    assert {k: v for k, v in current.items() if k != "arena_notice_receipt"} == {
        k: v for k, v in stored.items() if k != "arena_notice_receipt"}
    seeded.service_requests.update_one({"id": sr}, {"$unset": {"arena_notice_receipt": ""}})
    assert client.get(receipt, headers=admin).json()["notice_status"] == "delivered"
    assert seeded.notifications.count_documents({"event_id": sr}) == 1
    seeded.notifications.delete_one({"event_id": sr})
    assert client.get(receipt, headers=admin).json()["notice_status"] == "unknown"
    assert client.post(receipt + "/retry", headers=admin).status_code == 409
    assert seeded.notifications.count_documents({"event_id": sr}) == 0


def _command(client, headers, adapter, operation, request_id):
    source = client.get("/api/editor-sources/" + adapter, params={"subject_id": BARN}, headers=headers)
    return {"request_id": operation, "base_version": source.json()["source_version"],
            "context": {"subject_id": BARN, "source_version": "everyday-editor:v1"}, "data": {"target_id": request_id}}


@pytest.mark.parametrize("action,decision", [("approve", "approved"), ("decline", "declined")])
def test_with_notices_off_a_decision_is_saved_and_answered_as_before_notices(client, seeded, monkeypatch, action, decision):
    """With arena_notices off, neither the decision route nor the editor command writes or answers anything about
    notices: no receipt on the request, no notice status, no notice operation, and the decision names no screen."""
    monkeypatch.setenv("FACILITY_FEATURES", "")
    admin, owner = _h("ah_admin", "admin"), _h("ah_owner", "horse_owner")
    direct = client.post("/api/service-requests", headers=owner, json=REQUEST).json()["id"]
    answer = client.post(f"/api/service-requests/{direct}/{action}", headers=admin)
    assert answer.status_code == 200, answer.text
    # The saved row, nothing added, and without who it was raised as: that is for deleting an account, not for a screen.
    assert answer.json() == seeded.service_requests.find_one({"id": direct}, {"_id": 0, "requested_as": 0})
    assert answer.json()["status"] == decision
    assert not {"notice_status", "arena_notice_receipt", "recovery_decision"} & set(answer.json())

    adapter, operation = "service_decision_portal", "arena-off-0001"
    sr = client.post("/api/service-requests", headers=owner, json={**REQUEST, "requested_date": "2026-11-03"}).json()["id"]
    saved = client.post(f"/api/editor-commands/{adapter}/{action}", headers=admin,
                        json=_command(client, admin, adapter, operation, sr))
    assert saved.status_code == 200, saved.text
    assert saved.json()["result"] == {"id": sr, "status": decision}
    stored = seeded.service_requests.find_one({"id": sr})
    assert stored["recovery_decision"] == {"request_id": operation, "actor_id": "ah_admin"}
    assert "arena_notice_receipt" not in stored
    receipt = client.get(f"/api/editor-commands/{adapter}/{action}/{operation}", headers=admin).json()
    assert receipt["state"] == "completed" and receipt["result"] == {"id": sr, "status": decision}
    listed = client.get("/api/service-requests", headers=admin).json()
    assert {row["id"] for row in listed} == {direct, sr}
    assert not any({"arena_notice_receipt", "notice_status", "notice_operation_id"} & set(row) for row in listed)
    assert seeded.notifications.count_documents({}) == 0


def _lost_before_saving(client, monkeypatch, headers, adapter, action, command):
    """Sends a decision whose reply is lost before anything is saved: its receipt stays pending."""
    from fastapi import HTTPException
    from core import arena_admission
    from routes import operations

    async def outage(*args, **kwargs):
        raise HTTPException(503, "Injected outage")

    def no_clock():
        raise HTTPException(503, "Injected outage")

    with monkeypatch.context() as patched:
        patched.setattr(arena_admission, "approve_request", outage)
        patched.setattr(operations, "_now_utc", no_clock)
        assert client.post(f"/api/editor-commands/{adapter}/{action}", headers=headers, json=command).status_code == 503
    assert client.get(f"/api/editor-commands/{adapter}/{action}/{command['request_id']}",
                      headers=headers).json()["state"] == "pending"


@pytest.mark.parametrize("notices", ["arena_notices", ""])
@pytest.mark.parametrize("action,decision", [("approve", "approved"), ("decline", "declined")])
def test_a_lost_reply_completes_from_the_saved_decision_after_the_manager_is_fenced(client, seeded, monkeypatch,
                                                                                    notices, action, decision):
    """As before notices: a receipt read finishes from the decision this manager saved under the operation, without
    the fence that now keeps them from deciding on that horse; nothing is decided again."""
    from fastapi import HTTPException
    from core import audit, service_request_fence

    monkeypatch.setenv("FACILITY_FEATURES", notices)
    admin = _h("ah_admin", "admin")
    sr = client.post("/api/service-requests", headers=_h("ah_owner", "horse_owner"), json=REQUEST).json()["id"]
    adapter, operation = "service_decision_notice", "arena-lost-0001"
    original = audit.record

    async def lost_reply(*args, **kwargs):
        if kwargs.get("action") == "service_request." + decision:
            raise HTTPException(503, "Injected lost reply")
        return await original(*args, **kwargs)

    command = _command(client, admin, adapter, operation, sr)
    other = "decline" if action == "approve" else "approve"
    _lost_before_saving(client, monkeypatch, admin, adapter, other, command)
    monkeypatch.setattr(audit, "record", lost_reply)
    assert client.post(f"/api/editor-commands/{adapter}/{action}", headers=admin, json=command).status_code == 503
    monkeypatch.setattr(audit, "record", original)
    assert seeded.service_requests.find_one({"id": sr})["status"] == decision  # saved before the reply was lost

    async def fenced(db, user):
        return {"id": {"$in": []}}  # the manager may no longer decide on this request's horse

    monkeypatch.setattr(service_request_fence, "decision_clause", fenced)
    read = client.get(f"/api/editor-commands/{adapter}/{action}/{operation}", headers=admin)
    assert read.status_code == 200, read.text
    assert read.json()["state"] == "completed"
    assert read.json()["result"] == {"id": sr, "status": decision, **({"notice_operation_id": operation} if notices else {})}
    # The other action, sent under the same operation before this one, finds no decision of its kind.
    assert client.get(f"/api/editor-commands/{adapter}/{other}/{operation}", headers=admin).json()["state"] == "pending"


def _older_approval_with_its_reply_lost(client, seeded, monkeypatch, operation):
    """An approval whose booking was not written and whose reply was lost: its receipt is pending."""
    admin = _h("ah_admin", "admin")
    sr = client.post("/api/service-requests", headers=_h("ah_owner", "horse_owner"), json=REQUEST).json()["id"]
    adapter = "service_decision_portal"
    command = _command(client, admin, adapter, operation, sr)
    _lost_before_saving(client, monkeypatch, admin, adapter, "approve", command)
    return sr, command, f"/api/editor-commands/{adapter}/approve/{operation}"


def _saved_by_an_older_server(seeded, sr, operation):
    """What an older server left: the decision saved without the screen it came from, the booking not yet written."""
    from core.service_editor_commands import arena_reservation_data

    row = seeded.service_requests.find_one({"id": sr}, {"_id": 0})
    block = {"_id": "legacy-block", "id": "legacy-block", "barn_id": BARN, "data": arena_reservation_data(row)}
    seeded.service_requests.update_one({"id": sr}, {"$set": {
        "status": "approved", "approved_by_user_id": "ah_admin",
        "recovery_decision": {"request_id": operation, "actor_id": "ah_admin"},
        "arena_projection": {"state": "pending", "block": block}}})
    return block


def test_an_older_approval_whose_booking_was_not_written_is_finished_when_its_receipt_is_read(client, seeded, monkeypatch):
    """An approval saved before the operation named its screen, whose arena booking was not yet written, is
    finished by its receipt read, as it was before notices were added. Nothing else is approved."""
    admin = _h("ah_admin", "admin")
    operation = "arena-legacy-0001"
    sr, command, receipt = _older_approval_with_its_reply_lost(client, seeded, monkeypatch, operation)
    # A decline sent under the same operation while the request was still pending, its reply lost too.
    _lost_before_saving(client, monkeypatch, admin, "service_decision_portal", "decline", command)
    declined = receipt.replace("/approve/", "/decline/")
    _saved_by_an_older_server(seeded, sr, operation)
    read = client.get(receipt, headers=admin)
    assert read.status_code == 200, read.text
    assert read.json()["state"] == "completed" and read.json()["result"] == {"id": sr, "status": "approved"}
    assert [b["id"] for b in seeded.arena_schedule_blocks.find({"data.source_request_id": sr})] == ["legacy-block"]
    assert seeded.service_requests.find_one({"id": sr})["arena_projection"]["state"] == "complete"
    # The decline sent under the same operation finds no decline: its receipt stays pending.
    assert client.get(declined, headers=admin).json()["state"] == "pending"
    assert seeded.service_requests.find_one({"id": sr})["status"] == "approved"


def test_an_older_approval_whose_slot_was_taken_returns_to_review_when_its_receipt_is_read(client, seeded, monkeypatch):
    """If another booking took the slot meanwhile, the receipt read returns the request to review and writes no
    booking for it, as it did before notices were added."""
    admin = _h("ah_admin", "admin")
    operation = "arena-legacy-0002"
    sr, _command_body, receipt = _older_approval_with_its_reply_lost(client, seeded, monkeypatch, operation)
    block = _saved_by_an_older_server(seeded, sr, operation)
    seeded.arena_schedule_blocks.insert_one({"id": "taken", "barn_id": BARN,
                                             "data": {**block["data"], "source_request_id": "another_request"}})
    read = client.get(receipt, headers=admin)
    assert read.status_code == 200, read.text
    assert read.json()["state"] == "completed"
    assert read.json()["result"] == {"id": sr, "status": "reservation_review_required"}
    saved = seeded.service_requests.find_one({"id": sr})
    assert saved["status"] == "pending" and saved["arena_projection"]["state"] == "review_required"
    assert saved["last_approval_outcome"] == "reservation_review_required"
    assert seeded.arena_schedule_blocks.count_documents({"data.source_request_id": sr}) == 0
    assert [b["id"] for b in seeded.arena_schedule_blocks.find({})] == ["taken"]
