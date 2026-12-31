"""Rider records (F1) and student profiles (F2) on the staff routes (core/student_reach.withheld_from): for a person
withheld from a student, that student's rows are left out of lists, and a by-id route answers exactly as for a record
that isn't there, writing nothing. The same person still reaches the barn's other student, and someone withheld from
no one reaches both students.

Real Mongo (test_student_reach_fence.world), with each route's own router on it."""
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI

from core import audit
from core.helpers import clean, new_id
from core.student_profile_ties import NO_SUCH_PROFILE
from routes import adulthood as adulthood_routes
from routes import care
from routes import minor_contact_restrictions as contact_routes
from routes import student_guardians
from test_student_reach_fence import BARN, seed, withhold, world  # noqa: F401 - world is a fixture

ROLE = {"mgr": "barn_manager", "mgr2": "barn_manager", "own": "barn_owner", "trn": "trainer"}
BARN_ROW = {"id": BARN, "name": "Fence Barn", "status": "active"}
ALL_RIDERS = ["r-other", "r-teen", "r-teen-login"]
ALL_PROFILES = ["sp-other", "sp-teen", "sp-teen-2"]
FENCED_RIDERS = ["r-teen", "r-teen-login"]
FENCED_PROFILES = ["sp-teen", "sp-teen-2"]

RIDER_NOT_FOUND = {"detail": "Rider not found"}
AUTHORITY_CHANGED = {"detail": "This student authority changed. Review the current record before trying again."}
RECORD_NOT_FOUND = {"detail": "Rider record not found."}
PROFILE_NOT_FOUND = {"detail": "Student profile not found"}
EDITOR_UNAVAILABLE = {"detail": "This access editor is not available in the current context."}

LINKS = "/api/rider-profile-links"
FINANCE_SOURCE = "/api/editor-sources/rider_financial_identity"
GUARDIAN_SOURCE = "/api/student-profiles/editor-sources/care_editor_access_guardian"
# What a rider link change or a new tied rider can write: the row, its link history and receipt, guardian notices,
# the admission fences, and the authority rows the transaction fences.
LINK_WRITES = ("riders", "rider_student_profile_links", "rider_student_profile_link_receipts", "notifications",
               "student_guardian_admission_fences", "users", "barns", "student_profiles")


# ------------------------------------------------------------------ harness

def _care(db, current):
    async def list_collection(name, query, sort_field=None):
        return await db[name].find(query, {"_id": 0}).to_list(1000)
    return care.build_router(db=db, get_current_user=current, list_collection=list_collection, clean=clean,
                             new_id=new_id)


def _students(db, current):
    async def mailer_send(**kwargs):
        raise AssertionError("no mail is sent here")
    return student_guardians.build_router(db=db, get_current_user=current, mailer_send=mailer_send,
                                          base_url_from_request=lambda request: "http://t", new_id=new_id)


def _adulthood(db, current):
    return adulthood_routes.build_router(db=db, get_current_user=current)


def _contacts(db, current):
    return contact_routes.build_router(db=db, get_current_user=current, new_id=new_id)


