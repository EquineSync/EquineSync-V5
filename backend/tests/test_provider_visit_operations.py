"""FF-10-R010 PR 2 (plan #1700): provider visit retries and stale changes, behind CARE_ORDER_OPERATIONS_ENABLED.

A replayed operation id (plan, or a result) returns what it wrote only after the provider's grant for the horse is
decided again, as the first write decided it: a provider who has since lost the horse gets the same refusal a new write
gets. A change sent with a stale ``expected_revision`` is refused with the fields that changed since that revision, read
from a short record each write keeps on the visit; where a revision was written without one (before the switch, or with
it off), the answer says it can't list them. With the switch off, both behave as before. Real app and MongoDB."""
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
