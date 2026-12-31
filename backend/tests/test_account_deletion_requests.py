"""Deleting an account clears the person from the requests they made to a provider or a barn, and withdraws one still
waiting (core/account_lifecycle.py with provider_service_menu, provider_visit_requests and barn_joining; lead, 15 Dec
2026).

Deleted as the screen does it (POST /api/account/delete) over the real app and a real MongoDB wherever the route is
what matters; the races, the failures and the hourly pass call the deletion on a fresh database each.
"""
from datetime import datetime, timedelta, timezone

import pytest

import test_provider_service_menu as sm
import test_provider_visit_requests as vq
from fastapi import HTTPException

from core import account_lifecycle as al
from core import barn_joining as bj
from core import provider_service_menu as menu
from core import provider_visit_requests as vr
from core import retention
from test_account_deletion_billing import _delete, _deleted, _owner
from test_care_editor_recovery import run_db
from test_legal_hold_blocks_deletion import SUPPORT, _lift, _place

SERVICE, VISIT, JOIN = menu.REQUESTS, vr.COLLECTION, bj.COLLECTION
NAME = "Deleted User"
ENDED = "provider_visit_request.withdrawn"
LEE = {"id": "u-1", "email": "lee@example.com", "full_name": "Lee Leaver", "account_status": "active"}
THEN = "2026-12-01T00:00:00+00:00"


def _at(**delta):
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat()


def _service(rid, uid, **over):
    """As provider_service_menu.request_service stores a custom request."""
    return {"id": rid, "provider_user_id": "p-1", "provider_name": "Dr Avery", "service_id": None, "service": None,
            "custom_title": "Help for Lee's mare", "horse_id": "h-1", "horse_name": "Bella", "barn_id": "b_far",
            "requester_user_id": uid, "requester_name": "Lee Leaver", "details": "Call me on 555-0100",
            "status": "submitted", "decision": None, "operation_id": None, "revision": 1, "created_at": THEN,
            "updated_at": THEN, **over}


def _visit(rid, uid, **over):
    """As provider_visit_requests.create stores an owner's request."""
    return {"id": rid, "provider_user_id": "p-1", "provider_name": "Dr Avery", "barn_id": "b_far",
            "horse_ids": ["h-1"], "horse_names": ["Bella"], "category": "vet", "service": "Spring vaccinations",
            "preferred_timing": {"mode": "day", "day": "2027-01-04"}, "respond_by": _at(days=3),
            "note": "Call me on 555-0100", "requested_by": uid, "requested_by_name": "Lee Leaver", "status": "open",
            "visit_id": None, "decision_reason": None, "decided_at": None, "created_at": THEN, "version": 1,
            "requested_as": "owner", "operation_id": None, "operation_scope": None, "source": None,
            "requested_through": None, **over}


def _join(rid, uid, **over):
    """As barn_joining.request_to_join stored one, before joining became invitation only."""
    return {"id": rid, "barn_id": "b_far", "barn_name": "Far Barn", "user_id": uid, "requester_name": "Lee Leaver",
            "requester_email": "lee@example.com", "role": "rider", "message": "My number is 555-0100",
            "status": "pending", "created_at": THEN, **over}


ROWS = {SERVICE: _service, VISIT: _visit, JOIN: _join}
GONE = {SERVICE: {"requester_name": NAME, "details": None, "custom_title": None, "on_behalf_of_user_ids": None},
        VISIT: {"requested_by_name": NAME, "note": None},
        JOIN: {"requester_name": NAME, "requester_email": None, "message": None}}
EACH = pytest.mark.parametrize("name", [SERVICE, VISIT, JOIN])


def _planned(rid, vid="pvisit_orphan"):
    """The visit an accept planned for a request and never recorded on it: the process stopped in between."""
    return {"id": vid, "operation_id": f"visit-request-{rid}", "provider_user_id": "p-1", "barn_id": "b_visit",
            "horse_ids": ["h-1"], "category": "vet", "service": "Spring vaccinations",
            "timing": {"mode": "day", "day": "2027-01-04"}, "timing_history": [], "status": "planned", "results": [],
            "revision": 0, "created_at": THEN, "updated_at": THEN}


# ---- through the app: what the provider is left with -----------------------------------------------------------------

