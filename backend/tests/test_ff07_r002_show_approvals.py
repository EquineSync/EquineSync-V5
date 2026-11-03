"""FF-07-R002 slice S: the owner's approval to take a leased horse to a show, dormant behind
HLC_FEATURES=show_approvals.

- Founder, 3 Nov 2026: a show needs the owner's approval unless the lease grants compete-and-haul; the show organizer
  receives the owner's name and contact.
- Privacy (lead, 3 Nov): the owner agrees to the disclosure before approving and chooses the one contact shared.
- permits(use="compete") is allowed while an approval covers the show asked about; a lease that ends closes them.
- Switch off: every route is absent and no approval counts.

Real Mongo; the authenticated dependency is synthetic.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core import audit, hlc_features, lease_terms  # noqa: E402
from core import leasee_grants as lg  # noqa: E402
from core import show_approvals  # noqa: E402
from routes.show_approvals import build_router  # noqa: E402
from test_onboarding_recovery_commands import run_db  # noqa: E402

BARN = "barn-1"
OWNER = {"id": "owner-1", "role": "horse_owner", "barn_id": BARN, "email": "olive@example.com", "full_name": "Olive",
         "phone": "+15550100"}
LESSEE = {"id": "lessee-1", "role": "horse_owner", "barn_id": BARN, "email": "lee@example.com", "full_name": "Lee",
          "account_status": "active"}
MANAGER = {"id": "mgr-1", "role": "barn_manager", "barn_id": BARN, "email": "m@example.com", "full_name": "Mo"}
STRANGER = {"id": "rider-9", "role": "rider", "barn_id": BARN, "email": "r9@example.com", "minor_status": "adult"}
HORSE = {"id": "h-bella", "barn_id": BARN, "name": "Bella", "primary_owner_id": "owner-1", "lessee_user_ids": ["lessee-1"]}
TERMS = lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}}})
PATH = "/horses/h-bella/show-approvals"


AUDITED: list = []


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    AUDITED.clear()

    async def keep(**kwargs):
        AUDITED.append(kwargs)
    monkeypatch.setattr(audit, "record", keep)
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.SHOW_APPROVALS)


async def _seed(db, terms=TERMS, ends_at=None):
    await db.users.insert_many([dict(u) for u in (OWNER, LESSEE, MANAGER, STRANGER)])
    await db.horses.insert_one(dict(HORSE))
    grant = lg.new_grant(horse=HORSE, grantor=OWNER, grantor_kind="owner", grantee_user_id="lessee-1",
                         grantee_email=LESSEE["email"], ends_at=ends_at, note=None, now=lg.now_utc())
    grant["lease_terms_v2"] = terms
    await db[lg.COLLECTION].insert_one(grant)
    return grant["id"]


async def _call(db, user, method, path, body=None):
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=lambda: dict(user)), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, f"/api{path}", json=body)


def _day(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).date().isoformat()


def _show(days=10, **extra):
    return {"name": "County Fair", "starts_on": _day(days), "ends_on": _day(days + 1), "location": "Fairgrounds", **extra}


async def _compete(db, **kwargs):
    return await lease_terms.permits(db, horse_id="h-bella", person_user_id="lessee-1", use="compete", **kwargs)


@pytest.mark.requires_mongo
def test_the_lessee_asks_the_owner_approves_with_the_disclosure_and_the_show_is_allowed(_require_mongo):
    async def check(db):
        await _seed(db)
        assert (await _compete(db, on_date=_day(10)))["reason"] == "owner_approval_needed"
        listed = (await _call(db, LESSEE, "GET", PATH)).json()
        assert listed["can_request"] is True and listed["disclosure_wording"] == lease_terms.DISCLOSURE_WORDING
        made = await _call(db, LESSEE, "POST", PATH, _show(note="First rated show"))
        assert made.status_code == 200, made.text
        row = made.json()["approval"]
        assert row["status"] == "requested" and row["show"]["name"] == "County Fair"
        assert [n["event_type"] async for n in db.notifications.find({"user_id": "owner-1"})] == ["show_approval.requested"]
        decide = f"{PATH}/{row['id']}/decide"
        # Approving needs the owner's agreement to the disclosure, and only the owner decides.
        assert (await _call(db, OWNER, "POST", decide, {"approve": True, "contact_kind": "email"})).status_code == 422
        assert (await _call(db, MANAGER, "POST", decide, {"approve": True, "agree_disclosure": True,
                                                          "contact_kind": "email"})).status_code == 403
        assert (await _call(db, LESSEE, "POST", decide, {"approve": True, "agree_disclosure": True,
                                                         "contact_kind": "email"})).status_code == 403
        done = await _call(db, OWNER, "POST", decide, {"approve": True, "agree_disclosure": True, "contact_kind": "phone"})
        assert done.status_code == 200, done.text
        approved = done.json()["approval"]
        assert approved["status"] == "approved"
        assert approved["disclosure"]["version"] == lease_terms.DISCLOSURE_VERSION
        # Only the owner's name and the one chosen contact go to the organizer, read from the account (a reference).
        assert approved["organizer_contact"] == {"name": "Olive", "kind": "phone", "value": "+15550100"}
        stored = await db[show_approvals.COLLECTION].find_one({"id": row["id"]}, {"_id": 0})
        assert "+15550100" not in str(stored) and stored["disclosure"]["contact_kind"] == "phone"
        await db.users.update_one({"id": "owner-1"}, {"$set": {"phone": "+15550199"}})
        listed = (await _call(db, LESSEE, "GET", PATH)).json()["items"]
        assert listed[0]["organizer_contact"]["value"] == "+15550199"
        # No contact value in any notice or audit metadata (audit keeps only the actor's id, email and role).
        notices = str([n async for n in db.notifications.find({}, {"_id": 0})])
        assert "+1555" not in notices + str([a["metadata"] for a in AUDITED]) and "olive@example.com" not in notices
        assert [a["action"] for a in AUDITED] == ["show_approval.requested", "show_approval.approved"]
        assert AUDITED[-1]["metadata"]["contact_kind"] == "phone"
        assert [n["event_type"] async for n in db.notifications.find({"user_id": "lessee-1"})] == ["show_approval.approved"]
        covered = await _compete(db, on_date=_day(11))
        assert covered["allowed"] is True and covered["show_approval_id"] == row["id"]
        assert (await _compete(db, on_date=_day(13)))["allowed"] is False    # another show still needs asking
        assert (await _compete(db))["allowed"] is False                       # no show named, nothing covered
        assert (await lease_terms.permits(db, horse_id="h-bella", person_user_id="rider-9", use="compete",
                                          on_date=_day(10)))["allowed"] is False
    run_db(check)


@pytest.mark.requires_mongo
def test_decline_revoke_and_withdraw_end_the_approval(_require_mongo):
    async def check(db):
        await _seed(db)
        first = (await _call(db, LESSEE, "POST", PATH, _show())).json()["approval"]
        declined = await _call(db, OWNER, "POST", f"{PATH}/{first['id']}/decide", {"approve": False, "reason": "Not ready"})
        assert declined.json()["approval"]["status"] == "declined"
        assert declined.json()["approval"]["organizer_contact"] is None
        assert (await _compete(db, on_date=_day(10)))["allowed"] is False
        second = (await _call(db, LESSEE, "POST", PATH, _show())).json()["approval"]
        await _call(db, OWNER, "POST", f"{PATH}/{second['id']}/decide",
                    {"approve": True, "agree_disclosure": True, "contact_kind": "email"})
        revoked = await _call(db, OWNER, "POST", f"{PATH}/{second['id']}/revoke", {"reason": "Lameness"})
        assert revoked.json()["approval"]["status"] == "revoked"
        assert revoked.json()["approval"]["organizer_contact"] is None
        assert (await _compete(db, on_date=_day(10)))["allowed"] is False
        third = (await _call(db, LESSEE, "POST", PATH, _show())).json()["approval"]
        assert (await _call(db, OWNER, "POST", f"{PATH}/{third['id']}/withdraw")).status_code == 403
        gone = await _call(db, LESSEE, "POST", f"{PATH}/{third['id']}/withdraw")
        assert gone.json()["approval"]["status"] == "withdrawn"
        assert (await _call(db, OWNER, "POST", f"{PATH}/{third['id']}/decide",
                            {"approve": True, "agree_disclosure": True, "contact_kind": "email"})).status_code == 409
        events = sorted([n["event_type"] async for n in db.notifications.find({"user_id": "lessee-1"})])
        assert events == ["show_approval.approved", "show_approval.declined", "show_approval.revoked"]
    run_db(check)


@pytest.mark.requires_mongo
def test_requests_are_refused_when_not_needed_past_the_lease_or_already_over(_require_mongo):
    async def check(db):
        await _seed(db, ends_at=(lg.now_utc() + timedelta(days=20)).isoformat())
        assert (await _call(db, LESSEE, "POST", PATH, _show(days=25))).json()["detail"]["code"] == "after_lease_ends"
        assert (await _call(db, LESSEE, "POST", PATH, _show(days=-5))).status_code == 422
        assert (await _call(db, LESSEE, "POST", PATH, {"name": "Long", "starts_on": _day(1),
                                                         "ends_on": _day(40)})).status_code == 422
        assert (await _call(db, STRANGER, "POST", PATH, _show())).status_code == 403
        assert (await _call(db, STRANGER, "GET", PATH)).status_code == 403
        # Compete-and-haul with the disclosure agreed needs no per-show approval.
        await db[lg.COLLECTION].update_many({}, {"$set": {
            "lease_terms_v2": lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}, "compete_and_haul": True}}),
            "show_disclosure": {"agreed_at": lg.now_utc().isoformat(), "version": lease_terms.DISCLOSURE_VERSION}}})
        refused = await _call(db, LESSEE, "POST", PATH, _show())
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "approval_not_needed"
        assert (await _call(db, LESSEE, "GET", PATH)).json()["can_request"] is False
    run_db(check)


@pytest.mark.requires_mongo
def test_compete_and_haul_without_the_disclosure_still_asks_per_show(_require_mongo):
    async def check(db):
        await _seed(db, terms=lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}, "compete_and_haul": True}}))
        assert (await _compete(db, on_date=_day(10)))["reason"] == "owner_disclosure_missing"
        row = (await _call(db, LESSEE, "POST", PATH, _show())).json()["approval"]
        await _call(db, OWNER, "POST", f"{PATH}/{row['id']}/decide",
                    {"approve": True, "agree_disclosure": True, "contact_kind": "email"})
        assert (await _compete(db, on_date=_day(10)))["allowed"] is True
    run_db(check)


@pytest.mark.requires_mongo
def test_a_training_show_event_is_named_by_id_and_its_staff_read_the_contact(_require_mongo):
    async def check(db):
        await _seed(db)
        await db.training_events.insert_many([
            {"id": "ev-show", "barn_id": BARN, "kind": "show", "status": "open", "title": "Spring Show",
             "start_date": _day(14), "end_date": _day(15), "location": "Main ring"},
            {"id": "ev-draft", "barn_id": BARN, "kind": "show", "status": "draft", "title": "Draft", "start_date": _day(3)},
            {"id": "ev-clinic", "barn_id": BARN, "kind": "clinic", "status": "open", "title": "Clinic", "start_date": _day(3)},
            {"id": "ev-other", "barn_id": "barn-2", "kind": "show", "status": "open", "title": "Away", "start_date": _day(3)}])
        for missing in ("ev-draft", "ev-clinic", "ev-other", "ev-none"):
            assert (await _call(db, LESSEE, "POST", PATH, {"event_id": missing})).status_code == 404
        row = (await _call(db, LESSEE, "POST", PATH, {"event_id": "ev-show"})).json()["approval"]
        assert row["show"] == {"event_id": "ev-show", "name": "Spring Show", "starts_on": _day(14),
                               "ends_on": _day(15), "location": "Main ring"}
        assert await show_approvals.organizer_contact_for(db, horse_id="h-bella", person_user_id="lessee-1",
                                                          event_id="ev-show") is None
        await _call(db, OWNER, "POST", f"{PATH}/{row['id']}/decide",
                    {"approve": True, "agree_disclosure": True, "contact_kind": "email"})
        assert (await _compete(db, event_id="ev-show"))["allowed"] is True
        assert (await _compete(db, event_id="ev-clinic"))["allowed"] is False
        assert await show_approvals.organizer_contact_for(db, horse_id="h-bella", person_user_id="lessee-1",
                                                          event_id="ev-show") == {
            "name": "Olive", "kind": "email", "value": "olive@example.com"}
    run_db(check)


@pytest.mark.requires_mongo
def test_the_owner_without_a_phone_is_told_and_a_retry_answers_with_its_request(_require_mongo):
    async def check(db):
        await _seed(db)
        await db.users.update_one({"id": "owner-1"}, {"$unset": {"phone": ""}})
        first = await _call(db, LESSEE, "POST", PATH, _show(request_id="show-attempt-1"))
        again = await _call(db, LESSEE, "POST", PATH, _show(request_id="show-attempt-1"))
        assert again.json()["replayed"] is True and again.json()["approval"]["id"] == first.json()["approval"]["id"]
        assert await db[show_approvals.COLLECTION].count_documents({}) == 1
        missing = await _call(db, OWNER, "POST", f"{PATH}/{first.json()['approval']['id']}/decide",
                              {"approve": True, "agree_disclosure": True, "contact_kind": "phone"})
        assert missing.status_code == 422 and missing.json()["detail"]["code"] == "contact_missing"
    run_db(check)


@pytest.mark.requires_mongo
def test_a_lease_that_ends_closes_its_requests_and_approvals(_require_mongo):
    async def check(db):
        lease = await _seed(db)
        asked = (await _call(db, LESSEE, "POST", PATH, _show())).json()["approval"]
        other = (await _call(db, LESSEE, "POST", PATH, _show(days=20))).json()["approval"]
        await _call(db, OWNER, "POST", f"{PATH}/{other['id']}/decide",
                    {"approve": True, "agree_disclosure": True, "contact_kind": "email"})
        row = await db[lg.COLLECTION].find_one({"id": lease}, {"_id": 0})
        await lg.revoke(db, grant_row=row, actor=OWNER, reason="lease ended early")
        states = {r["id"]: r["status"] async for r in db[show_approvals.COLLECTION].find({}, {"_id": 0})}
        assert states == {asked["id"]: "lease_ended", other["id"]: "lease_ended"}
    run_db(check)


def test_the_switch_off_hides_the_routes_and_no_approval_counts(monkeypatch):
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    app = FastAPI()
    app.include_router(build_router(db=None, get_current_user=lambda: dict(LESSEE)), prefix="/api")
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def probe():
        async with client:
            return [(await client.request(m, f"/api{p}", json=b)).status_code for m, p, b in (
                ("GET", PATH, None), ("POST", PATH, _show()), ("POST", f"{PATH}/sa_1/withdraw", None))]
    assert asyncio.run(probe()) == [404, 404, 404]
    assert asyncio.run(show_approvals.approval_covering(None, lease_ids=["l"], person_user_id="lessee-1",
                                                        on_date=_day(1))) is None


@pytest.mark.requires_mongo
def test_the_owner_may_share_no_contact_and_still_approve(_require_mongo):
    async def check(db):
        await _seed(db)
        row = (await _call(db, LESSEE, "POST", PATH, _show())).json()["approval"]
        done = await _call(db, OWNER, "POST", f"{PATH}/{row['id']}/decide", {"approve": True, "contact_kind": "none"})
        assert done.status_code == 200, done.text
        assert done.json()["approval"]["organizer_contact"] is None
        assert done.json()["approval"]["disclosure"] == {"agreed_at": None, "version": None, "contact_kind": "none"}
        assert (await _compete(db, on_date=_day(10)))["allowed"] is True
        assert (await _call(db, OWNER, "POST", f"{PATH}/{row['id']}/decide",
                            {"approve": False})).status_code == 409   # decided once
    run_db(check)


@pytest.mark.requires_mongo
def test_the_permits_contract_training_calls_for_a_show(_require_mongo):
    """The read Training's show-entry path calls (lead, 3 Nov): permits(use="compete", event_id=... or on_date=...).
    Uncovered, the answer is unchanged; covered, it is exactly this shape."""
    async def check(db):
        lease = await _seed(db)
        await db.training_events.insert_one({"id": "ev-show", "barn_id": BARN, "kind": "show", "status": "open",
                                             "title": "Spring Show", "start_date": _day(14), "end_date": _day(14)})
        before = {"restricted": True, "role": "lessee", "allowed": False, "reason": "owner_approval_needed",
                  "lease_id": lease}
        assert await _compete(db, event_id="ev-show") == before
        assert await _compete(db, on_date=_day(14)) == before
        row = (await _call(db, LESSEE, "POST", PATH, {"event_id": "ev-show"})).json()["approval"]
        await _call(db, OWNER, "POST", f"{PATH}/{row['id']}/decide", {"approve": True, "contact_kind": "none"})
        covered = {"restricted": True, "role": "lessee", "allowed": True, "lease_id": lease, "show_approval_id": row["id"]}
        assert await _compete(db, event_id="ev-show") == covered
        assert await _compete(db, on_date=_day(14)) == before      # an outside show that day is another show
        assert await _compete(db) == before                        # no show named: nothing is covered
        outside = (await _call(db, LESSEE, "POST", PATH, {"name": "Open Show", "starts_on": _day(20)})).json()["approval"]
        await _call(db, OWNER, "POST", f"{PATH}/{outside['id']}/decide", {"approve": True, "contact_kind": "none"})
        assert await _compete(db, on_date=_day(20)) == {**covered, "show_approval_id": outside["id"]}
        assert await _compete(db, on_date=_day(21)) == before
    run_db(check)


@pytest.mark.requires_mongo
def test_show_days_are_the_barns_days(_require_mongo, monkeypatch):
    """At 21:00 in New York on a show's last day, UTC is already the next day; the show is still on."""
    async def check(db):
        await _seed(db)
        await db.barns.insert_one({"id": BARN, "name": "Barn", "timezone": "America/New_York"})
        last_day = "2030-05-06"
        monkeypatch.setattr(show_approvals, "now_utc", lambda: datetime(2030, 5, 7, 1, 0, tzinfo=timezone.utc))
        made = await _call(db, LESSEE, "POST", PATH, {"name": "Evening Show", "starts_on": last_day, "ends_on": last_day})
        assert made.status_code == 200, made.text
        row = made.json()["approval"]
        await _call(db, OWNER, "POST", f"{PATH}/{row['id']}/decide",
                    {"approve": True, "agree_disclosure": True, "contact_kind": "email"})
        assert (await _call(db, LESSEE, "GET", PATH)).json()["items"][0]["organizer_contact"]["kind"] == "email"
        assert (await _call(db, OWNER, "POST", f"{PATH}/{row['id']}/revoke", {})).status_code == 200
    run_db(check)


