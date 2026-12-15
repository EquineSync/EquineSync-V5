"""FF-15-R003 round 1: group openings, the eligible list, joining a date, capacity and the same-group trainer rule.

Founder rulings: GP4/GP4b (19 Nov 10:39:15Z, the trainer keeps an eligible list per group, each rider with an optional
start date; a rider on it joins without a request; anyone else can't join and can't ask), G3 (18 Nov 23:52:59Z, names
shown by default, the trainer can turn them off; stored here, shown in round 3), C103 (a guardian acts for a minor).
Founder GL3/GL4 (19 Nov 11:53-11:54Z): one date at a time; a listed rider sees the group before their start date but cannot join yet.

Real app and MongoDB (a replica set: every join is one transaction). Dates are derived from today.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_grp"
ROLES = {"trainer_g": "trainer", "trainer_x": "trainer", "manager_g": "barn_manager", "rider_a": "rider", "rider_b": "rider",
         "rider_c": "rider", "minor_g": "rider", "guardian_g": "parent", "stranger_g": "parent"}
TODAY = datetime.now(timezone.utc).date()
DAY3 = TODAY + timedelta(days=3)


@pytest.fixture(autouse=True)
def _dates_now():
    """Dates are read when each test starts, not at import: a long run can cross midnight (UTC)."""
    global TODAY, DAY3
    TODAY = datetime.now(timezone.utc).date()
    DAY3 = TODAY + timedelta(days=3)


def h(user="rider_a"):
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], BARN)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    detail = response.json().get("detail")
    assert isinstance(detail, dict) and "code" in detail, response.text
    return detail["code"]


def slot(day=None, at="10:00"):
    return f"{(day or DAY3).isoformat()}T{at}:00+00:00"


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,group_lessons")
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "Group Barn", "status": "active", "timezone": "UTC"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": f"Name {uid}", "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active",
                            "minor_status": "minor_13_to_17" if uid == "minor_g" else "adult"})
    d.student_profiles.insert_many([
        {"id": "s_a", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_a"},
        {"id": "s_b", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_b"},
        {"id": "s_c", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_c"},
        {"id": "s_m", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": "minor_g"}])
    d.riders.insert_many([
        {"id": "r_a", "barn_id": BARN, "full_name": "Ada Amberly", "student_profile_id": "s_a", "minor_status": "adult"},
        {"id": "r_b", "barn_id": BARN, "full_name": "Bea Birch", "student_profile_id": "s_b", "minor_status": "adult"},
        {"id": "r_c", "barn_id": BARN, "full_name": "Cal Cobb", "student_profile_id": "s_c", "minor_status": "adult"},
        {"id": "r_m", "barn_id": BARN, "full_name": "Tia Thorn", "student_profile_id": "s_m", "minor_status": "minor_13_to_17"}])
    d.guardian_links.insert_one({"id": "gl_g", "barn_id": BARN, "guardian_user_id": "guardian_g", "student_profile_id": "s_m",
                                 "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    return d


def make_group(client, rid="grp-open-1", trainer="trainer_g", **over):
    body = {"request_id": rid, "weekday": DAY3.weekday(), "start": "10:00", "duration_min": 45,
            "valid_from": (TODAY - timedelta(days=14)).isoformat(), "notice_hours": 24, "horizon_days": 14,
            "group": True, "capacity": 2,
            "eligible": [{"rider_id": r, "starts_on": None} for r in ("r_a", "r_b", "r_c", "r_m")], **over}
    return client.post("/api/lesson-openings", headers=h(trainer), json=body)


@pytest.fixture
def group(client, db):
    return ok(make_group(client))


def join(client, opening, rider="r_a", user="rider_a", rid=None, day=None, **extra):
    return client.post("/api/my-lessons/group-lessons/join", headers=h(user), json={
        "request_id": rid or f"gj-{rider}-{(day or DAY3).isoformat()}", "opening_id": opening["id"],
        "date": (day or DAY3).isoformat(), "rider_id": rider, **extra})


def dates(client, user="rider_a", days=14):
    return ok(client.get(f"/api/my-lessons/group-lessons?days={days}", headers=h(user)))["dates"]


def patch(client, opening, user="trainer_g", rid="grp-patch-1", **body):
    return client.patch(f"/api/lesson-openings/{opening['id']}", headers=h(user),
                        json={"request_id": rid, "version": opening["version"], **body})


def lesson(db, lid, rider="r_x", trainer="trainer_g", start=None, minutes=45, barn=BARN, **extra):
    db.lessons.insert_one({"id": lid, "barn_id": barn, "rider_id": rider, "trainer_id": trainer, "duration_min": minutes,
                           "start_time": start or slot(), **extra})


def booked(db, day=None):
    return sorted(row["rider_id"] for row in db.lessons.find({"group_date": (day or DAY3).isoformat(), "cancelled": {"$ne": True}}))


# ---------------------------------------------------------------- the group opening (GP4b, G3)

def test_a_trainer_publishes_a_group_with_capacity_an_eligible_list_and_names_shown(client, db):
    made = ok(make_group(client, eligible=[{"rider_id": "r_b", "starts_on": DAY3.isoformat()}, {"rider_id": "r_a", "starts_on": None}]))
    assert made["group"] is True and made["capacity"] == 2 and made["show_names"] is True          # G3: shown by default
    assert made["eligible"] == [{"rider_id": "r_a", "starts_on": None}, {"rider_id": "r_b", "starts_on": DAY3.isoformat()}]
    assert made["audience"] == {"kind": "group"} and made["version"] == 1
    assert ok(make_group(client, eligible=[{"rider_id": "r_b", "starts_on": DAY3.isoformat()}, {"rider_id": "r_a", "starts_on": None}]))["id"] == made["id"]
    listed = ok(client.get("/api/lesson-openings", headers=h("trainer_g")))["openings"]
    assert [(o["id"], o["capacity"], o["show_names"]) for o in listed] == [(made["id"], 2, True)]
    assert ok(make_group(client, rid="grp-open-2", show_names=False, eligible=[]))["show_names"] is False


@pytest.mark.parametrize("over", [
    {"capacity": 1}, {"capacity": 31}, {"capacity": "3"}, {"capacity": True}, {"capacity": None},
    {"group": "yes"}, {"show_names": "no"},
    {"eligible": "r_a"}, {"eligible": [{"rider_id": "r_a"}, {"rider_id": "r_a"}]},
    {"eligible": [{"rider_id": "r_nobody"}]}, {"eligible": [{"rider_id": "r_a", "starts_on": "soon"}]},
    {"eligible": [{"rider_id": "r_a", "starts_on": None, "note": "x"}]}, {"eligible": [{"rider_id": {"$ne": None}}]},
    {"audience": {"kind": "all_riders"}},
])
def test_bad_groups_are_refused(client, db, over):
    assert make_group(client, **over).status_code == 422
    assert db.lesson_openings.count_documents({}) == 0


def test_group_fields_belong_to_a_group_only(client, db):
    body = {"request_id": "priv-open-1", "weekday": DAY3.weekday(), "start": "10:00", "duration_min": 45,
            "valid_from": TODAY.isoformat(), "audience": {"kind": "all_riders"}}
    for extra in ({"capacity": 3}, {"eligible": []}, {"show_names": True}, {"group": False, "capacity": 3}):
        assert client.post("/api/lesson-openings", headers=h("trainer_g"), json={**body, **extra}).status_code == 422
    private = ok(client.post("/api/lesson-openings", headers=h("trainer_g"), json={**body, "group": False}))
    assert "capacity" not in private and private["audience"] == {"kind": "all_riders"}
    assert patch(client, private, capacity=3).status_code == 422                      # a private opening has no capacity
    assert patch(client, private, eligible=[]).status_code == 422


def test_the_switch_keeps_every_group_field_off(client, db, monkeypatch):
    made = ok(make_group(client))
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    assert make_group(client, rid="grp-open-off").status_code == 422                  # nothing writes group fields
    assert ok(client.get("/api/lesson-openings", headers=h("trainer_g"))) == {"openings": []}
    assert patch(client, made, capacity=3).status_code == 422
    assert client.get("/api/my-lessons/group-lessons", headers=h()).status_code == 404
    assert join(client, made).status_code == 404
    assert ok(client.get("/api/my-lessons/find-a-time", headers=h()))["times"] == []    # never a private opening
    monkeypatch.setenv("TRAINING_FEATURES", "group_lessons")                          # needs lessons too
    assert client.get("/api/my-lessons/group-lessons", headers=h()).status_code == 404


def test_a_group_is_never_asked_for_held_or_found_as_a_private_time(client, db, group):
    """GP4b: anyone else can't ask; a rider on the list joins instead. GL3: one date at a time, so no standing hold."""
    assert ok(client.get("/api/my-lessons/find-a-time", headers=h()))["times"] == []
    asked = client.post("/api/my-lessons/booking-requests", headers=h(), json={
        "request_id": "grp-ask-1", "kind": "opening", "opening_id": group["id"], "date": DAY3.isoformat(), "rider_id": "r_a"})
    assert asked.status_code == 404 and db.lesson_booking_requests.count_documents({}) == 0
    held = client.post(f"/api/lesson-openings/{group['id']}/commitments", headers=h("trainer_g"),
                       json={"request_id": "grp-hold-1", "rider_id": "r_a", "starts_on": DAY3.isoformat()})
    assert held.status_code == 422 and "one date at a time" in held.json()["detail"]
    assert db.lesson_standing_commitments.count_documents({}) == 0