def test_a_waiting_service_request_is_withdrawn_with_no_name_or_words_and_the_provider_cannot_answer_it(
        client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "service_menu")
    db = sm.seed(isolated_app_database)
    sid = sm.add(client).json()["id"]
    asked = sm.ask(client, service_id=sid)
    assert asked.status_code == 201, asked.text
    rid = asked.json()["id"]
    before = db[SERVICE].find_one({"id": rid}, {"_id": 0})
    assert _delete(client, sm.h(sm.OWNER)).status_code == 200
    after = db[SERVICE].find_one({"id": rid}, {"_id": 0})
    assert after == {**before, **GONE[SERVICE], "status": "withdrawn", "revision": 2,
                     "updated_at": after["updated_at"]}
    assert after["updated_at"] > before["updated_at"]
    listed = client.get("/api/service-provider/service-requests", headers=sm.h(sm.VET)).json()["items"]
    # The provider holds no grant on the horse, so no name is served at all (provider_service_menu.for_provider).
    assert [(r["status"], r["requester_name"], r["details"]) for r in listed] == [("withdrawn", None, None)]
    refused = client.post(f"/api/service-provider/service-requests/{rid}/decision", headers=sm.h(sm.VET),
                          json={"decision": "accept"})
    assert (refused.status_code, refused.json()["detail"]) \
        == (409, "This request has already been decided or withdrawn.")
    assert db.notifications.count_documents({"user_id": sm.VET}) == 0   # service requests send no notices