@pytest.mark.requires_mongo
def test_each_approval_covers_only_its_own_show(_require_mongo):
    async def check(db):
        await _seed(db)
        await db.training_events.insert_one({"id": "ev-show", "barn_id": BARN, "kind": "show", "status": "open",
                                             "title": "Spring Show", "start_date": _day(14), "end_date": _day(14)})
        row = (await _call(db, LESSEE, "POST", PATH, {"event_id": "ev-show"})).json()["approval"]
        await _call(db, OWNER, "POST", f"{PATH}/{row['id']}/decide", {"approve": True, "contact_kind": "none"})
        assert (await _compete(db, event_id="ev-show"))["allowed"] is True
        # The Training show's approval does not cover an outside show on the same day.
        assert (await _compete(db, on_date=_day(14)))["allowed"] is False
        # A rescheduled or cancelled show needs asking again.
        await db.training_events.update_one({"id": "ev-show"}, {"$set": {"start_date": _day(15), "end_date": _day(15)}})
        assert (await _compete(db, event_id="ev-show"))["allowed"] is False
        await db.training_events.update_one({"id": "ev-show"}, {"$set": {"start_date": _day(14), "end_date": _day(14),
                                                                         "status": "cancelled"}})
        assert (await _compete(db, event_id="ev-show"))["allowed"] is False
        with pytest.raises(ValueError):
            await _compete(db, on_date="not-a-date")
    run_db(check)


