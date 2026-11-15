"""C65's urgent hold on recording a dose given (the lead's rulings, 15 Nov 2026).

A worker owed an urgent care-instruction change on a horse can't record its task done until they review it
(core/care_instruction_reviews.require_reviewed). Two other ways of recording a dose given went around that:

- **Health Care Logs** (the ``medication-logs`` feature module): marking a record "administered", or creating one
  that way. These records name the horse in free text, so the horse is found by the lead's name rule:
  - a server-written top-level ``horse_id`` decides;
  - otherwise the normalised ``horse_name`` is matched against every horse in the barn with that name or barn name,
    and the worker is held if any of them holds them;
  - a client ``data.horse_id`` can only add a horse;
  - a name matching no horse fails closed (the lead's ruling on review, 15 Nov 2026): the dose is held while the
    worker owes an urgent change on any horse in the barn, so a typo or a look-alike name never slips through;
  - a name is folded as the fence folds it (case, spacing, Unicode compatibility forms, invisible format characters),
    and a name that isn't text is refused (422).
- **A held queued dose written on review** (sync conflicts, ``write_incoming`` or ``both_distinct``): barn management
  writes it as the queued worker's record, so the queued worker's hold applies. The queue time is the device time,
  judged against the dose's scheduled time the way a task's window is.

Real app and MongoDB; the urgent change goes through the care-plan route. Dates are relative to now."""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import care_instruction_reviews as cir
from core.auth import create_token

BARN = "barn_med_hold"
USERS = {"mgr_m": "barn_manager", "groom_m": "groom", "groom_n": "groom"}
RECORDS = "/api/feature-modules/medication-logs/records"
DOSE = {"medication_name": "Bute", "dosage": "1 g"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "X-Active-Barn": BARN,
            "Content-Type": "application/json"}


def at(**kw):
    return (datetime.now(timezone.utc) + timedelta(**kw)).isoformat()