def test_the_trainer_keeps_the_list_capacity_and_names_and_each_edit_moves_the_version(client, db, group):
    changed = ok(patch(client, group, capacity=4, show_names=False,
                       eligible=[{"rider_id": "r_c", "starts_on": DAY3.isoformat()}]))
    assert (changed["capacity"], changed["show_names"], changed["version"]) == (4, False, 2)
    assert changed["eligible"] == [{"rider_id": "r_c", "starts_on": DAY3.isoformat()}]
    assert code(patch(client, group, rid="grp-patch-2", capacity=5)) == "opening_changed"   # stale version
    assert patch(client, changed, rid="grp-patch-3", audience={"kind": "all_riders"}).status_code == 422
    assert patch(client, changed, rid="grp-patch-4", group=False).status_code == 422
    assert patch(client, changed, rid="grp-patch-5", capacity=1).status_code == 422
    assert patch(client, changed, user="trainer_x", rid="grp-patch-6", capacity=5).status_code == 403
    assert ok(patch(client, changed, user="manager_g", rid="grp-patch-7", capacity=6))["capacity"] == 6


# ---------------------------------------------------------------- joining a date (GP4b, C103, every lesson check)

def test_an_eligible_rider_joins_a_date_and_one_lesson_is_booked_for_them(client, db, group):
    request_id = "gj-a-once"
    done = ok(join(client, group, rid=request_id))
    row = db.lessons.find_one({"id": done["lesson_id"]})
    assert (row["rider_id"], row["trainer_id"], row["start_time"], row["duration_min"]) == ("r_a", "trainer_g", slot(), 45)
    assert (row["group_opening_id"], row["group_date"], row["barn_id"]) == (group["id"], DAY3.isoformat(), BARN)
    assert done == {"lesson_id": row["id"], "opening_id": group["id"], "date": DAY3.isoformat(), "rider_id": "r_a",
                    "start_time": slot(), "duration_min": 45, "trainer_name": "Name trainer_g"}
    assert db.lesson_booking_requests.count_documents({}) == 0                       # no request: a join books
    assert ok(join(client, group, rid=request_id)) == done and db.lessons.count_documents({}) == 1  # same request, same lesson
    assert code(join(client, group, rid=request_id, day=DAY3 + timedelta(weeks=1))) == "request_id_reused"
    assert db.audit_log.find_one({"action": "lesson_group.joined"})["metadata"] == {
        "opening_id": group["id"], "date": DAY3.isoformat(), "rider_id": "r_a", "lesson_id": row["id"]}


