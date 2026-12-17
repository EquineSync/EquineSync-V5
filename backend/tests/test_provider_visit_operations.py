"""FF-10-R010 PR 2 (plan #1700): provider visit retries and stale changes, behind CARE_ORDER_OPERATIONS_ENABLED.

A replayed operation id (plan, or a result) returns what it wrote only after the provider's grant for the horse is
decided again, as the first write decided it: a provider who has since lost the horse gets the same refusal a new write
gets. A change sent with a stale ``expected_revision`` is refused with the fields that changed since that revision, read
from a short record each write keeps on the visit; where a revision was written without one (before the switch, or with
it off), the answer says it can't list them. A visit planned directly can't take an operation id the server plans
under (the lead on #2073). With the switch off, all three behave as before. Real app and MongoDB."""
from __future__ import annotations

import asyncio
import os

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import provider_visits as pv
from test_provider_visits import OWNER1, VET, VET_H, future, headers, plan, result, seed

OPERATIONS_ENV = "CARE_ORDER_OPERATIONS_ENABLED"
STALE = "This visit changed since you loaded it. Reload and try again."


@pytest.fixture
def visits(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits")


@pytest.fixture
def ops(visits, monkeypatch):
    monkeypatch.setenv(OPERATIONS_ENV, "1")


def _revoke(db, horse="pv-h1"):
    db.horse_provider_assignments.update_one({"id": f"pv-hpa-{horse}"}, {"$set": {"status": "revoked"}})


def _reschedule(client, vid, revision):
    return client.post(f"/api/service-provider/visits/{vid}/reschedule", headers=VET_H(),
                       json={"timing": {"mode": "exact", "at": future(72)}, "expected_revision": revision})


def _cancel(client, vid, revision):
    return client.post(f"/api/service-provider/visits/{vid}/cancel", headers=VET_H(), json={"expected_revision": revision})


# --- replays recheck the grant ---------------------------------------------------------------------------------------
def test_a_planned_visit_replayed_after_the_grant_ended_returns_nothing(client, isolated_app_database, ops):
    db = seed(isolated_app_database)
    first = plan(client, operation_id="op-visit-0001")
    assert first.status_code == 201, first.text
    _revoke(db)
    again = plan(client, operation_id="op-visit-0001")
    assert again.status_code == 404, again.text
    assert first.json()["id"] not in again.text and "Spring vaccinations" not in again.text
    assert db.provider_visits.count_documents({}) == 1


def test_a_planned_visit_replayed_with_the_grant_held_is_the_same_visit(client, isolated_app_database, ops):
    db = seed(isolated_app_database)
    first, again = plan(client, operation_id="op-visit-0001"), plan(client, operation_id="op-visit-0001")
    assert (first.status_code, again.status_code) == (201, 201), (first.text, again.text)
    assert again.json()["id"] == first.json()["id"] and db.provider_visits.count_documents({}) == 1
    assert db.audit_log.count_documents({"action": "provider.visit.planned"}) == 1


def test_a_replay_found_only_when_two_plans_meet_rechecks_the_grant_too(isolated_app_database, ops):
    """Two plans under one operation id at once: the second finds the first only when its own insert is refused. That
    path returns the first visit after the same recheck."""
    db = seed(isolated_app_database)
    vet = db.users.find_one({"id": VET}, {"_id": 0})

    class _Visits:   # the visits collection, whose first lookup misses: as if the other plan had not yet written
        def __init__(self, inner):
            self.inner, self.missed = inner, False

        async def find_one(self, *args, **kwargs):
            if not self.missed:
                self.missed = True
                return None
            return await self.inner.find_one(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    class _Db:
        def __init__(self, inner):
            self.inner, self.visits = inner, _Visits(inner[pv.COLLECTION])

        def __getitem__(self, name):
            return self.visits if name == pv.COLLECTION else self.inner[name]

        def __getattr__(self, name):
            return getattr(self.inner, name)

    async def run():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        adb = motor[os.environ["DB_NAME"]]
        try:
            await pv.plan(adb, vet, horse_ids=["pv-h1"], category="vet", service="Check",
                          timing={"mode": "day", "day": "2030-05-01"}, operation_id="op-race-visit-1")
            db.horse_provider_assignments.update_one({"id": "pv-hpa-pv-h1"}, {"$set": {"status": "revoked"}})
            return await pv.plan(_Db(adb), vet, horse_ids=["pv-h2"], category="vet", service="Check",
                                 timing={"mode": "day", "day": "2030-05-01"}, operation_id="op-race-visit-1")
        finally:
            motor.close()

    with pytest.raises(HTTPException) as refused:
        asyncio.run(run())
    assert refused.value.status_code == 404
    assert db.provider_visits.count_documents({}) == 1


def test_a_result_replayed_after_the_grant_ended_returns_nothing(client, isolated_app_database, ops):
    db = seed(isolated_app_database)
    vid = plan(client).json()["id"]
    first = result(client, vid, 0, operation_id="op-result-0001", notes="Tender on the left fore")
    assert first.status_code == 200, first.text
    _revoke(db)
    again = result(client, vid, 0, operation_id="op-result-0001", notes="Tender on the left fore")
    assert again.status_code == 404, again.text
    assert "Tender" not in again.text and vid not in again.text
    assert len(db.provider_visits.find_one({"id": vid})["results"]) == 1


def test_a_result_replayed_with_the_grant_held_returns_the_visit_once(client, isolated_app_database, ops):
    db = seed(isolated_app_database)
    vid = plan(client).json()["id"]
    first, again = result(client, vid, 0, operation_id="op-result-0001"), result(client, vid, 0, operation_id="op-result-0001")
    assert (first.status_code, again.status_code) == (200, 200), (first.text, again.text)
    assert again.json()["result_history"] == first.json()["result_history"]
    assert db.audit_log.count_documents({"action": "provider.visit.result_recorded"}) == 1
    other = result(client, vid, 1, horse_id="pv-h2", operation_id="op-result-0001")   # one operation, one horse
    assert other.status_code == 409, other.text


def test_with_the_switch_off_replays_answer_as_before(client, isolated_app_database, visits, monkeypatch):
    monkeypatch.delenv(OPERATIONS_ENV, raising=False)
    db = seed(isolated_app_database)
    first = plan(client, operation_id="op-visit-0001")
    vid = first.json()["id"]
    assert result(client, vid, 0, operation_id="op-result-0001").status_code == 200
    _revoke(db)
    again = plan(client, operation_id="op-visit-0001")
    assert (again.status_code, again.json()["id"]) == (201, vid)
    assert result(client, vid, 0, operation_id="op-result-0001").status_code == 200


# --- a stale change lists what changed -------------------------------------------------------------------------------
def _changed(fields, message):
    return {"code": "provider_visit_changed", "changed_fields": fields, "message": message}


def test_a_stale_change_lists_the_time_that_changed(client, isolated_app_database, ops):
    seed(isolated_app_database)
    vid = plan(client).json()["id"]
    assert _reschedule(client, vid, 0).status_code == 200
    assert _reschedule(client, vid, 1).status_code == 200
    stale = _cancel(client, vid, 0)
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"] == _changed(
        ["timing"], "This visit changed since you loaded it (its time changed). Reload and try again.")


def test_a_stale_result_lists_another_horses_result(client, isolated_app_database, ops):
    seed(isolated_app_database)
    vid = plan(client).json()["id"]
    assert result(client, vid, 0).status_code == 200
    stale = result(client, vid, 0, horse_id="pv-h2")
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"] == _changed(
        ["results"], "This visit changed since you loaded it (a result was recorded). Reload and try again.")


