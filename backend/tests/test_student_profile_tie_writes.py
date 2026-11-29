"""#1736: the tie between a rider record or a lesson and a child's student profile is barn management's to write, and
it must name a current profile in the writer's barn.

The issue (28 Nov 2026): on create, ``student_profile_id`` must name a profile that exists, has not ended, and is in
the writer's barn; otherwise a plain refusal that writes nothing. The lead, 28 Nov 2026 16:04Z (on the issue): "the tie
is barn management's to make." Only admin, barn owner and barn manager may set it on a rider record or a lesson; from
a trainer, or anyone else, a request that sets it is refused and writes nothing, and the same request without the
field saves as before. And a family's view of a rider row leaves ``created_by`` out; staff still read it.

Where it is written (main bde4e079): a rider record only through ``POST /riders`` (Quick Add goes through the same
handler); a lesson's own id only in ``_prepare_lesson``, which builds the direct booking and the lesson an approved
request books from the approver's ``lesson`` body. No route changes either id after creation.

Real app and MongoDB (the lesson-request tests' fixture, with an admin, a barn owner, and profiles that have ended or
are in another barn added here).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token
from test_lesson_booking_requests import BARN, ask, db, decide, ok, opening  # noqa: F401 (db and opening are fixtures)

FAR = "barn_far"
START = (datetime.now(timezone.utc) + timedelta(days=5)).replace(hour=10, minute=0, second=0, microsecond=0).isoformat()
ROLES = {"admin_t": "admin", "owner_t": "barn_owner", "manager_br": "barn_manager", "trainer_br": "trainer",
         "groom_t": "groom", "rider_br": "rider", "guardian_br": "parent"}
MANAGEMENT = ("admin_t", "owner_t", "manager_br")
NOT_MANAGEMENT_WORDS = "Only barn management ties a {record} to a student profile."
NO_SUCH_PROFILE = "No current student profile in this barn has that id."


def h(user):
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def tie_db(db):
    for uid in ("admin_t", "owner_t", "groom_t"):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": f"Name {uid}", "role": ROLES[uid],
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})
    db.barns.insert_one({"id": FAR, "name": "Far", "status": "active", "timezone": "UTC"})
    db.student_profiles.insert_many([
        {"id": "s_live", "barn_id": BARN, "minor_status": "adult"},
        {"id": "s_far", "barn_id": FAR, "minor_status": "adult"},
        {"id": "s_deleted", "barn_id": BARN, "minor_status": "adult", "deleted_at": "2026-11-01T00:00:00+00:00"},
        {"id": "s_archived", "barn_id": BARN, "minor_status": "adult", "archived_at": "2026-11-01T00:00:00+00:00"},
        {"id": "s_inactive", "barn_id": BARN, "minor_status": "adult", "status": "inactive"},
    ])
    db.riders.update_one({"id": "r_a"}, {"$set": {"created_by": "manager_br", "created_at": "2026-11-01T00:00:00+00:00"}})
    return db


def add_rider(client, user, **fields):
    return client.post("/api/riders", headers=h(user), json={"full_name": "New Rider", "age": 30, **fields})


def book(client, user, **fields):
    return client.post("/api/lessons", headers=h(user), json={"rider_id": "r_a", "start_time": START, "duration_min": 45,
                                                               "trainer_id": "trainer_br", **fields})


def riders_named(db, name="New Rider"):
    return list(db.riders.find({"full_name": name}, {"_id": 0}))


def detail(response):
    body = response.json()
    return body.get("detail")


# ---------------------------------------------------------------- the rider record

@pytest.mark.parametrize("user", MANAGEMENT)
def test_management_ties_a_new_rider_record_to_a_current_profile_in_its_barn(client, tie_db, user):
    made = ok(add_rider(client, user, student_profile_id="s_live"))
    assert made["student_profile_id"] == "s_live"
    assert [r["student_profile_id"] for r in riders_named(tie_db)] == ["s_live"]


def test_a_trainer_who_sends_a_tie_on_a_new_rider_record_is_refused_and_nothing_is_written(client, tie_db):
    refused = add_rider(client, "trainer_br", student_profile_id="s_live")
    assert refused.status_code == 403, refused.text
    assert detail(refused) == NOT_MANAGEMENT_WORDS.format(record="rider record")
    assert riders_named(tie_db) == []


def test_a_trainers_tie_is_refused_whichever_id_it_names(client, tie_db):
    # The role is asked first: a trainer learns nothing about which ids are profiles in this barn or another.
    for profile in ("s_live", "s_far", "s_nobody", "s_deleted"):
        refused = add_rider(client, "trainer_br", student_profile_id=profile)
        assert (refused.status_code, detail(refused)) == (403, NOT_MANAGEMENT_WORDS.format(record="rider record")), profile
    assert riders_named(tie_db) == []


def test_a_trainers_new_rider_record_without_a_tie_saves_as_before(client, tie_db):
    made = ok(add_rider(client, "trainer_br"))
    rows = riders_named(tie_db)
    assert len(rows) == 1 and rows[0].get("student_profile_id") is None and rows[0]["created_by"] == "trainer_br"
    assert made["id"] == rows[0]["id"]


@pytest.mark.parametrize("blank", ["", "   ", None])
def test_an_empty_tie_is_no_tie_and_a_trainers_record_saves_with_none(client, tie_db, blank):
    made = ok(add_rider(client, "trainer_br", student_profile_id=blank))
    rows = riders_named(tie_db)
    assert len(rows) == 1 and rows[0]["student_profile_id"] is None and made["student_profile_id"] is None


def test_a_tie_is_stored_without_surrounding_spaces(client, tie_db):
    made = ok(add_rider(client, "manager_br", student_profile_id="  s_live  "))
    assert made["student_profile_id"] == "s_live"
    assert [r["student_profile_id"] for r in riders_named(tie_db)] == ["s_live"]


@pytest.mark.parametrize("profile", ["s_far", "s_nobody", "s_deleted", "s_archived", "s_inactive"])
def test_management_cannot_tie_a_rider_record_to_a_profile_that_is_not_current_in_its_barn(client, tie_db, profile):
    refused = add_rider(client, "manager_br", student_profile_id=profile)
    # One answer for another barn's profile, no profile and an ended one: a refusal says nothing about other barns.
    assert (refused.status_code, detail(refused)) == (422, NO_SUCH_PROFILE), refused.text
    assert riders_named(tie_db) == []


def test_a_quick_add_rider_with_a_trainers_tie_is_refused_cleanly_and_its_reference_is_free_again(client, tie_db):
    headers = {**h("trainer_br"), "X-Editor-Request-ID": "tie-quick-1"}
    body = {"full_name": "New Rider", "age": 30}
    refused = client.post("/api/riders", headers=headers, json={**body, "student_profile_id": "s_live"})
    assert refused.status_code == 403, refused.text
    # A clean refusal: Quick Add's marker, so the form is told and may try again; no attempt is held.
    assert refused.json() == {"detail": NOT_MANAGEMENT_WORDS.format(record="rider record"), "code": "quick_add_rejected"}
    assert riders_named(tie_db) == []
    saved = ok(client.post("/api/riders", headers=headers, json=body))
    assert [r["id"] for r in riders_named(tie_db)] == [saved["id"]]


def test_a_quick_add_lesson_with_a_trainers_tie_is_refused_cleanly_and_its_reference_is_free_again(client, tie_db):
    headers = {**h("trainer_br"), "X-Editor-Request-ID": "tie-quick-lesson-1"}
    body = {"rider_id": "r_a", "start_time": START, "duration_min": 45, "trainer_id": "trainer_br"}
    refused = client.post("/api/lessons", headers=headers, json={**body, "student_profile_id": "s_a"})
    assert refused.status_code == 403, refused.text
    assert refused.json() == {"detail": NOT_MANAGEMENT_WORDS.format(record="lesson"), "code": "quick_add_rejected"}
    assert tie_db.lessons.count_documents({}) == 0
    booked = ok(client.post("/api/lessons", headers=headers, json=body))
    assert [r["id"] for r in tie_db.lessons.find({}, {"_id": 0, "id": 1})] == [booked["id"]]


@pytest.mark.parametrize("profile", ["s_far", "s_deleted"])
def test_an_age_recorded_on_a_rider_record_whose_stored_tie_no_longer_stands_still_saves(client, tie_db, profile):
    # The issue: "an unchanged id on an unrelated edit still saves". A tie stored before #1736 (or by a trainer then) is
    # not checked again by an edit that does not set it; the age route is open to trainers and pins the id it read.
    tie_db.riders.insert_one({"id": "r_old", "barn_id": BARN, "full_name": "Old Tie", "student_profile_id": profile,
                              "created_by": "trainer_br", "created_at": "2026-10-01T00:00:00+00:00"})
    ok(client.put("/api/riders/r_old/age", headers=h("trainer_br"), json={"age": 30}))
    row = tie_db.riders.find_one({"id": "r_old"}, {"_id": 0})
    assert (row["student_profile_id"], row["age"]) == (profile, 30)


# ---------------------------------------------------------------- the lesson

@pytest.mark.parametrize("user", ["admin_t", "manager_br"])   # POST /lessons is training:write: admin, manager, trainer
def test_management_ties_a_lesson_to_a_current_profile_in_its_barn(client, tie_db, user):
    lesson = ok(book(client, user, student_profile_id="s_a"))
    assert tie_db.lessons.find_one({"id": lesson["id"]}, {"_id": 0})["student_profile_id"] == "s_a"


def test_a_trainer_who_sends_a_tie_on_a_lesson_is_refused_and_no_lesson_is_written(client, tie_db):
    refused = book(client, "trainer_br", student_profile_id="s_a")
    assert (refused.status_code, detail(refused)) == (403, NOT_MANAGEMENT_WORDS.format(record="lesson")), refused.text
    assert tie_db.lessons.count_documents({}) == 0
    assert tie_db.audit_log.count_documents({"action": "lesson.created"}) == 0


def test_a_trainers_lesson_without_a_tie_books_as_before(client, tie_db):
    lesson = ok(book(client, "trainer_br"))
    row = tie_db.lessons.find_one({"id": lesson["id"]}, {"_id": 0})
    assert row.get("student_profile_id") is None and row["created_by_user_id"] == "trainer_br"


@pytest.mark.parametrize("blank", ["", "   "])
def test_an_empty_tie_on_a_trainers_lesson_books_with_none(client, tie_db, blank):
    lesson = ok(book(client, "trainer_br", student_profile_id=blank))
    assert tie_db.lessons.find_one({"id": lesson["id"]}, {"_id": 0})["student_profile_id"] is None


def test_a_lessons_tie_is_stored_without_surrounding_spaces(client, tie_db):
    lesson = ok(book(client, "manager_br", student_profile_id=" s_a "))
    assert tie_db.lessons.find_one({"id": lesson["id"]}, {"_id": 0})["student_profile_id"] == "s_a"


def test_a_lesson_whose_stored_tie_no_longer_stands_can_still_be_cancelled(client, tie_db):
    tie_db.lessons.insert_one({"id": "l_old", "barn_id": BARN, "rider_id": "r_a", "trainer_id": "trainer_br",
                               "start_time": START, "duration_min": 45, "student_profile_id": "s_far"})
    ok(client.post("/api/lessons/l_old/cancel", headers=h("trainer_br"), json={"reason": "Weather"}))
    row = tie_db.lessons.find_one({"id": "l_old"}, {"_id": 0})
    assert row["student_profile_id"] == "s_far" and row.get("status") == "cancelled"


@pytest.mark.parametrize("profile", ["s_far", "s_nobody", "s_deleted", "s_archived", "s_inactive"])
def test_management_cannot_tie_a_lesson_to_a_profile_that_is_not_current_in_its_barn(client, tie_db, profile):
    refused = book(client, "manager_br", student_profile_id=profile)
    assert (refused.status_code, detail(refused)) == (422, NO_SUCH_PROFILE), refused.text
    assert tie_db.lessons.count_documents({}) == 0
    # Refused before the guardian gate. For a missing or another barn's id, main's gate read it as a student of unknown
    # age and wrote this row (the 422 above already fails there; this pins that the plain refusal writes none).
    assert tie_db.audit_log.count_documents({"action": "guardian_minor.workflow_blocked"}) == 0


def test_a_trainer_who_approves_a_request_with_a_tie_books_nothing_and_the_request_stays_pending(client, tie_db, opening):
    asked = ok(ask(client, opening))
    before = tie_db.lesson_booking_requests.find_one({"id": asked["id"]}, {"_id": 0})
    refused = decide(client, asked, user="trainer_br", decision="approve", lesson={"student_profile_id": "s_a"})
    assert (refused.status_code, detail(refused)) == (403, NOT_MANAGEMENT_WORDS.format(record="lesson")), refused.text
    assert tie_db.lessons.count_documents({}) == 0
    assert tie_db.lesson_booking_requests.find_one({"id": asked["id"]}, {"_id": 0}) == before   # still pending, unchanged
    assert before["status"] == "pending"
    assert tie_db.audit_log.count_documents({"action": "lesson_request.decided"}) == 0


def test_a_trainer_approves_the_same_request_without_a_tie(client, tie_db, opening):
    asked = ok(ask(client, opening))
    done = ok(decide(client, asked, user="trainer_br", decision="approve", lesson={}))
    row = tie_db.lessons.find_one({"id": done["lesson_id"]}, {"_id": 0})
    assert row.get("student_profile_id") is None


def test_management_approves_a_request_with_a_tie_to_a_current_profile(client, tie_db, opening):
    asked = ok(ask(client, opening))
    done = ok(decide(client, asked, user="manager_br", decision="approve", lesson={"student_profile_id": "s_a"}))
    assert tie_db.lessons.find_one({"id": done["lesson_id"]}, {"_id": 0})["student_profile_id"] == "s_a"


def test_management_cannot_approve_with_a_tie_to_another_barns_profile(client, tie_db, opening):
    asked = ok(ask(client, opening))
    before = tie_db.lesson_booking_requests.find_one({"id": asked["id"]}, {"_id": 0})
    refused = decide(client, asked, user="manager_br", decision="approve", lesson={"student_profile_id": "s_far"})
    assert (refused.status_code, detail(refused)) == (422, NO_SUCH_PROFILE), refused.text
    assert tie_db.lessons.count_documents({}) == 0
    assert tie_db.lesson_booking_requests.find_one({"id": asked["id"]}, {"_id": 0}) == before
    assert tie_db.audit_log.count_documents({"action": "lesson_request.decided"}) == 0


# ---------------------------------------------------------------- the rule itself, for every role

@pytest.mark.parametrize("role,allowed", [("admin", True), ("barn_owner", True), ("barn_manager", True),
                                          ("Barn_Manager", True), ("trainer", False), ("groom", False),
                                          ("working_student", False), ("rider", False), ("parent", False),
                                          ("owner", False), ("", False), (None, False)])
def test_only_management_roles_may_write_a_tie(role, allowed):
    # The role the request runs as: core/active_barn sets it from the active barn's membership before any route runs.
    import importlib
    import importlib.util
    assert importlib.util.find_spec("core.student_profile_ties") is not None, "the rule has no module of its own"
    rule = importlib.import_module("core.student_profile_ties")
    assert rule.may_write({"id": "u_x", "role": role, "barn_id": BARN}) is allowed


@pytest.mark.parametrize("role", ["groom", "trainer", "working_student"])
def test_a_delegated_capability_does_not_make_a_writer_management(role):
    # A delegation adds capabilities (core/permissions.has_capability), never a role: a groom covering training may
    # book lessons, but not tie one to a student profile.
    import importlib
    import importlib.util
    assert importlib.util.find_spec("core.student_profile_ties") is not None, "the rule has no module of its own"
    rule = importlib.import_module("core.student_profile_ties")
    delegate = {"id": "u_d", "role": role, "barn_id": BARN,
                "delegated_capabilities": ["training:write", "operations:write", "health:write"]}
    assert rule.may_write(delegate) is False


# ---------------------------------------------------------------- what a family is shown

def test_a_family_is_not_shown_who_made_a_rider_record(client, tie_db):
    staff = next(r for r in ok(client.get("/api/riders", headers=h("manager_br"))) if r["id"] == "r_a")
    assert staff.get("created_by") == "manager_br"                         # management still reads it
    family = next(r for r in ok(client.get("/api/riders", headers=h("rider_br"))) if r["id"] == "r_a")
    assert "created_by" not in family
    assert family["full_name"] == "Ada" and family["student_profile_id"] == "s_a"   # the rest of the row is unchanged


def test_a_guardian_is_not_shown_who_made_their_wards_rider_record(client, tie_db):
    tie_db.riders.update_one({"id": "r_m"}, {"$set": {"created_by": "trainer_br"}})
    ward = next(r for r in ok(client.get("/api/riders", headers=h("guardian_br"))) if r["id"] == "r_m")
    assert "created_by" not in ward
    trainer = next(r for r in ok(client.get("/api/riders", headers=h("trainer_br"))) if r["id"] == "r_m")
    assert trainer.get("created_by") == "trainer_br"