def test_a_waiting_visit_request_is_withdrawn_and_the_provider_is_told_once(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits")
    db = vq.seed(isolated_app_database)
    asked = vq.ask(client, note="Gate code 4411")
    assert asked.status_code == 201, asked.text
    rid = asked.json()["id"]
    before = db[VISIT].find_one({"id": rid}, {"_id": 0})
    assert _delete(client, vq.h(vq.OWNER1)).status_code == 200
    after = db[VISIT].find_one({"id": rid}, {"_id": 0})
    assert after == {**before, **GONE[VISIT], "status": "withdrawn", "version": 2, "withdrawn_by": vq.OWNER1,
                     "decided_at": after["decided_at"]}
    assert after["decided_at"]
    listed = client.get("/api/service-provider/visit-requests", headers=vq.h(vq.VET)).json()["items"]
    assert [(r["status"], r["requested_by_name"], r["note"]) for r in listed] == [("withdrawn", NAME, None)]
    assert vq.accept(client, rid).status_code == 409 and db.provider_visits.count_documents({}) == 0
    told = list(db.notifications.find({"user_id": vq.VET, "event_type": ENDED}))
    assert [(n["title"], n["summary"]) for n in told] \
        == [("Visit request no longer open: Spring vaccinations", "There's nothing for you to answer.")]


def test_a_guardian_who_deletes_their_account_takes_the_minor_off_the_request_they_made_for_them(
        client, isolated_app_database, monkeypatch):
    """Asked and deleted through the routes. A second guardian stands for the minor, so the first may leave."""
    monkeypatch.setenv("PROVIDER_FEATURES", "service_menu")
    db = sm.seed_people(sm.seed(isolated_app_database))
    db.users.insert_one({"id": "psm-coparent", "barn_id": sm.BARN, "role": "parent", "full_name": "Co Parent",
                         "email": "psm-coparent@example.invalid", "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "m-psm-coparent", "user_id": "psm-coparent", "account_id": sm.BARN,
                                       "barn_id": sm.BARN, "account_type": "facility", "role": "parent",
                                       "role_status": "active", "membership_status": "active"})
    db.guardian_links.insert_one({**db.guardian_links.find_one(sm.LINK, {"_id": 0}), "id": "psm-gl-kid-2",
                                  "guardian_user_id": "psm-coparent", "is_primary": False})
    sent = sm.ask_for_kid(client)
    assert sent.status_code == 201, sent.text
    rid = sent.json()["id"]
    before = db[SERVICE].find_one({"id": rid}, {"_id": 0})
    assert (before["requested_through"], before["on_behalf_of_user_ids"]) == ("guardian", [sm.KID])
    assert _delete(client, sm.h(sm.PARENT)).status_code == 200
    after = db[SERVICE].find_one({"id": rid}, {"_id": 0})
    assert after == {**before, **GONE[SERVICE], "status": "withdrawn", "revision": 2,
                     "updated_at": after["updated_at"]}   # requested_through stays: it is never shown
    assert sm.KID not in str(after)
    listed = client.get(sm.PROVIDER_LIST, headers=sm.h(sm.VET))
    # As above: no grant on the horse, so no name is served, the deleted account's placeholder included.
    assert [(r["status"], r["requester_name"]) for r in listed.json()["items"]] == [("withdrawn", None)]
    assert sm.KID not in listed.text and "on_behalf_of" not in listed.text
    refused = sm.decide(client, rid)
    assert (refused.status_code, refused.json()["detail"]) \
        == (409, "This request has already been decided or withdrawn.")


def test_a_minor_whose_guardian_deletes_their_account_is_taken_off_the_request_and_it_closes_unanswered(
        client, isolated_app_database, monkeypatch):
    """The guardian deletes the minor's account (POST /api/account/{id}/delete). Their request stays theirs on the
    stored row, but nobody is left for them to speak for: hidden from them, and closed on the provider's next read."""
    monkeypatch.setenv("PROVIDER_FEATURES", "service_menu")
    db = sm.seed_people(sm.seed(isolated_app_database))
    sent = sm.ask_for_kid(client)
    assert sent.status_code == 201, sent.text
    rid = sent.json()["id"]
    gone = client.post(f"/api/account/{sm.KID}/delete", headers=sm.h(sm.PARENT), json={"confirm": True})
    assert gone.status_code == 200, gone.text
    row = db[SERVICE].find_one({"id": rid}, {"_id": 0})
    assert (row["requester_user_id"], row["on_behalf_of_user_ids"], row["status"]) == (sm.PARENT, [], menu.OPEN)
    assert client.get(sm.MINE, headers=sm.h(sm.PARENT)).json()["items"] == []
    listed = client.get(sm.PROVIDER_LIST, headers=sm.h(sm.VET))
    assert [r["status"] for r in listed.json()["items"]] == ["withdrawn"]
    assert sm.KID not in listed.text
    assert db[SERVICE].find_one({"id": rid})["status"] == menu.CLOSED
    refused = sm.decide(client, rid)
    assert (refused.status_code, refused.json()["detail"]) \
        == (409, "This request has already been decided or withdrawn.")


def test_a_request_made_for_a_barn_stays_open_with_its_note_and_loses_only_the_name(
        client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits")
    db = vq.seed(isolated_app_database)
    # A second manager, so the one leaving is not the barn's only one.
    db.users.insert_one({"id": "vq-stays", "barn_id": vq.BARN, "role": "admin", "full_name": "Stays",
                         "email": "stays@example.invalid", "account_status": "active", "role_status": "active"})
    asked = vq.ask(client, vq.MANAGER, horses=("vq-h1", "vq-h2"), note="Use the side gate")
    assert asked.status_code == 201, asked.text
    before = db[VISIT].find_one({"id": asked.json()["id"]}, {"_id": 0})
    assert _delete(client, vq.h(vq.MANAGER)).status_code == 200
    assert db[VISIT].find_one({"id": before["id"]}, {"_id": 0}) == {**before, "requested_by_name": NAME}
    assert db.notifications.count_documents({"event_type": ENDED}) == 0
    assert vq.accept(client, before["id"]).status_code == 200   # the barn's request can still be answered


@EACH
def test_it_all_runs_with_every_feature_off_and_changes_no_one_elses_request(
        client, isolated_app_database, monkeypatch, name):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    db = isolated_app_database
    user, headers = _owner(client)
    others = ROWS[name]("others", "u-other")
    db[name].insert_many([ROWS[name]("mine", user["id"]), dict(others)])
    assert _delete(client, headers).status_code == 200
    assert _deleted(db, user)
    mine = db[name].find_one({"id": "mine"}, {"_id": 0})
    assert mine["status"] == "withdrawn" and {k: mine[k] for k in GONE[name]} == GONE[name]
    assert db[name].find_one({"id": "others"}, {"_id": 0}) == others


# ---- what else is on the row stays -----------------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["accepted", "declined", "withdrawn"])
def test_an_answered_service_request_keeps_its_answer_and_its_dates(status):
    async def check(db):
        row = _service("r", "u-1", status=status, decision={"by": "p-1", "at": THEN, "note": "See you then"})
        await db[SERVICE].insert_one(dict(row))
        await menu.forget_person(db, "u-1")
        assert await db[SERVICE].find_one({"id": "r"}, {"_id": 0}) == {**row, **GONE[SERVICE]}
    run_db(check)


@pytest.mark.parametrize("over", [
    {"status": "accepted", "visit_id": "v-1", "decided_at": THEN},
    {"status": "declined", "decision_reason": "Away", "decided_at": THEN},
    {"status": "closed", "closed_reason": "asker_no_longer_speaks", "decided_at": THEN},
    {"respond_by": "2026-12-04T00:00:00+00:00"},   # its deadline has passed: it has ended, though stored as open
], ids=["accepted", "declined", "closed", "expired"])
def test_a_visit_request_that_has_ended_loses_only_the_name_and_the_note_and_no_one_is_told(over):
    async def check(db):
        row = _visit("r", "u-1", **over)
        await db[VISIT].insert_one(dict(row))
        await db.provider_visits.insert_one({"id": "v-1", "status": "planned", "operation_id": "visit-request-r"})
        assert await vr.unfinished_visits(db, "u-1") is None
        await vr.forget_person(db, "u-1")
        assert await db[VISIT].find_one({"id": "r"}, {"_id": 0}) == {**row, **GONE[VISIT]}
        assert (await db.provider_visits.find_one({"id": "v-1"}))["status"] == "planned"   # the visit is left alone
        assert await db.notifications.count_documents({}) == 0
    run_db(check)


def test_a_name_that_was_withheld_from_the_provider_stays_withheld():
    async def check(db):
        await db[VISIT].insert_many([_visit("open", "u-1", requested_by_name=None),
                                     _visit("done", "u-1", requested_by_name=None, status="declined")])
        await vr.forget_person(db, "u-1")
        rows = {r["id"]: r async for r in db[VISIT].find({})}
        assert {(r["requested_by_name"], r["note"]) for r in rows.values()} == {(None, None)}
        assert (rows["open"]["status"], rows["done"]["status"]) == ("withdrawn", "declined")
        assert await db[VISIT].count_documents(vr.unforgotten("u-1")) == 0
    run_db(check)


@pytest.mark.parametrize("status", ["approved", "declined", "withdrawn"])
def test_an_answered_join_request_loses_the_name_the_address_and_the_message_and_keeps_its_answer(status):
    async def check(db):
        row = _join("r", "u-1", status=status, decided_at=THEN, decided_by="m-1", decline_reason="No lesson places")
        await db[JOIN].insert_one(dict(row))
        await bj.forget_person(db, "u-1")
        assert await db[JOIN].find_one({"id": "r"}, {"_id": 0}) == {**row, **GONE[JOIN]}
    run_db(check)


def test_a_waiting_join_request_is_withdrawn_and_a_half_made_decision_lets_go_of_it():
    async def check(db):
        row = _join("r", "u-1", editor_effect_request_id="held-by-a-decision")
        await db[JOIN].insert_one(dict(row))
        await bj.forget_person(db, "u-1")
        after = await db[JOIN].find_one({"id": "r"}, {"_id": 0})
        del row["editor_effect_request_id"]
        assert after == {**row, **GONE[JOIN], "status": "withdrawn", "decided_at": after["decided_at"]}
        assert after["decided_at"] > THEN
    run_db(check)


def test_someone_a_request_was_made_for_is_taken_off_it_and_the_request_stays():
    """``on_behalf_of_user_ids`` as core/provider_service_menu.py stores it."""
    async def check(db):
        row = _service("r", "u-parent", requested_through="guardian", on_behalf_of_user_ids=["u-1", "u-sibling"])
        await db[SERVICE].insert_one(dict(row))
        await db.users.insert_one(dict(LEE))
        await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        assert await db[SERVICE].find_one({"id": "r"}, {"_id": 0}) == {**row, "on_behalf_of_user_ids": ["u-sibling"]}
        assert await db[SERVICE].count_documents(menu.unforgotten("u-1")) == 0
    run_db(check)


# ---- the provider answers while the deletion runs --------------------------------------------------------------------

class _Around:
    """The real database, except that ``before`` runs ahead of the first write of that kind to one collection."""

    def __init__(self, real, name, write, before):
        self._real, self._name, self._write, self._before, self.ran = real, name, write, before, False

    def __getitem__(self, name):
        real, outer = self._real[name], self
        if name != self._name:
            return real

        class _Collection:
            def __getattr__(_, attr):
                if attr != outer._write:
                    return getattr(real, attr)

                async def write(*args, **kwargs):
                    if not outer.ran:
                        outer.ran = True
                        await outer._before()
                    return await getattr(real, attr)(*args, **kwargs)
                return write
        return _Collection()

    def __getattr__(self, name):
        return self[name]


async def _provider(db):
    provider = {"id": "p-1", "role": "veterinarian", "full_name": "Dr Avery", "account_status": "active"}
    await db.users.insert_many([dict(LEE), dict(provider)])
    return provider


def test_a_service_request_accepted_first_stays_accepted_and_is_cleared():
    async def check(db):
        provider = await _provider(db)
        await db[SERVICE].insert_one(_service("r", "u-1"))

        async def accept():
            assert (await menu.decide(db, provider, "r", decision="accept", note=None))["status"] == "accepted"
        racing = _Around(db, SERVICE, "update_many", accept)
        await al.anonymize_and_deactivate_user(racing, LEE, performed_by=LEE)
        row = await db[SERVICE].find_one({"id": "r"}, {"_id": 0})
        assert racing.ran and row["status"] == "accepted" and row["decision"]["by"] == "p-1"
        assert {k: row[k] for k in GONE[SERVICE]} == GONE[SERVICE]
    run_db(check)


def test_a_service_request_withdrawn_first_refuses_the_accept_already_under_way():
    async def check(db):
        provider = await _provider(db)
        await db[SERVICE].insert_one(_service("r", "u-1"))

        async def delete():
            await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        racing = _Around(db, SERVICE, "update_one", delete)
        with pytest.raises(HTTPException) as refused:
            await menu.decide(racing, provider, "r", decision="accept", note=None)
        assert racing.ran and refused.value.status_code == 409
        row = await db[SERVICE].find_one({"id": "r"})
        assert (row["status"], row["decision"], row["requester_name"]) == ("withdrawn", None, NAME)
    run_db(check)


def test_a_visit_request_accepted_first_stays_accepted_with_its_visit_and_is_cleared():
    async def check(db):
        await _provider(db)
        await db[VISIT].insert_one(_visit("r", "u-1"))
        await db.provider_visits.insert_one(_planned("r", "v-1"))

        async def accept():   # what provider_visit_requests.accept writes once its visit is planned
            done = await db[VISIT].update_one({"id": "r", "status": "open"}, {
                "$set": {"status": "accepted", "visit_id": "v-1", "decided_at": THEN}, "$inc": {"version": 1}})
            assert done.matched_count == 1
        racing = _Around(db, VISIT, "update_one", accept)
        await al.anonymize_and_deactivate_user(racing, LEE, performed_by=LEE)
        row = await db[VISIT].find_one({"id": "r"}, {"_id": 0})
        assert racing.ran and (row["status"], row["visit_id"], row["version"]) == ("accepted", "v-1", 2)
        assert {k: row[k] for k in GONE[VISIT]} == GONE[VISIT] and "withdrawn_by" not in row
        assert (await db.provider_visits.find_one({"id": "v-1"}))["status"] == "planned"
        assert await db.notifications.count_documents({"event_type": ENDED}) == 0
    run_db(check)


def test_a_visit_request_withdrawn_while_it_is_being_accepted_cancels_the_visit_just_planned(
        client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits")
    db = vq.seed(isolated_app_database)
    rid = vq.ask(client).json()["id"]
    real = vq.pv.plan

    async def plan_then_delete(mdb, user, **kw):
        out = await real(mdb, user, **kw)
        leaving = await mdb.users.find_one({"id": vq.OWNER1}, {"_id": 0})
        await al.anonymize_and_deactivate_user(mdb, leaving, performed_by=leaving)
        return out
    monkeypatch.setattr(vq.pv, "plan", plan_then_delete)
    assert vq.accept(client, rid).status_code == 409
    assert [v["status"] for v in db.provider_visits.find({})] == ["cancelled"]
    row = db[VISIT].find_one({"id": rid})
    assert (row["status"], row["visit_id"], row["requested_by_name"]) == ("withdrawn", None, NAME)


# ---- a write that fails ----------------------------------------------------------------------------------------------

class _NoWrites:
    """The real database, except that the numbered write to one collection fails."""

    def __init__(self, real, name, fails=1, kinds=("update_one", "update_many", "insert_one")):
        self._real, self._name, self._fails, self._kinds, self._writes = real, name, fails, kinds, 0

    def __getitem__(self, name):
        real, outer = self._real[name], self
        if name != self._name:
            return real

        class _Failing:
            def __getattr__(_, attr):
                if attr not in outer._kinds:
                    return getattr(real, attr)

                async def write(*args, **kwargs):
                    outer._writes += 1
                    if outer._writes == outer._fails:
                        raise RuntimeError("synthetic database failure")
                    return await getattr(real, attr)(*args, **kwargs)
                return write
        return _Failing()

    def __getattr__(self, name):
        return self[name]


@pytest.mark.parametrize("name, fails", [(SERVICE, 1), (SERVICE, 2), (SERVICE, 3), (VISIT, 1), (VISIT, 3), (VISIT, 4),
                                         (JOIN, 1), (JOIN, 2)])
def test_when_a_request_cannot_be_cleared_the_account_is_not_deleted_and_a_second_try_finishes(name, fails):
    """``fails`` is the write that fails. A visit request's second takes its mark off, and never stops one (below)."""
    async def check(db):
        await db.users.insert_one(dict(LEE))
        done = {SERVICE: "accepted", VISIT: "accepted", JOIN: "approved"}[name]
        await db[name].insert_many([ROWS[name]("waiting", "u-1"), ROWS[name]("answered", "u-1", status=done)])
        with pytest.raises(RuntimeError):
            await al.anonymize_and_deactivate_user(_NoWrites(db, name, fails), LEE, performed_by=LEE)
        assert await db.users.find_one({"id": "u-1"}, {"_id": 0}) == LEE
        await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        assert (await db.users.find_one({"id": "u-1"}))["account_status"] == "deleted"
        rows = {r["id"]: r async for r in db[name].find({})}
        assert (rows["waiting"]["status"], rows["answered"]["status"]) == ("withdrawn", done)
        for row in rows.values():
            assert {k: row[k] for k in GONE[name]} == GONE[name], row["id"]
    run_db(check)


@pytest.mark.parametrize("what, fails", [("notifications", 1), ("provider_visits", 1), (VISIT, 2)],
                         ids=["notice", "cancel", "mark"])
def test_a_failed_notice_or_visit_cancel_never_stops_the_deletion_and_the_hourly_pass_finishes_the_cancel(what, fails):
    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[VISIT].insert_many([_visit("r-a", "u-1"), _visit("r-b", "u-1")])
        await db.provider_visits.insert_many([_planned("r-a", "v-a"), _planned("r-b", "v-b")])
        await al.anonymize_and_deactivate_user(_NoWrites(db, what, fails), LEE, performed_by=LEE)
        assert (await db.users.find_one({"id": "u-1"}))["account_status"] == "deleted"
        assert await db[VISIT].distinct("status") == ["withdrawn"]
        assert await db[VISIT].distinct("requested_by_name") == [NAME]

        async def now():
            return (await db.notifications.count_documents({"event_type": ENDED}),
                    await db.provider_visits.count_documents({"status": "cancelled"}),
                    await db[VISIT].count_documents({vr.CANCEL_DUE: {"$exists": True}}))
        # (notices, visits cancelled, requests still marked): what went wrong for one request, the other's went through.
        assert await now() == {"notifications": (1, 2, 0), "provider_visits": (2, 1, 1), VISIT: (2, 2, 1)}[what]
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["requests_cleared"], counts["failed"]) == (0 if what == "notifications" else 1, 0)
        assert await now() == (1 if what == "notifications" else 2, 2, 0)   # finished, and no one is told twice
        assert (await al.finish_removals_of_deleted_accounts(db))["requests_open"] == 0
    run_db(check)


def test_a_deletion_stopped_at_one_visit_request_has_finished_the_one_before_it():
    """The person may never try again, and the hourly pass reads only the requests of deleted accounts."""
    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[VISIT].insert_many([_visit("r-a", "u-1"), _visit("r-b", "u-1")])
        await db.provider_visits.insert_many([_planned("r-a", "v-a"), _planned("r-b", "v-b")])
        with pytest.raises(RuntimeError):   # the first request takes two writes, so this is the second's withdrawal
            await al.anonymize_and_deactivate_user(_NoWrites(db, VISIT, 3), LEE, performed_by=LEE)
        assert (await db.users.find_one({"id": "u-1"}))["account_status"] == "active"
        ended, waiting = [(await db[VISIT].find_one({"status": s}))["id"] for s in ("withdrawn", "open")]
        visits = {v["operation_id"]: v["status"] async for v in db.provider_visits.find({})}
        assert visits == {f"visit-request-{ended}": "cancelled", f"visit-request-{waiting}": "planned"}
        assert await db[VISIT].count_documents({vr.CANCEL_DUE: {"$exists": True}}) == 0
    run_db(check)


# ---- legal holds -----------------------------------------------------------------------------------------------------

@EACH
@pytest.mark.parametrize("by", ["barn", "record"])
def test_a_hold_on_a_request_refuses_the_deletion_until_it_is_lifted(client, isolated_app_database, name, by):
    db = isolated_app_database
    user, headers = _owner(client)
    row = ROWS[name]("held", user["id"])
    db[name].insert_one(dict(row))
    hold = _place(db, **({"barn_id": "b_far"} if by == "barn" else {"record_id": "held", "collection": name}))
    r = _delete(client, headers)
    assert (r.status_code, db[name].find_one({"id": "held"}, {"_id": 0})) == (409, row)
    assert r.json()["detail"]["code"] == al.REASON_DELETION_UNAVAILABLE
    assert not _deleted(db, user)
    _lift(db, hold)
    assert _delete(client, headers).status_code == 200
    assert db[name].find_one({"id": "held"})["status"] == "withdrawn"


def test_a_hold_on_a_request_made_for_the_person_refuses_their_deletion(client, isolated_app_database):
    db = isolated_app_database
    user, headers = _owner(client)
    row = _service("held", "u-parent", on_behalf_of_user_ids=[user["id"]])
    db[SERVICE].insert_one(dict(row))
    _place(db, record_id="held", collection=SERVICE)
    assert (_delete(client, headers).status_code, db[SERVICE].find_one({"id": "held"}, {"_id": 0})) == (409, row)


def test_a_hold_on_a_visit_the_deletion_would_cancel_refuses_it(client, isolated_app_database):
    db = isolated_app_database
    user, headers = _owner(client)
    db[VISIT].insert_one(_visit("r", user["id"]))
    db.provider_visits.insert_one(_planned("r"))
    hold = _place(db, barn_id="b_visit")
    assert _delete(client, headers).status_code == 409
    assert db.provider_visits.find_one({"id": "pvisit_orphan"})["status"] == "planned"
    _lift(db, hold)
    assert _delete(client, headers).status_code == 200
    assert db.provider_visits.find_one({"id": "pvisit_orphan"})["status"] == "cancelled"


def test_a_hold_on_a_planned_visit_with_results_does_not_refuse_the_deletion(client, isolated_app_database):
    """The provider has recorded what they did: the visit is theirs, and the deletion leaves it as it is."""
    db = isolated_app_database
    user, headers = _owner(client)
    db[VISIT].insert_one(_visit("r", user["id"]))
    visit = {**_planned("r"), "results": [{"horse_id": "h-1", "outcome": "done"}]}
    db.provider_visits.insert_one(dict(visit))
    _place(db, barn_id="b_visit")
    assert _delete(client, headers).status_code == 200
    assert db.provider_visits.find_one({"id": "pvisit_orphan"}, {"_id": 0}) == visit


def test_the_deletion_names_every_field_its_filters_use():
    rows = al.deletion_rows()
    assert rows[SERVICE] == ("requester_user_id", "on_behalf_of_user_ids")
    assert (rows[VISIT], rows[JOIN]) == (("requested_by",), ("user_id",))
    assert vq.pv.COLLECTION in al._other_collections()


# ---- the hourly pass: accounts deleted before this shipped -----------------------------------------------------------

@EACH
def test_the_hourly_pass_clears_and_withdraws_the_requests_of_accounts_already_deleted(name):
    async def check(db):
        for uid, status in (("u-old", "deleted"), ("u-held", "deleted"), ("u-active", "active")):
            await db.users.insert_one({**LEE, "id": uid, "account_status": status})
        rows = {uid: ROWS[name](uid, uid) for uid in ("u-old", "u-held", "u-active")}
        await db[name].insert_many([dict(r) for r in rows.values()])
        hold = await retention.place_legal_hold(
            db, reference="Notice synthetic", reason="Synthetic reason",
            scope={"record_id": "u-held", "collection": name}, placed_by=SUPPORT)

        async def read(uid):
            return await db[name].find_one({"id": uid}, {"_id": 0})

        async def run(**kw):
            counts = await al.finish_removals_of_deleted_accounts(db, **kw)
            assert counts["failed"] == 0
            return tuple(counts.get(f"requests_{k}") for k in ("open", "cleared", "held"))
        assert await run(apply=False) == (2, 0, 1)
        assert await read("u-old") == rows["u-old"]
        assert await run() == (2, 1, 1)
        old = await read("u-old")
        assert old["status"] == "withdrawn" and {k: old[k] for k in GONE[name]} == GONE[name]
        assert (await read("u-held"), await read("u-active")) == (rows["u-held"], rows["u-active"])
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        assert await run() == (1, 1, None)
        assert (await read("u-held"))["status"] == "withdrawn"
        assert await run() == (0, 0, None)
        told = await db.notifications.distinct("event_id", {"event_type": ENDED})
        assert sorted(told) == (["u-held", "u-old"] if name == VISIT else [])
    run_db(check)


def test_the_hourly_pass_clears_an_answered_request_and_leaves_a_barns_open():
    async def check(db):
        await db.users.insert_one({**LEE, "account_status": "deleted"})
        barns = _visit("barns", "u-1", requested_as="management")
        await db[VISIT].insert_many([_visit("answered", "u-1", status="declined"), dict(barns)])
        await db[SERVICE].insert_one(_service("answered", "u-1", status="declined"))
        await db[JOIN].insert_one(_join("answered", "u-1", status="declined"))
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["requests_open"], counts["requests_cleared"], counts["failed"]) == (4, 4, 0)
        for name in (SERVICE, VISIT, JOIN):
            row = await db[name].find_one({"id": "answered"}, {"_id": 0})
            assert row["status"] == "declined" and {k: row[k] for k in GONE[name]} == GONE[name]
        assert await db[VISIT].find_one({"id": "barns"}, {"_id": 0}) == {**barns, "requested_by_name": NAME}
    run_db(check)


@pytest.mark.parametrize("over", [{}, {"status": "withdrawn", "requested_by_name": NAME, "note": None,
                                       vr.CANCEL_DUE: True}], ids=["waiting", "withdrawn-cancel-due"])
def test_in_the_hourly_pass_a_hold_on_a_planned_visit_holds_back_only_the_visit_request(over):
    async def check(db):
        await db.users.insert_one({**LEE, "account_status": "deleted"})
        await db[SERVICE].insert_one(_service("r", "u-1"))
        await db[VISIT].insert_one(_visit("r", "u-1", **over))
        await db[JOIN].insert_one(_join("r", "u-1"))
        await db.provider_visits.insert_one(_planned("r"))
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                                scope={"barn_id": "b_visit"}, placed_by=SUPPORT)

        async def run():
            counts = await al.finish_removals_of_deleted_accounts(db)
            assert counts["failed"] == 0
            return ({name: (await db[name].find_one({"id": "r"}))["status"] for name in (SERVICE, VISIT, JOIN)},
                    (await db.provider_visits.find_one({"id": "pvisit_orphan"}))["status"], counts.get("requests_held"))
        held = over.get("status", "open")   # the visit request as it was
        assert await run() == ({SERVICE: "withdrawn", VISIT: held, JOIN: "withdrawn"}, "planned", 1)
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        assert await run() == ({SERVICE: "withdrawn", VISIT: "withdrawn", JOIN: "withdrawn"}, "cancelled", None)
    run_db(check)


