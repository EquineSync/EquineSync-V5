"""Document requests (core/student_reach.request_withheld): a manager withheld from a student gets, for that student's
requests, the same 404 as for a request that isn't there. Their request list leaves those requests out, a new request
naming the student is refused as for a profile that isn't there, and the signed copy and trainer panel of the
student's agreement answer as for anyone else. The same manager still reaches every other student's requests.

Real Mongo; DocuSign is faked (test_docusign_sending.py)."""
import pytest

import test_ff30_r009_minor_amendments as minors
from core import safeguarding
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from test_docusign_sending import BARN, ds, on_mongo, request_row, user  # noqa: F401 - ds and on_mongo are fixtures
from test_ff30_r006_f1c_readers import minor_kept, nothing_named, staff_side, switched_on
from test_ff30_r006_who_made_it import panel_path
from test_ff30_r009_minor_amendments import minor  # noqa: F401 - a fixture
from test_guardian_envelopes import voids  # noqa: F401 - a fixture
from test_signer_copies import as_person

NOT_FOUND = {"detail": "Document request not found"}
NO_PROFILE = {"detail": "Student profile not found"}


async def withhold(db, person="mgr2", profile="sp-teen"):
    """A row that withholds this person from the student."""
    await db[safeguarding.REPORTS_COLLECTION].insert_one({
        "id": f"sg-{person}", "barn_id": BARN, "student_profile_id": profile, "about_user_id": person,
        "guardian_notice_exception": True, "status": "open"})


async def other_students_request(db):
    """req-3: an agreement about sp-other, another student of the barn."""
    await db.student_profiles.insert_one({"id": "sp-other", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    await db[REQUESTS].insert_one(request_row(
        rid="req-3", subject_user_id=None, subject_student_profile_id="sp-other", minor_status="minor_13_to_17",
        signer_roles=["guardian", "subject", "facility_countersigner"], required_signer_user_ids=["other"]))


async def answer(as_, who, route, request_id="req-1"):
    api = await as_(who)
    if route == "read":
        return await api.get(f"/api/document-signatures/requests/{request_id}")
    return await api.post(f"/api/document-signatures/requests/{request_id}/docusign-send", json={})


@pytest.mark.parametrize("route", ["read", "send"])
def test_a_withheld_manager_gets_the_missing_requests_404_for_the_students_request(minor, route):  # noqa: F811
    async def scenario(db, as_):
        await withhold(db)
        before = await minors.snapshot(db)
        refused, missing = await answer(as_, "mgr2", route), await answer(as_, "mgr2", route, "req-none")
        assert (refused.status_code, refused.json()) == (404, NOT_FOUND), refused.text
        assert (missing.status_code, missing.json()) == (404, NOT_FOUND), missing.text
        assert await minors.snapshot(db) == before
        other = await answer(as_, "mgr", route)
        assert (other.status_code, other.json()) != (404, NOT_FOUND), other.text
    minor(scenario)


def test_a_request_that_names_only_the_students_login_is_fenced_too(minor):  # noqa: F811
    async def scenario(db, as_):
        await withhold(db)
        await db[REQUESTS].insert_one(request_row(rid="req-4", subject_user_id="teen", subject_student_profile_id=None))
        refused = await answer(as_, "mgr2", "read", "req-4")
        assert (refused.status_code, refused.json()) == (404, NOT_FOUND), refused.text
        assert (await answer(as_, "mgr", "read", "req-4")).status_code == 200
    minor(scenario)


def test_the_withheld_manager_still_reaches_another_students_request(minor):  # noqa: F811
    async def scenario(db, as_):
        await withhold(db)
        await other_students_request(db)
        assert (await answer(as_, "mgr2", "read", "req-3")).status_code == 200
    minor(scenario)


def test_the_request_list_leaves_out_the_students_requests_and_keeps_the_rest(minor):  # noqa: F811
    async def scenario(db, as_):
        await withhold(db)
        await other_students_request(db)
        listed = {}
        for who in ("mgr", "mgr2"):
            shown = await (await as_(who)).get("/api/document-signatures/requests")
            assert shown.status_code == 200, shown.text
            listed[who] = {row["id"] for row in shown.json()["requests"]}
        assert {"req-1", "req-3"} <= listed["mgr"]
        assert "req-3" in listed["mgr2"] and "req-1" not in listed["mgr2"]
        assert listed["mgr2"] == listed["mgr"] - {"req-1"}
    minor(scenario)


@pytest.mark.parametrize("named", [{"subject_student_profile_id": "sp-teen"}, {"subject_user_id": "teen"}],
                         ids=["profile", "login"])
def test_a_new_request_naming_the_student_is_refused_as_for_a_profile_that_isnt_there(minor, named):  # noqa: F811
    async def scenario(db, as_):
        await withhold(db)
        before = await db[REQUESTS].count_documents({})
        refused = await (await as_("mgr2")).post("/api/document-signatures/requests", json={"template_id": "tpl-1", **named})
        assert (refused.status_code, refused.json()) == (404, NO_PROFILE), refused.text
        assert await db[REQUESTS].count_documents({}) == before
        other = await (await as_("mgr")).post("/api/document-signatures/requests", json={"template_id": "tpl-1", **named})
        assert (other.status_code, other.json()) != (404, NO_PROFILE), other.text
    minor(scenario)


def test_a_withheld_manager_cannot_open_the_students_signed_copy(on_mongo, ds, voids, monkeypatch):  # noqa: F811
    switched_on(monkeypatch)

    async def scenario(db, api):
        await minor_kept(db, api, monkeypatch)
        await db.users.insert_one(user("mgr2", role="barn_manager"))
        await withhold(db)
        assert nothing_named(await as_person(db, "mgr2", path=staff_side()))
        assert nothing_named(await as_person(db, "mgr2", path=staff_side(part="certificate")))
        assert (await as_person(db, "mgr", path=staff_side())).status_code == 200
    on_mongo(scenario)


def test_a_withheld_manager_gets_the_trainer_panels_404_for_the_students_agreement(  # noqa: F811
        on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await minor_kept(db, api, monkeypatch)
        await db.users.insert_one(user("mgr2", role="barn_manager"))
        await withhold(db)
        assert nothing_named(await as_person(db, "mgr2", path=panel_path()))
        assert (await as_person(db, "mgr", path=panel_path())).status_code == 200
    on_mongo(scenario)
