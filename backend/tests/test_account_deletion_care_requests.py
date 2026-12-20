"""Deleting an account clears the person from the care requests they sent about a horse (core/care_owner_requests.py,
``forget_person``). Their words and name go, and an open request is withdrawn by the system with nobody told. The
request stays with the horse: its kind, its dates and what the barn wrote.

One stays open: a temporary change that has started and whose end the barn has not reviewed, so the barn is still asked
to review it. Each test has a fresh MongoDB and the feature's own routes over it: the app mounts them only where the
feature was on when it started. The races pass the row as it was read before the other change landed.
"""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI, Request

from core import account_lifecycle as al
from core import care_owner_requests as cor
from core import leasee_grants as grants
from core import lease_terms
from routes.care_owner_requests import build_router
from test_care_editor_recovery import run_db

BARN, HORSE = "barn_cd", "h_cd"
PEOPLE = {"cd_owner": ("horse_owner", "Olive Owner"), "cd_lessee": ("horse_owner", "Lee Lessee"),
          "cd_manager": ("barn_manager", "Mo Manager"), "cd_second": ("barn_manager", "Sal Second")}
URL = f"/api/horses/{HORSE}/care-requests"
NAME = "Deleted User"
WORDS = "Half ration please, and call me on 555-0100"
SYSTEM = {"user_id": None, "name": None}


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv(cor.ENV, "1")
    monkeypatch.setenv(lease_terms.CARE_REQUESTS_ENV, "1")


def scenario(check):
    """Run ``check(client, db)``: the feature's routes over a fresh database, as whoever the request names."""
    async def run(db):
        await db.barns.insert_one({"id": BARN, "name": "Care Barn", "status": "active", "timezone": "America/Denver"})
        await db.users.insert_many([
            {"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role, "barn_id": BARN,
             "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"}
            for uid, (role, name) in PEOPLE.items()])
        await db.horses.insert_one({"id": HORSE, "barn_id": BARN, "name": "Bella", "status": "active",
                                    "owner_id": "cd_owner"})
        await db.invoice_quick_items.insert_one({"id": "svc-clip", "barn_id": BARN, "description": "Body clip",
                                                 "unit_amount": 85.0, "active": True})

        async def current(request: Request):
            return await db.users.find_one({"id": request.headers["x-as"]}, {"_id": 0})
        app = FastAPI()
        app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://synthetic") as client:
            await check(client, db)
    run_db(run)


def _as(uid):
    return {"x-as": uid}


async def _delete(db, uid="cd_owner"):
    person = await db.users.find_one({"id": uid}, {"_id": 0})
    await al.anonymize_and_deactivate_user(db, person, performed_by=person)
    assert (await db.users.find_one({"id": uid}))["account_status"] == "deleted"


def _dates(start, end, afterward="review"):
    """A temporary change from ``start`` to ``end`` days from today."""
    today = datetime.now(timezone.utc).date()
    return {"start_date": (today + timedelta(days=start)).isoformat(), "afterward": afterward,
            "end_date": (today + timedelta(days=end)).isoformat(), "timezone": "America/Denver"}


def _temporary(start, end):
    return {"category": "care_change", "duration": "temporary", "temporary": _dates(start, end)}


UPCOMING, IN_EFFECT, ENDED = _temporary(5, 9), _temporary(-5, 5), _temporary(-9, -5)
ONGOING = {"category": "care_change"}
OFFERED = {"category": "service", "service": {"catalog_item_id": "svc-clip"}}
CUSTOM = {"category": "service", "service": {"custom": "Braid her the way Olive likes"}}
SHARING = {"category": "visibility", "visibility": {"what": "Her vet notes", "with_whom": "My sister Ann"}}


async def _ask(client, body, uid="cd_owner"):
    asked = await client.post(URL, headers=_as(uid), json={"request_id": f"req-{uid}-0001", "details": WORDS, **body})
    assert asked.status_code == 200, asked.text
    return asked.json()["request"]["id"]


async def _row(db, rid):
    return await db[cor.COLLECTION].find_one({"id": rid})


async def _seen(client, rid, uid="cd_manager"):
    listed = await client.get(URL, headers=_as(uid))
    assert listed.status_code == 200, listed.text
    [row] = [r for r in listed.json()["items"] if r["id"] == rid]
    return row


async def _to_review(client):
    listed = await client.get("/api/care-requests/review-required", headers=_as("cd_manager"))
    assert listed.status_code == 200, listed.text
    return {r["id"]: r for r in listed.json()["items"]}


def _cleared(before, **more):
    return {**before, "requested_by": {**before["requested_by"], "name": NAME}, "details": None, **more}


