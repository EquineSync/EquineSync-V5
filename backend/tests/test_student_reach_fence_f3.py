"""The fence (core/student_reach.py) on the training sites: the practice list and its history, a rider's profile and
program, assessment corrections, lesson horse choices, the two lesson AI drafts and practice photos. A staff member
withheld from a student gets each route's own answer for a record that isn't there, for every rider row of that
student, and still reaches the other student's rider.

Real Mongo (test_student_reach_fence.world). The two AI drafts' sources are called directly (their routes add the AI
workflow's account checks, not set up here), and so is the lesson request's rider check."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from core import ai_lesson_prep, ai_practice_checklist, lesson_booking_requests, lesson_horse_choice, practice_media
from core import practice_assignments as pa
from core import rider_assessments as ra
from routes.lesson_openings import build_router as openings_routes
from routes.practice_assignments import build_router as practice_routes
from routes.rider_rubric import build_router as rubric_routes
from test_student_reach_fence import BARN, seed, withhold, world  # noqa: F401 - world is a fixture

STAFF = {"mgr": "barn_manager", "mgr2": "barn_manager", "own": "barn_owner", "trn": "trainer"}
FENCED = ("r-teen", "r-teen-login")   # the withheld student's rider rows: one on their profile, one naming their login
RIDERS = (*FENCED, "r-other")
STAMP = "2026-12-01T10:00:00+00:00"
RIDER_MISSING = "Rider not found"


def person(who, role=None):
    return {"id": who, "role": role or STAFF[who], "barn_id": BARN}


async def staff_world(db, withheld="trn"):
    """The seed's barn, with trn training every rider and ``withheld`` withheld from sp-teen's student."""
    await db.barns.insert_one({"id": BARN, "name": "Fence Barn", "status": "active", "timezone": "UTC"})
    await db.users.update_many({}, {"$set": {"account_status": "active", "role_status": "active",
                                             "email_verified": True}})
    await db.riders.update_many({}, {"$set": {"trainer_id": "trn"}})
    await withhold(db, withheld)


async def call(db, routes, user, method, path, body=None):
    app = FastAPI()
    app.include_router(routes(db=db, get_current_user=lambda: user), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
        return await api.request(method, path, json=body)


def answer(response):
    return response.status_code, response.json()


async def refusal(pending):
    with pytest.raises(HTTPException) as refused:
        await pending
    return refused.value.status_code, refused.value.detail


# ------------------------------------------------------------ the practice list (core/practice_assignments._rider)

async def practice_rows(db):
    """One item on each rider's practice list, and one practice entry the family logged against it."""
    for rider in RIDERS:
        await db[pa.ITEMS].insert_one({
            "id": f"pri-{rider}", "barn_id": BARN, "rider_id": rider, "version": 1, "text_version": 1,
            "text": "Two-point, 3 x 1 minute", "order": 1, "status": "active", "versions": [], "trainer_user_id": "trn",
            "created_at": STAMP, "updated_at": STAMP, "create_request_id": f"seed-{rider}", "create_body_hash": "seed",
            "request_log": []})
        await db[pa.REPORTS].insert_one({
            "id": f"prr-{rider}", "barn_id": BARN, "rider_id": rider, "item_id": f"pri-{rider}", "item_version": 1,
            "practiced_on": "2026-12-01", "note": None, "reported_at": STAMP, "response": None,
            "request_id": f"seed-{rider}", "body_hash": "seed"})


# route: method, path, body (from the rider and a tag unique to the caller), the route's own not-found words
PRACTICE = {
    "add_item": ("POST", "/api/riders/{rider}/practice-items",
                 lambda rider, tag: {"request_id": f"add-{tag}", "text": "Sitting trot"}, RIDER_MISSING),
    "reorder": ("PUT", "/api/riders/{rider}/practice-order", lambda rider, tag: {"item_ids": [f"pri-{rider}"]},
                RIDER_MISSING),
    "staff_view": ("GET", "/api/riders/{rider}/practice", None, RIDER_MISSING),
    "history": ("GET", "/api/riders/{rider}/history", None, RIDER_MISSING),   # core/rider_history._reader
    "change_item": ("PATCH", "/api/practice-items/pri-{rider}",
                    lambda rider, tag: {"request_id": f"chg-{tag}", "version": 1, "order": 2}, "Item not found"),
    "respond": ("PUT", "/api/practice-reports/prr-{rider}/response",
                lambda rider, tag: {"text": "Well done.", "shared": False}, "Report not found"),
}