def test_a_stale_change_lists_every_kind_of_change_once(client, isolated_app_database, ops):
    seed(isolated_app_database)
    vid = plan(client).json()["id"]
    assert _reschedule(client, vid, 0).status_code == 200
    assert result(client, vid, 1).status_code == 200
    assert result(client, vid, 2, horse_id="pv-h1", corrects_version=1, outcome="partial",
                  remaining_work="Booster next week").status_code == 200
    stale = result(client, vid, 0, horse_id="pv-h2")
    assert stale.json()["detail"] == _changed(
        ["results", "timing"],
        "This visit changed since you loaded it (its time changed; a result was recorded). Reload and try again.")
    only_since = result(client, vid, 2, horse_id="pv-h2")   # what changed after the revision given, not before it
    assert only_since.json()["detail"]["changed_fields"] == ["results"]


def test_a_stale_change_the_change_since_makes_impossible_still_says_what_changed(client, isolated_app_database, ops):
    """What changed is said before why the change can't be made now: a result recorded since, a cancel since, or the
    same horse's correction from another tab."""
    seed(isolated_app_database)
    vid = plan(client).json()["id"]
    assert result(client, vid, 0).status_code == 200   # revision 1
    after_result = _reschedule(client, vid, 0)
    assert after_result.json()["detail"] == _changed(
        ["results"], "This visit changed since you loaded it (a result was recorded). Reload and try again.")
    assert _cancel(client, vid, 0).json()["detail"]["changed_fields"] == ["results"]
    assert result(client, vid, 1, corrects_version=1, outcome="partial", remaining_work="Booster").status_code == 200
    other_tab = result(client, vid, 1, corrects_version=1, outcome="deferred", remaining_work="Next week")
    assert other_tab.json()["detail"]["changed_fields"] == ["results"]
    other = plan(client, horses=("pv-h2",)).json()["id"]
    assert _cancel(client, other, 0).status_code == 200
    cancelled_since = result(client, other, 0, horse_id="pv-h2")
    assert cancelled_since.json()["detail"] == _changed(
        ["status"], "This visit changed since you loaded it (it was cancelled). Reload and try again.")
    assert _reschedule(client, other, 0).json()["detail"]["changed_fields"] == ["status"]
    assert _cancel(client, other, 1).status_code == 409   # over the revision read now: why it can't be done, as before
    assert _cancel(client, other, 1).json()["detail"] == "Only a planned visit with no recorded results can be cancelled."


