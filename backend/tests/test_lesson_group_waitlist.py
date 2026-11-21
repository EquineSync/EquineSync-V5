"""Single-date group waitlist intents: real API and transactional local MongoDB.

This slice enrolls, lists and withdraws family intent; it does not promote riders.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

import test_lesson_group_openings as gt

# Reuse the established real-app family/barn fixture and per-test current dates.
db = gt.db
_dates_now = gt._dates_now
URL = "/api/my-lessons/group-lessons/waitlist"
PUBLIC_FIELDS = {"id", "opening_id", "date", "rider_id", "status"}


def enroll(client, opening, *, user="rider_a", rider="r_a", request_id="wait-a-enroll-1", day=None, **extra):
    return client.post(URL, headers=gt.h(user), json={
        "request_id": request_id, "opening_id": opening["id"],
        "date": (day or gt.DAY3).isoformat(), "rider_id": rider, **extra})


def withdraw(client, entry, *, user="rider_a", request_id="wait-a-withdraw-1", **extra):
    return client.post(f"{URL}/{entry['id']}/withdraw", headers=gt.h(user),
                       json={"request_id": request_id, **extra})


def mine(client, user="rider_a"):
    return gt.ok(client.get(URL, headers=gt.h(user)))["entries"]


@pytest.fixture
def full(client, db):
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening, rider="r_b", user="rider_b"))
    gt.ok(gt.join(client, opening, rider="r_c", user="rider_c"))
    assert gt.booked(db) == ["r_b", "r_c"]
    return opening


def test_a_full_date_enrolls_one_family_intent_once_without_booking(client, db, full):
    result = gt.ok(enroll(client, full))
    assert set(result) == PUBLIC_FIELDS
    assert result == {"id": result["id"], "opening_id": full["id"],
                      "date": gt.DAY3.isoformat(), "rider_id": "r_a", "status": "waiting"}
    assert gt.ok(enroll(client, full)) == result
    assert mine(client) == [result]
    row = db.lesson_group_waitlist.find_one({"id": result["id"]})
    assert row["barn_id"] == gt.BARN and row["enrolled_by_user_id"] == "rider_a"
    assert type(row["sequence"]) is int and row["sequence"] > 0
    assert db.lesson_group_waitlist.count_documents({}) == 1
    assert db.lesson_group_waitlist_receipts.count_documents({}) == 1
    assert db.audit_log.count_documents({"action": "lesson_group.waitlisted"}) == 1
    assert gt.booked(db) == ["r_b", "r_c"]
    assert db.lessons.count_documents({}) == 2
    assert db.lesson_group_join_receipts.count_documents({}) == 2
    assert db.lesson_booking_requests.count_documents({}) == 0


def test_withdrawal_and_rejoining_preserve_history_and_get_a_later_sequence(client, db, full):
    first = gt.ok(enroll(client, full))
    first_sequence = db.lesson_group_waitlist.find_one({"id": first["id"]})["sequence"]
    withdrawn = gt.ok(withdraw(client, first))
    assert set(withdrawn) == PUBLIC_FIELDS and withdrawn == {**first, "status": "withdrawn"}
    assert gt.ok(withdraw(client, first)) == withdrawn and mine(client) == []
    assert gt.ok(enroll(client, full)) == first  # Immutable receipt, not a new queue position.
    assert db.lesson_group_waitlist.find_one({"id": first["id"]})["status"] == "withdrawn"
    second = gt.ok(enroll(client, full, request_id="wait-a-enroll-again"))
    second_row = db.lesson_group_waitlist.find_one({"id": second["id"]})
    assert second["id"] != first["id"] and second_row["sequence"] > first_sequence
    assert mine(client) == [second]
    assert db.audit_log.count_documents({"action": "lesson_group.waitlist_withdrawn"}) == 1
    assert db.lesson_group_waitlist.count_documents({"status": "waiting"}) == 1
    assert db.lessons.count_documents({}) == 2


@pytest.mark.parametrize("user,rider,status", [
    ("stranger_g", "r_a", 404), ("minor_g", "r_m", 403),
    ("trainer_g", "r_a", 403), ("rider_a", "r_b", 404),
])
def test_only_the_current_family_actor_can_enroll(client, db, full, user, rider, status):
    response = enroll(client, full, user=user, rider=rider)
    assert response.status_code == status, response.text
    assert db.lesson_group_waitlist.count_documents({}) == 0
    assert db.lesson_group_waitlist_receipts.count_documents({}) == 0


def test_a_current_guardian_enrolls_but_revoked_authority_cannot_read_replay_or_withdraw(client, db, full):
    entry = gt.ok(enroll(client, full, user="guardian_g", rider="r_m"))
    assert mine(client, "guardian_g") == [entry] and mine(client, "minor_g") == []
    db.guardian_links.update_one({"id": "gl_g"}, {"$set": {"status": "revoked"}})
    assert mine(client, "guardian_g") == []
    for response in [enroll(client, full, user="guardian_g", rider="r_m"), withdraw(client, entry, user="guardian_g")]:
        assert response.status_code == 404, response.text
    assert db.lesson_group_waitlist.find_one({"id": entry["id"]})["status"] == "waiting"
    assert db.lesson_group_waitlist_receipts.count_documents({}) == 1


@pytest.mark.parametrize("flags", ["", "lessons", "group_lessons"])
def test_both_switches_are_required_and_stored_intents_stay_unchanged(client, db, full, monkeypatch, flags):
    entry = gt.ok(enroll(client, full))
    monkeypatch.setenv("TRAINING_FEATURES", flags)
    for response in [client.get(URL, headers=gt.h()), enroll(client, full, request_id="wait-off-new"), withdraw(client, entry)]:
        assert response.status_code == 404, response.text
    assert db.lesson_group_waitlist.find_one({"id": entry["id"]})["status"] == "waiting"
    assert db.lesson_group_waitlist_receipts.count_documents({}) == 1
    assert gt.booked(db) == ["r_b", "r_c"]


@pytest.mark.parametrize("extra", [
    {"dates": ["2027-01-01"]}, {"sequence": -1}, {"status": "booked"},
    {"enrolled_by_user_id": "guardian_g"}, {"promoted_at": "2000-01-01T00:00:00Z"},
])
def test_enrollment_refuses_client_owned_order_authority_and_batch_fields(client, db, full, extra):
    response = enroll(client, full, **extra)
    assert response.status_code == 422, response.text
    assert db.lesson_group_waitlist.count_documents({}) == 0
    assert db.lesson_group_waitlist_receipts.count_documents({}) == 0


@pytest.mark.parametrize("field,value", [("request_id", True), ("opening_id", {"$ne": None}), ("date", []), ("rider_id", 12)])
def test_required_inputs_are_strict_scalars(client, db, full, field, value):
    body = {"request_id": "wait-invalid-field", "opening_id": full["id"], "date": gt.DAY3.isoformat(), "rider_id": "r_a"}
    body[field] = value
    response = client.post(URL, headers=gt.h(), json=body)
    assert response.status_code == 422, response.text
    assert db.lesson_group_waitlist.count_documents({}) == 0


@pytest.mark.parametrize("case,status,code", [
    ("not_run", 422, None), ("past", 422, None), ("blackout", 409, "blackout"),
    ("outside_horizon", 409, "outside_limits"), ("too_soon", 409, "outside_limits"),
    ("archived", 404, None), ("private", 404, None),
])
def test_only_an_available_eligible_group_date_can_be_waitlisted(client, db, full, case, status, code):
    opening, day = full, gt.DAY3
    if case == "not_run":
        day += timedelta(days=1)
    elif case == "past":
        day -= timedelta(weeks=1)
    elif case == "blackout":
        db.lesson_openings.update_one({"id": full["id"]}, {"$set": {"blackout_dates": [day.isoformat()]}})
    elif case == "outside_horizon":
        day += timedelta(weeks=2)
    elif case == "too_soon":
        db.lesson_openings.update_one({"id": full["id"]}, {"$set": {"notice_hours": 24 * 5}})
    elif case == "archived":
        db.lesson_openings.update_one({"id": full["id"]}, {"$set": {"status": "archived"}})
    else:
        opening = gt._private_opening_for_group_isolation(client, "private-not-waitlist")
    response = enroll(client, opening, day=day)
    assert response.status_code == status, response.text
    if code:
        assert gt.code(response) == code
    assert db.lesson_group_waitlist.count_documents({}) == 0


def test_a_future_eligible_start_is_visible_but_cannot_enroll_yet(client, db, full):
    starts = (gt.TODAY + timedelta(days=1)).isoformat()
    changed = gt.ok(gt.patch(client, full, eligible=[{"rider_id": "r_a", "starts_on": starts}]))
    assert gt.dates(client)[0]["opening_id"] == full["id"]
    response = enroll(client, changed)
    assert response.status_code == 409 and gt.code(response) == "group_not_started", response.text
    assert starts in response.text and db.lesson_group_waitlist.count_documents({}) == 0


def test_a_rider_not_on_the_list_cannot_enroll(client, db, full):
    changed = gt.ok(gt.patch(client, full, eligible=[{"rider_id": "r_b", "starts_on": None}]))
    response = enroll(client, changed)
    assert response.status_code == 404 and response.json()["detail"] == "Opening not found", response.text
    assert db.lesson_group_waitlist.count_documents({}) == 0


def test_a_date_with_room_is_joined_normally_instead_of_waitlisted(client, db):
    opening = gt.ok(gt.make_group(client))
    response = enroll(client, opening)
    assert response.status_code == 409 and gt.code(response) == "group_not_full", response.text
    assert db.lesson_group_waitlist.count_documents({}) == 0
    assert gt.ok(gt.join(client, opening))["rider_id"] == "r_a"


def test_a_booked_rider_cannot_also_wait_for_the_same_date(client, db, full):
    response = enroll(client, full, user="rider_b", rider="r_b")
    assert response.status_code == 409 and gt.code(response) == "group_already_joined", response.text
    assert db.lesson_group_waitlist.count_documents({}) == 0


@pytest.mark.parametrize("case", ["cancelled_flag", "cancelled_status", "deleted", "other_date", "other_barn", "other_opening"])
def test_only_current_exact_occurrence_occupants_make_a_date_full(client, db, case):
    opening = gt.ok(gt.make_group(client))
    fields = {"group_opening_id": opening["id"], "group_date": gt.DAY3.isoformat()}
    if case == "cancelled_flag":
        fields["cancelled"] = True
    elif case == "cancelled_status":
        fields["status"] = "cancelled"
    elif case == "deleted":
        fields["deleted_at"] = "2026-01-01T00:00:00+00:00"
    elif case == "other_date":
        fields["group_date"] = (gt.DAY3 + timedelta(weeks=1)).isoformat()
    elif case == "other_barn":
        fields["barn"] = "barn_elsewhere"
    else:
        fields["group_opening_id"] = "another-group"
    for i in range(2):
        gt.lesson(db, f"unrelated-seat-{i}", rider=f"unrelated-rider-{i}", **fields)
    response = enroll(client, opening)
    assert response.status_code == 409 and gt.code(response) == "group_not_full", response.text
    assert db.lesson_group_waitlist.count_documents({}) == 0


def test_duplicate_active_intent_and_operation_key_reuse_are_refused(client, db, full):
    entry = gt.ok(enroll(client, full))
    duplicate = enroll(client, full, request_id="wait-duplicate-newkey")
    assert duplicate.status_code == 409 and gt.code(duplicate) == "group_already_waitlisted", duplicate.text
    reused = withdraw(client, entry, request_id="wait-a-enroll-1")
    assert reused.status_code == 409 and gt.code(reused) == "request_id_reused", reused.text
    assert mine(client) == [entry]
    assert db.lesson_group_waitlist_receipts.count_documents({}) == 1


def test_only_own_current_waiting_entries_are_listed_and_other_entries_cannot_be_withdrawn(client, db, full):
    entry = gt.ok(enroll(client, full))
    hidden = {**db.lesson_group_waitlist.find_one({"id": entry["id"]}, {"_id": 0}),
              "id": "foreign-waitlist-entry", "barn_id": "barn_elsewhere", "opening_id": "secret-foreign-group"}
    db.lesson_group_waitlist.insert_one(hidden)
    assert mine(client) == [entry] and mine(client, "rider_b") == []
    for user, target in [("rider_b", entry), ("rider_a", {"id": hidden["id"]})]:
        response = withdraw(client, target, user=user)
        assert response.status_code == 404, response.text
    assert "foreign" not in client.get(URL, headers=gt.h()).text
    assert db.lesson_group_waitlist.find_one({"id": entry["id"]})["status"] == "waiting"


@pytest.mark.parametrize("change", ["archive", "eligibility", "past"])
def test_current_family_can_withdraw_even_after_the_original_terms_change(client, db, full, change):
    entry = gt.ok(enroll(client, full))
    if change == "archive":
        db.lesson_openings.update_one({"id": full["id"]}, {"$set": {"status": "archived"}})
    elif change == "eligibility":
        db.lesson_openings.update_one({"id": full["id"]}, {"$set": {"eligible": []}})
    else:
        db.lesson_group_waitlist.update_one({"id": entry["id"]}, {"$set": {"date": (gt.TODAY - timedelta(days=1)).isoformat()}})
    assert gt.ok(withdraw(client, entry))["status"] == "withdrawn"
    assert mine(client) == []


def _race(two_attempts):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    start = Barrier(2)
    def run(fn):
        start.wait(timeout=20)
        return fn()
    with ThreadPoolExecutor(2) as pool:
        return list(pool.map(run, two_attempts))


def test_simultaneous_exact_enrollment_retries_share_one_entry_receipt_and_audit(client, db, full):
    answers = _race([lambda: enroll(client, full), lambda: enroll(client, full)])
    assert [r.status_code for r in answers] == [200, 200], [r.text for r in answers]
    assert answers[0].json() == answers[1].json()
    assert db.lesson_group_waitlist.count_documents({}) == 1
    assert db.lesson_group_waitlist_receipts.count_documents({}) == 1
    assert db.audit_log.count_documents({"action": "lesson_group.waitlisted"}) == 1


def test_two_current_guardians_racing_create_only_one_active_intent_for_the_ward(client, db, full, monkeypatch):
    monkeypatch.setitem(gt.ROLES, "guardian_two", "parent")
    db.users.insert_one({"id": "guardian_two", "email": "guardian_two@example.test", "full_name": "Second Guardian",
                         "role": "parent", "barn_id": gt.BARN, "email_verified": True,
                         "account_status": "active", "role_status": "active", "minor_status": "adult"})
    link = db.guardian_links.find_one({"id": "gl_g"}, {"_id": 0})
    db.guardian_links.insert_one({**link, "id": "gl_two", "guardian_user_id": "guardian_two"})
    answers = _race([lambda: enroll(client, full, user="guardian_g", rider="r_m", request_id="ward-intent-one"),
                     lambda: enroll(client, full, user="guardian_two", rider="r_m", request_id="ward-intent-two")])
    assert sorted(r.status_code for r in answers) == [200, 409], [r.text for r in answers]
    assert gt.code(next(r for r in answers if r.status_code == 409)) == "group_already_waitlisted"
    assert db.lesson_group_waitlist.count_documents({"rider_id": "r_m", "status": "waiting"}) == 1
    assert db.lesson_group_waitlist_receipts.count_documents({}) == 1


def test_simultaneous_withdrawal_retries_share_one_transition(client, db, full):
    entry = gt.ok(enroll(client, full))
    answers = _race([lambda: withdraw(client, entry), lambda: withdraw(client, entry)])
    assert [r.status_code for r in answers] == [200, 200], [r.text for r in answers]
    assert answers[0].json() == answers[1].json() == {**entry, "status": "withdrawn"}
    assert db.lesson_group_waitlist_receipts.count_documents({}) == 2
    assert db.audit_log.count_documents({"action": "lesson_group.waitlist_withdrawn"}) == 1


def test_current_authority_is_rechecked_after_the_initial_family_read(client, db, full, monkeypatch):
    from core import lesson_group_bookings as groups
    original = groups._family_authority
    reached = []
    async def revoke_before_transaction_authority(*args, **kwargs):
        if not reached:
            reached.append(True)
            db.guardian_links.update_one({"id": "gl_g"}, {"$set": {"status": "revoked"}})
        return await original(*args, **kwargs)
    monkeypatch.setattr(groups, "_family_authority", revoke_before_transaction_authority)
    response = enroll(client, full, user="guardian_g", rider="r_m")
    assert reached and response.status_code == 404, response.text
    assert db.lesson_group_waitlist.count_documents({}) == 0
    assert db.lesson_group_waitlist_receipts.count_documents({}) == 0


def test_fullness_is_rechecked_after_a_capacity_edit_before_the_opening_fence(client, db, full, monkeypatch):
    from core import lesson_group_waitlist as wl
    original = wl._fence_opening
    reached = []
    async def grow_before_fence(*args, **kwargs):
        if not reached:
            reached.append(True)
            db.lesson_openings.update_one({"id": full["id"]}, {"$set": {"capacity": 3}, "$inc": {"version": 1}})
        return await original(*args, **kwargs)
    monkeypatch.setattr(wl, "_fence_opening", grow_before_fence)
    response = enroll(client, full)
    assert reached and response.status_code == 409, response.text
    assert gt.code(response) in {"group_not_full", "opening_changed"}
    assert db.lesson_group_waitlist.count_documents({}) == 0


@pytest.mark.parametrize("operation,action", [("enroll", "lesson_group.waitlisted"), ("withdraw", "lesson_group.waitlist_withdrawn")])
def test_receipt_entry_and_success_audit_are_atomic_and_retryable(client, db, full, monkeypatch, operation, action):
    from core import lesson_group_waitlist as wl
    from fastapi import HTTPException
    entry = gt.ok(enroll(client, full)) if operation == "withdraw" else None
    original = wl._audit
    async def fail_selected_audit(*args, **kwargs):
        raise HTTPException(503, "Synthetic waitlist audit interruption")
    monkeypatch.setattr(wl, "_audit", fail_selected_audit)
    response = withdraw(client, entry) if entry else enroll(client, full)
    assert response.status_code == 503 and "Synthetic waitlist audit interruption" in response.text, response.text
    assert db.lesson_group_waitlist_receipts.count_documents({}) == (1 if entry else 0)
    assert db.lesson_group_waitlist.count_documents({}) == (1 if entry else 0)
    if entry:
        assert db.lesson_group_waitlist.find_one({"id": entry["id"]})["status"] == "waiting"
    assert db.audit_log.count_documents({"action": action}) == 0
    monkeypatch.setattr(wl, "_audit", original)
    done = gt.ok(withdraw(client, entry) if entry else enroll(client, full))
    assert done["status"] == ("withdrawn" if entry else "waiting")
    assert db.audit_log.count_documents({"action": action}) == 1
    assert db.lessons.count_documents({}) == 2


def _free_one_place(client, db):
    lesson = db.lessons.find_one({"rider_id": "r_b"})
    gt.ok(client.post(f"/api/lessons/{lesson['id']}/cancel", headers=gt.h("trainer_g"), json={"reason": "Synthetic freed place"}))
    assert gt.booked(db) == ["r_c"]


def test_manual_join_after_a_vacancy_atomically_settles_own_waiting_entry(client, db, full):
    entry = gt.ok(enroll(client, full))
    _free_one_place(client, db)
    joined = gt.ok(gt.join(client, full, rid="wait-manual-join"))
    row = db.lesson_group_waitlist.find_one({"id": entry["id"]})
    assert row["status"] == "booked" and row["lesson_id"] == joined["lesson_id"]
    assert mine(client) == [] and gt.booked(db) == ["r_a", "r_c"]
    assert gt.ok(gt.join(client, full, rid="wait-manual-join")) == joined
    assert gt.ok(enroll(client, full)) == entry
    refused = withdraw(client, entry)
    assert refused.status_code == 409 and gt.code(refused) == "group_waitlist_booked", refused.text
    assert db.audit_log.count_documents({"action": "lesson_group.waitlist_booked"}) == 1


def test_failed_direct_join_leaves_intent_waiting_and_retries_atomically(client, db, full, monkeypatch):
    from core import lesson_group_waitlist as wl
    from fastapi import HTTPException
    entry = gt.ok(enroll(client, full))
    _free_one_place(client, db)
    original = wl._audit
    async def fail_booked_audit(*args, **kwargs):
        raise HTTPException(503, "Synthetic waitlist booking interruption")
    monkeypatch.setattr(wl, "_audit", fail_booked_audit)
    response = gt.join(client, full, rid="wait-failed-manual-join")
    assert response.status_code == 503, response.text
    assert db.lesson_group_waitlist.find_one({"id": entry["id"]})["status"] == "waiting"
    assert gt.booked(db) == ["r_c"]
    assert db.lesson_group_join_receipts.count_documents({"request_id": "wait-failed-manual-join"}) == 0
    monkeypatch.setattr(wl, "_audit", original)
    joined = gt.ok(gt.join(client, full, rid="wait-failed-manual-join"))
    row = db.lesson_group_waitlist.find_one({"id": entry["id"]})
    assert row["status"] == "booked" and row["lesson_id"] == joined["lesson_id"]
    assert db.audit_log.count_documents({"action": "lesson_group.waitlist_booked"}) == 1


def test_fifo_is_server_ordered_and_rejoining_does_not_reclaim_a_place_in_line(client, db, full):
    first = gt.ok(enroll(client, full))
    second = gt.ok(enroll(client, full, user="guardian_g", rider="r_m", request_id="wait-minor-second"))
    gt.ok(withdraw(client, first))
    rejoined = gt.ok(enroll(client, full, request_id="wait-adult-third"))
    order = [db.lesson_group_waitlist.find_one({"id": item["id"]})["sequence"] for item in (first, second, rejoined)]
    assert order[0] < order[1] < order[2]
    assert mine(client) == [rejoined] and mine(client, "guardian_g") == [second]
    assert all(set(item) == PUBLIC_FIELDS for item in (first, second, rejoined))


def test_a_committed_native_cancel_after_the_full_snapshot_prevents_stale_enrollment(client, db, full, monkeypatch):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from core import lesson_group_waitlist as wl
    original = wl._fence_occupied
    reached, release = Event(), Event()
    calls = []
    async def pause_after_full_read(*args, **kwargs):
        if not calls:
            calls.append(True)
            reached.set()
            assert await asyncio.to_thread(release.wait, 20), "cancel race was not released"
        return await original(*args, **kwargs)
    monkeypatch.setattr(wl, "_fence_occupied", pause_after_full_read)
    booked = db.lessons.find_one({"rider_id": "r_b"})
    with ThreadPoolExecutor(2) as pool:
        waiting = pool.submit(enroll, client, full)
        try:
            assert reached.wait(20), "enrollment did not reach the full-snapshot fence"
            cancelled = pool.submit(client.post, f"/api/lessons/{booked['id']}/cancel", headers=gt.h("trainer_g"),
                                    json={"reason": "Synthetic snapshot race"}).result(timeout=20)
            assert cancelled.status_code == 200, cancelled.text
            assert db.lessons.find_one({"id": booked["id"]})["cancelled"] is True
        finally:
            release.set()
        response = waiting.result(timeout=30)
    assert response.status_code == 409 and gt.code(response) == "group_not_full", response.text
    assert gt.booked(db) == ["r_c"]
    assert db.lesson_group_waitlist.count_documents({}) == 0
    assert db.lesson_group_waitlist_receipts.count_documents({}) == 0
    assert db.audit_log.count_documents({"action": "lesson_group.waitlisted"}) == 0


def _make_trainer_a_guest(db):
    db.barns.insert_one({"id": "guest_trainer_home", "status": "active", "timezone": "UTC"})
    db.users.update_one({"id": "trainer_g"}, {"$set": {"barn_id": "guest_trainer_home"}})
    db.account_memberships.insert_one({
        "id": "guest_trainer_member", "compatibility_key": "group-guest-trainer", "user_id": "trainer_g",
        "source": "invite", "account_type": "facility", "account_id": gt.BARN, "barn_id": gt.BARN,
        "membership_status": "active", "role_status": "active", "role": "trainer"})


def test_a_current_guest_trainer_membership_supports_the_waitlist(client, db, full):
    _make_trainer_a_guest(db)
    entry = gt.ok(enroll(client, full))
    assert entry["status"] == "waiting"
    assert db.account_memberships.find_one({"id": "guest_trainer_member"})["membership_status"] == "active"


def test_guest_trainer_membership_revocation_after_resolution_is_rechecked(client, db, full, monkeypatch):
    from core import lesson_group_bookings as groups
    _make_trainer_a_guest(db)
    original = groups._fence_source
    reached = []
    async def revoke_at_guest_membership_fence(store, collection, query, session, seen):
        if collection == "account_memberships" and query.get("id") == "guest_trainer_member" and not reached:
            reached.append(True)
            db.account_memberships.update_one({"id": "guest_trainer_member"}, {"$set": {"membership_status": "inactive"}})
        return await original(store, collection, query, session, seen)
    monkeypatch.setattr(groups, "_fence_source", revoke_at_guest_membership_fence)
    response = enroll(client, full)
    assert reached, "resolved guest trainer membership was not fenced"
    assert response.status_code == 404 and response.json()["detail"] == "Opening not found", response.text
    assert db.lesson_group_waitlist.count_documents({}) == 0
    assert db.lesson_group_waitlist_receipts.count_documents({}) == 0
    assert db.lessons.count_documents({}) == 2


def test_waitlist_intents_do_not_change_private_opening_discovery(client, db, full, monkeypatch):
    private = gt._private_opening_for_group_isolation(client, "waitlist-private-isolation")
    before = gt._private_dates(client, private)
    gt.ok(enroll(client, full))
    assert gt._private_dates(client, private) == before
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    assert gt._private_dates(client, private) == before


@pytest.mark.parametrize("staff", ["trainer_g", "manager_g"])
def test_staff_substitution_settles_only_the_effective_riders_exact_waiting_intent(client, db, full, staff):
    entry = gt.ok(enroll(client, full))
    unrelated = gt.ok(enroll(client, full, user="guardian_g", rider="r_m", request_id="wait-sub-other-family"))
    later = gt.DAY3 + timedelta(weeks=1)
    gt.ok(gt.join(client, full, rider="r_b", user="rider_b", day=later))
    gt.ok(gt.join(client, full, rider="r_c", user="rider_c", day=later))
    other_date = gt.ok(enroll(client, full, request_id="wait-sub-other-date", day=later))
    lesson = db.lessons.find_one({"rider_id": "r_b", "group_date": gt.DAY3.isoformat()})
    response = client.post(f"/api/lessons/{lesson['id']}/substitute", headers=gt.h(staff),
                           json={"substitute_rider_id": "r_a", "reason": "Synthetic waitlisted replacement"})
    saved = gt.ok(response)
    assert saved["rider_id"] == "r_b" and saved["substitute_rider_id"] == "r_a"
    row = db.lesson_group_waitlist.find_one({"id": entry["id"]})
    assert row["status"] == "booked" and row["lesson_id"] == lesson["id"]
    assert db.lesson_group_waitlist.find_one({"id": unrelated["id"]})["status"] == "waiting"
    assert db.lesson_group_waitlist.find_one({"id": other_date["id"]})["status"] == "waiting"
    assert mine(client) == [other_date] and mine(client, "guardian_g") == [unrelated]
    assert db.audit_log.count_documents({"action": "lesson_group.waitlist_booked"}) == 1
    assert db.lessons.count_documents({}) == 4  # A substitution never inserts a replacement lesson.


def test_staff_substitution_and_waitlist_settlement_roll_back_together_on_bookkeeping_failure(client, db, full, monkeypatch):
    from core import lesson_group_waitlist as wl
    from fastapi import HTTPException
    entry = gt.ok(enroll(client, full))
    lesson = db.lessons.find_one({"rider_id": "r_b"})
    before_entry = db.lesson_group_waitlist.find_one({"id": entry["id"]})
    before_receipts = list(db.lesson_group_waitlist_receipts.find({}))
    before_events = db.lesson_training_events.count_documents({})
    original = wl._audit
    async def fail_booked_audit(*args, **kwargs):
        raise HTTPException(503, "Synthetic substitution bookkeeping interruption")
    monkeypatch.setattr(wl, "_audit", fail_booked_audit)
    response = client.post(f"/api/lessons/{lesson['id']}/substitute", headers=gt.h("trainer_g"),
                           json={"substitute_rider_id": "r_a", "reason": "Synthetic rollback proof"})
    assert response.status_code == 503 and "Synthetic substitution bookkeeping interruption" in response.text, response.text
    assert db.lessons.find_one({"id": lesson["id"]}) == lesson
    assert db.lesson_group_waitlist.find_one({"id": entry["id"]}) == before_entry
    assert list(db.lesson_group_waitlist_receipts.find({})) == before_receipts
    assert db.lesson_training_events.count_documents({}) == before_events
    assert db.audit_log.count_documents({"action": "lesson_group.waitlist_booked"}) == 0
    monkeypatch.setattr(wl, "_audit", original)
    done = gt.ok(client.post(f"/api/lessons/{lesson['id']}/substitute", headers=gt.h("trainer_g"),
                             json={"substitute_rider_id": "r_a", "reason": "Synthetic rollback proof"}))
    assert done["substitute_rider_id"] == "r_a"
    row = db.lesson_group_waitlist.find_one({"id": entry["id"]})
    assert row["status"] == "booked" and row["lesson_id"] == lesson["id"]
    assert db.audit_log.count_documents({"action": "lesson_group.waitlist_booked"}) == 1


def test_switch_off_preserves_normal_staff_substitution_without_settling_parked_intents(client, db, full, monkeypatch):
    entry = gt.ok(enroll(client, full))
    before = db.lesson_group_waitlist.find_one({"id": entry["id"]})
    lesson = db.lessons.find_one({"rider_id": "r_b"})
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    saved = gt.ok(client.post(f"/api/lessons/{lesson['id']}/substitute", headers=gt.h("trainer_g"),
                              json={"substitute_rider_id": "r_a", "reason": "Synthetic switch-off compatibility"}))
    assert saved["rider_id"] == "r_b" and saved["substitute_rider_id"] == "r_a"
    assert db.lesson_group_waitlist.find_one({"id": entry["id"]}) == before
    assert before["status"] == "waiting"
    assert client.get(URL, headers=gt.h()).status_code == 404
    assert db.audit_log.count_documents({"action": "lesson_group.waitlist_booked"}) == 0
