"""FF-04-R013: the adulthood transition. Real MongoDB, in process.

Founder decisions, 27 Oct 2026: notices 30, 15 and 3 days before; at
adulthood the stored status becomes adult (so the SafeSport guardian copy
lifts), guardian links end unless the guardian opted in for billing and/or
horse care, the adult rider can end that, and guardian-made stop-contact
requests end with the rider told which.
"""
from __future__ import annotations

from datetime import date, timedelta

import httpx
import pytest
from fastapi import FastAPI

from test_care_editor_recovery import run_db
from core import adulthood, audit
from core.minor_safety import minor_status_for_student, release_adult_guardian_links
from routes import adulthood as adulthood_routes

TODAY = date(2026, 10, 27)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")

    async def noop(**kwargs):
        return None
    monkeypatch.setattr(audit, "record", noop)
    monkeypatch.setattr(adulthood, "_indexed", False)


def _born(days_until_18: int, today: date = TODAY) -> str:
    target = today + timedelta(days=days_until_18)
    return target.replace(year=target.year - 18).isoformat()


async def _seed(db, *, born: str, status="minor_13_to_17", linked="u-rider"):
    await db.student_profiles.insert_one({"id": "sp1", "barn_id": "barn-1", "birthdate": born, "minor_status": status,
                                          "linked_user_id": linked})
    await db.users.insert_many([
        {"id": "u-rider", "barn_id": "barn-1", "role": "rider", "minor_status": status, "full_name": "Rider"},
        {"id": "g-a", "barn_id": "barn-1", "role": "parent", "full_name": "Guardian A"},
        {"id": "g-b", "barn_id": "barn-1", "role": "parent", "full_name": "Guardian B"},
        {"id": "coach", "barn_id": "barn-1", "role": "trainer", "full_name": "Coach Name"},
    ])
    await db.guardian_links.insert_many([
        {"id": "gl-a", "student_profile_id": "sp1", "guardian_user_id": "g-a", "barn_id": "barn-1", "status": "active",
         "authority_scopes": ["COMMUNICATION", "BILLING_PAYMENT"], "version": 1},
        {"id": "gl-b", "student_profile_id": "sp1", "guardian_user_id": "g-b", "barn_id": "barn-1", "status": "active",
         "authority_scopes": ["COMMUNICATION"], "version": 1},
    ])
    await db.guardian_workflow_consents.insert_many([
        {"id": "c-a", "student_profile_id": "sp1", "guardian_user_id": "g-a", "status": "granted", "version": 1},
        {"id": "c-b", "student_profile_id": "sp1", "guardian_user_id": "g-b", "status": "granted", "version": 1},
    ])
    await db.horses.insert_one({"id": "h1", "owner_id": linked, "guardian_user_ids": ["g-a", "g-b"], "guardian_user_id": "g-b"})
    await db.minor_contact_restrictions.insert_one({"id": "mcr1", "student_profile_id": "sp1", "guardian_user_id": "g-b",
                                                    "adult_user_id": "coach", "status": "active"})
    await db.riders.insert_one({"id": "r1", "student_profile_id": "sp1", "minor_status": status})
    await db.billing_responsibilities.insert_one({"id": "br1", "payer_user_id": "g-a", "rider_id": "r1", "status": "active"})


async def _notices(db, user_id):
    return await db.notifications.find({"user_id": user_id, "category": "adulthood_transition"}, {"_id": 0}).to_list(50)


def test_nothing_happens_while_the_switch_is_off_and_the_old_lazy_release_still_works(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)

    async def check(db):
        await _seed(db, born=_born(-1, date.today()), status="")
        assert await adulthood.sweep(db, today=TODAY) == {"opened": 0, "notices": 0, "completed": 0}
        assert await db.adulthood_transitions.count_documents({}) == 0
        released = await release_adult_guardian_links(db, await db.student_profiles.find_one({"id": "sp1"}))
        assert released == 2, "with no stored status the birthdate decides, as before"
    run_db(check)


def test_a_stale_minor_status_is_why_a_case_is_needed():
    profile = {"birthdate": _born(-1, date.today()), "minor_status": "minor_13_to_17"}
    assert minor_status_for_student(profile) == "minor_13_to_17", "stricter wins: the status stored at 15 never relaxes"