def test_a_change_overtaken_between_reading_and_writing_is_told_what_changed(client, isolated_app_database, ops, monkeypatch):
    """Another change can land after the visit is read and before it is written: the write itself is refused the same
    way, naming what changed."""
    db = seed(isolated_app_database)
    vid = plan(client).json()["id"]
    as_read = db.provider_visits.find_one({"id": vid}, {"_id": 0})   # revision 0
    assert _reschedule(client, vid, 0).status_code == 200            # lands meanwhile: revision 1

    async def _read_before(_db, _user, _visit_id):
        return dict(as_read)
    monkeypatch.setattr(pv, "_own", _read_before)
    raced = _cancel(client, vid, 0)
    assert raced.json()["detail"] == _changed(
        ["timing"], "This visit changed since you loaded it (its time changed). Reload and try again.")


def test_a_change_from_before_the_switch_is_not_listed_as_if_known(client, isolated_app_database, visits, monkeypatch):
    seed(isolated_app_database)
    monkeypatch.delenv(OPERATIONS_ENV, raising=False)
    vid = plan(client).json()["id"]
    assert _reschedule(client, vid, 0).status_code == 200   # written with the switch off: no record of what changed
    monkeypatch.setenv(OPERATIONS_ENV, "1")
    assert _reschedule(client, vid, 1).status_code == 200
    unknown = _cancel(client, vid, 0)
    assert unknown.json()["detail"] == _changed(None, STALE)
    known = _cancel(client, vid, 1)
    assert known.json()["detail"]["changed_fields"] == ["timing"]


def test_with_the_switch_off_a_stale_change_answers_as_before_and_keeps_no_record(
        client, isolated_app_database, visits, monkeypatch):
    monkeypatch.delenv(OPERATIONS_ENV, raising=False)
    db = seed(isolated_app_database)
    vid = plan(client).json()["id"]
    assert _reschedule(client, vid, 0).status_code == 200
    stale = _cancel(client, vid, 0)
    assert (stale.status_code, stale.json()["detail"]) == (409, STALE)
    assert "change_log" not in db.provider_visits.find_one({"id": vid})
    assert result(client, vid, 1).status_code == 200
    assert _reschedule(client, vid, 0).json()["detail"] == "Only a planned visit with no recorded results can be rescheduled."


def test_what_changed_is_kept_off_every_reader(client, isolated_app_database, ops):
    db = seed(isolated_app_database)
    vid = plan(client).json()["id"]
    assert _reschedule(client, vid, 0).status_code == 200
    written = result(client, vid, 1)
    assert written.status_code == 200 and "change_log" not in written.text
    assert db.provider_visits.find_one({"id": vid})["change_log"]   # kept on the visit itself
    own = client.get("/api/service-provider/visits", headers=VET_H())
    owner = client.get("/api/horses/pv-h1/provider-visits", headers=headers(OWNER1, "horse_owner"))
    assert own.status_code == owner.status_code == 200
    assert "change_log" not in own.text and "change_log" not in owner.text


