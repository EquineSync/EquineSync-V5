"""A person withheld from a student can't reach that student's agreement changes or paperwork review in any role
(core/student_reach.py): the staff routes answer them as if the record weren't there, and everyone else as before.

Real Mongo; DocuSign is faked (test_docusign_sending.py)."""
import asyncio

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pymongo.errors import PyMongoError

import test_ff30_r009_minor_amendments as minors
from core import birthdate_corrections, safeguarding, student_reach
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from routes.paperwork_review import build_router as paperwork_routes
from test_docusign_sending import BARN, ds, request_row  # noqa: F401 - ds is a fixture the one below uses
from test_ff30_r009_minor_amendments import minor  # noqa: F401 - a fixture
from test_paperwork_review import on_mongo  # noqa: F401 - a fixture

NOT_FOUND = "Document request not found"
ROUTES = ["read", "propose", "withdraw", "void"]


@pytest.mark.parametrize("person, named", [
    ("mgr", {}), ("mgr", {"profile_id": None, "account_id": None}), ("mgr", {"profile_id": "", "account_id": ""}),
    (None, {"profile_id": "sp-teen"}), ("", {"account_id": "teen"}),
], ids=["no-student", "student-none", "student-blank", "no-person", "person-blank"])
def test_a_call_that_names_no_student_or_no_person_is_never_within_reach(monkeypatch, person, named):
    async def nobody(*args):
        return set()
    monkeypatch.setattr(student_reach, "_withheld", nobody)
    with pytest.raises(ValueError):
        asyncio.run(student_reach.out_of_reach(None, person, **named))


@pytest.mark.parametrize("start, read", [
    ({"profile_id": "p1"}, ["p1", "p2"]), ({"account_id": "l1"}, ["p1", "p2", "p3"]),
], ids=["from-a-profile", "from-a-login"])
def test_the_walk_stops_after_the_other_logins_profiles(monkeypatch, start, read):
    # A chain p1 - l1 - p2 - l2 - p3 - l3 - p4, each login on two profiles: the profiles named, their logins, those
    # logins' profiles, and no further, so one login tied to the wrong student can't spread a withholding along it.
    chain = {"l1": ["p1", "p2"], "l2": ["p2", "p3"], "l3": ["p3", "p4"]}
    asked = []

    async def profiles(db, account_id):
        return chain[account_id]

    async def logins(db, profile_id):
        return {login for login, on in chain.items() if profile_id in on}

    async def withheld(db, profile_ids):
        asked.extend(profile_ids)
        return set()
    monkeypatch.setattr(student_reach, "_profiles", profiles)
    monkeypatch.setattr(student_reach, "_logins", logins)
    monkeypatch.setattr(birthdate_corrections, "withheld_guardians", withheld)
    assert asyncio.run(student_reach.out_of_reach(None, "mgr", **start)) is False
    assert asked == read


def test_a_caller_says_a_failed_read_in_its_own_words(monkeypatch):
    async def unreadable(*args):
        raise PyMongoError("no answer")
    monkeypatch.setattr(student_reach, "_withheld", unreadable)
    for own, said in (({}, student_reach.UNREAD), ({"unread": "This bill can't be opened."}, "This bill can't be opened.")):
        with pytest.raises(HTTPException) as refused:
            asyncio.run(student_reach.out_of_reach(None, "mgr", profile_id="sp-teen", **own))
        assert (refused.value.status_code, refused.value.detail) == (503, said)


def at(request_id):
    return f"/api/document-signatures/requests/{request_id}/amendments"


async def ask(as_, db, who, route, request_id="req-1"):
    api = await as_(who)
    if route == "read":
        return await api.get(at(request_id))
    if route == "propose":
        newest = await minors.newer(db)
        return await api.post(at(request_id), json={
            "text_version_id": newest["id"], "text_sha256": newest["sha256"], "effective_from": minors.LATER,
            "effects": minors.EFFECTS})
    return await api.post(f"{at(request_id)}/2/{'withdraw' if route == 'withdraw' else 'void-draft'}")


async def ready_for(as_, db, route):
    """The agreement where this action works for a manager: nothing proposed, a change proposed, or one approved."""
    if route in ("withdraw", "void"):
        assert (await minors.propose(as_, db)).status_code == 200
    if route == "void":
        assert (await minors.decide(as_, "dad")).status_code == 200


async def linked_and_withheld(db, who="mgr2", **report):
    """A barn manager who is also a guardian of the student, withheld from them."""
    await minors.link(db, who)
    await minors.withhold(db, who)
    if report:
        await db.safeguarding_reports.update_one({"about_user_id": who}, {"$set": report})


@pytest.mark.parametrize("route", ROUTES)
def test_a_manager_withheld_from_the_student_is_answered_as_if_the_agreement_werent_there(minor, route):  # noqa: F811
    async def scenario(db, as_):
        await ready_for(as_, db, route)
        await linked_and_withheld(db)
        before = await minors.snapshot(db)
        refused = await ask(as_, db, "mgr2", route)
        missing = await ask(as_, db, "mgr2", route, "req-none")
        assert (refused.status_code, refused.json()) == (404, {"detail": NOT_FOUND}), refused.text
        assert (missing.status_code, missing.json()) == (404, {"detail": NOT_FOUND}), missing.text
        assert await minors.snapshot(db) == before
        assert (await ask(as_, db, "mgr", route)).status_code == 200
    minor(scenario)