def test_a_familys_join_is_not_asked_for_a_delegators_reach(client, db, group, monkeypatch):
    # #1780: a delegate's reach is asked of the writer's own booking (POST /lessons), not of a family's join, which
    # books through the same checks as the family. With the switch on and the delegation store unable to answer, the
    # join is as before.
    from core import delegation

    async def unanswering(*args, **kwargs):
        raise RuntimeError("the store cannot answer")
    monkeypatch.setenv("IDENTITY_FEATURES", "delegated_reach")
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering)
    done = ok(join(client, group, rid="gj-a-reach"))
    assert db.lessons.find_one({"id": done["lesson_id"]})["rider_id"] == "r_a"


def test_two_riders_share_the_trainer_on_the_same_group_date(client, db, group):
    ok(join(client, group))
    ok(join(client, group, rider="r_b", user="rider_b"))
    assert booked(db) == ["r_a", "r_b"]


@pytest.mark.parametrize("user,rider,status", [
    ("stranger_g", "r_a", 404),       # not a family member who may act for Ada (as asking: core/rider_profile's reader)
    ("minor_g", "r_m", 403),          # C103: a minor never joins by their own login
    ("trainer_g", "r_a", 403),        # staff book lessons directly
    ("rider_a", "r_b", 404),
])
def test_who_may_join(client, db, group, user, rider, status):
    assert join(client, group, rider=rider, user=user).status_code == status
    assert db.lessons.count_documents({}) == 0


@pytest.mark.parametrize("role", ["groom", "working_student"])
def test_work_roles_keep_the_staff_direct_booking_refusal(client, db, group, role, monkeypatch):
    uid = "work_group"
    monkeypatch.setitem(ROLES, uid, role)
    db.users.insert_one({"id": uid, "role": role, "barn_id": BARN, "email": f"{uid}@example.test",
                         "account_status": "active", "role_status": "active", "minor_status": "adult", "email_verified": True})
    response = join(client, group, rider="r_a", user=uid)
    assert response.status_code == 403
    assert response.json()["detail"] == "Staff book lessons directly; requests come from riders and their families."
    assert db.lessons.count_documents({}) == 0


def test_a_rider_not_on_the_list_cannot_join_or_see_the_group(client, db, group):
    ok(patch(client, group, eligible=[{"rider_id": "r_b", "starts_on": None}]))
    refused = join(client, group)
    assert refused.status_code == 404 and refused.json()["detail"] == "Opening not found"
    assert dates(client) == [] and db.lessons.count_documents({}) == 0
    assert [d["date"] for d in dates(client, "rider_b")][:1] == [DAY3.isoformat()]


def test_gl4_before_their_start_date_the_group_is_visible_but_cannot_be_joined(client, db, group):
    """Founder GL4: a listed rider sees the group before their start date; the refusal says when they may join."""
    starts_on = (TODAY + timedelta(days=1)).isoformat()
    ok(patch(client, group, eligible=[{"rider_id": "r_a", "starts_on": starts_on},
                                      {"rider_id": "r_b", "starts_on": TODAY.isoformat()}]))
    assert dates(client)[0]["opening_id"] == group["id"]
    refused = join(client, group)
    assert refused.status_code == 409 and starts_on in refused.text, refused.text
    assert db.lessons.count_documents({}) == 0
    assert dates(client, "rider_b")[0]["date"] == DAY3.isoformat()
    assert ok(join(client, group, rider="r_b", user="rider_b"))["rider_id"] == "r_b"