_DB: dict = {}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(cir.ENV, "1")
    monkeypatch.setattr(cir, "_indexed", set())


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    _DB["name"] = db.name
    db.barns.insert_one({"id": BARN, "name": "Medication Hold Barn", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                           "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                           "minor_status": "adult"} for uid, role in USERS.items()])
    db.horses.insert_many([
        {"id": "h_comet", "barn_id": BARN, "name": "Comet", "status": "active"},
        {"id": "h_comet2", "barn_id": BARN, "name": "comet", "status": "active"},   # the same name, another horse
        {"id": "h_star", "barn_id": BARN, "name": "Star", "barn_name": "Starlight", "status": "active"},
    ])
    for horse in ("h_comet", "h_comet2", "h_star"):
        db.horse_care_profiles.insert_one({"id": f"hcp_{horse}", "horse_id": horse, "barn_id": BARN,
                                           "feeding": {"grain_feed_type": "Senior", "amount": "2 qt"}})
    return db


def task(db, horse, user="groom_m"):
    due = at(hours=-1)
    db.tasks.insert_one({"id": f"t_{horse}_{user}", "tenant_id": "default", "barn_id": BARN, "category": "custom",
                         "title": "Meds", "linked_horse_ids": [horse], "assignee_user_id": user, "assignee_role": None,
                         "scheduled_at": due, "window_start": due, "window_end": at(hours=2), "status": "scheduled",
                         "priority": "standard", "created_at": at(days=-1), "updated_at": at(days=-1)})


def change(client, horse, *, urgent=True):
    r = client.post(f"/api/horse-ledger/{horse}/care-plan-changes", headers=h("mgr_m"),
                    json={"reason": "Vet: no grain", "urgent": urgent, "sections": {"feeding": {"amount": "none"}}})
    assert r.status_code == 200, r.text
    return r.json()["instruction_review"]


def review(client, horse, version=1, user="groom_m"):
    """Through the review route, mounted over the same database as the server mounts it (only with the switch on at
    start, so here on its own app, as test_care_correction_meets_the_hold does)."""
    import httpx
    from fastapi import FastAPI
    from routes.care_instruction_reviews import build_router

    async def go(name):
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        actor = {"id": user, "role": USERS[user], "barn_id": BARN, "full_name": user.title()}
        app = FastAPI()
        app.include_router(build_router(db=mongo[name], get_current_user=lambda: dict(actor)), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                r = await c.post(f"/api/care/instruction-reviews/horses/{horse}/review", json={"version": version})
                return r.status_code, r.json()
        finally:
            mongo.close()
    status, body = asyncio.run(go(_DB["name"]))
    assert status == 200, body


def planned(db, name="Comet", **top):
    record_id = f"hcl_{uuid.uuid4().hex}"
    db.medication_administration_logs.insert_one({
        "id": record_id, "barn_id": BARN, "data": {**DOSE, "horse_name": name, "status": "scheduled"},
        "created_at": at(hours=-2), "updated_at": at(hours=-2), "created_by": "mgr_m", "updated_by": "mgr_m", **top})
    return record_id


def stored(db, record_id):
    return db.medication_administration_logs.find_one({"id": record_id}, {"_id": 0})


def administer(client, record_id, user="groom_m", **data):
    return client.patch(f"{RECORDS}/{record_id}", headers=h(user), json={"data": {"status": "administered", **data}})


DOSE_HOLD = "You have an urgent care change you haven't reviewed yet. Review it before you record a dose as given."


def held(response, horses, message=DOSE_HOLD):
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "instruction_review_required", detail
    assert detail["horse_ids"] == horses
    assert detail["message"] == message                                      # about a dose, never "this task"


# ---------------- Health Care Logs: "Administered" ----------------

def test_marking_a_planned_dose_administered_meets_the_hold_and_writes_nothing(client, on, db):
    task(db, "h_comet")
    change(client, "h_comet")
    rid = planned(db)
    before = stored(db, rid)
    held(administer(client, rid), ["h_comet"])
    assert stored(db, rid) == before                                         # still a plan: nobody recorded it
    review(client, "h_comet")
    done = administer(client, rid)
    assert done.status_code == 200, done.text
    assert stored(db, rid)["recorded_by"] == "groom_m"


def test_creating_a_dose_already_administered_meets_the_hold_too(client, on, db):
    task(db, "h_comet")
    change(client, "h_comet")
    made = client.post(RECORDS, headers=h("groom_m"), json={"data": {**DOSE, "horse_name": "Comet", "status": "administered"}})
    held(made, ["h_comet"])
    assert db.medication_administration_logs.count_documents({}) == 0
    planned_ok = client.post(RECORDS, headers=h("groom_m"), json={"data": {**DOSE, "horse_name": "Comet", "status": "scheduled"}})
    assert planned_ok.status_code == 200, planned_ok.text                    # a plan is not a dose given


def test_the_name_is_matched_as_the_fence_matches_it(client, on, db):
    task(db, "h_star")
    change(client, "h_star")
    held(administer(client, planned(db, name="  STAR ")), ["h_star"])        # spacing and case
    held(administer(client, planned(db, name="starlight")), ["h_star"])     # the barn name


def test_two_horses_with_the_name_hold_if_either_holds_the_worker(client, on, db):
    task(db, "h_comet2")
    change(client, "h_comet2")                                               # the other Comet's urgent change
    held(administer(client, planned(db, name="Comet")), ["h_comet2"])


def test_a_client_horse_id_can_add_a_horse_but_never_take_one_away(client, on, db):
    task(db, "h_comet")
    change(client, "h_comet")
    held(administer(client, planned(db, name="Star"), horse_id="h_comet"), ["h_comet"])     # adds: Star holds nobody
    held(administer(client, planned(db, name="Comet"), horse_id="h_star"), ["h_comet"])     # can't release


def test_a_server_written_horse_id_decides(client, on, db):
    task(db, "h_comet")
    change(client, "h_comet")
    held(administer(client, planned(db, name="Nobody", horse_id="h_comet")), ["h_comet"])
    done = administer(client, planned(db, name="Comet", horse_id="h_star"))   # the server id, not the held name
    assert done.status_code == 200, done.text


def test_a_name_matching_no_horse_fails_closed_for_a_worker_held_in_the_barn(client, on, db):
    task(db, "h_comet")
    change(client, "h_comet")
    held(administer(client, planned(db, name="Comett")), ["h_comet"])        # a typo of a held horse's name
    done = administer(client, planned(db, name="Comett"), user="groom_n")    # groom_n is owed nothing here
    assert done.status_code == 200, done.text


@pytest.mark.parametrize("name", ["Comet\u200b", "\u200dComet", "\uff23\uff4f\uff4d\uff45\uff54"],
                         ids=["zero_width_space", "zero_width_joiner", "fullwidth"])
def test_a_look_alike_name_is_folded_as_the_fence_folds_it(client, on, db, name):
    """Held on Comet and on Star: the folded name matches Comet alone. Unfolded it would match nothing, and the
    fail-closed rule would name both horses, so the horse ids tell the two apart."""
    task(db, "h_comet")
    task(db, "h_star")
    change(client, "h_comet")
    change(client, "h_star")
    held(administer(client, planned(db, name=name)), ["h_comet"])


@pytest.mark.parametrize("name", [["Comet"], {"name": "Comet"}, 7])
def test_a_name_that_is_not_text_is_refused(client, on, db, name):
    r = client.post(RECORDS, headers=h("groom_m"), json={"data": {**DOSE, "horse_name": name, "status": "scheduled"}})
    assert r.status_code == 422, r.text
    rid = planned(db)
    r = client.patch(f"{RECORDS}/{rid}", headers=h("groom_m"), json={"data": {"horse_name": name}})
    assert r.status_code == 422, r.text
    assert db.medication_administration_logs.count_documents({}) == 1


@pytest.mark.parametrize("outcome", ["missed", "held"])
def test_a_dose_not_given_is_never_held(client, on, db, outcome):
    task(db, "h_comet")
    change(client, "h_comet")
    rid = planned(db)
    r = client.patch(f"{RECORDS}/{rid}", headers=h("groom_m"), json={"data": {"status": outcome}})
    assert r.status_code == 200, r.text


def test_correcting_a_missed_dose_to_administered_is_held_but_editing_a_given_dose_is_not(client, on, db):
    task(db, "h_comet")
    rid = planned(db)
    assert client.patch(f"{RECORDS}/{rid}", headers=h("groom_m"), json={"data": {"status": "missed"}}).status_code == 200
    given = planned(db)
    assert administer(client, given).status_code == 200                      # before any change: not held
    change(client, "h_comet")
    held(client.patch(f"{RECORDS}/{rid}", headers=h("groom_m"),
                      json={"data": {"status": "administered"}, "reason": "It was given after all"}), ["h_comet"])
    noted = client.patch(f"{RECORDS}/{given}", headers=h("groom_m"),
                         json={"data": {"notes": "Given with feed"}, "reason": "Add a note"})
    assert noted.status_code == 200, noted.text                              # already given: not a new dose


def test_the_hold_is_the_recorders_own(client, on, db):
    task(db, "h_comet")                                                      # groom_m is owed it
    change(client, "h_comet")
    done = administer(client, planned(db), user="groom_n")                   # groom_n has nothing owed here
    assert done.status_code == 200, done.text


def test_reviews_off_is_as_before(client, on, db, monkeypatch):
    task(db, "h_comet")
    change(client, "h_comet")                                                # recorded while on
    monkeypatch.delenv(cir.ENV, raising=False)
    done = administer(client, planned(db))
    assert done.status_code == 200, done.text
    made = client.post(RECORDS, headers=h("groom_m"), json={"data": {**DOSE, "horse_name": "Comet", "status": "administered"}})
    assert made.status_code == 200, made.text


# ---------------- a held queued dose written on review ----------------

def _held_dose(db, *, queued_at, scheduled_time, status="given"):
    """A queued dose held for review, opened by the real writer (core.field_reliability.open_sync_conflict) as the
    medication-log route opens it."""
    from core import field_reliability as fr
    db.medications.insert_one({"id": "med_c", "barn_id": BARN, "horse_id": "h_comet", "name": "Bute", "active": True})

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await fr.open_sync_conflict(
                mongo[db.name], kind="medication_log", barn_id=BARN, horse_id="h_comet", existing={"id": None},
                incoming={"medication_id": "med_c", "scheduled_time": scheduled_time, "status": status, "notes": None},
                client_write_id=f"cw_{uuid.uuid4().hex[:12]}", queued_at=queued_at,
                user={"id": "groom_m", "role": "groom", "barn_id": BARN}, compare_keys=["scheduled_time"])
        finally:
            mongo.close()
    return asyncio.run(go())


@pytest.mark.parametrize("decision,status", [("write_incoming", "given"), ("both_distinct", "given"),
                                             ("write_incoming", "completed")])
def test_writing_a_held_given_dose_meets_the_queued_workers_hold(client, on, db, decision, status):
    task(db, "h_comet")
    change(client, "h_comet")
    conflict = _held_dose(db, queued_at=at(), scheduled_time=at(minutes=-30), status=status)   # queued after the change
    r = client.post(f"/api/sync-conflicts/{conflict['id']}/resolve", headers=h("mgr_m"), json={"decision": decision})
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "instruction_review_required" and detail["horse_ids"] == ["h_comet"]
    assert "the person who recorded" in detail["message"].lower(), detail["message"]   # not the manager's own hold
    assert db.medication_logs.count_documents({}) == 0
    assert db.sync_conflicts.find_one({"id": conflict["id"]})["status"] == "open"
    review(client, "h_comet")
    r = client.post(f"/api/sync-conflicts/{conflict['id']}/resolve", headers=h("mgr_m"), json={"decision": decision})
    assert r.status_code == 200, r.text
    assert db.medication_logs.count_documents({"completed_by": "groom_m"}) == 1


def test_a_dose_queued_before_the_change_is_the_truth_about_then(client, on, db):
    task(db, "h_comet")
    queued = at(minutes=-20)                                                  # on the device, before the change
    change(client, "h_comet")
    conflict = _held_dose(db, queued_at=queued, scheduled_time=at(minutes=-30))
    r = client.post(f"/api/sync-conflicts/{conflict['id']}/resolve", headers=h("mgr_m"),
                    json={"decision": "write_incoming"})
    assert r.status_code == 200, r.text


def test_an_implausible_queue_time_is_not_an_exception(client, on, db):
    task(db, "h_comet")
    change(client, "h_comet")
    conflict = _held_dose(db, queued_at=at(days=-3), scheduled_time=at(minutes=-30))    # long before the dose was due
    r = client.post(f"/api/sync-conflicts/{conflict['id']}/resolve", headers=h("mgr_m"),
                    json={"decision": "write_incoming"})
    assert r.status_code == 409, r.text


def test_keeping_the_existing_dose_or_a_held_dose_not_given_is_never_held(client, on, db):
    task(db, "h_comet")
    change(client, "h_comet")
    keep = _held_dose(db, queued_at=at(minutes=-1), scheduled_time=at(minutes=-30))
    r = client.post(f"/api/sync-conflicts/{keep['id']}/resolve", headers=h("mgr_m"), json={"decision": "keep_existing"})
    assert r.status_code == 200, r.text
    db.medications.delete_many({})
    missed = _held_dose(db, queued_at=at(minutes=-1), scheduled_time=at(minutes=-30), status="missed")
    r = client.post(f"/api/sync-conflicts/{missed['id']}/resolve", headers=h("mgr_m"), json={"decision": "write_incoming"})
    assert r.status_code == 200, r.text


# ---------------- the legacy medication log routes (held now; retired later, the lead 15 Nov 2026) ----------------
# Their logs carry the medication's horse, stamped by the server (test_medication_log_horse_id), so the hold is exact.

def _med(db):
    db.medications.insert_one({"id": "med_l", "barn_id": BARN, "horse_id": "h_comet", "name": "Bute", "dosage": "1g",
                               "frequency": "daily", "status": "active", "created_at": at(days=-2)})


def _log_body(**fields):
    return {"medication_id": "med_l", "scheduled_time": at(minutes=-30), "status": "given", **fields}


def post_log(client, user="groom_m", **fields):
    return client.post("/api/medication-logs", headers=h(user), json=_log_body(**fields))


@pytest.mark.parametrize("status", ["given", "completed"])
def test_recording_a_dose_given_on_the_legacy_route_meets_the_hold(client, on, db, status):
    task(db, "h_comet")
    _med(db)
    change(client, "h_comet")
    held(post_log(client, status=status), ["h_comet"])
    assert db.medication_logs.count_documents({}) == 0
    review(client, "h_comet")
    assert post_log(client, status=status).status_code == 200


@pytest.mark.parametrize("status", ["scheduled", "missed", "skipped"])
def test_a_dose_not_given_on_the_legacy_route_is_never_held(client, on, db, status):
    task(db, "h_comet")
    _med(db)
    change(client, "h_comet")
    r = post_log(client, status=status)
    assert r.status_code == 200, r.text


def test_the_legacy_hold_is_the_recorders_own(client, on, db):
    task(db, "h_comet")
    _med(db)
    change(client, "h_comet")
    assert post_log(client, user="mgr_m").status_code == 200                 # the manager is owed nothing here


def test_a_dose_queued_on_a_device_before_the_change_is_not_held(client, on, db):
    task(db, "h_comet")
    _med(db)
    queued = at(minutes=-20)
    change(client, "h_comet")
    r = post_log(client, client_write_id="cw-before-change-01", queued_at=queued)
    assert r.status_code == 200, r.text
    held(post_log(client, client_write_id="cw-after-change-002", queued_at=at(), scheduled_time=at(minutes=-29)),
         ["h_comet"])                                                         # queued after it: held


def test_a_replay_of_a_dose_stored_before_the_change_is_replayed_not_held(client, on, db):
    task(db, "h_comet")
    _med(db)
    first = post_log(client, client_log_id="client-log-replay-1")
    assert first.status_code == 200, first.text
    change(client, "h_comet")
    again = post_log(client, client_log_id="client-log-replay-1")
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"], again.text


def test_marking_a_scheduled_legacy_log_given_is_held_but_editing_a_given_log_is_not(client, on, db):
    """A legacy log changes status only from scheduled (a terminal one goes nowhere but voided, which is never held),
    so the one way a PATCH records a dose given is scheduled to given or completed."""
    task(db, "h_comet")
    _med(db)
    planned_log = post_log(client, status="scheduled")
    given = post_log(client, scheduled_time=at(minutes=-90))
    assert planned_log.status_code == 200 and given.status_code == 200, (planned_log.text, given.text)
    change(client, "h_comet")
    r = client.patch(f"/api/medication-logs/{planned_log.json()['id']}", headers=h("groom_m"),
                     json={"status": "given", "reason": "Given at the scheduled time"})
    held(r, ["h_comet"])
    assert db.medication_logs.find_one({"id": planned_log.json()["id"]})["status"] == "scheduled"
    noted = client.patch(f"/api/medication-logs/{given.json()['id']}", headers=h("groom_m"),
                         json={"notes": "With feed", "reason": "Add a note"})
    assert noted.status_code == 200, noted.text
    review(client, "h_comet")
    r = client.patch(f"/api/medication-logs/{planned_log.json()['id']}", headers=h("groom_m"),
                     json={"status": "given", "reason": "Given at the scheduled time"})
    assert r.status_code == 200, r.text


# ---------------- the independent review's points (15 Nov 2026) ----------------

def test_renaming_a_record_while_marking_it_administered_still_holds_on_the_old_name(client, on, db):
    task(db, "h_comet")
    change(client, "h_comet")
    held(administer(client, planned(db, name="Comet"), horse_name="Star"), ["h_comet"])   # before and after are read


def test_pointing_a_given_dose_at_a_held_horse_is_held_on_that_horse(client, on, db):
    task(db, "h_comet")
    given = planned(db, name="Star")
    assert administer(client, given).status_code == 200                      # given on Star, nobody owed anything
    change(client, "h_comet")
    r = client.patch(f"{RECORDS}/{given}", headers=h("groom_m"),
                     json={"data": {"horse_name": "Comet"}, "reason": "It was Comet's dose"})
    held(r, ["h_comet"])                                                      # a dose given, now on Comet
    assert stored(db, given)["data"]["horse_name"] == "Star"


def test_a_held_queued_dose_with_an_untidy_status_is_still_a_dose_given(client, on, db):
    task(db, "h_comet")
    change(client, "h_comet")
    conflict = _held_dose(db, queued_at=at(), scheduled_time=at(minutes=-30), status=" Given")
    r = client.post(f"/api/sync-conflicts/{conflict['id']}/resolve", headers=h("mgr_m"), json={"decision": "write_incoming"})
    assert r.status_code == 409, r.text
    assert db.medication_logs.count_documents({}) == 0


def test_a_legacy_log_stored_with_an_untidy_given_status_is_already_given(client, on, db):
    """CodeRabbit on #1509: a held queued dose written on review keeps its status as queued (" Given"). Sending "given"
    again with a note is the same status, so it records no new dose and is not held."""
    task(db, "h_comet")
    _med(db)
    db.medication_logs.insert_one({"id": "ml_untidy", "barn_id": BARN, "horse_id": "h_comet", "medication_id": "med_l",
                                   "status": " Given", "scheduled_time": at(minutes=-30), "completed_by": "groom_m",
                                   "completed_at": at(minutes=-20)})
    change(client, "h_comet")
    r = client.patch("/api/medication-logs/ml_untidy", headers=h("groom_m"),
                     json={"status": "given", "notes": "With feed", "reason": "Add a note"})
    assert r.status_code == 200, r.text


# ---------------- the lead's review of 121ff456 (15 Nov 2026): tests that fail when their code is taken out ----------------

def test_an_archived_horse_is_matched_by_name(db):
    """Records keep their horse's name after it leaves the list, as the fence reads them."""
    from core import health_module_fence as fence
    db.horses.insert_one({"id": "h_gone", "barn_id": BARN, "name": "Rocket", "status": "archived", "archived_at": at(days=-3)})

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await fence.horses_named_by(mongo[db.name], BARN, {"data": {"horse_name": "rocket"}})
        finally:
            mongo.close()
    assert asyncio.run(go()) == {"h_gone"}


def test_a_client_list_of_horse_ids_adds_each(client, on, db):
    task(db, "h_comet")
    change(client, "h_comet")
    held(administer(client, planned(db, name="Star"), horse_ids=["h_star", "h_comet"]), ["h_comet"])


def test_a_quick_add_held_by_the_dose_hold_releases_its_claim(client, on, db):
    task(db, "h_comet")
    change(client, "h_comet")
    headers = {**h("groom_m"), "X-Editor-Request-ID": "dose-hold-quick-add"}
    body = {"data": {**DOSE, "horse_name": "Comet", "status": "administered"}}
    held(client.post(RECORDS, headers=headers, json=body), ["h_comet"])
    review(client, "h_comet")
    retried = client.post(RECORDS, headers=headers, json=body)               # the same attempt, after the review
    assert retried.status_code == 200, retried.text
    assert db.medication_administration_logs.count_documents({}) == 1


@pytest.mark.parametrize("owed_on", ["h_comet", "h_star"], ids=["the_logs_horse", "the_medications_horse"])
def test_a_legacy_patch_holds_on_the_logs_horse_and_the_medications_horse(client, on, db, owed_on):
    """A merge moves the medication to the kept horse; the log keeps the horse it was recorded on. Both count."""
    task(db, owed_on)
    db.medications.insert_one({"id": "med_m", "barn_id": BARN, "horse_id": "h_star", "name": "Bute", "dosage": "1g",
                               "frequency": "daily", "status": "active", "created_at": at(days=-2)})
    db.medication_logs.insert_one({"id": "ml_split", "barn_id": BARN, "horse_id": "h_comet", "medication_id": "med_m",
                                   "status": "scheduled", "scheduled_time": at(minutes=-30), "completed_by": "groom_m",
                                   "completed_at": at(minutes=-40)})
    change(client, owed_on)
    r = client.patch("/api/medication-logs/ml_split", headers=h("groom_m"),
                     json={"status": "given", "reason": "Given at the scheduled time"})
    assert r.status_code == 409 and r.json()["detail"]["horse_ids"] == [owed_on], r.text


@pytest.mark.parametrize("owed_on", ["h_comet", "h_star"], ids=["the_conflicts_horse", "the_medications_horse"])
def test_a_held_queued_dose_holds_on_the_conflicts_horse_and_the_medications_horse(client, on, db, owed_on):
    task(db, owed_on)
    conflict = _held_dose(db, queued_at=at(minutes=1), scheduled_time=at(minutes=-30))   # conflict on Comet
    db.medications.update_one({"id": "med_c"}, {"$set": {"horse_id": "h_star"}})        # merged since: moved to Star
    change(client, owed_on)
    db.sync_conflicts.update_one({"id": conflict["id"]}, {"$set": {"queued_at": at()}})   # queued after the change
    r = client.post(f"/api/sync-conflicts/{conflict['id']}/resolve", headers=h("mgr_m"), json={"decision": "write_incoming"})
    assert r.status_code == 409 and r.json()["detail"]["horse_ids"] == [owed_on], r.text


def test_reviews_off_the_legacy_and_sync_routes_are_as_before(client, on, db, monkeypatch):
    task(db, "h_comet")
    _med(db)
    change(client, "h_comet")                                                # recorded while on
    conflict = _held_dose(db, queued_at=at(), scheduled_time=at(minutes=-30))
    monkeypatch.delenv(cir.ENV, raising=False)
    assert post_log(client).status_code == 200
    r = client.post(f"/api/sync-conflicts/{conflict['id']}/resolve", headers=h("mgr_m"), json={"decision": "write_incoming"})
    assert r.status_code == 200, r.text


# ---------------- CodeRabbit on 321a65bd (15 Nov 2026): the fail-closed fallback ----------------

def test_an_unmatched_name_holds_a_worker_assigned_after_the_urgent_change(client, on, db):
    """No review row of theirs exists yet: they were put on the horse's work after the change. The fallback still
    finds the horse, because it reads the barn's urgent changes, and the hold's own settle gives them their need."""
    change(client, "h_comet")
    task(db, "h_comet")                                                       # assigned after the change
    assert db[cir.REVIEWS].count_documents({"worker_id": "groom_m"}) == 0
    held(administer(client, planned(db, name="Comett")), ["h_comet"])


def test_a_client_id_naming_no_horse_never_skips_the_fallback(client, on, db):
    task(db, "h_comet")
    change(client, "h_comet")
    held(administer(client, planned(db, name="Comett"), horse_id="h_nonexistent"), ["h_comet"])


def test_a_note_on_a_given_dose_whose_name_matches_no_horse_is_not_held(client, on, db):
    task(db, "h_comet")
    given = planned(db, name="Comett")
    assert administer(client, given).status_code == 200                       # given before any change
    change(client, "h_comet")
    noted = client.patch(f"{RECORDS}/{given}", headers=h("groom_m"),
                         json={"data": {"notes": "Given with feed"}, "reason": "Add a note"})
    assert noted.status_code == 200, noted.text                               # it points the dose at no new horse
    moved = client.patch(f"{RECORDS}/{given}", headers=h("groom_m"),
                         json={"data": {"horse_name": "Comet"}, "reason": "It was Comet's dose"})
    held(moved, ["h_comet"])                                                  # renaming it onto a held horse is held


# ---------------- CodeRabbit on 16bac8dc (15 Nov 2026) ----------------

def test_a_plan_stored_under_an_unmatched_name_fails_closed_when_renamed_and_given(client, on, db):
    """The stored name matched no horse, so it could be any horse that holds the worker; renaming the plan to a horse
    that holds nobody while marking it given must not release that."""
    task(db, "h_comet")
    change(client, "h_comet")
    rid = planned(db, name="Comett")
    held(administer(client, rid, horse_name="Star"), ["h_comet"])


def test_a_held_queued_dose_is_written_on_the_horse_the_hold_checked(client, on, db, monkeypatch):
    """The medication is moved to another horse between the hold's read and the write: the dose is written on the
    horse the hold checked, never on one it didn't."""
    task(db, "h_star")                                                         # groom_m owes nothing on Comet
    conflict = _held_dose(db, queued_at=at(), scheduled_time=at(minutes=-30))
    from core import care_instruction_reviews as cirm
    real = cirm.require_reviewed

    async def moved_after_the_check(*a, **k):
        out = await real(*a, **k)
        db.medications.update_one({"id": "med_c"}, {"$set": {"horse_id": "h_star"}})   # moved after the check
        return out
    monkeypatch.setattr(cirm, "require_reviewed", moved_after_the_check)
    change(client, "h_star")
    r = client.post(f"/api/sync-conflicts/{conflict['id']}/resolve", headers=h("mgr_m"), json={"decision": "write_incoming"})
    assert r.status_code == 200, r.text
    written = db.medication_logs.find_one({"id": r.json()["written_id"]})
    assert written["horse_id"] == "h_comet"                                    # the horse the hold checked


def test_a_stored_client_id_naming_no_horse_never_skips_the_stored_names_fallback(client, on, db):
    """CodeRabbit on 24e16b4e: the stored record's own client id can't stand in for a match either."""
    task(db, "h_comet")
    change(client, "h_comet")
    rid = planned(db, name="Comett")
    db.medication_administration_logs.update_one({"id": rid}, {"$set": {"data.horse_id": "h_nonexistent"}})
    held(administer(client, rid, horse_name="Star"), ["h_comet"])


# ---------------- the lead's review of 24e16b4e (15 Nov 2026) ----------------

def test_creating_a_dose_under_an_unmatched_name_with_a_client_id_naming_no_horse_is_held(client, on, db):
    """Fix B on create, where no stored record can rescue it: the client id can't stand in for a match."""
    task(db, "h_comet")
    change(client, "h_comet")
    made = client.post(RECORDS, headers=h("groom_m"), json={"data": {**DOSE, "horse_name": "Comett",
                                                                     "horse_id": "h_nonexistent", "status": "administered"}})
    held(made, ["h_comet"])
    assert db.medication_administration_logs.count_documents({}) == 0


def test_the_fallback_reads_the_barns_urgent_changes_through_an_index_once_per_request(client, on, db, monkeypatch):
    task(db, "h_comet")
    change(client, "h_comet")
    real = cir.urgent_horses_of
    calls = []

    async def counted(*a, **k):
        calls.append(1)
        return await real(*a, **k)
    monkeypatch.setattr(cir, "urgent_horses_of", counted)
    rid = planned(db, name="Comett")                                         # stored and new names both unmatched
    held(administer(client, rid, horse_name="Cometz"), ["h_comet"])
    assert len(calls) == 1                                                   # once, though both names needed it
    keys = [tuple(v["key"]) for v in db[cir.CHANGES].index_information().values()]
    assert (("barn_id", 1), ("urgent", 1), ("horse_id", 1)) in keys