def test_the_hourly_pass_counts_a_visit_it_could_not_cancel_until_it_has():
    async def check(db):
        await db.users.insert_one({**LEE, "account_status": "deleted"})
        await db[VISIT].insert_one(_visit("r", "u-1"))
        await db.provider_visits.insert_one(_planned("r"))

        async def run(through):
            counts = await al.finish_removals_of_deleted_accounts(through)
            return (counts["requests_open"], counts["requests_cleared"], counts["failed"],
                    (await db.provider_visits.find_one({"id": "pvisit_orphan"}))["status"])
        assert await run(_NoWrites(db, "provider_visits")) == (1, 0, 1, "planned")
        assert (await db[VISIT].find_one({"id": "r"}))["status"] == "withdrawn"
        assert await run(db) == (1, 1, 0, "cancelled")
        assert await run(db) == (0, 0, 0, "cancelled")
        assert await db.notifications.count_documents({"event_type": ENDED}) == 1
    run_db(check)


def test_the_hourly_pass_takes_a_deleted_person_off_a_request_and_leaves_its_living_sender_alone():
    async def check(db):
        await db.users.insert_many([{**LEE, "account_status": "deleted"},
                                    {**LEE, "id": "u-parent", "email": "parent@example.com"}])
        made_for, own = _service("r", "u-parent", on_behalf_of_user_ids=["u-1"]), _service("own", "u-parent")
        await db[SERVICE].insert_many([dict(made_for), dict(own)])
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["requests_open"], counts["requests_cleared"]) == (1, 1)
        assert await db[SERVICE].find_one({"id": "r"}, {"_id": 0}) == {**made_for, "on_behalf_of_user_ids": []}
        assert await db[SERVICE].find_one({"id": "own"}, {"_id": 0}) == own
        assert (await al.finish_removals_of_deleted_accounts(db))["requests_open"] == 0
    run_db(check)