@pytest.mark.requires_mongo
def test_a_request_under_an_ended_lease_cannot_be_approved_and_past_shows_keep_no_contact(_require_mongo):
    async def check(db):
        lease = await _seed(db)
        asked = (await _call(db, LESSEE, "POST", PATH, _show())).json()["approval"]
        done = (await _call(db, LESSEE, "POST", PATH, _show(days=3))).json()["approval"]
        await _call(db, OWNER, "POST", f"{PATH}/{done['id']}/decide",
                    {"approve": True, "agree_disclosure": True, "contact_kind": "email"})
        await db[show_approvals.COLLECTION].update_one({"id": done["id"]}, {"$set": {
            "show.starts_on": _day(-3), "show.ends_on": _day(-2)}})
        listed = {i["id"]: i for i in (await _call(db, OWNER, "GET", PATH)).json()["items"]}
        assert listed[done["id"]]["status"] == "approved" and listed[done["id"]]["organizer_contact"] is None
        # The lease passed its end before any expiry pass ran: the request cannot be approved, and it closes.
        await db[lg.COLLECTION].update_one({"id": lease}, {"$set": {"ends_at": (lg.now_utc() - timedelta(hours=1)).isoformat()}})
        late = await _call(db, OWNER, "POST", f"{PATH}/{asked['id']}/decide",
                           {"approve": True, "agree_disclosure": True, "contact_kind": "email"})
        assert late.status_code == 409 and late.json()["detail"]["code"] == "lease_ended"
        assert (await db[show_approvals.COLLECTION].find_one({"id": asked["id"]}))["status"] == "lease_ended"
    run_db(check)