async def practice(db, who, route, rider):
    method, path, body, _ = PRACTICE[route]
    return await call(db, practice_routes, person(who), method, path.format(rider=rider),
                      body(rider, f"{who}-{rider}") if body else None)


async def practice_state(db):
    return [await db[name].find({}, {"_id": 0}).sort("id", 1).to_list(None) for name in (pa.ITEMS, pa.REPORTS)]


@pytest.mark.parametrize("route", sorted(PRACTICE))
def test_a_trainer_withheld_from_a_student_gets_each_practice_routes_own_not_found(world, monkeypatch,  # noqa: F811
                                                                                   route):
    monkeypatch.setenv("TRAINING_FEATURES", "practice")

    async def scenario(db):
        await staff_world(db)
        await practice_rows(db)
        before = await practice_state(db)
        missing = (404, {"detail": PRACTICE[route][3]})
        for rider in (*FENCED, "r-none"):   # r-none: a rider (or item) that isn't there
            got = await practice(db, "trn", route, rider)
            assert answer(got) == missing, (rider, got.text)
        assert await practice_state(db) == before
        for who, rider in (("trn", "r-other"), ("mgr", "r-teen")):
            got = await practice(db, who, route, rider)
            assert got.status_code == 200, (who, rider, got.text)
    world(scenario)


# ------------------------------------------------------------ a rider's profile (core/rider_profile._reader_rider)

@pytest.mark.parametrize("switches, path, missing, reached", [
    ("practice", "/api/riders/{}/profile", RIDER_MISSING, lambda body: body["rider"]["id"] == "r-other"),
    ("practice,rider_programs", "/api/riders/{}/program", "Not found",   # core/rider_programs.progress
     lambda body: body == {"can_manage": True, "current": None}),
], ids=["profile", "program-progress"])
def test_a_trainer_withheld_from_a_student_cant_open_their_riders_profile(world, monkeypatch,  # noqa: F811
                                                                           switches, path, missing, reached):
    monkeypatch.setenv("TRAINING_FEATURES", switches)

    async def scenario(db):
        await staff_world(db)
        for rider in (*FENCED, "r-none"):
            got = await call(db, practice_routes, person("trn"), "GET", path.format(rider))
            assert answer(got) == (404, {"detail": missing}), (rider, got.text)
        other = await call(db, practice_routes, person("trn"), "GET", path.format("r-other"))
        assert other.status_code == 200 and reached(other.json()), other.text
    world(scenario)


def test_a_lesson_request_tells_staff_withheld_from_the_rider_it_isnt_there(world):  # noqa: F811
    # Staff are sent to book directly, unless the rider is a withheld student's: then the rider isn't there.
    async def scenario(db):
        await staff_world(db)
        for rider in (*FENCED, "r-none"):
            assert await refusal(lesson_booking_requests._rider_to_ask_for(db, person("trn"), rider)) == (
                404, RIDER_MISSING), rider
        assert await refusal(lesson_booking_requests._rider_to_ask_for(db, person("trn"), "r-other")) == (
            403, "Staff book lessons directly; requests come from riders and their families.")
    world(scenario)


# ------------------------------------------------------------------ rider programs (core/rider_programs.command)

DEFINITION = {"name": "Arena practice", "discipline": "Flatwork", "levels": [
    {"id": "first", "name": "Introduction", "steps": [
        {"id": "care", "name": "Care routine", "category": "care"},
        {"id": "groom", "name": "Grooming routine", "category": "grooming"},
        {"id": "tack", "name": "Tack routine", "category": "tack_management"}]},
    {"id": "second", "name": "Next exercises",
     "steps": [{"id": "ride", "name": "Practice turns", "category": "riding"}]},
]}


async def enroll(db, program, rider):
    return await call(db, practice_routes, person("trn"), "POST", f"/api/riders/{rider}/program/enroll", {
        "request_id": f"enroll-{rider}", "expected_version": 0, "program_id": program, "revision": 1,
        "level_id": "first"})