def test_they_still_reach_another_students_agreement(minor):  # noqa: F811
    async def scenario(db, as_):
        await linked_and_withheld(db)
        await db.student_profiles.insert_one({"id": "sp-other", "barn_id": BARN, "minor_status": "minor_13_to_17"})
        await db[REQUESTS].insert_one(request_row(
            rid="req-3", subject_user_id=None, subject_student_profile_id="sp-other", minor_status="minor_13_to_17",
            signer_roles=["guardian", "subject", "facility_countersigner"], required_signer_user_ids=["other"]))
        assert (await ask(as_, db, "mgr2", "read", "req-3")).status_code == 200
        assert (await ask(as_, db, "mgr2", "read")).status_code == 404
    minor(scenario)


def test_the_withholding_covers_every_profile_of_the_student(minor):  # noqa: F811
    async def scenario(db, as_):
        await db.student_profiles.insert_one({"id": "sp-teen-2", "barn_id": BARN, "user_id": "teen",
                                              "minor_status": "minor_13_to_17"})
        await linked_and_withheld(db, student_profile_id="sp-teen-2")
        assert (await ask(as_, db, "mgr2", "read")).status_code == 404
        assert (await ask(as_, db, "mgr", "read")).status_code == 200
    minor(scenario)


@pytest.mark.parametrize("tied_by, status", [("login", 404), ("rider-row", 404), ("ended-rider-row", 200),
                                             ("another-barns-row", 200)])
def test_a_login_the_profile_doesnt_name_leads_to_the_students_other_profiles(minor, tied_by, status):  # noqa: F811
    # The agreement names sp-teen, which names no login; the withholding is on sp-teen-2, which names teen.
    async def scenario(db, as_):
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$unset": {"user_id": ""}})
        if tied_by == "login":
            await db.users.update_one({"id": "teen"}, {"$set": {"student_profile_id": "sp-teen"}})
        else:   # an ended row says nothing about the student now (core.rider_access.is_live_record)
            await db.riders.insert_one({"id": "row-1", "user_id": "teen", "student_profile_id": "sp-teen",
                                        "barn_id": "another-barn" if tied_by == "another-barns-row" else BARN,
                                        **({"status": "archived"} if tied_by == "ended-rider-row" else {})})
        await db.student_profiles.insert_one({"id": "sp-teen-2", "barn_id": BARN, "user_id": "teen",
                                              "minor_status": "minor_13_to_17"})
        await linked_and_withheld(db, student_profile_id="sp-teen-2")
        assert (await ask(as_, db, "mgr2", "read")).status_code == status
        assert (await ask(as_, db, "mgr", "read")).status_code == 200
    minor(scenario)


def test_a_student_with_no_account_is_covered_too(minor):  # noqa: F811
    async def scenario(db, as_):
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$unset": {"user_id": ""}})
        await linked_and_withheld(db)
        assert (await ask(as_, db, "mgr2", "read")).status_code == 404
        assert (await ask(as_, db, "mgr", "read")).status_code == 200
    minor(scenario)


@pytest.mark.parametrize("named_by", ["profile", "account"])
def test_an_agreement_that_names_only_the_students_account_is_covered_too(minor, named_by):  # noqa: F811
    async def scenario(db, as_):
        if named_by == "account":   # the login names the profile, and the profile doesn't name the login
            await db.student_profiles.update_one({"id": "sp-teen"}, {"$unset": {"user_id": ""}})
            await db.users.update_one({"id": "teen"}, {"$set": {"student_profile_id": "sp-teen"}})
        await linked_and_withheld(db)
        await db[REQUESTS].insert_one(request_row(rid="req-3", subject_user_id="teen", minor_status="minor_13_to_17",
                                                  required_signer_user_ids=["teen"]))
        assert (await ask(as_, db, "mgr2", "read", "req-3")).status_code == 404
        assert (await ask(as_, db, "mgr", "read", "req-3")).status_code == 200
    minor(scenario)


def test_an_agreement_naming_one_login_reaches_the_profiles_of_the_students_other_login(minor):  # noqa: F811
    # sp-teen names two logins, teen and teen-2; only teen-2 leads to sp-teen-2, where the withholding is.
    async def scenario(db, as_):
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$set": {"linked_user_id": "teen-2"}})
        await db.student_profiles.insert_one({"id": "sp-teen-2", "barn_id": BARN, "user_id": "teen-2",
                                              "minor_status": "minor_13_to_17"})
        await linked_and_withheld(db, student_profile_id="sp-teen-2")
        await db[REQUESTS].insert_one(request_row(rid="req-3", subject_user_id="teen", minor_status="minor_13_to_17",
                                                  required_signer_user_ids=["teen"]))
        assert (await ask(as_, db, "mgr2", "read", "req-3")).status_code == 404
        assert (await ask(as_, db, "mgr", "read", "req-3")).status_code == 200
    minor(scenario)