def _withdrawn(before, after, **more):
    """``before`` as the deletion leaves one it withdraws. The time is the deletion's own."""
    at = after["updated_at"]
    assert at and at != before.get("updated_at")
    return _cleared(before, status="withdrawn", updated_at=at,
                    closed={"status": "withdrawn", "at": at, "by": SYSTEM, "reason": None},
                    status_history=[*before["status_history"], {"status": "withdrawn", "at": at, "by": None}], **more)


# ---- what is withdrawn -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("body, more", [
    (ONGOING, {}), (UPCOMING, {}), (OFFERED, {}),
    (CUSTOM, {"service": {"kind": "custom", "description": None}}),
    (SHARING, {"visibility": {"what": None, "with_whom": None}}),
], ids=["ongoing", "upcoming", "offered-service", "custom-service", "visibility"])
def test_an_open_request_is_withdrawn_without_the_words_or_the_name_and_nobody_is_told(body, more):
    async def check(client, db):
        rid = await _ask(client, body)
        before, notices = await _row(db, rid), await db.notifications.count_documents({})
        await _delete(db)
        after = await _row(db, rid)
        assert after == _withdrawn(before, after, **more)   # its kind, dates, listed service and price all stay
        assert await db.notifications.count_documents({}) == notices
        stored = json.dumps(after, default=str)
        assert not [w for w in ("Olive", "555-0100", "Her vet notes", "sister Ann") if w in stored]
        seen = await _seen(client, rid)
        assert (seen["status"], seen["details"], seen["requested_by"]["name"], seen["sender_deleted"]) \
            == ("withdrawn", None, NAME, True)
        assert seen["closed"]["by"] == SYSTEM
    scenario(check)


def test_it_is_cleared_the_same_with_the_feature_off(monkeypatch):
    async def check(client, db):
        rid = await _ask(client, ONGOING)
        before = await _row(db, rid)
        monkeypatch.delenv(cor.ENV)
        await _delete(db)
        after = await _row(db, rid)
        assert after == _withdrawn(before, after)
    scenario(check)


def test_what_the_barn_closed_before_keeps_its_answer_and_loses_the_words():
    async def check(client, db):
        rid = await _ask(client, ONGOING)
        closed = await client.post(f"{URL}/{rid}/cancel", headers=_as("cd_manager"),
                                   json={"reason": "The vet advised against it"})
        assert closed.status_code == 200, closed.text
        before = await _row(db, rid)
        assert (before["closed"]["by"]["name"], before["closed"]["reason"]) \
            == ("Mo Manager", "The vet advised against it")
        await _delete(db)
        assert await _row(db, rid) == _cleared(before)
    scenario(check)


def test_one_they_withdrew_themselves_loses_their_name_there_too():
    async def check(client, db):
        rid = await _ask(client, ONGOING)
        assert (await client.post(f"{URL}/{rid}/withdraw", headers=_as("cd_owner"))).status_code == 200
        before = await _row(db, rid)
        assert before["closed"]["by"] == {"user_id": "cd_owner", "name": "Olive Owner"}
        await _delete(db)
        by = {"user_id": "cd_owner", "name": NAME}
        assert await _row(db, rid) == _cleared(before, closed={**before["closed"], "by": by})
    scenario(check)


def test_another_persons_request_about_the_horse_stays_as_it_is():
    async def check(client, db):
        rid = await _ask(client, ONGOING)
        theirs = {**await _row(db, rid), "_id": "other", "id": "other",
                  "requested_by": {"user_id": "cd_other", "name": "Ann Other"}}
        await db[cor.COLLECTION].insert_one(dict(theirs))
        await _delete(db)
        assert await _row(db, "other") == theirs
        assert "sender_deleted" not in await _seen(client, "other")
    scenario(check)


# ---- the one that stays open -----------------------------------------------------------------------------------------

def test_a_change_in_effect_stays_open_and_the_barn_is_asked_to_review_it_once_it_ends():
    async def check(client, db):
        rid = await _ask(client, IN_EFFECT)
        before = await _row(db, rid)
        await _delete(db)
        after = await _row(db, rid)
        assert after == _cleared(before)   # its dates and what happens afterward included
        assert (after["status"], await _to_review(client)) == ("submitted", {})
        # As it stands once its last day has passed.
        await db[cor.COLLECTION].update_one({"id": rid}, {"$set": {"temporary": ENDED["temporary"]}})
        listed = (await _to_review(client))[rid]
        assert (listed["details"], listed["requested_by"]["name"], listed["sender_deleted"]) == (None, NAME, True)
        assert listed["temporary_state"]["review_required"] is True
    scenario(check)