def test_a_guardian_joins_their_ward_once_the_lesson_consent_stands(client, db, group):
    from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope
    refused = join(client, group, rider="r_m", user="guardian_g")
    assert refused.status_code == 409 and code(refused) == "STUDENT_WORKFLOW_BLOCKED", refused.text
    assert db.lessons.count_documents({}) == 0
    db.guardian_workflow_consents.insert_one({
        "id": "consent_m", "barn_id": BARN, "student_profile_id": "s_m", "guardian_user_id": "guardian_g",
        "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope("s_m", WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})
    assert ok(join(client, group, rider="r_m", user="guardian_g", rid="gj-m-2"))["rider_id"] == "r_m"


def test_an_active_safety_stop_on_the_rider_books_nothing(client, db, group):
    db.safety_stops.insert_one({"id": "stop_g", "barn_id": BARN, "subject_type": "rider", "subject_id": "r_a",
                                "status": "active", "reason": "Fall"})
    refused = join(client, group)
    assert refused.status_code == 409 and "Safety Stop" in refused.json()["detail"]
    assert db.lessons.count_documents({}) == 0


@pytest.mark.parametrize("case", ["not_run", "past", "blackout", "outside_horizon", "too_soon", "unknown_field", "archived",
                                  "departed", "private"])
def test_a_date_that_cannot_be_joined_is_refused(client, db, group, case):
    day, extra = DAY3, {}
    if case == "not_run":
        day = DAY3 + timedelta(days=1)
    elif case == "past":
        day = DAY3 - timedelta(weeks=1)
    elif case == "blackout":
        group = ok(patch(client, group, blackout_dates=[DAY3.isoformat()]))
    elif case == "outside_horizon":
        day = DAY3 + timedelta(weeks=2)
    elif case == "too_soon":
        group = ok(patch(client, group, notice_hours=24 * 5))
    elif case == "unknown_field":
        extra = {"dates": [DAY3.isoformat()]}                                         # GL3: one date at a time
    elif case == "archived":
        group = ok(patch(client, group, status="archived"))
    elif case == "departed":
        db.users.update_one({"id": "trainer_g"}, {"$set": {"account_status": "disabled"}})
    elif case == "private":
        group = ok(client.post("/api/lesson-openings", headers=h("trainer_g"), json={
            "request_id": "priv-open-2", "weekday": DAY3.weekday(), "start": "10:00", "duration_min": 45,
            "valid_from": TODAY.isoformat(), "audience": {"kind": "all_riders"}}))
    refused = join(client, group, day=day, **extra)
    expected = {"not_run": 422, "past": 422, "blackout": 409, "outside_horizon": 409, "too_soon": 409, "unknown_field": 422,
                "archived": 404, "departed": 404, "private": 404}[case]
    assert refused.status_code == expected, refused.text
    if case in ("blackout", "outside_horizon", "too_soon"):
        assert code(refused) == ("blackout" if case == "blackout" else "outside_limits")
    assert db.lessons.count_documents({}) == 0


# ---------------------------------------------------------------- capacity, inside the booking's transaction

def test_a_full_date_takes_no_one_more_and_a_cancel_frees_a_place(client, db, group):
    ok(join(client, group))
    ok(join(client, group, rider="r_b", user="rider_b"))
    full = join(client, group, rider="r_c", user="rider_c")
    assert full.status_code == 409 and code(full) == "group_full", full.text
    assert booked(db) == ["r_a", "r_b"]
    db.lessons.update_one({"rider_id": "r_b"}, {"$set": {"cancelled": True, "status": "cancelled"}})
    assert ok(join(client, group, rider="r_c", user="rider_c", rid="gj-c-2"))["rider_id"] == "r_c"
    assert booked(db) == ["r_a", "r_c"]
    assert ok(join(client, group, rider="r_b", user="rider_b", day=DAY3 + timedelta(weeks=1)))  # another date has room


def test_a_cancelled_rider_may_join_the_same_date_again(client, db, group):
    first = ok(join(client, group))
    ok(client.post(f"/api/lessons/{first['lesson_id']}/cancel", headers=h("trainer_g"), json={"reason": "Sick horse"}))
    again = ok(join(client, group, rid="gj-a-again"))
    assert again["lesson_id"] != first["lesson_id"] and booked(db) == ["r_a"]


def test_two_joins_for_the_last_place_at_once_book_one(client, db, group):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    ok(join(client, group, rider="r_c", user="rider_c"))
    start = Barrier(2)

    def attempt(pair):
        start.wait(timeout=30)
        return join(client, group, rider=pair[0], user=pair[1])

    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(attempt, [("r_a", "rider_a"), ("r_b", "rider_b")]))
    assert sorted(r.status_code for r in answers) == [200, 409], [r.text for r in answers]
    assert [code(r) for r in answers if r.status_code == 409] == ["group_full"]
    assert len(booked(db)) == 2


def test_a_capacity_cut_and_a_join_meet_on_the_groups_fence(client, db):
    """A reachable capacity 3-to-2 cut and a join must not overfill the group.

    A current-capacity read may refuse as group_full; a stale opening version may
    refuse as opening_changed. Both are safe. The join must meet the held fence.
    """
    import threading
    import time
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    group = ok(make_group(client, capacity=3))
    ok(join(client, group))
    ok(join(client, group, rider="r_c", user="rider_c"))
    result = {}
    worker = None
    try:
        with db.client.start_session() as session:
            session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"))
            db.lesson_openings.update_one({"id": group["id"]}, {"$set": {"capacity": 2}, "$inc": {"version": 1}}, session=session)
            worker = threading.Thread(target=lambda: result.update(answer=join(client, group, rider="r_b", user="rider_b")))
            worker.start()
            time.sleep(1.5)
            assert worker.is_alive()  # waiting on the group's fence, never booking past the uncommitted cut
            session.commit_transaction()
    finally:
        if worker is not None:
            worker.join(30)
    assert worker is not None and not worker.is_alive(), "join worker did not finish"
    answer = result["answer"]
    assert answer.status_code == 409 and code(answer) in {"group_full", "opening_changed"}, answer.text
    assert booked(db) == ["r_a", "r_c"]


@pytest.mark.parametrize("stale", ["eligible", "start", "status", "group"])
def test_a_group_changed_since_the_first_checks_books_nothing(client, db, group, monkeypatch, stale):
    """The join reads the group again inside its transaction: a change the first checks missed refuses it."""
    from core import lesson_openings as lo
    before = db.lesson_openings.find_one({"id": group["id"]}, {"_id": 0})
    change = {"eligible": {"eligible": [{"rider_id": "r_b", "starts_on": None}]}, "start": {"start": "10:15"},
              "status": {"status": "archived"}, "group": {"group": False}}[stale]
    db.lesson_openings.update_one({"id": group["id"]}, {"$set": change, "$inc": {"version": 1}})
    real = lo._opening

    async def first_read_stale(database, user, opening_id, session=None):
        row = await real(database, user, opening_id, session=session)
        return dict(before) if session is None else row
    monkeypatch.setattr(lo, "_opening", first_read_stale)
    refused = join(client, group)
    assert refused.status_code == 409 and code(refused) == "opening_changed", refused.text
    assert db.lessons.count_documents({}) == 0
    assert db.lesson_group_join_receipts.count_documents({}) == 0
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == 0


# ---------------------------------------------------------------- the trainer overlap: this group, date and time only

def test_the_trainers_private_lesson_then_refuses_a_join(client, db, group):
    """Narrower than the calendar import's rule (#1574), which lets any lesson at this barn share the trainer."""
    lesson(db, "l_private", rider="r_x")
    refused = join(client, group)
    assert code(refused) == "trainer_busy", refused.text
    assert db.lessons.count_documents({}) == 1


def test_another_groups_date_at_the_same_time_refuses_a_join(client, db, group):
    other = ok(make_group(client, rid="grp-open-other"))
    ok(join(client, other, rider="r_b", user="rider_b", rid="gj-other-b"))
    assert code(join(client, group)) == "trainer_busy"
    assert booked(db) == ["r_b"]


def test_a_lesson_of_this_group_moved_to_another_time_refuses_a_join(client, db, group):
    ok(join(client, group, rider="r_b", user="rider_b"))
    db.lessons.update_one({"rider_id": "r_b"}, {"$set": {"start_time": slot(at="10:15")}})
    assert code(join(client, group)) == "trainer_busy"


def test_a_planned_ride_or_teaching_at_another_barn_refuses_a_join(client, db, group):
    ok(join(client, group, rider="r_b", user="rider_b"))
    db.barns.insert_one({"id": "barn_away", "name": "Away Barn", "status": "active", "timezone": "UTC"})
    db.account_memberships.insert_one({"id": "m_away", "user_id": "trainer_g", "barn_id": "barn_away", "account_id": "barn_away",
                                       "account_type": "facility", "membership_status": "active", "source": "invite",
                                       "role": "trainer"})
    lesson(db, "l_away", rider="r_far", barn="barn_away", start=slot(at="10:30"), rider_name="Far Away Rider")
    refused = join(client, group)
    assert code(refused) == "trainer_busy", refused.text
    assert "Far Away" not in refused.text and "Away Barn" not in refused.text
    assert booked(db) == ["r_b"]


def test_a_training_session_that_day_only_warns(client, db, group):
    db.training.insert_one({"id": "t_day", "barn_id": BARN, "trainer_id": "trainer_g", "horse_id": "h_none", "date": DAY3.isoformat()})
    ok(join(client, group))
    assert booked(db) == ["r_a"]


def test_the_riders_own_clash_still_refuses(client, db, group):
    ok(join(client, group))
    assert code(join(client, group, rid="gj-a-twice")) == "rider_busy"                # the same rider, the same date
    lesson(db, "l_b_elsewhere", rider="r_b", trainer="trainer_x", start=slot(at="10:30"))
    assert code(join(client, group, rider="r_b", user="rider_b")) == "rider_busy"
    assert booked(db) == ["r_a"]


def test_a_request_approval_never_shares_the_trainer_with_a_group(client, db, group):
    """The same-group rule is the join's alone: an approved request at the group's time is still trainer_busy."""
    ok(join(client, group))
    req = ok(client.post("/api/my-lessons/booking-requests", headers=h("rider_c"), json={
        "request_id": "grp-extra-c", "kind": "extra", "trainer_user_id": "trainer_g", "start_time": slot(), "duration_min": 45,
        "rider_id": "r_c"}))
    refused = client.post(f"/api/lesson-booking-requests/{req['id']}/decision", headers=h("trainer_g"),
                          json={"request_id": "grp-dec-c", "version": req["version"], "decision": "approve"})
    assert code(refused) == "trainer_busy", refused.text
    assert booked(db) == ["r_a"] and db.lessons.count_documents({}) == 1


# ---------------------------------------------------------------- what the trainer may change while riders are booked

@pytest.mark.parametrize("edit", ["start", "weekday", "duration_min", "status", "valid_to", "valid_from"])
def test_what_a_booked_date_relies_on_cannot_change_under_it(client, db, group, edit):
    # All date-relative values follow the per-test clock, including a run crossing UTC midnight.
    body = {"start": {"start": "11:00"}, "weekday": {"weekday": (DAY3.weekday() + 1) % 7},
            "duration_min": {"duration_min": 60}, "status": {"status": "archived"},
            "valid_to": {"valid_to": (DAY3 - timedelta(days=1)).isoformat()},
            "valid_from": {"valid_from": (DAY3 + timedelta(days=1)).isoformat()}}[edit]
    ok(join(client, group))
    refused = patch(client, group, **body)
    assert refused.status_code == 409 and code(refused) == "group_has_bookings", refused.text
    db.lessons.update_one({"rider_id": "r_a"}, {"$set": {"cancelled": True, "status": "cancelled"}})
    assert ok(patch(client, group, rid="grp-patch-after", **body))["version"] == 2


def test_capacity_cannot_go_below_a_booked_date(client, db):
    group = ok(make_group(client, capacity=3))
    ok(join(client, group))
    ok(join(client, group, rider="r_b", user="rider_b"))
    ok(join(client, group, rider="r_c", user="rider_c"))
    refused = patch(client, group, capacity=2)  # valid capacity, below the three booked riders
    assert refused.status_code == 409 and code(refused) == "capacity_below_booked", refused.text
    assert ok(patch(client, group, rid="grp-patch-up", capacity=4))["capacity"] == 4


def test_the_list_and_names_change_freely_and_a_booked_lesson_stays(client, db, group):
    ok(join(client, group))
    changed = ok(patch(client, group, eligible=[{"rider_id": "r_b", "starts_on": None}], show_names=False))
    assert changed["version"] == 2 and booked(db) == ["r_a"]                          # the list governs joining only


# ---------------------------------------------------------------- the family's group dates

def test_a_family_sees_their_group_dates_with_places_and_no_one_elses_name(client, db, group):
    seen = dates(client)
    assert [d["date"] for d in seen] == [DAY3.isoformat(), (DAY3 + timedelta(weeks=1)).isoformat()]
    assert seen[0] == {"opening_id": group["id"], "trainer_name": "Name trainer_g", "date": DAY3.isoformat(),
                       "start_time": slot(), "duration_min": 45, "capacity": 2, "places_left": 2,
                       "for_rider_ids": ["r_a"], "joined_rider_ids": []}
    ok(join(client, group))
    mine = dates(client)[0]
    assert (mine["places_left"], mine["for_rider_ids"], mine["joined_rider_ids"]) == (1, [], ["r_a"])
    theirs = dates(client, "rider_b")[0]
    assert (theirs["places_left"], theirs["for_rider_ids"], theirs["joined_rider_ids"]) == (1, ["r_b"], [])
    ok(join(client, group, rider="r_b", user="rider_b"))
    assert dates(client, "rider_c")[0]["places_left"] == 0
    text = client.get("/api/my-lessons/group-lessons", headers=h("rider_c")).text
    assert "Ada" not in text and "Bea" not in text and "r_a" not in text and "r_b" not in text


def test_only_those_who_may_join_see_group_dates(client, db, group):
    assert dates(client, "stranger_g") == [] and dates(client, "minor_g") == []      # C103: the guardian acts
    assert {tuple(d["for_rider_ids"]) for d in dates(client, "guardian_g")} == {("r_m",)}
    assert client.get("/api/my-lessons/group-lessons", headers=h("trainer_g")).status_code == 403


def test_a_date_the_trainer_is_busy_or_off_is_not_offered(client, db, group):
    lesson(db, "l_private", rider="r_x")
    ok(patch(client, group, blackout_dates=[(DAY3 + timedelta(weeks=1)).isoformat()]))
    assert dates(client) == []
    assert dates(client, days=30) == []                                              # the horizon bounds it too


# Group-only effects stay isolated from the existing private-opening surface.
def _private_opening_for_group_isolation(client, request_id):
    return ok(client.post("/api/lesson-openings", headers=h("trainer_g"), json={
        "request_id": request_id, "weekday": DAY3.weekday(), "start": "11:00", "duration_min": 45,
        "valid_from": TODAY.isoformat(), "notice_hours": 24, "horizon_days": 14,
        "audience": {"kind": "all_riders"}}))


def _private_dates(client, opening):
    body = ok(client.get("/api/my-lessons/find-a-time?days=14", headers=h()))
    return [row["date"] for row in body["times"] if row["opening_id"] == opening["id"]]


def test_a_group_blackout_stops_affecting_private_times_when_the_group_switch_is_off(client, db, monkeypatch):
    ok(make_group(client, blackout_dates=[DAY3.isoformat()], eligible=[]))
    private = _private_opening_for_group_isolation(client, "private-group-blackout")
    # A trainer's day off is shared while its group is available.
    assert DAY3.isoformat() not in _private_dates(client, private)
    assert (DAY3 + timedelta(weeks=1)).isoformat() in _private_dates(client, private)
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    assert DAY3.isoformat() in _private_dates(client, private)


def test_many_group_openings_never_hide_a_private_time_from_the_family(client, db):
    # All group openings sort earlier (10:00) than the private opening (11:00), so its visibility is deterministic.
    for number in range(501):
        ok(make_group(client, rid=f"group-isolation-{number}", eligible=[]))
    private = _private_opening_for_group_isolation(client, "private-after-many-groups")
    assert _private_dates(client, private) == [DAY3.isoformat(), (DAY3 + timedelta(weeks=1)).isoformat()]


# Request identity and its result commit with the lesson, even when callers race.
def test_concurrent_retries_of_one_join_return_one_lesson_and_one_receipt(client, db, group):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    request_id = "gj-concurrent-same"
    start = Barrier(2)

    def attempt(_):
        start.wait(timeout=30)
        return join(client, group, rid=request_id)

    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(attempt, range(2)))
    assert [response.status_code for response in answers] == [200, 200], [r.text for r in answers]
    assert answers[0].json() == answers[1].json()
    lesson_id = answers[0].json()["lesson_id"]
    assert db.lessons.count_documents({}) == 1 and db.lessons.find_one({"id": lesson_id})
    assert db.lesson_group_join_receipts.count_documents({"barn_id": BARN, "request_id": request_id}) == 1
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == 1