@asynccontextmanager
async def api(db, who, router):
    """A client signed in as this seed person, on an app holding one router."""
    user = {"id": who, "role": ROLE[who], "barn_id": BARN}

    async def current():
        return dict(user)
    app = FastAPI()
    app.include_router(router(db, current), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        yield client


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def answered(response):
    return response.status_code, response.json()


async def stored(db, *collections):
    """Every row of these collections, to show a refused call wrote nothing."""
    return {name: await db[name].find({}).sort("_id", 1).to_list(None) for name in collections}


def quiet_audit(monkeypatch):
    """The account route's audit row goes to the app's own database, which these tests don't use."""
    async def noop(**kwargs):
        return None
    monkeypatch.setattr(audit, "record", noop)


# ------------------------------------------------------------------ F1: rider records

async def listed_riders(client):
    return sorted(row["id"] for row in ok(await client.get("/api/riders")))


@pytest.mark.parametrize("person", ["mgr2", "own", "trn"])
def test_the_rider_list_leaves_out_both_rows_of_the_student_for_a_withheld_person(world, person):  # noqa: F811
    async def scenario(db):
        await withhold(db, person)
        async with api(db, person, _care) as them, api(db, "mgr", _care) as mgr:
            assert await listed_riders(them) == ["r-other"]
            assert await listed_riders(mgr) == ALL_RIDERS
    world(scenario)


@pytest.mark.parametrize("rider", FENCED_RIDERS)
def test_a_withheld_manager_setting_the_students_age_gets_the_missing_riders_404(world, rider):  # noqa: F811
    async def scenario(db):
        await withhold(db, "mgr2")
        before = await stored(db, "riders")
        body = {"age": 15, "reason": "Age taken from the signed form."}
        async with api(db, "mgr2", _care) as mgr2, api(db, "mgr", _care) as mgr:
            refused = await mgr2.put(f"/api/riders/{rider}/age", json=body)
            missing = await mgr2.put("/api/riders/r-none/age", json=body)
            assert answered(refused) == (404, RIDER_NOT_FOUND), refused.text
            assert answered(missing) == (404, RIDER_NOT_FOUND), missing.text
            assert await stored(db, "riders") == before
            # Past the check, the route reads the age it was given: none here, so nothing is written.
            for who, target in ((mgr2, "r-other"), (mgr, rider)):
                past = await who.put(f"/api/riders/{target}/age", json={})
                assert answered(past) == (422, {"detail": "Enter a valid age or date of birth"}), (target, past.text)
        assert await stored(db, "riders") == before
    world(scenario)


def test_a_withheld_manager_linking_the_students_rows_to_an_account_gets_a_404(world, monkeypatch):  # noqa: F811
    quiet_audit(monkeypatch)

    async def scenario(db):
        await db.barns.insert_one(dict(BARN_ROW))
        await withhold(db, "mgr2")
        before = await stored(db, "riders", "users", "barns")
        unlink = {"account_user_id": None}
        async with api(db, "mgr2", _care) as mgr2, api(db, "mgr", _care) as mgr:
            for rider in (*FENCED_RIDERS, "r-none"):
                refused = await mgr2.put(f"/api/riders/{rider}/account", json=unlink)
                assert answered(refused) == (404, AUTHORITY_CHANGED), (rider, refused.text)
            assert await stored(db, "riders", "users", "barns") == before
            assert answered(await mgr2.put("/api/riders/r-other/account", json=unlink)) == (
                200, {"id": "r-other", "account_user_id": None})
            assert answered(await mgr.put("/api/riders/r-teen/account", json=unlink)) == (
                200, {"id": "r-teen", "account_user_id": None})
    world(scenario)


@pytest.mark.parametrize("person", ["mgr2", "own"])
def test_the_rider_link_profile_picker_leaves_out_the_students_for_a_withheld_person(world, person):  # noqa: F811
    async def scenario(db):
        await withhold(db, person)
        async with api(db, person, _care) as them, api(db, "mgr", _care) as mgr:
            only_other = {"items": [{"id": "sp-other", "name": "Other Rider"}], "next_after": None}
            assert ok(await them.get(f"{LINKS}/students")) == only_other
            # A page of one: the fenced profiles after it don't count, so there is no next page.
            assert ok(await them.get(f"{LINKS}/students", params={"limit": 1})) == only_other
            assert [item["id"] for item in ok(await mgr.get(f"{LINKS}/students"))["items"]] == ALL_PROFILES
    world(scenario)


@pytest.mark.parametrize("person", ["mgr2", "own", "trn"])
def test_the_rider_link_directory_pages_leave_out_the_students_rows_for_a_withheld_person(world, person):  # noqa: F811
    async def scenario(db):
        await withhold(db, person)
        async with api(db, person, _care) as them, api(db, "mgr", _care) as mgr:
            for params in ({}, {"limit": 1}):
                page = ok(await them.get(LINKS, params=params))
                assert ([item["id"] for item in page["items"]], page["next_after"]) == (["r-other"], None), params
            assert [item["id"] for item in ok(await mgr.get(LINKS))["items"]] == ALL_RIDERS
    world(scenario)


@pytest.mark.parametrize("rider", FENCED_RIDERS)
def test_the_rider_link_directory_answers_a_withheld_manager_as_for_a_row_that_isnt_there(world, rider):  # noqa: F811
    async def scenario(db):
        await withhold(db, "mgr2")
        async with api(db, "mgr2", _care) as mgr2, api(db, "mgr", _care) as mgr:
            refused = await mgr2.get(LINKS, params={"rider_id": rider})
            missing = await mgr2.get(LINKS, params={"rider_id": "r-none"})
            assert answered(refused) == (404, RECORD_NOT_FOUND), refused.text
            assert answered(missing) == (404, RECORD_NOT_FOUND), missing.text
            other = ok(await mgr2.get(LINKS, params={"rider_id": "r-other"}))["items"]
            assert [(item["id"], item["profile"]) for item in other] == [("r-other", {"id": "sp-other",
                                                                                      "name": "Other Rider"})]
            assert [item["id"] for item in ok(await mgr.get(LINKS, params={"rider_id": rider}))["items"]] == [rider]
    world(scenario)


def link_change(profile, request_id):
    return {"student_profile_id": profile, "expected_version": 0, "request_id": request_id}


@pytest.mark.parametrize("rider", FENCED_RIDERS)
def test_a_withheld_manager_changing_the_students_rider_link_gets_the_missing_rows_404(world, rider):  # noqa: F811
    async def scenario(db):
        await db.barns.insert_one(dict(BARN_ROW))
        await withhold(db, "mgr2")
        before = await stored(db, *LINK_WRITES)
        async with api(db, "mgr2", _care) as mgr2, api(db, "mgr", _care) as mgr:
            refused = await mgr2.put(f"{LINKS}/{rider}", json=link_change("sp-other", "fence-link-1"))
            missing = await mgr2.put(f"{LINKS}/r-none", json=link_change("sp-other", "fence-link-2"))
            assert answered(refused) == (404, RECORD_NOT_FOUND), refused.text
            assert answered(missing) == (404, RECORD_NOT_FOUND), missing.text
            assert await stored(db, *LINK_WRITES) == before
            # The other student's row: its link kept as it is, so nothing changes and the version stays 0.
            kept = await mgr2.put(f"{LINKS}/r-other", json=link_change("sp-other", "fence-link-3"))
            assert answered(kept) == (200, {"id": "r-other", "version": 0}), kept.text
            moved = await mgr.put(f"{LINKS}/{rider}", json=link_change("sp-other", "fence-link-4"))
            assert answered(moved) == (200, {"id": rider, "version": 1}), moved.text
            assert (await db.riders.find_one({"id": rider}))["student_profile_id"] == "sp-other"
    world(scenario)


# ------------------------------------------------------------------ F1/F2: a new rider tied to a profile

def new_rider(profile):
    return {"full_name": "New Rider", "age": 15, "student_profile_id": profile}


def test_a_withheld_manager_tying_a_new_rider_to_the_student_gets_the_missing_profiles_answer(world):  # noqa: F811
    async def scenario(db):
        await db.barns.insert_one(dict(BARN_ROW))
        await withhold(db, "mgr2")
        before = await stored(db, *LINK_WRITES)
        async with api(db, "mgr2", _care) as mgr2, api(db, "mgr", _care) as mgr:
            for profile in (*FENCED_PROFILES, "sp-none"):
                refused = await mgr2.post("/api/riders", json=new_rider(profile))
                assert answered(refused) == (422, {"detail": NO_SUCH_PROFILE}), (profile, refused.text)
            assert await stored(db, *LINK_WRITES) == before
            other = ok(await mgr2.post("/api/riders", json=new_rider("sp-other")))
            assert other["student_profile_id"] == "sp-other"
            theirs = ok(await mgr.post("/api/riders", json=new_rider("sp-teen")))
            assert theirs["student_profile_id"] == "sp-teen"
            assert await db.riders.count_documents({"id": {"$in": [other["id"], theirs["id"]]}}) == 2
    world(scenario)


# ------------------------------------------------------------------ F1: the rider finance editor's source

async def finance_source_ids(client):
    source = ok(await client.get(FINANCE_SOURCE, params={"subject_id": BARN, "review": "true"}))
    return sorted(row["values"]["id"] for row in source["review"] if row["label"] == "riders")


@pytest.mark.parametrize("person", ["mgr2", "own", "trn"])
def test_the_rider_finance_source_leaves_out_the_students_rows_for_a_withheld_person(world, person):  # noqa: F811
    async def scenario(db):
        await withhold(db, person)
        async with api(db, person, _care) as them, api(db, "mgr", _care) as mgr:
            assert await finance_source_ids(them) == ["r-other"]
            assert await finance_source_ids(mgr) == ALL_RIDERS
            mine = ok(await them.get(FINANCE_SOURCE, params={"subject_id": BARN}))["source_version"]
            assert mine != ok(await mgr.get(FINANCE_SOURCE, params={"subject_id": BARN}))["source_version"]
    world(scenario)


# ------------------------------------------------------------------ F2: student profiles

async def listed_profiles(client):
    return sorted(row["id"] for row in ok(await client.get("/api/student-profiles")))


@pytest.mark.parametrize("person", ["mgr2", "trn"])
def test_the_student_profile_list_leaves_out_the_students_profiles_for_a_withheld_person(world, person):  # noqa: F811
    async def scenario(db):
        await withhold(db, person)
        async with api(db, person, _students) as them, api(db, "mgr", _students) as mgr:
            assert await listed_profiles(them) == ["sp-other"]
            assert await listed_profiles(mgr) == ALL_PROFILES
    world(scenario)


async def profile_call(client, route, profile):
    if route == "read":
        return await client.get(f"/api/student-profiles/{profile}")
    if route == "guardian-links":
        return await client.get(f"/api/student-profiles/{profile}/guardian-links")
    return await client.patch(f"/api/student-profiles/{profile}/status", json={"status": "archived"})


@pytest.mark.parametrize("route", ["read", "guardian-links", "status"])
@pytest.mark.parametrize("profile", FENCED_PROFILES)
def test_a_withheld_manager_gets_the_missing_profiles_404_for_the_students_profile(world, profile, route):  # noqa: F811
    async def scenario(db):
        await withhold(db, "mgr2")
        before = await stored(db, "student_profiles", "guardian_links", "audit_log")
        async with api(db, "mgr2", _students) as mgr2, api(db, "mgr", _students) as mgr:
            refused = await profile_call(mgr2, route, profile)
            missing = await profile_call(mgr2, route, "sp-none")
            assert answered(refused) == (404, PROFILE_NOT_FOUND), refused.text
            assert answered(missing) == (404, PROFILE_NOT_FOUND), missing.text
            assert await stored(db, "student_profiles", "guardian_links", "audit_log") == before
            other = ok(await profile_call(mgr2, route, "sp-other"))
            theirs = ok(await profile_call(mgr, route, profile))
        if route == "guardian-links":
            assert (other["student_profile_id"], theirs["student_profile_id"]) == ("sp-other", profile)
        else:
            assert (other["id"], theirs["id"]) == ("sp-other", profile)
        if route == "status":
            assert (other["status"], theirs["status"]) == ("archived", "archived")
    world(scenario)


@pytest.mark.parametrize("person", ["mgr2", "trn"])
def test_the_guardian_access_editor_answers_a_withheld_person_as_for_a_missing_profile(world, person):  # noqa: F811
    async def scenario(db):
        await withhold(db, person)
        async with api(db, person, _students) as them, api(db, "mgr", _students) as mgr:
            for profile in (*FENCED_PROFILES, "sp-none"):
                refused = await them.get(GUARDIAN_SOURCE, params={"subject_id": profile})
                assert answered(refused) == (404, EDITOR_UNAVAILABLE), (profile, refused.text)
            assert set(ok(await them.get(GUARDIAN_SOURCE, params={"subject_id": "sp-other"}))) == {"source_version"}
            for profile in FENCED_PROFILES:
                assert set(ok(await mgr.get(GUARDIAN_SOURCE, params={"subject_id": profile}))) == {"source_version"}
    world(scenario)


# ------------------------------------------------------------------ F2: the adulthood case

CASE_FIELDS = ("id", "student_profile_id", "adult_on", "status", "majority_age", "threshold_version")
MANAGEMENT_FIELDS = ("notices", "continuations", "outcome", "history", "completed_at")


def a_case(profile):
    """A completed adulthood case, with a continuation recorded on the link gl-mgr2."""
    return {"id": f"adt-{profile}", "student_profile_id": profile, "barn_id": BARN, "adult_on": "2026-12-01",
            "status": "completed", "majority_age": 18, "threshold_version": "majority-2026-10-27-v1",
            "notices": {"30": "2026-11-01T00:00:00+00:00"}, "continuations": {"gl-mgr2": {"billing": True}},
            "outcome": "completed", "history": [{"action": "opened", "at": "2026-11-01T00:00:00+00:00"}],
            "completed_at": "2026-12-01T00:00:00+00:00"}


def management_view(profile):
    case = a_case(profile)
    return {"case": {field: case[field] for field in (*CASE_FIELDS, *MANAGEMENT_FIELDS)}}


def case_at(profile):
    return f"/api/student-profiles/{profile}/adulthood-transition"


async def with_cases(db):
    await db.adulthood_transitions.insert_many([a_case(profile) for profile in ALL_PROFILES])


@pytest.mark.parametrize("person", ["mgr2", "own"])
def test_the_adulthood_case_gets_a_withheld_person_the_missing_profiles_404(world, monkeypatch, person):  # noqa: F811
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")

    async def scenario(db):
        await withhold(db, person)
        await with_cases(db)
        async with api(db, person, _adulthood) as them, api(db, "mgr", _adulthood) as mgr:
            for profile in (*FENCED_PROFILES, "sp-none"):
                refused = await them.get(case_at(profile))
                assert answered(refused) == (404, PROFILE_NOT_FOUND), (profile, refused.text)
            assert ok(await them.get(case_at("sp-other"))) == management_view("sp-other")
            for profile in FENCED_PROFILES:
                assert ok(await mgr.get(case_at(profile))) == management_view(profile)
    world(scenario)


# ------------------------------------------------------------------ F2: the barn's contact restrictions

def a_restriction(rid, profile, day):
    return {"id": rid, "barn_id": BARN, "student_profile_id": profile, "guardian_user_id": "guardian-1",
            "scope": "organization", "status": "active", "created_at": f"2026-12-{day:02d}T00:00:00+00:00"}


async def listed_restrictions(client):
    listed = ok(await client.get("/api/minor-contact-restrictions"))
    assert listed["role"] == "admin", listed
    return sorted(row["id"] for row in listed["items"])


@pytest.mark.parametrize("person", ["mgr2", "own"])
def test_the_barns_contact_restrictions_leave_out_the_students_rows_for_a_withheld_person(world, person):  # noqa: F811
    async def scenario(db):
        await withhold(db, person)
        await db.minor_contact_restrictions.insert_many([
            a_restriction("mcr-teen", "sp-teen", 1), a_restriction("mcr-teen-2", "sp-teen-2", 2),
            a_restriction("mcr-other", "sp-other", 3)])
        async with api(db, person, _contacts) as them, api(db, "mgr", _contacts) as mgr:
            assert await listed_restrictions(them) == ["mcr-other"]
            assert await listed_restrictions(mgr) == ["mcr-other", "mcr-teen", "mcr-teen-2"]
    world(scenario)