def test_a_case_opens_thirty_days_out_and_sends_each_notice_once(on):
    async def check(db):
        await _seed(db, born=_born(40))
        assert (await adulthood.sweep(db, today=TODAY))["opened"] == 0
        await adulthood.sweep(db, today=TODAY + timedelta(days=12))   # 28 days left: the 30-day notice
        await adulthood.sweep(db, today=TODAY + timedelta(days=12))   # same day again: nothing new
        await adulthood.sweep(db, today=TODAY + timedelta(days=27))   # 13 days left: the 15-day notice
        await adulthood.sweep(db, today=TODAY + timedelta(days=38))   # 2 days left: the 3-day notice
        case = await db.adulthood_transitions.find_one({"student_profile_id": "sp1"})
        assert set(case["notices"]) == {"d30", "d15", "d3"} and case["status"] == "scheduled"
        assert case["majority_age"] == 18 and case["threshold_version"] == adulthood.THRESHOLDS["version"]
        for uid in ("g-a", "g-b", "u-rider"):
            assert len(await _notices(db, uid)) == 3, uid
    run_db(check)


def test_a_case_opened_late_sends_only_the_latest_notice(on):
    async def check(db):
        await _seed(db, born=_born(2))
        await adulthood.sweep(db, today=TODAY)
        case = await db.adulthood_transitions.find_one({"student_profile_id": "sp1"})
        assert set(case["notices"]) == {"d3"}
        assert len(await _notices(db, "g-a")) == 1
    run_db(check)


def test_at_adulthood_the_status_lifts_and_only_opted_in_guardians_continue(on):
    async def check(db):
        await _seed(db, born=_born(5))
        await adulthood.sweep(db, today=TODAY)
        case = await db.adulthood_transitions.find_one({"student_profile_id": "sp1"}, {"_id": 0})
        link_a = await db.guardian_links.find_one({"id": "gl-a"}, {"_id": 0})
        await adulthood.set_continuation(db, case, link_a, billing=True, horse_care=True, actor_id="g-a")
        counts = await adulthood.sweep(db, today=TODAY + timedelta(days=5))
        assert counts["completed"] == 1
        profile = await db.student_profiles.find_one({"id": "sp1"})
        assert profile["minor_status"] == "adult" and profile["minor_status_source"] == "adulthood_transition"
        assert minor_status_for_student(profile, as_of=TODAY + timedelta(days=5)) == "adult", "the SafeSport guardian copy now lifts"
        assert (await db.users.find_one({"id": "u-rider"}))["minor_status"] == "adult"
        assert (await db.riders.find_one({"id": "r1"}))["minor_status"] == "adult"
        a, b = await db.guardian_links.find_one({"id": "gl-a"}), await db.guardian_links.find_one({"id": "gl-b"})
        assert a["status"] == "continuing" and a["authority_scopes"] == [] and a["continuation"]["billing"] is True
        assert b["status"] == "revoked" and b["revoked_reason"] == "minor_reached_18"
        consents = {c["id"]: c["status"] for c in await db.guardian_workflow_consents.find({}).to_list(10)}
        assert consents == {"c-a": "revoked", "c-b": "revoked"}, "no guardian consent survives adulthood"
        horse = await db.horses.find_one({"id": "h1"})
        assert horse["guardian_user_ids"] == ["g-a"] and horse["guardian_user_id"] is None
        assert (await db.minor_contact_restrictions.find_one({"id": "mcr1"}))["status"] == "ended_at_adulthood"
        rider = {n["event_type"]: n for n in await _notices(db, "u-rider")}
        assert "Coach Name" in rider["adulthood_restrictions_ended"]["summary"]
        assert "adulthood_completed" in rider
        done = await db.adulthood_transitions.find_one({"student_profile_id": "sp1"})
        assert done["status"] == "completed"
        assert done["outcome"]["kept_link_ids"] == ["gl-a"] and done["outcome"]["ended_link_ids"] == ["gl-b"]
        assert done["outcome"]["billing_responsibility_ids_for_review"] == ["br1"]
        assert (await db.billing_responsibilities.find_one({"id": "br1"}))["status"] == "active", "Finance's rows are untouched"
        assert (await adulthood.sweep(db, today=TODAY + timedelta(days=6)))["completed"] == 0
        assert await release_adult_guardian_links(db, profile) == 0, "the lazy release defers to the case"
    run_db(check)