def test_concurrent_reuse_of_a_join_key_for_different_dates_books_only_the_winner(client, db, group):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    request_id = "gj-concurrent-different"
    start = Barrier(2)

    def attempt(day):
        start.wait(timeout=30)
        return join(client, group, rid=request_id, day=day)

    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(attempt, [DAY3, DAY3 + timedelta(weeks=1)]))
    assert sorted(response.status_code for response in answers) == [200, 409], [r.text for r in answers]
    refused = next(response for response in answers if response.status_code == 409)
    assert code(refused) == "request_id_reused", refused.text
    winner = next(response.json() for response in answers if response.status_code == 200)
    assert db.lessons.count_documents({}) == 1
    assert db.lessons.find_one({"id": winner["lesson_id"]})["group_date"] == winner["date"]
    assert db.lesson_group_join_receipts.count_documents({"barn_id": BARN, "request_id": request_id}) == 1
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == 1


@pytest.mark.parametrize("shape", ["missing_duration", "null_duration", "text_duration", "naive_start"])
def test_a_valid_same_group_overlap_never_hides_an_unreadable_recorded_span(client, db, shape):
    """Explicit legacy corruption: another valid row must not hide an unreadable peer.

    The normal API does not create these shapes. Lenient booking-window defaults
    must not turn them into permission to share the trainer with a group.
    """
    group = ok(make_group(client, capacity=3, duration_min=60))
    ok(join(client, group))
    second = ok(join(client, group, rider="r_b", user="rider_b"))
    if shape == "missing_duration":
        db.lessons.update_one({"id": second["lesson_id"]}, {"$unset": {"duration_min": ""}})
    else:
        malformed = {"null_duration": {"duration_min": None}, "text_duration": {"duration_min": "60"},
                     "naive_start": {"start_time": f"{DAY3.isoformat()}T10:00:00"}}[shape]
        db.lessons.update_one({"id": second["lesson_id"]}, {"$set": malformed})
    seen = dates(client, user="rider_c")
    refused = join(client, group, rider="r_c", user="rider_c")
    assert refused.status_code == 409 and code(refused) == "trainer_busy", refused.text
    assert booked(db) == ["r_a", "r_b"]
    assert db.lesson_group_join_receipts.count_documents({}) == 2
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == 2
    assert DAY3.isoformat() not in {entry["date"] for entry in seen}
    assert (DAY3 + timedelta(weeks=1)).isoformat() in {entry["date"] for entry in seen}