def test_an_agreement_that_names_no_student_is_refused_in_its_own_words(minor):  # noqa: F811
    # None is made this way now (request create refuses it), and an old one still gets its own answer, not an error.
    async def scenario(db, as_):
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"subject_student_profile_id": None,
                                                                 "subject_user_id": None}})
        try:
            r = await minors.propose(as_, db)
        except ValueError as error:
            pytest.fail(f"the check raised, so it would answer 500: {error}")
        assert (r.status_code, r.json()["detail"]["code"]) == (422, "subject_age_unknown"), r.text
    minor(scenario)


def test_the_withholding_doesnt_depend_on_the_guardian_link(minor):  # noqa: F811
    async def scenario(db, as_):
        await linked_and_withheld(db)
        await db.guardian_links.update_one({"guardian_user_id": "mgr2"}, {"$set": {"status": "revoked"}})
        assert (await ask(as_, db, "mgr2", "read")).status_code == 404
    minor(scenario)


@pytest.mark.parametrize("report, status", [
    ({"status": "closed", "outcome": "unsubstantiated"}, 200),
    ({"status": "closed", "outcome": "substantiated"}, 404),
    ({"status": "closed", "outcome": "substantiated", "guardian_restored_at": "2026-12-01T10:00:00+00:00"}, 200),
], ids=["ended", "stands", "restored"])
def test_the_agreement_is_back_once_the_withholding_ends(minor, report, status):  # noqa: F811
    async def scenario(db, as_):
        await linked_and_withheld(db, **report)
        assert (await ask(as_, db, "mgr2", "read")).status_code == status
    minor(scenario)


@pytest.mark.parametrize("route", ROUTES)
def test_when_it_cant_be_read_every_manager_is_answered_alike(minor, monkeypatch, route):  # noqa: F811
    async def scenario(db, as_):
        await ready_for(as_, db, route)
        await linked_and_withheld(db)
        before = await minors.snapshot(db)

        async def unreadable(*args, **kwargs):
            raise PyMongoError("no answer")
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", unreadable)
        for who in ("mgr", "mgr2"):
            refused = await minors.answered(ask(as_, db, who, route))
            assert (refused.status_code, refused.json()) == (503, {"detail": student_reach.UNREAD}), (who, refused.text)
        assert await minors.snapshot(db) == before
    minor(scenario)


# ------------------------------------------------------------------ a member's paperwork review

NOT_A_MEMBER = "Not a current member of this barn"


async def paperwork(db, who, member="rider-1"):
    app = FastAPI()
    app.include_router(paperwork_routes(db=db, get_current_user=lambda: {
        "id": who, "role": "barn_manager", "barn_id": "barn"}), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
        return await minors.answered(api.get(f"/api/paperwork-review/{member}"))


async def a_withheld_manager(db):
    """mgr2 is a guardian withheld from rider-1; rider-2 is another member."""
    await db.student_profiles.insert_one({"id": "sp-1", "barn_id": "barn", "user_id": "rider-1",
                                          "minor_status": "minor_13_to_17"})
    await db.guardian_links.insert_one({"id": "gl-1", "barn_id": "barn", "student_profile_id": "sp-1",
                                        "guardian_user_id": "mgr2", "status": "active"})
    await db.safeguarding_reports.insert_one({"id": "sg-1", "barn_id": "barn", "student_profile_id": "sp-1",
                                              "about_user_id": "mgr2", "guardian_notice_exception": True,
                                              "status": "open"})
    await db.users.insert_one({"id": "rider-2", "role": "rider", "barn_id": "barn", "minor_status": "adult"})
    await db.account_memberships.insert_one({"user_id": "rider-2", "barn_id": "barn", "role": "rider",
                                             "membership_status": "active"})


def test_a_manager_withheld_from_a_member_is_answered_as_if_they_werent_one(on_mongo):  # noqa: F811
    async def scenario(db):
        await a_withheld_manager(db)
        refused, missing = await paperwork(db, "mgr2"), await paperwork(db, "mgr2", "nobody")
        assert (refused.status_code, refused.json()) == (404, {"detail": NOT_A_MEMBER}), refused.text
        assert (missing.status_code, missing.json()) == (404, {"detail": NOT_A_MEMBER}), missing.text
        assert (await paperwork(db, "mgr")).status_code == 200
        assert (await paperwork(db, "mgr2", "rider-2")).status_code == 200
    on_mongo(scenario)


def test_when_it_cant_be_read_every_managers_paperwork_review_is_refused_alike(on_mongo, monkeypatch):  # noqa: F811
    async def scenario(db):
        await a_withheld_manager(db)

        async def unreadable(*args, **kwargs):
            raise PyMongoError("no answer")
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", unreadable)
        for who in ("mgr", "mgr2"):
            refused = await paperwork(db, who)
            assert (refused.status_code, refused.json()) == (503, {"detail": student_reach.UNREAD}), (who, refused.text)
    on_mongo(scenario)