@pytest.mark.requires_mongo
def test_two_retries_at_once_make_one_request(_require_mongo):
    async def check(db):
        await _seed(db)
        both = await asyncio.gather(*[_call(db, LESSEE, "POST", PATH, _show(request_id="show-attempt-9")) for _ in range(2)])
        assert all(r.status_code == 200 for r in both), [r.text for r in both]
        assert len({r.json()["approval"]["id"] for r in both}) == 1
        assert await db[show_approvals.COLLECTION].count_documents({}) == 1
    run_db(check)



@pytest.mark.requires_mongo
def test_a_rescheduled_show_asked_again_is_covered_by_the_new_approval(_require_mongo):
    async def check(db):
        await _seed(db)
        await db.training_events.insert_one({"id": "ev-show", "barn_id": BARN, "kind": "show", "status": "open",
                                             "title": "Spring Show", "start_date": _day(14), "end_date": _day(14)})
        first = (await _call(db, LESSEE, "POST", PATH, {"event_id": "ev-show"})).json()["approval"]
        await _call(db, OWNER, "POST", f"{PATH}/{first['id']}/decide",
                    {"approve": True, "agree_disclosure": True, "contact_kind": "email"})
        await db.training_events.update_one({"id": "ev-show"}, {"$set": {"start_date": _day(15), "end_date": _day(15)}})
        assert (await _compete(db, event_id="ev-show"))["allowed"] is False
        assert await show_approvals.organizer_contact_for(db, horse_id="h-bella", person_user_id="lessee-1",
                                                          event_id="ev-show") is None
        second = (await _call(db, LESSEE, "POST", PATH, {"event_id": "ev-show"})).json()["approval"]
        await _call(db, OWNER, "POST", f"{PATH}/{second['id']}/decide",
                    {"approve": True, "agree_disclosure": True, "contact_kind": "phone"})
        covered = await _compete(db, event_id="ev-show")
        assert covered["allowed"] is True and covered["show_approval_id"] == second["id"]
        assert (await show_approvals.organizer_contact_for(db, horse_id="h-bella", person_user_id="lessee-1",
                                                           event_id="ev-show"))["kind"] == "phone"
    run_db(check)