def test_a_failed_settlement_rolls_back_lesson_receipt_and_audit_then_same_key_retries(client, db, group, monkeypatch):
    from fastapi import HTTPException
    from core import lesson_booking_writer
    real_book = lesson_booking_writer.book
    request_id = "gj-settlement-fault"
    revision = db.lesson_openings.find_one({"id": group["id"]}).get("group_join_revision")

    async def fail_after_settlement(router, fields, request, user, also, **options):
        async def fault(session, doc):
            await also(session, doc)  # real lesson receipt and audit writes, before the transaction commits
            raise HTTPException(503, "Synthetic settlement fault before commit")
        return await real_book(router, fields, request, user, fault, **options)

    monkeypatch.setattr(lesson_booking_writer, "book", fail_after_settlement)
    refused = join(client, group, rid=request_id)
    assert refused.status_code == 503, refused.text
    assert db.lessons.count_documents({}) == 0
    assert db.lesson_group_join_receipts.count_documents({}) == 0
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == 0
    assert db.lesson_openings.find_one({"id": group["id"]}).get("group_join_revision") == revision
    monkeypatch.setattr(lesson_booking_writer, "book", real_book)
    done = ok(join(client, group, rid=request_id))
    assert db.lessons.count_documents({"id": done["lesson_id"]}) == 1
    assert db.lesson_group_join_receipts.count_documents({"request_id": request_id}) == 1
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == 1