def test_an_ended_change_nobody_reviewed_is_still_the_barns_to_review_and_to_cancel():
    async def check(client, db):
        rid = await _ask(client, ENDED)
        before = await _row(db, rid)
        assert list(await _to_review(client)) == [rid]
        await _delete(db)
        assert await _row(db, rid) == _cleared(before)
        assert list(await _to_review(client)) == [rid]
        told = await db.notifications.count_documents({"user_id": "cd_owner"})
        reviewed = await client.post(f"{URL}/{rid}/end-review", headers=_as("cd_manager"),
                                     json={"outcome": "no_change", "note": "Back on her usual ration."})
        assert reviewed.status_code == 200, reviewed.text
        assert await _to_review(client) == {}
        cancelled = await client.post(f"{URL}/{rid}/cancel", headers=_as("cd_manager"), json={"reason": "Finished"})
        assert cancelled.status_code == 200, cancelled.text
        after = await _row(db, rid)
        assert (after["status"], after["end_review"]["note"], after["closed"]["reason"]) \
            == ("cancelled", "Back on her usual ration.", "Finished")
        assert (after["details"], after["requested_by"]["name"]) == (None, NAME)
        # Neither change told the person who left. The barn's other manager was told of both, without their name.
        assert await db.notifications.count_documents({"user_id": "cd_owner"}) == told
        kinds = ["care_owner_request.end_reviewed", "care_owner_request.cancelled"]
        barns = await db.notifications.find({"user_id": "cd_second", "event_id": rid,
                                             "event_type": {"$in": kinds}}).to_list(None)
        assert len(barns) == 2 and "Olive" not in json.dumps(barns, default=str)
    scenario(check)


def test_the_barns_message_about_a_cleared_request_has_no_deleted_person_to_go_to():
    async def check(client, db):
        rid = await _ask(client, IN_EFFECT)
        draft = f"{URL}/{rid}/messages/draft"
        opened = await client.get(draft, headers=_as("cd_manager"))
        assert opened.status_code == 200 and opened.json()["suggested_recipient_ids"] == ["cd_owner"], opened.text
        await _delete(db)
        assert "cd_owner" not in (await client.get(draft, headers=_as("cd_manager"))).text
    scenario(check)


def _stored(body, **over):
    """As ``submit`` stores one."""
    return {"_id": "r", "id": "r", "barn_id": BARN, "horse_id": HORSE, "category": "care_change", "details": WORDS,
            "duration": None, "temporary": None, "service": None, "visibility": None, "price": None, "attachments": [],
            **body, "status": "submitted", "requested_by": {"user_id": "cd_owner", "name": "Olive Owner"},
            "request_id": "req-0001", "fingerprint": "f", "created_at": "2026-12-01T00:00:00+00:00",
            "status_history": [{"status": "submitted", "at": "2026-12-01T00:00:00+00:00", "by": "cd_owner"}], **over}


REVIEW = {"outcome": "no_change", "note": "All well.", "at": "2026-12-10T00:00:00+00:00",
          "by": {"user_id": "cd_manager", "name": "Mo Manager"}}


def test_an_ended_change_the_barn_has_reviewed_is_withdrawn_like_the_rest():
    async def check(db):
        before = _stored(ENDED, end_review=REVIEW)
        await db[cor.COLLECTION].insert_one(dict(before))
        await cor.forget_person(db, "cd_owner")
        after = await db[cor.COLLECTION].find_one({"id": "r"})
        assert after == _withdrawn(before, after)
    run_db(check)


def test_a_manager_who_reviewed_a_change_of_their_own_loses_their_name_there_and_the_review_stays():
    async def check(db):
        before = _stored(ENDED, requested_by={"user_id": "cd_manager", "name": "Mo Manager"}, end_review=REVIEW)
        await db[cor.COLLECTION].insert_one(dict(before))
        await cor.forget_person(db, "cd_manager")
        after = await db[cor.COLLECTION].find_one({"id": "r"})
        by = {"user_id": "cd_manager", "name": NAME}
        assert after == _withdrawn(before, after, end_review={**REVIEW, "by": by})
    run_db(check)


@pytest.mark.parametrize("dates", [None, {}, {"start_date": "soon", "end_date": "2099-01-01"},
                                   {"start_date": "2099-01-01"}, {"start_date": "2099-01-01", "end_date": "later"}],
                         ids=["none", "empty", "start-unreadable", "no-end", "end-unreadable"])
def test_a_temporary_change_whose_dates_cannot_be_read_stays_open(dates):
    async def check(db):
        before = _stored({"duration": "temporary", "temporary": dates})
        await db[cor.COLLECTION].insert_one(dict(before))
        await cor.forget_person(db, "cd_owner")
        assert await db[cor.COLLECTION].find_one({"id": "r"}) == _cleared(before)
    run_db(check)