# --- the lead on #2054 (7750772813), before the switch goes on -------------------------------------------------------
# A result sent again is how a failed care-ledger write is repaired (routes/provider_visits: sync_ledger after a
# replay). With the switch on, a provider whose grant has ended gets the 404 first; the entry the first send owed is
# still written, and the answer is the same 404.
def test_a_result_sent_again_after_the_grant_ended_still_repairs_the_care_ledger(client, isolated_app_database,
                                                                                 monkeypatch):
    from core import care_provider_visits as care
    from test_provider_visit_ledger import VET as LEDGER_VET, h, ledger, plan as plan_one, seed as seed_ledger
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure")
    monkeypatch.setenv(OPERATIONS_ENV, "1")
    db = seed_ledger(isolated_app_database)
    real, calls = care.record_completed_visit, []

    async def fails_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database unreachable")
        return await real(*args, **kwargs)
    monkeypatch.setattr(care, "record_completed_visit", fails_once)
    visit = plan_one(client)
    route = f"/api/service-provider/visits/{visit['id']}/results"
    body = {"horse_id": "vl-h1", "outcome": "completed", "service_performed": "EWT and rabies",
            "notes": "Mild swelling expected at the site.", "expected_revision": visit["revision"],
            "operation_id": "vl-op-lost-0001"}
    assert client.post(route, headers=h(LEDGER_VET), json=body).status_code == 200   # the result is saved
    assert ledger(client) == []                                                       # its ledger write failed
    db.horse_provider_assignments.update_one({"id": "vl-hpa"}, {"$set": {"status": "revoked"}})
    never = client.post(f"/api/service-provider/visits/{visit['id']}/results", headers=h(LEDGER_VET),
                        json={**body, "operation_id": "vl-op-never-0001",   # what a provider without the grant gets
                              "corrects_version": 1, "expected_revision": visit["revision"] + 1})
    again = client.post(route, headers=h(LEDGER_VET), json=body)
    assert (again.status_code, again.json()) == (404, never.json()) and never.status_code == 404, (again.text, never.text)
    assert "Mild swelling" not in again.text and visit["id"] not in again.text
    assert len(ledger(client)) == 1                                                   # the entry the first send owed
    assert len(db.provider_visits.find_one({"id": visit["id"]})["results"]) == 1


def test_a_result_sent_again_after_the_grant_ended_writes_no_ledger_entry_a_result_did_not_owe(
        client, isolated_app_database, monkeypatch):
    from test_provider_visit_ledger import VET as LEDGER_VET, h, ledger, plan as plan_one, seed as seed_ledger
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure")
    monkeypatch.setenv(OPERATIONS_ENV, "1")
    db = seed_ledger(isolated_app_database)
    visit = plan_one(client)
    route = f"/api/service-provider/visits/{visit['id']}/results"
    body = {"horse_id": "vl-h1", "outcome": "partial", "remaining_work": "Second dose in two weeks",
            "expected_revision": visit["revision"], "operation_id": "vl-op-part-0001"}
    assert client.post(route, headers=h(LEDGER_VET), json=body).status_code == 200
    db.horse_provider_assignments.update_one({"id": "vl-hpa"}, {"$set": {"status": "revoked"}})
    assert client.post(route, headers=h(LEDGER_VET), json=body).status_code == 404
    assert ledger(client) == []   # only a completed result goes into the ledger, as before


# A plan sent again with a different body is refused, as a result already is: with the switch on, 409 when the horses,
# the category or the service differ from the visit that operation planned. The timing is not compared: a booking
# request plans again with a new time on purpose.
@pytest.mark.parametrize("change", [{"horses": ("pv-h1",)}, {"horses": ("pv-h1", "pv-h2", "pv-h3")},
                                    {"category": "farrier"}, {"service": "Dental float"}])
def test_a_plan_sent_again_with_other_horses_category_or_service_is_refused(client, isolated_app_database, ops, change):
    db = seed(isolated_app_database)
    first = plan(client, operation_id="op-visit-0001")
    assert first.status_code == 201, first.text
    again = plan(client, operation_id="op-visit-0001", **change)
    assert again.status_code == 409, again.text
    assert again.json()["detail"] == "That operation id was used for another visit."
    assert first.json()["id"] not in again.text and "Spring vaccinations" not in again.text
    assert db.provider_visits.count_documents({}) == 1
    assert db.audit_log.count_documents({"action": "provider.visit.planned"}) == 1