def test_a_concurrent_guardian_retry_rechecks_authority_before_returning_the_receipt(client, db, group, monkeypatch):
    """Both calls pass initial checks; the second reaches its transactional hook after revocation."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from core import lesson_booking_writer
    from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope
    db.guardian_workflow_consents.insert_one({
        "id": "consent_retry", "barn_id": BARN, "student_profile_id": "s_m", "guardian_user_id": "guardian_g",
        "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope("s_m", WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})
    real_book = lesson_booking_writer.book
    state = {"calls": 0}

    async def controlled_book(router, fields, request, user, also, **options):
        if "second_prepared" not in state:
            state["second_prepared"], state["first_committed"] = asyncio.Event(), asyncio.Event()
        index = state["calls"]
        state["calls"] += 1
        original_before = options["before"]

        async def controlled_before(session, doc):
            if index == 0:
                await asyncio.wait_for(state["second_prepared"].wait(), timeout=30)
            else:
                state["second_prepared"].set()
                await asyncio.wait_for(state["first_committed"].wait(), timeout=30)
                db.guardian_links.update_one({"id": "gl_g"}, {"$set": {"status": "revoked"}})
            return await original_before(session, doc)

        try:
            return await real_book(router, fields, request, user, also, **{**options, "before": controlled_before})
        finally:
            if index == 0:
                state["first_committed"].set()

    monkeypatch.setattr(lesson_booking_writer, "book", controlled_book)
    start = Barrier(2)

    def attempt(_):
        start.wait(timeout=30)
        return join(client, group, rider="r_m", user="guardian_g", rid="gj-guardian-retry")

    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(attempt, range(2)))
    assert state["calls"] == 2, "both requests must reach the real booking writer before the first commits"
    assert sum(response.status_code == 200 for response in answers) == 1, [r.text for r in answers]
    refused = next(response for response in answers if response.status_code != 200)
    assert refused.status_code in {403, 404, 409}, refused.text
    assert "lesson_id" not in refused.json()
    assert db.lessons.count_documents({}) == 1
    assert db.lesson_group_join_receipts.count_documents({"request_id": "gj-guardian-retry"}) == 1
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == 1


@pytest.mark.parametrize("opening_kind", ["private", "group"])
def test_publishing_a_new_blackout_after_a_join_reads_the_day_refuses_that_join(client, db, group, monkeypatch, opening_kind):
    """A new opening's day off must invalidate an older join snapshot, for private and group publishers alike."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from core import lesson_group_bookings as groups

    read_day, release_join = Event(), Event()
    real_slot = groups._slot

    async def pause_after_read(database, *args, **kwargs):
        result = await real_slot(database, *args, **kwargs)
        if kwargs.get("joining") and isinstance(database, groups._SessionDB) and not read_day.is_set():
            read_day.set()  # the join's snapshot has already read this day as open
            assert await asyncio.to_thread(release_join.wait, 30), "join was not released after the blackout committed"
        return result

    def publish_blackout():
        if opening_kind == "group":
            return make_group(client, rid="new-blackout-group", eligible=[], blackout_dates=[DAY3.isoformat()])
        return client.post("/api/lesson-openings", headers=h("trainer_g"), json={
            "request_id": "new-blackout-private", "weekday": DAY3.weekday(), "start": "11:00", "duration_min": 45,
            "valid_from": TODAY.isoformat(), "audience": {"kind": "all_riders"}, "blackout_dates": [DAY3.isoformat()]})

    monkeypatch.setattr(groups, "_slot", pause_after_read)
    with ThreadPoolExecutor(1) as pool:
        joining = pool.submit(join, client, group)
        try:
            assert read_day.wait(30), "join did not reach its in-session day-off check"
            published = ok(publish_blackout())
            assert published["blackout_dates"] == [DAY3.isoformat()]
        finally:
            release_join.set()
        refused = joining.result(timeout=30)
    assert refused.status_code == 409 and code(refused) == "blackout", refused.text
    assert db.lessons.count_documents({}) == 0
    assert db.lesson_group_join_receipts.count_documents({}) == 0
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == 0
    assert ok(publish_blackout())["id"] == published["id"]  # the publisher's retry retains its opening identity