def test_a_stale_adult_is_completed_at_once_without_notices(on):
    async def check(db):
        await _seed(db, born=_born(-400))
        counts = await adulthood.sweep(db, today=TODAY)
        assert counts == {"opened": 1, "notices": 0, "completed": 1}
        assert (await db.student_profiles.find_one({"id": "sp1"}))["minor_status"] == "adult"
    run_db(check)


def test_a_29_february_birthday_reaches_adulthood_on_1_march():
    assert adulthood.adult_on(date(2008, 2, 29), 18) == date(2026, 3, 1)
    assert adulthood.adult_on(date(2008, 3, 1), 18) == date(2026, 3, 1)


async def _call(db, user, method, path, body=None):
    app = FastAPI()

    async def get_user():
        return dict(user)
    app.include_router(adulthood_routes.build_router(db=db, get_current_user=get_user), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, json=body)


G_A = {"id": "g-a", "role": "parent", "barn_id": "barn-1"}
G_B = {"id": "g-b", "role": "parent", "barn_id": "barn-1"}
RIDER = {"id": "u-rider", "role": "rider", "barn_id": "barn-1"}
OTHER = {"id": "u-other", "role": "rider", "barn_id": "barn-1"}
MANAGER = {"id": "bm", "role": "barn_manager", "barn_id": "barn-1"}


def test_routes_are_404_while_off(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)

    async def check(db):
        for method, path, body in (("GET", "/api/student-profiles/sp1/adulthood-transition", None),
                                   ("POST", "/api/student-profiles/sp1/adulthood-transition/continuation", {}),
                                   ("GET", "/api/me/guardian-continuations", None),
                                   ("POST", "/api/me/guardian-continuations/gl-a/end", None)):
            assert (await _call(db, G_A, method, path, body)).status_code == 404, path
    run_db(check)


def test_a_guardian_opts_in_and_the_adult_rider_can_end_it(on):
    async def check(db):
        await _seed(db, born=_born(10, date.today()))
        base = "/api/student-profiles/sp1/adulthood-transition"
        r = await _call(db, OTHER, "GET", base)
        assert r.status_code == 404
        r = await _call(db, OTHER, "POST", base + "/continuation", {"billing": True})
        assert r.status_code == 403
        r = await _call(db, G_A, "POST", base + "/continuation", {"billing": True, "horse_care": False})
        assert r.status_code == 200, r.text
        assert list(r.json()["case"]["continuations"]) == ["gl-a"]
        r = await _call(db, G_B, "GET", base)
        assert r.json()["case"]["continuations"] == {}, "a guardian does not see another guardian's choice"
        assert len((await _call(db, MANAGER, "GET", base)).json()["case"]["continuations"]) == 1
        await adulthood.sweep(db, today=date.today() + timedelta(days=10))
        listed = (await _call(db, RIDER, "GET", "/api/me/guardian-continuations")).json()["items"]
        assert [i["id"] for i in listed] == ["gl-a"] and listed[0]["guardian_name"] == "Guardian A"
        assert (await _call(db, OTHER, "POST", "/api/me/guardian-continuations/gl-a/end")).status_code == 404
        r = await _call(db, RIDER, "POST", "/api/me/guardian-continuations/gl-a/end")
        assert r.status_code == 200
        link = await db.guardian_links.find_one({"id": "gl-a"})
        assert link["status"] == "revoked" and link["revoked_reason"] == "continuation_ended_by_rider"
        ended = [n for n in await _notices(db, "g-a") if n["event_type"] == "adulthood_continuation_ended"]
        assert len(ended) == 1
        r = await _call(db, G_A, "POST", base + "/continuation", {"billing": True})
        assert r.status_code == 403, "a former guardian cannot opt back in"
    run_db(check)


def test_continuation_outside_the_window_is_refused(on):
    async def check(db):
        await _seed(db, born=_born(200, date.today()))
        r = await _call(db, G_A, "POST", "/api/student-profiles/sp1/adulthood-transition/continuation", {"billing": True})
        assert r.status_code == 409
    run_db(check)
