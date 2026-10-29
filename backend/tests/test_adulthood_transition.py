"""FF-04-R013: the adulthood transition. Real MongoDB, in process.

Founder decisions, 27 Oct 2026: notices 30, 15 and 3 days before; at
adulthood the stored status becomes adult (so the SafeSport guardian copy
lifts), guardian links end unless the guardian opted in for billing and/or
horse care, the adult rider can end that, and guardian-made stop-contact
requests end with the rider told which.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI

from test_care_editor_recovery import run_db
from core import adulthood, audit
from core.minor_safety import active_guardian_links, minor_status_for_student, release_adult_guardian_links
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
    return adulthood.adult_on(target, -18).isoformat()


async def _seed(db, *, born: str, status="minor_13_to_17", linked="u-rider"):
    await db.student_profiles.insert_one({"id": "sp1", "barn_id": "barn-1", "birthdate": born, "minor_status": status,
                                          "linked_user_id": linked})
    await db.users.insert_many([
        {"id": "u-rider", "barn_id": "barn-1", "role": "rider", "minor_status": status, "full_name": "Rider"},
        {"id": "g-a", "barn_id": "barn-1", "role": "parent", "full_name": "Guardian A"},
        {"id": "g-b", "barn_id": "barn-1", "role": "parent", "full_name": "Guardian B"},
        {"id": "coach", "barn_id": "barn-1", "role": "trainer", "full_name": "Coach Name"},
        {"id": "bm", "barn_id": "barn-1", "role": "barn_manager", "full_name": "Manager"},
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
    await db.horses.insert_many([
        {"id": "h1", "owner_id": linked, "guardian_user_ids": ["g-a", "g-b"], "guardian_user_id": "g-b"},
        {"id": "h2", "owner_user_ids": [linked], "guardian_user_ids": ["g-b"]},
    ])
    await db.minor_contact_restrictions.insert_one({"id": "mcr1", "student_profile_id": "sp1", "guardian_user_id": "g-b",
                                                    "adult_user_id": "coach", "status": "active"})
    await db.riders.insert_one({"id": "r1", "student_profile_id": "sp1", "minor_status": status})
    await db.billing_responsibilities.insert_one({"id": "br1", "payer_user_id": "g-a", "rider_id": "r1", "status": "active"})


async def _notices(db, user_id, event=None):
    rows = await db.notifications.find({"user_id": user_id, "category": "adulthood_transition"}, {"_id": 0}).to_list(50)
    return [r for r in rows if event is None or r["event_type"] == event]


async def _case(db):
    return await db.adulthood_transitions.find_one({"student_profile_id": "sp1"}, {"_id": 0})


def test_nothing_happens_while_the_switch_is_off_and_the_old_lazy_release_still_works(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)

    async def check(db):
        await _seed(db, born=_born(-1, date.today()), status="")
        assert await adulthood.sweep(db, today=TODAY) == {"opened": 0, "notices": 0, "completed": 0, "failed": 0}
        assert await db.adulthood_transitions.count_documents({}) == 0
        released = await release_adult_guardian_links(db, await db.student_profiles.find_one({"id": "sp1"}))
        assert released == 2, "with no stored status the birthdate decides, as before"
    run_db(check)


def test_with_the_switch_on_the_lazy_release_still_backs_up_profiles_with_no_open_case(on):
    async def check(db):
        await _seed(db, born=_born(-1, date.today()), status="adult")
        profile = await db.student_profiles.find_one({"id": "sp1"})
        assert await release_adult_guardian_links(db, profile) == 2, "no case owns these links, so the release runs"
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
        case = await _case(db)
        assert set(case["notices"]) == {"d30", "d15", "d3"} and case["status"] == "scheduled"
        assert case["majority_age"] == 18 and case["threshold_version"] == adulthood.THRESHOLDS["version"]
        for uid in ("g-a", "g-b", "u-rider"):
            assert len(await _notices(db, uid)) == 3, uid
    run_db(check)


def test_a_case_opened_late_sends_only_the_latest_notice_and_a_login_issued_later_still_hears(on):
    async def check(db):
        await _seed(db, born=_born(2), linked=None)
        await adulthood.sweep(db, today=TODAY)
        assert set((await _case(db))["notices"]) == {"d3"}
        assert len(await _notices(db, "g-a")) == 1
        await db.users.update_one({"id": "u-rider"}, {"$set": {"student_profile_id": "sp1"}})
        await adulthood.sweep(db, today=TODAY + timedelta(days=2))
        assert (await db.users.find_one({"id": "u-rider"}))["minor_status"] == "adult", \
            "a login issued after the case opened is lifted too"
        assert await _notices(db, "u-rider", "adulthood_completed")
    run_db(check)


def test_at_adulthood_the_status_lifts_and_only_opted_in_guardians_continue(on):
    async def check(db):
        await _seed(db, born=_born(5))
        await adulthood.sweep(db, today=TODAY)
        link_a = await db.guardian_links.find_one({"id": "gl-a"}, {"_id": 0})
        await adulthood.set_continuation(db, await _case(db), link_a, billing=True, horse_care=True, actor_id="g-a",
                                         today=TODAY)
        counts = await adulthood.sweep(db, today=TODAY + timedelta(days=5))
        assert counts["completed"] == 1 and counts["failed"] == 0
        profile = await db.student_profiles.find_one({"id": "sp1"})
        assert profile["minor_status"] == "adult" and profile["minor_status_source"] == "adulthood_transition"
        assert minor_status_for_student(profile, as_of=TODAY + timedelta(days=5)) == "adult", "the guardian copy lifts"
        assert (await db.users.find_one({"id": "u-rider"}))["minor_status"] == "adult"
        assert (await db.riders.find_one({"id": "r1"}))["minor_status"] == "adult"
        a, b = await db.guardian_links.find_one({"id": "gl-a"}), await db.guardian_links.find_one({"id": "gl-b"})
        assert a["status"] == "continuing" and a["authority_scopes"] == [] and a["continuation"]["billing"] is True
        assert active_guardian_links([a]) == [], "no existing guardian check honours a continuing link"
        assert b["status"] == "revoked" and b["revoked_reason"] == "minor_reached_18"
        consents = {c["id"]: c["status"] for c in await db.guardian_workflow_consents.find({}).to_list(10)}
        assert consents == {"c-a": "revoked", "c-b": "revoked"}, "no guardian consent survives adulthood"
        h1, h2 = await db.horses.find_one({"id": "h1"}), await db.horses.find_one({"id": "h2"})
        assert h1["guardian_user_ids"] == ["g-a"] and h1["guardian_user_id"] is None
        assert h2["guardian_user_ids"] == [], "ownership through owner_user_ids counts too"
        assert (await db.minor_contact_restrictions.find_one({"id": "mcr1"}))["status"] == "ended_at_adulthood"
        assert "Coach Name" in (await _notices(db, "u-rider", "adulthood_restrictions_ended"))[0]["summary"]
        assert await _notices(db, "u-rider", "adulthood_completed")
        done = await _case(db)
        assert done["status"] == "completed"
        assert done["outcome"]["kept_link_ids"] == ["gl-a"] and done["outcome"]["ended_link_ids"] == ["gl-b"]
        assert done["outcome"]["billing_responsibility_ids_for_review"] == ["br1"]
        assert await _notices(db, "bm", "adulthood_billing_review"), "barn management is asked to review"
        assert (await db.billing_responsibilities.find_one({"id": "br1"}))["status"] == "active", "Finance's rows stay"
        assert (await adulthood.sweep(db, today=TODAY + timedelta(days=6)))["completed"] == 0
        assert len(profile["status_history"]) == 1
    run_db(check)


def test_completion_reads_the_continuations_stored_when_it_claims_the_case(on):
    async def check(db):
        await _seed(db, born=_born(0))
        profile = await db.student_profiles.find_one({"id": "sp1"}, {"_id": 0})
        case = await adulthood.open_case(db, profile, today=TODAY - timedelta(days=1))
        await db.adulthood_transitions.update_one({"id": case["id"]}, {"$set": {"continuations.gl-b": {
            "billing": False, "horse_care": True, "guardian_user_id": "g-b"}}})
        await adulthood.complete(db, case["id"], today=TODAY)
        assert (await db.guardian_links.find_one({"id": "gl-b"}))["status"] == "continuing", \
            "completion reads the claimed document, not an earlier snapshot"
    run_db(check)


def test_a_completion_that_stopped_part_way_is_retried(on):
    async def check(db):
        await _seed(db, born=_born(-1))
        profile = await db.student_profiles.find_one({"id": "sp1"}, {"_id": 0})
        case = await adulthood.open_case(db, profile, today=TODAY)
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        await db.adulthood_transitions.update_one({"id": case["id"]},
                                                  {"$set": {"status": "completing", "completing_at": old}})
        await db.student_profiles.update_one({"id": "sp1"}, {"$set": {"minor_status": "adult"}})
        counts = await adulthood.sweep(db, today=TODAY)
        assert counts["completed"] == 1
        assert (await _case(db))["status"] == "completed"
        assert (await db.guardian_links.find_one({"id": "gl-a"}))["status"] == "revoked"
        fresh = (await db.adulthood_transitions.find_one({"id": case["id"]}))
        assert fresh["status"] == "completed"
    run_db(check)


def test_a_fresh_completing_claim_is_not_taken_twice(on):
    async def check(db):
        await _seed(db, born=_born(-1))
        case = await adulthood.open_case(db, await db.student_profiles.find_one({"id": "sp1"}, {"_id": 0}), today=TODAY)
        await db.adulthood_transitions.update_one(
            {"id": case["id"]}, {"$set": {"status": "completing", "completing_at": datetime.now(timezone.utc).isoformat()}})
        assert await adulthood.complete(db, case["id"], today=TODAY) is None
    run_db(check)


def test_a_disputed_restricted_or_ended_guardian_cannot_continue(on):
    async def check(db):
        await _seed(db, born=_born(5))
        await adulthood.sweep(db, today=TODAY)
        case = await _case(db)
        await db.guardian_links.update_one({"id": "gl-a"}, {"$set": {"disputed": True}})
        with pytest.raises(adulthood.ContinuationRefused):
            await adulthood.set_continuation(db, case, await db.guardian_links.find_one({"id": "gl-a"}), billing=True,
                                             horse_care=False, actor_id="g-a", today=TODAY)
        for field in ("restricted_scopes", "restricted_workflows"):
            await db.guardian_links.update_one({"id": "gl-a"}, {"$set": {"disputed": False, field: ["MESSAGING"]}})
            with pytest.raises(adulthood.ContinuationRefused):
                await adulthood.set_continuation(db, case, await db.guardian_links.find_one({"id": "gl-a"}),
                                                 billing=True, horse_care=False, actor_id="g-a", today=TODAY)
            await db.guardian_links.update_one({"id": "gl-a"}, {"$unset": {field: ""}})
        healthy = await db.guardian_links.find_one({"id": "gl-b"})
        with pytest.raises(adulthood.ContinuationRefused):
            await adulthood.set_continuation(db, case, healthy, billing=True, horse_care=False, actor_id="g-b",
                                             today=TODAY + timedelta(days=5))
        await db.users.update_one({"id": "g-b"}, {"$set": {"account_status": "deleted"}})
        with pytest.raises(adulthood.ContinuationRefused):
            await adulthood.set_continuation(db, case, healthy, billing=True, horse_care=False, actor_id="g-b", today=TODAY)
    run_db(check)


def test_an_opt_in_that_stops_qualifying_before_the_birthday_ends_and_the_guardian_is_told(on):
    async def check(db):
        await _seed(db, born=_born(5))
        await adulthood.sweep(db, today=TODAY)
        await adulthood.set_continuation(db, await _case(db), await db.guardian_links.find_one({"id": "gl-a"}),
                                         billing=False, horse_care=True, actor_id="g-a", today=TODAY)
        await db.guardian_links.update_one({"id": "gl-a"}, {"$set": {"disputed": True}})
        await adulthood.sweep(db, today=TODAY + timedelta(days=5))
        assert (await db.guardian_links.find_one({"id": "gl-a"}))["status"] == "revoked"
        assert "g-a" not in (await db.horses.find_one({"id": "h1"}))["guardian_user_ids"]
        assert await _notices(db, "g-a", "adulthood_continuation_refused")
    run_db(check)


def test_a_retry_finishes_a_link_that_was_ended_before_the_crash(on):
    async def check(db):
        await _seed(db, born=_born(-1))
        case = await adulthood.open_case(db, await db.student_profiles.find_one({"id": "sp1"}, {"_id": 0}), today=TODAY)
        # Crash state: gl-b already revoked, but its consent and horse guardianship left behind.
        await db.guardian_links.update_one({"id": "gl-b"}, {"$set": {"status": "revoked", "revoked_reason": "minor_reached_18"}})
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        await db.adulthood_transitions.update_one({"id": case["id"]},
                                                  {"$set": {"status": "completing", "completing_at": old}})
        await adulthood.sweep(db, today=TODAY)
        assert "g-b" not in (await db.horses.find_one({"id": "h1"}))["guardian_user_ids"]
        assert (await db.horses.find_one({"id": "h2"}))["guardian_user_ids"] == []
        assert (await db.guardian_workflow_consents.find_one({"id": "c-b"}))["status"] == "revoked"
    run_db(check)


def test_an_open_case_defers_the_lazy_release_until_it_completes(on):
    async def check(db):
        await _seed(db, born=_born(5))
        await adulthood.sweep(db, today=TODAY)
        profile = await db.student_profiles.find_one({"id": "sp1"})
        await db.student_profiles.update_one({"id": "sp1"}, {"$set": {"minor_status": "adult"}})
        assert await release_adult_guardian_links(db, {**profile, "minor_status": "adult"}) == 0, "the case owns the links"
        assert (await db.guardian_links.find_one({"id": "gl-a"}))["status"] == "active"
        counts = await adulthood.sweep(db, today=TODAY + timedelta(days=5))
        assert counts["completed"] == 1, "a due case completes even after its profile was set adult by hand"
        assert (await _case(db))["status"] == "completed"
    run_db(check)


def test_a_stale_adult_is_completed_at_once_without_notices(on):
    async def check(db):
        await _seed(db, born=_born(-400))
        counts = await adulthood.sweep(db, today=TODAY)
        assert counts == {"opened": 1, "notices": 0, "completed": 1, "failed": 0}
        assert (await db.student_profiles.find_one({"id": "sp1"}))["minor_status"] == "adult"
    run_db(check)


def test_deleting_a_guardian_account_ends_a_continuing_link(on):
    async def check(db):
        from core.account_lifecycle import anonymize_and_deactivate_user
        await _seed(db, born=_born(-1))
        await db.guardian_links.update_one({"id": "gl-a"}, {"$set": {"status": "continuing"}})
        guardian = await db.users.find_one({"id": "g-a"}, {"_id": 0})
        await anonymize_and_deactivate_user(db, guardian, performed_by={"id": "g-a", "role": "parent"})
        link = await db.guardian_links.find_one({"id": "gl-a"})
        assert link["status"] == "revoked" and link["revoked_reason"] == "guardian_account_deleted"
    run_db(check)


def test_a_29_february_birthday_reaches_adulthood_on_1_march():
    assert adulthood.adult_on(date(2008, 2, 29), 18) == date(2026, 3, 1)
    assert adulthood.adult_on(date(2008, 3, 1), 18) == date(2026, 3, 1)


async def _call(db, user, method, path, body=None):
    app = FastAPI()

    async def get_user():
        return dict(user)
    app.include_router(adulthood_routes.build_router(db=db, get_current_user=get_user), prefix="/api")
    app.include_router(adulthood_routes.build_me_router(db=db, get_current_user=get_user), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, json=body)


G_A = {"id": "g-a", "role": "parent", "barn_id": "barn-1"}
G_B = {"id": "g-b", "role": "parent", "barn_id": "barn-1"}
RIDER = {"id": "u-rider", "role": "rider", "barn_id": "barn-1"}
OTHER = {"id": "u-other", "role": "rider", "barn_id": "barn-1"}
MANAGER = {"id": "bm", "role": "barn_manager", "barn_id": "barn-1"}
OTHER_MANAGER = {"id": "bm2", "role": "barn_manager", "barn_id": "barn-2"}


def test_routes_are_404_while_off_even_for_a_real_guardian(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)

    async def check(db):
        await _seed(db, born=_born(10, date.today()))
        await db.guardian_links.update_one({"id": "gl-b"}, {"$set": {"status": "continuing"}})
        await db.student_profiles.update_one({"id": "sp1"}, {"$set": {"minor_status": "adult"}})
        for user, method, path, body in (
                (G_A, "GET", "/api/student-profiles/sp1/adulthood-transition", None),
                (G_A, "POST", "/api/student-profiles/sp1/adulthood-transition/continuation", {"billing": True}),
                (RIDER, "GET", "/api/me/guardian-continuations", None),
                (RIDER, "POST", "/api/me/guardian-continuations/gl-b/end", None)):
            assert (await _call(db, user, method, path, body)).status_code == 404, path
    run_db(check)


def test_a_guardian_opts_in_sees_only_their_choice_and_the_adult_rider_can_end_it(on):
    async def check(db):
        await _seed(db, born=_born(10, date.today()))
        base = "/api/student-profiles/sp1/adulthood-transition"
        assert (await _call(db, OTHER, "GET", base)).status_code == 404
        assert (await _call(db, OTHER_MANAGER, "GET", base)).status_code == 404, "another barn's manager sees nothing"
        assert (await _call(db, G_A, "GET", base)).json()["case"] is None, "reading never opens a case"
        assert (await _call(db, OTHER, "POST", base + "/continuation", {"billing": True})).status_code == 403
        r = await _call(db, G_A, "POST", base + "/continuation", {"billing": True, "horse_care": False})
        assert r.status_code == 200, r.text
        assert r.json()["case"]["my_continuation"]["billing"] is True
        await _call(db, G_B, "POST", base + "/continuation", {"billing": False, "horse_care": True})
        seen_by_b = (await _call(db, G_B, "GET", base)).json()["case"]
        assert seen_by_b["my_continuation"]["horse_care"] is True
        assert not {"continuations", "history", "outcome", "notices"} & set(seen_by_b), "no other guardian's choice leaks"
        managed = (await _call(db, MANAGER, "GET", base)).json()["case"]
        assert set(managed["continuations"]) == {"gl-a", "gl-b"}
        assert "continuations" not in (await _call(db, RIDER, "GET", base)).json()["case"]
        await adulthood.sweep(db, today=date.today() + timedelta(days=10))
        listed = (await _call(db, RIDER, "GET", "/api/me/guardian-continuations")).json()["items"]
        assert sorted(i["id"] for i in listed) == ["gl-a", "gl-b"]
        assert (await _call(db, OTHER, "POST", "/api/me/guardian-continuations/gl-a/end")).status_code == 404
        r = await _call(db, RIDER, "POST", "/api/me/guardian-continuations/gl-b/end")
        assert r.status_code == 200
        link = await db.guardian_links.find_one({"id": "gl-b"})
        assert link["status"] == "revoked" and link["revoked_reason"] == "continuation_ended_by_rider"
        assert (await db.horses.find_one({"id": "h1"}))["guardian_user_ids"] == [], "horse care ends with it"
        assert len(await _notices(db, "g-b", "adulthood_continuation_ended")) == 1
        r = await _call(db, G_B, "POST", base + "/continuation", {"billing": True})
        assert r.status_code == 403, "a former guardian cannot opt back in"
    run_db(check)


def test_continuation_outside_the_window_is_refused(on):
    async def check(db):
        await _seed(db, born=_born(200, date.today()))
        r = await _call(db, G_A, "POST", "/api/student-profiles/sp1/adulthood-transition/continuation", {"billing": True})
        assert r.status_code == 409
    run_db(check)


def _audit_calls(monkeypatch):
    calls = []

    async def capture(**kwargs):
        calls.append(kwargs)
    monkeypatch.setattr(audit, "record", capture)
    return calls


def test_a_completed_transition_leaves_no_stale_typed_age_on_the_rider_row(on, monkeypatch):
    # rider_access.adult_on_every_record (#684): with no birthdate on the rider row a
    # typed age under 18 keeps the rider hidden from account links, even once adult.
    from core.rider_access import adult_on_every_record
    calls = _audit_calls(monkeypatch)

    # adult_on_every_record reads the profile birthdate against the real clock, so
    # this rider is already past 18 today: a stale adult, completed on the first pass.
    today = date.today()

    async def check(db):
        await _seed(db, born=_born(-3, today))
        await db.riders.update_one({"id": "r1"}, {"$set": {"barn_id": "barn-1", "age": 15}})
        await db.riders.insert_one({"id": "r2", "student_profile_id": "sp1", "barn_id": "barn-1", "age": "fifteen",
                                    "minor_status": "minor_13_to_17"})
        assert not await adult_on_every_record(db, await db.riders.find_one({"id": "r1"}, {"_id": 0}))
        await adulthood.sweep(db, today=today)
        r1 = await db.riders.find_one({"id": "r1"}, {"_id": 0})
        r2 = await db.riders.find_one({"id": "r2"}, {"_id": 0})
        assert r1["minor_status"] == "adult" and r1["age"] == 18
        assert r2["minor_status"] == "adult" and r2["age"] == 18, "an unreadable typed age is replaced too"
        assert await adult_on_every_record(db, r1) and await adult_on_every_record(db, r2)
        done = await _case(db)
        assert sorted(done["outcome"]["rider_ids_updated"]) == ["r1", "r2"]
        assert done["outcome"]["rider_ids_birthdate_conflict"] == []
        rows = [c for c in calls if c["action"] == "identity.adulthood.rider_row_updated"]
        assert sorted(c["resource_id"] for c in rows) == ["r1", "r2"]
        r1_audit = next(c for c in rows if c["resource_id"] == "r1")
        assert r1_audit["metadata"]["before"] == {"minor_status": "minor_13_to_17", "age": 15}
        assert r1_audit["metadata"]["after"] == {"minor_status": "adult", "age": 18}
        # repeating the completion changes nothing more
        case = await _case(db)
        assert await adulthood._settle_rider_rows(db, case, await db.student_profiles.find_one({"id": "sp1"}),
                                                  today=today, now="t") == {
            "rider_ids_updated": [], "rider_ids_birthdate_conflict": []}
    run_db(check)


def test_a_rider_row_whose_own_birthdate_says_minor_is_left_and_listed(on, monkeypatch):
    _audit_calls(monkeypatch)

    async def check(db):
        await _seed(db, born=_born(5))
        await db.riders.insert_one({"id": "r-other", "student_profile_id": "sp1", "barn_id": "barn-1", "age": 12,
                                    "birthdate": _born(2000), "minor_status": "under_13"})
        await adulthood.sweep(db, today=TODAY)
        await adulthood.sweep(db, today=TODAY + timedelta(days=5))
        other = await db.riders.find_one({"id": "r-other"}, {"_id": 0})
        assert other["minor_status"] == "under_13" and other["age"] == 12, "a row's own birthdate is never overridden"
        assert (await _case(db))["outcome"]["rider_ids_birthdate_conflict"] == ["r-other"]
    run_db(check)


def test_a_rider_not_yet_adult_is_untouched(on, monkeypatch):
    calls = _audit_calls(monkeypatch)

    async def check(db):
        await _seed(db, born=_born(20))
        await db.riders.update_one({"id": "r1"}, {"$set": {"barn_id": "barn-1", "age": 17}})
        await adulthood.sweep(db, today=TODAY)
        r1 = await db.riders.find_one({"id": "r1"}, {"_id": 0})
        assert r1["minor_status"] == "minor_13_to_17" and r1["age"] == 17
        assert not [c for c in calls if c["action"] == "identity.adulthood.rider_row_updated"]
    run_db(check)


def test_a_rider_rows_own_adult_birthdate_wins_and_an_unreadable_profile_birthdate_unsets_the_age(on, monkeypatch):
    _audit_calls(monkeypatch)
    today = date.today()

    async def check(db):
        case = {"id": "adt_x", "student_profile_id": "sp1", "barn_id": "barn-1"}
        await db.riders.insert_many([
            {"id": "r-own", "student_profile_id": "sp1", "barn_id": "barn-1", "birthdate": _born(-400, today), "age": 15,
             "minor_status": "adult"},
            {"id": "r-typed", "student_profile_id": "sp1", "barn_id": "barn-1", "age": 15, "minor_status": "adult"}])
        result = await adulthood._settle_rider_rows(db, case, {"id": "sp1", "birthdate": "not a date"}, today=today, now="t")
        own = await db.riders.find_one({"id": "r-own"}, {"_id": 0})
        assert own["age"] == 15, "a row's own birthdate decides over its typed age; nothing to change"
        typed = await db.riders.find_one({"id": "r-typed"}, {"_id": 0})
        assert "age" not in typed and typed["minor_status"] == "adult"
        assert result == {"rider_ids_updated": ["r-typed"], "rider_ids_birthdate_conflict": []}
    run_db(check)