@pytest.mark.parametrize("opening_kind", ["private", "group"])
def test_reactivating_a_retained_blackout_after_a_join_reads_the_day_refuses_that_join(client, db, group, monkeypatch, opening_kind):
    """An archived opening's retained day off cannot reappear behind a join's snapshot."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from core import lesson_group_bookings as groups

    if opening_kind == "group":
        day_off = ok(make_group(client, rid="reactivation-dayoff-group", eligible=[], blackout_dates=[DAY3.isoformat()]))
    else:
        day_off = ok(client.post("/api/lesson-openings", headers=h("trainer_g"), json={
            "request_id": "reactivation-dayoff-private", "weekday": DAY3.weekday(), "start": "11:00", "duration_min": 45,
            "valid_from": TODAY.isoformat(), "audience": {"kind": "all_riders"}, "blackout_dates": [DAY3.isoformat()]}))
    archived = ok(patch(client, day_off, rid=f"archive-dayoff-{opening_kind}", status="archived"))
    assert archived["status"] == "archived" and archived["blackout_dates"] == [DAY3.isoformat()]
    read_day, release_join = Event(), Event()
    real_slot = groups._slot

    async def pause_after_read(database, *args, **kwargs):
        result = await real_slot(database, *args, **kwargs)
        if kwargs.get("joining") and isinstance(database, groups._SessionDB) and not read_day.is_set():
            read_day.set()
            assert await asyncio.to_thread(release_join.wait, 30), "join was not released after reactivation committed"
        return result

    monkeypatch.setattr(groups, "_slot", pause_after_read)
    with ThreadPoolExecutor(2) as pool:
        joining = pool.submit(join, client, group)
        try:
            assert read_day.wait(30), "join did not reach its in-session day-off check"
            reactivating = pool.submit(patch, client, archived, rid=f"reactivate-dayoff-{opening_kind}", status="active")
            active = ok(reactivating.result(timeout=30))
            assert active["status"] == "active" and active["blackout_dates"] == [DAY3.isoformat()]
        finally:
            release_join.set()
        refused = joining.result(timeout=30)
    assert refused.status_code == 409 and code(refused) == "blackout", refused.text
    assert db.lessons.count_documents({}) == 0
    assert db.lesson_group_join_receipts.count_documents({}) == 0
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == 0
    replayed = ok(patch(client, archived, rid=f"reactivate-dayoff-{opening_kind}", status="active"))
    assert replayed["id"] == active["id"] and replayed["version"] == active["version"]