def test_a_trainer_withheld_from_a_student_is_denied_as_for_a_rider_they_dont_train(world, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRAINING_FEATURES", "practice,rider_programs")

    async def scenario(db):
        await staff_world(db)
        await db.riders.insert_one({"id": "r-not-mine", "barn_id": BARN, "name": "Adult Rider", "trainer_id": "mgr",
                                    "minor_status": "adult"})
        made = await call(db, practice_routes, person("trn"), "POST", "/api/rider-programs",
                          {"request_id": "make-program", "expected_version": 0, "definition": DEFINITION})
        assert made.status_code == 200, made.text
        program = made.json()["program_id"]
        for rider in (*FENCED, "r-not-mine", "r-none"):
            got = await enroll(db, program, rider)
            assert answer(got) == (404, {"detail": "Not found"}), (rider, got.text)
        assert await db.rider_program_enrollments.count_documents({}) == 0
        other = await enroll(db, program, "r-other")
        assert other.status_code == 200 and other.json()["version"] == 1, other.text
        assert [row["rider_id"] async for row in db.rider_program_enrollments.find({})] == ["r-other"]
    world(scenario)


# ------------------------------------------------------------ assessments (core/rider_assessments._correction_source)

NO_VERSION = "version must be the whole-number version you last read."


async def assessments(db):
    """One signed assessment of each rider, by mgr."""
    for rider in RIDERS:
        await db[ra.ASSESSMENTS].insert_one({
            "id": f"ras-{rider}", "lineage_id": f"ras-{rider}", "version": 1, "barn_id": BARN, "rider_id": rider,
            "discipline": "flatwork", "level": 1, "date": "2026-12-01", "criteria": [], "all_secure": False,
            "assessor_user_id": "mgr", "assessor_basis": ra.MANAGEMENT, "signed_at": STAMP, "corrects_id": None,
            "correction_reason": None, "create_request_id": f"seed-{rider}", "create_body_hash": "seed"})


async def correct(db, who, rider):
    return await call(db, rubric_routes, person(who), "POST", f"/api/rider-assessments/ras-{rider}/corrections",
                      {"request_id": f"fix-{who}-{rider}"})


def test_a_manager_withheld_from_a_student_cant_correct_their_assessment(world, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRAINING_FEATURES", "assessments")

    async def scenario(db):
        await staff_world(db, withheld="mgr2")
        await assessments(db)
        before = await db[ra.ASSESSMENTS].find({}, {"_id": 0}).sort("id", 1).to_list(None)
        for rider in (*FENCED, "r-none"):   # ras-r-none: an assessment that isn't there
            got = await correct(db, "mgr2", rider)
            assert answer(got) == (404, {"detail": "Assessment not found"}), (rider, got.text)
        assert await db[ra.ASSESSMENTS].find({}, {"_id": 0}).sort("id", 1).to_list(None) == before
        # Past the fence the correction reads the version it was sent; none was, so it stops there.
        for who, rider in (("mgr2", "r-other"), ("mgr", "r-teen")):
            got = await correct(db, who, rider)
            assert answer(got) == (422, {"detail": NO_VERSION}), (who, rider, got.text)
    world(scenario)


# ------------------------------------------------------------ lesson horse choices (core/lesson_horse_choice._rider)

CHOICE = {"enabled": True, "horse_ids": [], "version": 0}


def test_a_trainer_withheld_from_a_student_cant_read_or_set_their_lesson_horses(world, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,lesson_horse_choice")

    async def scenario(db):
        await staff_world(db)
        trn = person("trn")
        for rider in (*FENCED, "r-none"):
            read = await call(db, openings_routes, trn, "GET", f"/api/lesson-horse-choices/{rider}")
            saved = await call(db, openings_routes, trn, "PUT", f"/api/lesson-horse-choices/{rider}", CHOICE)
            for got in (read, saved):
                assert answer(got) == (404, {"detail": RIDER_MISSING}), (rider, got.text)
        assert await db[lesson_horse_choice.COLLECTION].count_documents({}) == 0
        read = await call(db, openings_routes, trn, "GET", "/api/lesson-horse-choices/r-other")
        assert answer(read) == (200, {"rider_id": "r-other", "label": lesson_horse_choice.LABEL, "enabled": False,
                                      "horse_ids": [], "horses": [], "version": 0}), read.text
        saved = await call(db, openings_routes, trn, "PUT", "/api/lesson-horse-choices/r-other", CHOICE)
        assert saved.status_code == 200 and saved.json()["version"] == 1, saved.text
        assert [row["rider_id"] async for row in db[lesson_horse_choice.COLLECTION].find({})] == ["r-other"]
    world(scenario)


# ------------------------------------------------------------------ the lesson AI drafts' sources

LESSON = {"barn_id": BARN, "trainer_id": "trn", "start_time": "2026-12-20T16:00:00+00:00", "duration_min": 45,
          "focus": "Canter work"}


async def lessons(db):
    """trn's lessons. In l-in-place r-teen rode r-other's lesson in their place; l-gone names a rider row that isn't
    there."""
    await db.lessons.insert_many([
        {"id": "l-teen", "rider_id": "r-teen", **LESSON}, {"id": "l-teen-login", "rider_id": "r-teen-login", **LESSON},
        {"id": "l-in-place", "rider_id": "r-other", "substitute_rider_id": "r-teen", **LESSON},
        {"id": "l-other", "rider_id": "r-other", **LESSON}, {"id": "l-gone", "rider_id": "r-gone", **LESSON}])


def test_lesson_prep_answers_a_trainer_withheld_from_the_rider_as_for_a_lesson_that_isnt_there(world):  # noqa: F811
    async def scenario(db):
        await staff_world(db)
        await lessons(db)
        missing = (404, {"code": "summary_unavailable", "message": "Lesson not found."})
        for lesson in ("l-teen", "l-teen-login", "l-in-place", "l-none"):
            assert await refusal(ai_lesson_prep.sources(db, person("trn"), lesson)) == missing, lesson
        assert (await ai_lesson_prep.sources(db, person("trn"), "l-other"))["scope"]["lesson_id"] == "l-other"
    world(scenario)


def test_a_practice_checklist_draft_answers_a_trainer_withheld_from_the_rider_as_for_a_lesson_that_isnt_there(
        world):  # noqa: F811
    async def scenario(db):
        await staff_world(db)
        await lessons(db)
        missing = (404, {"code": "summary_unavailable", "message": "Lesson not found."})
        for lesson in ("l-teen", "l-teen-login", "l-in-place", "l-none"):
            assert await refusal(ai_practice_checklist.sources(db, person("trn"), lesson)) == missing, lesson
        # A lesson whose rider row isn't there keeps the practice list's own answer, as before.
        assert await refusal(ai_practice_checklist.sources(db, person("trn"), "l-gone")) == (404, RIDER_MISSING)
        assert (await ai_practice_checklist.sources(db, person("trn"), "l-other"))["scope"]["lesson_id"] == "l-other"
    world(scenario)


# ------------------------------------------------------------------ practice photos (core/practice_media._parties)

async def guardian_of_both(db):
    """gdn, a guardian of both students, with lesson and photo consent for each."""
    await db.users.insert_one({"id": "gdn", "role": "parent", "barn_id": BARN, "full_name": "Guardian One",
                               "account_status": "active", "role_status": "active", "email_verified": True,
                               "minor_status": "adult"})
    await db.guardian_links.insert_many([
        {"id": f"gl-{profile}", "barn_id": BARN, "guardian_user_id": "gdn", "student_profile_id": profile,
         "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION", "MEDIA_RELEASE"]}
        for profile in ("sp-teen", "sp-other")])


def photo_terms(request_id):
    return {"reviewer_id": "trn", "version": 1, "purpose": practice_media.PURPOSE,
            "policy_version": practice_media.POLICY, "accepted": True, "report_request_id": request_id,
            "sha256": "0" * 64, "mime_type": practice_media.MIME, "size": 100,
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()}


def test_a_reviewer_withheld_from_a_student_gets_no_photo_and_no_grant_names_them(world, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRAINING_FEATURES", "practice,practice_media")

    async def scenario(db):
        await staff_world(db)
        await practice_rows(db)
        await guardian_of_both(db)
        gdn = person("gdn", "parent")
        offered = await call(db, practice_routes, gdn, "GET", "/api/practice-items/pri-r-teen/media-reviewer")
        granted = await call(db, practice_routes, gdn, "POST", "/api/practice-items/pri-r-teen/media-consents",
                             photo_terms("photo-r-teen"))
        for got in (offered, granted):
            assert answer(got) == (404, {"detail": "Not found"}), got.text
        assert await db[practice_media.COLLECTION].count_documents({}) == 0
        offered = await call(db, practice_routes, gdn, "GET", "/api/practice-items/pri-r-other/media-reviewer")
        assert answer(offered) == (200, {"reviewer_id": "trn", "reviewer_name": "Trainer One",
                                         "purpose": practice_media.PURPOSE,
                                         "policy_version": practice_media.POLICY}), offered.text
        granted = await call(db, practice_routes, gdn, "POST", "/api/practice-items/pri-r-other/media-consents",
                             photo_terms("photo-r-other"))
        assert granted.status_code == 200, granted.text
        assert [(row["rider_id"], row["reviewer_id"]) async for row in db[practice_media.COLLECTION].find({})] == [
            ("r-other", "trn")]
    world(scenario)