# ---- the barn's change at the same moment ----------------------------------------------------------------------------

@pytest.mark.parametrize("body", [ONGOING, IN_EFFECT], ids=["withdrawn-otherwise", "open-otherwise"])
def test_a_cancel_that_lands_first_is_never_overwritten_and_the_words_still_go(body):
    async def check(db):
        await db[cor.COLLECTION].insert_one(_stored(body))
        as_read = await db[cor.COLLECTION].find_one({"id": "r"})
        at, by = "2026-12-12T00:00:00+00:00", {"user_id": "cd_manager", "name": "Mo Manager"}
        barns = {"status": "cancelled", "updated_at": at,
                 "closed": {"status": "cancelled", "at": at, "by": by, "reason": "Not today"},
                 "status_history": [*as_read["status_history"],
                                    {"status": "cancelled", "at": at, "by": "cd_manager", "reason": "Not today"}]}
        await db[cor.COLLECTION].update_one({"id": "r"}, {"$set": barns})
        await cor._forget(db, as_read)
        assert await db[cor.COLLECTION].find_one({"id": "r"}) == _cleared({**as_read, **barns})
    run_db(check)


def test_a_review_that_lands_first_is_never_overwritten_and_the_request_is_withdrawn_like_the_rest():
    async def check(db):
        await db[cor.COLLECTION].insert_one(_stored(ENDED))
        as_read = await db[cor.COLLECTION].find_one({"id": "r"})
        await db[cor.COLLECTION].update_one({"id": "r"}, {"$set": {"end_review": REVIEW}})
        await cor._forget(db, as_read)
        after = await db[cor.COLLECTION].find_one({"id": "r"})
        assert after == _withdrawn({**as_read, "end_review": REVIEW}, after)
    run_db(check)


@pytest.mark.parametrize("body", [ONGOING, IN_EFFECT], ids=["withdrawn-otherwise", "open-otherwise"])
def test_their_own_withdrawal_that_lands_first_stands_and_the_name_it_wrote_goes_too(body):
    async def check(db):
        await db[cor.COLLECTION].insert_one(_stored(body))
        as_read = await db[cor.COLLECTION].find_one({"id": "r"})
        at, by = "2026-12-12T00:00:00+00:00", {"user_id": "cd_owner", "name": "Olive Owner"}
        theirs = {"status": "withdrawn", "updated_at": at,
                  "closed": {"status": "withdrawn", "at": at, "by": by, "reason": None},
                  "status_history": [*as_read["status_history"], {"status": "withdrawn", "at": at, "by": "cd_owner"}]}
        await db[cor.COLLECTION].update_one({"id": "r"}, {"$set": theirs})
        await cor._forget(db, as_read)
        after = await db[cor.COLLECTION].find_one({"id": "r"})
        assert after == _cleared({**as_read, **theirs, "closed": {**theirs["closed"], "by": {**by, "name": NAME}}})
    run_db(check)


# ---- a lessee's request ----------------------------------------------------------------------------------------------

def test_a_lessees_request_is_cleared_the_same_way_and_the_owner_it_went_to_still_sees_it():
    async def check(client, db):
        await db.horses.update_one({"id": HORSE}, {"$set": {grants.HORSE_FIELD: ["cd_lessee"]}})
        await db[grants.COLLECTION].insert_one({
            "id": "lease-cd", "horse_id": HORSE, "barn_id": BARN, "grant_type": grants.GRANT_TYPE,
            "grantee_user_id": "cd_lessee", "status": grants.STATUS_ACTIVE, "ends_at": None,
            "lease_terms_v2": {"rights": {"riding": {"mode": "unlimited"}, "care_requests": True}}})
        rid = await _ask(client, ONGOING, "cd_lessee")
        before = await _row(db, rid)
        assert (before["requested_as"], before["relayed_to"]) == (cor.LESSEE, ["cd_owner"])
        assert (await _seen(client, rid, "cd_owner"))["details"] == WORDS
        notices = await db.notifications.count_documents({"event_type": {"$regex": "^care_owner_request"}})
        await _delete(db, "cd_lessee")
        after = await _row(db, rid)
        assert after == _withdrawn(before, after)
        for reader in ("cd_owner", "cd_manager"):
            seen = await _seen(client, rid, reader)
            assert (seen["status"], seen["requested_by"]["name"], seen["details"], seen["requested_as"]) \
                == ("withdrawn", NAME, None, cor.LESSEE), reader
        assert await db.notifications.count_documents({"event_type": {"$regex": "^care_owner_request"}}) == notices
    scenario(check)