@EACH
def test_a_failure_on_one_account_is_counted_and_the_hourly_pass_goes_on_to_the_next(name):
    async def check(db):
        for uid in ("u-a", "u-b"):
            await db.users.insert_one({**LEE, "id": uid, "account_status": "deleted"})
            await db[name].insert_one(ROWS[name](uid, uid))
        counts = await al.finish_removals_of_deleted_accounts(_NoWrites(db, name))
        assert (counts["failed"], counts["requests_cleared"]) == (1, 1)
        assert {r["id"]: r["status"] async for r in db[name].find({})}["u-b"] == "withdrawn"
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["failed"], counts["requests_cleared"]) == (0, 1)
        assert await db[name].distinct("status") == ["withdrawn"]
    run_db(check)


def test_the_preview_says_so():
    removed = next(s for s in al.DELETION_PREVIEW if s["kind"] == "removed")["items"]
    assert ("Your name, and any title, note or details you wrote, on the service, visit and booking requests you sent "
            "to providers. One still waiting is withdrawn. What a visit is for stays as you typed it: the service on "
            "a visit request, and the title of a visit the provider planned. On a visit or booking request you sent "
            "for a barn you manage, only your name goes: what you wrote stays with the barn, and a visit request "
            "stays open.") in removed
    assert ("Your name, email address and message on any request you made to join a barn. One still waiting is "
            "withdrawn.") in removed