@pytest.mark.parametrize("change", [{"timing": {"mode": "exact", "at": future(96)}}, {"horses": ("pv-h2", "pv-h1")},
                                    {"service": "  Spring vaccinations  "}])
def test_a_plan_sent_again_with_another_time_or_the_same_horses_in_another_order_is_the_same_visit(
        client, isolated_app_database, ops, change):
    db = seed(isolated_app_database)
    first = plan(client, operation_id="op-visit-0001")
    again = plan(client, operation_id="op-visit-0001", **change)
    assert again.status_code == 201, again.text
    assert again.json()["id"] == first.json()["id"]
    assert db.provider_visits.count_documents({}) == 1


def test_a_plan_sent_again_with_another_body_after_the_grant_ended_is_the_same_404(client, isolated_app_database, ops):
    db = seed(isolated_app_database)
    assert plan(client, operation_id="op-visit-0001").status_code == 201
    _revoke(db)
    again = plan(client, operation_id="op-visit-0001", service="Dental float")
    assert again.status_code == 404, again.text   # authority first: nothing says the operation was used


def test_a_plan_found_only_when_two_sends_meet_is_compared_too(isolated_app_database, ops):
    """Two sends under one operation id at once: the second finds the first only when its own insert is refused. That
    path compares the body too."""
    db = seed(isolated_app_database)
    vet = db.users.find_one({"id": VET}, {"_id": 0})

    class _Visits:   # the visits collection, whose first lookup misses: as if the other send had not yet written
        def __init__(self, inner):
            self.inner, self.missed = inner, False

        async def find_one(self, *args, **kwargs):
            if not self.missed:
                self.missed = True
                return None
            return await self.inner.find_one(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    class _Db:
        def __init__(self, inner):
            self.inner, self.visits = inner, _Visits(inner[pv.COLLECTION])

        def __getitem__(self, name):
            return self.visits if name == pv.COLLECTION else self.inner[name]

        def __getattr__(self, name):
            return getattr(self.inner, name)

    async def run():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        adb = motor[os.environ["DB_NAME"]]
        try:
            await pv.plan(adb, vet, horse_ids=["pv-h1"], category="vet", service="Check",
                          timing={"mode": "day", "day": "2030-05-01"}, operation_id="op-race-visit-2")
            return await pv.plan(_Db(adb), vet, horse_ids=["pv-h1"], category="farrier", service="Check",
                                 timing={"mode": "day", "day": "2030-05-01"}, operation_id="op-race-visit-2")
        finally:
            motor.close()

    with pytest.raises(HTTPException) as refused:
        asyncio.run(run())
    assert (refused.value.status_code, refused.value.detail) == (409, "That operation id was used for another visit.")
    assert db.provider_visits.count_documents({}) == 1


def test_with_the_switch_off_a_plan_sent_again_with_another_body_is_the_first_visit_as_before(
        client, isolated_app_database, visits, monkeypatch):
    monkeypatch.delenv(OPERATIONS_ENV, raising=False)
    seed(isolated_app_database)
    first = plan(client, operation_id="op-visit-0001")
    again = plan(client, operation_id="op-visit-0001", service="Dental float")
    assert again.status_code == 201, again.text
    assert again.json()["id"] == first.json()["id"]


def test_a_repair_that_fails_still_answers_the_same_404(client, isolated_app_database, monkeypatch):
    from core import provider_service_closure
    from test_provider_visit_ledger import VET as LEDGER_VET, h, plan as plan_one, seed as seed_ledger
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure")
    monkeypatch.setenv(OPERATIONS_ENV, "1")
    db = seed_ledger(isolated_app_database)
    visit = plan_one(client)
    route = f"/api/service-provider/visits/{visit['id']}/results"
    body = {"horse_id": "vl-h1", "outcome": "completed", "expected_revision": visit["revision"],
            "operation_id": "vl-op-fail-0001"}
    assert client.post(route, headers=h(LEDGER_VET), json=body).status_code == 200
    db.horse_provider_assignments.update_one({"id": "vl-hpa"}, {"$set": {"status": "revoked"}})

    calls = []

    async def unreachable(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("database unreachable")
    monkeypatch.setattr(provider_service_closure, "sync_ledger", unreachable)
    again = client.post(route, headers=h(LEDGER_VET), json=body)
    assert (again.status_code, again.json()) == (404, {"detail": "Horse not found"}), again.text
    assert len(calls) == 1   # the repair was tried, and its failure changed nothing in the answer


# The independent review of the follow-up: the repair also takes out an entry a correction away from completed owed,
# and runs only once the replay is refused, not when the provider's access couldn't be checked (503).
def test_a_correction_sent_again_after_the_grant_ended_still_takes_the_entry_out(client, isolated_app_database,
                                                                                 monkeypatch):
    from core import care_provider_visits as care
    from test_provider_visit_ledger import VET as LEDGER_VET, h, ledger, plan as plan_one, seed as seed_ledger
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure")
    monkeypatch.setenv(OPERATIONS_ENV, "1")
    db = seed_ledger(isolated_app_database)
    visit = plan_one(client)
    route = f"/api/service-provider/visits/{visit['id']}/results"
    done = {"horse_id": "vl-h1", "outcome": "completed", "service_performed": "EWT and rabies",
            "expected_revision": visit["revision"], "operation_id": "vl-op-done-0001"}
    assert client.post(route, headers=h(LEDGER_VET), json=done).status_code == 200
    assert len(ledger(client)) == 1
    real, calls = care.retract_completed_visit, []

    async def fails_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database unreachable")
        return await real(*args, **kwargs)
    monkeypatch.setattr(care, "retract_completed_visit", fails_once)
    correction = {"horse_id": "vl-h1", "outcome": "partial", "remaining_work": "Rabies still due", "corrects_version": 1,
                  "expected_revision": visit["revision"] + 1, "operation_id": "vl-op-fix-0001"}
    assert client.post(route, headers=h(LEDGER_VET), json=correction).status_code == 200
    assert len(ledger(client)) == 1                                   # the retraction failed
    db.horse_provider_assignments.update_one({"id": "vl-hpa"}, {"$set": {"status": "revoked"}})
    again = client.post(route, headers=h(LEDGER_VET), json=correction)
    assert (again.status_code, again.json()) == (404, {"detail": "Horse not found"}), again.text
    assert ledger(client) == [] and len(calls) == 2                   # the entry the correction owed is out


def test_a_replay_whose_access_could_not_be_checked_repairs_nothing_yet(client, isolated_app_database, monkeypatch):
    from fastapi import HTTPException as Refusal
    from core import provider_service_closure
    from test_provider_visit_ledger import VET as LEDGER_VET, h, plan as plan_one, seed as seed_ledger
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure")
    monkeypatch.setenv(OPERATIONS_ENV, "1")
    seed_ledger(isolated_app_database)
    visit = plan_one(client)
    route = f"/api/service-provider/visits/{visit['id']}/results"
    body = {"horse_id": "vl-h1", "outcome": "completed", "expected_revision": visit["revision"],
            "operation_id": "vl-op-wait-0001"}
    assert client.post(route, headers=h(LEDGER_VET), json=body).status_code == 200
    calls = []

    async def counted(*args, **kwargs):
        calls.append(args)

    async def unavailable(*args, **kwargs):
        raise Refusal(503, "Provider access is temporarily unavailable")
    monkeypatch.setattr(provider_service_closure, "sync_ledger", counted)
    monkeypatch.setattr(pv, "require_provider_horse_access", unavailable)
    again = client.post(route, headers=h(LEDGER_VET), json=body)
    assert again.status_code == 503, again.text
    assert calls == []   # nothing is written for a replay whose answer isn't decided yet


# --- the server's own operation ids (the lead on #2073) --------------------------------------------------------------
# A visit request's accept plans its visit under ``visit-request-<request id>`` and a booking request under
# ``booking-<request id>``. With the switch on, a visit planned directly can't take either; both server paths still do.
RESERVED = "Choose another operation id."   # the words themselves, so a change to them is seen


@pytest.mark.parametrize("prefix", ["visit-request-", "booking-"])
def test_a_visit_planned_directly_cannot_take_an_operation_id_the_server_plans_under(client, isolated_app_database,
                                                                                     ops, prefix):
    db = seed(isolated_app_database)
    r = plan(client, operation_id=f"{prefix}pvr_0001")
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == RESERVED
    assert db.provider_visits.count_documents({}) == 0
    assert db.audit_log.count_documents({"action": "provider.visit.planned"}) == 0


@pytest.mark.parametrize("operation_id", ["my-booking-0001", "op-visit-request-0001", "Booking-0001",
                                          "visit-requests-0001"])
def test_only_an_id_that_starts_with_one_of_those_prefixes_is_refused(client, isolated_app_database, ops, operation_id):
    db = seed(isolated_app_database)
    r = plan(client, operation_id=operation_id)
    assert r.status_code == 201, r.text
    assert db.provider_visits.find_one({}, {"_id": 0})["operation_id"] == operation_id


@pytest.mark.parametrize("prefix", ["visit-request-", "booking-"])
def test_with_the_switch_off_a_visit_planned_directly_takes_those_ids_as_before(client, isolated_app_database, visits,
                                                                                monkeypatch, prefix):
    monkeypatch.delenv(OPERATIONS_ENV, raising=False)
    db = seed(isolated_app_database)
    r = plan(client, operation_id=f"{prefix}pvr_0001")
    assert r.status_code == 201, r.text
    assert db.provider_visits.find_one({}, {"_id": 0})["operation_id"] == f"{prefix}pvr_0001"


def test_with_the_switch_on_accepting_a_visit_request_still_plans_under_its_own_id(client, isolated_app_database,
                                                                                    monkeypatch):
    import test_provider_visit_requests as requests
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits")
    monkeypatch.setenv(OPERATIONS_ENV, "1")
    db = requests.seed(isolated_app_database)
    rid = requests.ask(client).json()["id"]
    took = requests.accept(client, rid)
    assert took.status_code == 200, took.text
    visit = db.provider_visits.find_one({"id": took.json()["visit_id"]}, {"_id": 0})
    assert visit["operation_id"] == f"visit-request-{rid}" and visit["status"] == "planned"


def test_with_the_switch_on_an_accepted_requests_own_id_sent_directly_is_refused_and_tells_nothing(
        client, isolated_app_database, monkeypatch):
    """The case the lead's answer on #2073 is for: an id the server has already planned a visit under, sent by the
    provider to the direct route. Refused before any lookup, so the answer is the same whether that visit exists."""
    import test_provider_visit_requests as requests
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits")
    monkeypatch.setenv(OPERATIONS_ENV, "1")
    db = requests.seed(isolated_app_database)
    rid = requests.ask(client).json()["id"]
    vid = requests.accept(client, rid).json()["visit_id"]
    body = {"horse_ids": ["vq-h1"], "category": "vet", "service": "Spring vaccinations",
            "timing": {"mode": "exact", "at": requests.later(days=4)}}
    for operation_id in (f"visit-request-{rid}", "visit-request-pvr_never_asked"):   # used, and never used
        sent = client.post("/api/service-provider/visits", headers=requests.h(requests.VET),
                           json={**body, "operation_id": operation_id})
        assert (sent.status_code, sent.json()) == (422, {"detail": RESERVED}), operation_id
        assert vid not in sent.text
    assert [v["id"] for v in db.provider_visits.find({}, {"_id": 0})] == [vid]


def test_with_the_switch_on_a_booking_request_still_plans_under_its_own_id(client, isolated_app_database, monkeypatch):
    import test_provider_booking_accept as bookings
    from core import privileged_session
    for name, stub in (("enforce", lambda user: {"ok": True}), ("touch_activity", lambda user, db=None: None),
                       ("enforce_step_up", lambda user, now=None: {"ok": True})):
        monkeypatch.setattr(privileged_session, name, stub)   # as the booking tests' own autouse step_ups
    monkeypatch.setenv("PROVIDER_FEATURES", bookings.ON)
    monkeypatch.setenv(OPERATIONS_ENV, "1")
    db = bookings.seed(isolated_app_database)
    bookings.premium(db)
    rid = bookings.send(client, bookings.ready(client), share_records=True).json()["id"]
    took = bookings.accept(client, rid)
    assert took.status_code == 200, took.text
    visit = db.provider_visits.find_one({"id": took.json()["visit_id"]}, {"_id": 0})
    assert visit["operation_id"] == f"booking-{rid}" and visit["status"] == "planned"
