"""Deleting an account clears the person from the changes they asked for to a horse's records, and the documents they
asked for: identity (core/horse_identity_requests.py), turnout (core/turnout_approvals.py), health records
(core/clinical_correction_requests.py) and horse documents (core/horse_documents.py). A change still waiting is
withdrawn with nobody told. What was asked, and every answer, stays with the horse.

Through the real app and a real MongoDB; the races call the code with the row as it was read before a decision landed.
"""
import asyncio
import json
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

import test_clinical_correction_requests as clin
import test_ff06_r002_identity_requests as ident
import test_turnout_approvals as turn
from core import clinical_correction_requests as ccr
from core import hlc_features
from core import horse_documents as docs
from core import horse_identity_requests as hir
from core import turnout_approvals as ta
from core.auth import create_token
from test_account_deletion_billing import _delete
from test_care_editor_recovery import run_db
from test_horse_documents_a9 import _upload, world  # noqa: F401  (world is a fixture)

NAME = "Deleted User"
THEN = "2026-12-01T00:00:00+00:00"


def _row(db, collection, rid):
    return db[collection].find_one({"id": rid}, {"_id": 0})


def _notices(db):
    return db.notifications.count_documents({})


# ---- the horse's identity --------------------------------------------------------------------------------------------

@pytest.fixture
def identity(isolated_app_database, monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "identity_authority")
    ident._seed(isolated_app_database)
    return isolated_app_database


def test_a_waiting_identity_request_is_withdrawn_and_what_was_asked_and_why_stays(client, identity):
    db = identity
    rid = ident._rid(ident._ask(client, ident._trainer(), {"breed": "Arabian"}))
    before, notices = _row(db, hir.COLLECTION, rid), _notices(db)
    assert before["requester_name"] == ident.TRAINER
    assert _delete(client, ident._trainer()).status_code == 200
    after = _row(db, hir.COLLECTION, rid)
    assert after == {**before, "requester_name": NAME, "status": hir.WITHDRAWN, "decided_at": after["decided_at"],
                     "decided_by_user_id": None, "decision_note": None}
    assert after["decided_at"] and after["reason"] == "The registry paper says so"
    assert _notices(db) == notices
    [event] = db.horse_lifecycle_events.find({"event_type": "horse.identity_request_withdrawn"}, {"_id": 0})
    assert (event["horse_id"], event["barn_id"], event["actor_user_id"], event["payload"]) == (
        "h_comet", ident.BARN, None, {"source": "identity_request", "request_id": rid, "fields": ["breed"]})
    assert client.get(f"{ident.URL}/authority", headers=ident._owner()).json()["requests"] == []
    late = client.post(f"{ident.URL}/requests/{rid}/accept", json={}, headers=ident._owner())
    assert (late.status_code, db.horses.find_one({"id": "h_comet"})["breed"]) == (409, "Morgan")


def test_an_answered_identity_request_loses_only_the_name(client, identity):
    db = identity
    rid = ident._rid(ident._ask(client, ident._trainer(), {"breed": "Arabian"}))
    assert client.post(f"{ident.URL}/requests/{rid}/accept", json={}, headers=ident._owner()).status_code == 200
    before = _row(db, hir.COLLECTION, rid)
    assert _delete(client, ident._trainer()).status_code == 200
    assert _row(db, hir.COLLECTION, rid) == {**before, "requester_name": NAME}
    assert db.horse_lifecycle_events.count_documents({"event_type": "horse.identity_request_withdrawn"}) == 0
    assert db.horses.find_one({"id": "h_comet"})["breed"] == "Arabian"


def test_an_identity_decision_that_lands_first_stands_and_no_withdrawal_is_recorded():
    async def check(db):
        as_read = {"id": "r", "horse_id": "h-1", "barn_id": "barn", "fields": ["breed"], "reason": "Papers",
                   "requester_user_id": "u-1", "requester_name": "Lee Leaver", "status": hir.PENDING,
                   "created_at": THEN}
        declined = {"status": hir.DECLINED, "decided_at": THEN, "decided_by_user_id": "o-1", "decision_note": "No"}
        await db[hir.COLLECTION].insert_one({**as_read, **declined})
        await hir._withdraw_for_deleted(db, as_read)
        assert await db[hir.COLLECTION].find_one({}, {"_id": 0}) == {**as_read, **declined}
        assert await db.horse_lifecycle_events.count_documents({}) == 0
    run_db(check)


# ---- the horse's turnout ---------------------------------------------------------------------------------------------

@pytest.fixture
def turnout(isolated_app_database, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")
    db = isolated_app_database
    db.barns.insert_one({"id": turn.BARN, "name": "Approvals Barn", "status": "active"})
    for uid, role in turn.USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(),
                             "role": role, "barn_id": turn.BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_one({"id": "h_ace", "barn_id": turn.BARN, "name": "Ace", "owner_id": "owner_o",
                          "turnout_group": "geldings"})
    return db


def test_a_waiting_turnout_request_is_withdrawn_and_can_no_longer_be_decided(client, turnout):
    db = turnout
    turn.grant_trainer(client)
    asked = turn.ask(client)
    assert asked.status_code == 200, asked.text
    rid = asked.json()["id"]
    before, notices = _row(db, ta.REQUESTS, rid), _notices(db)
    assert (before["requested_by_name"], before["state"]) == ("Trainer T", ta.PENDING)
    assert _delete(client, turn.h("trainer_t")).status_code == 200
    after = _row(db, ta.REQUESTS, rid)
    assert after == {**before, "requested_by_name": NAME, "state": ta.WITHDRAWN, "decided_at": after["decided_at"],
                     "version": before["version"] + 1}
    assert after["decided_at"] and after["value"] == "night"
    assert _notices(db) == notices
    late = turn.decide(client, before)   # the owner's screen still shows the version they read
    assert late.status_code == 409, late.text
    assert "turnout_schedule" not in db.horses.find_one({"id": "h_ace"})


def test_a_declined_turnout_request_keeps_its_answer_and_loses_the_name(client, turnout):
    db = turnout
    turn.grant_trainer(client)
    asked = turn.ask(client).json()
    declined = turn.decide(client, asked, decision="decline", reason="He is fine on days")
    assert declined.status_code == 200, declined.text
    before = _row(db, ta.REQUESTS, asked["id"])
    assert _delete(client, turn.h("trainer_t")).status_code == 200
    assert _row(db, ta.REQUESTS, asked["id"]) == {**before, "requested_by_name": NAME}
    assert (before["state"], before["reason"]) == (ta.DECLINED, "He is fine on days")


# ---- the horse's health records --------------------------------------------------------------------------------------

@pytest.fixture
def clinical(isolated_app_database, monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    clin._seed(isolated_app_database)
    return isolated_app_database


WHY = "It was a bruise, not a cut"


def test_a_waiting_correction_request_is_withdrawn_without_the_reason_and_the_change_asked_for_stays(client, clinical):
    db = clinical
    injury = clin._injury(client)
    rid = clin._asked(client, injury)
    before, notices = _row(db, ccr.COLLECTION, rid), _notices(db)
    assert (before["requested_by_name"], before["reason"], before["status"]) == ("Owner O", WHY, ccr.PENDING)
    assert _delete(client, clin._as("owner_o")).status_code == 200
    after = _row(db, ccr.COLLECTION, rid)
    assert after == {**before, "requested_by_name": NAME, "reason": None, "status": ccr.WITHDRAWN,
                     "updated_at": after["updated_at"], "withdrawn_at": after["updated_at"]}
    assert after["updated_at"] != before["updated_at"] and after["changes"] == {"title": "Heel bruise"}
    assert _notices(db) == notices
    assert clin._decline(client, "manager", rid).status_code == 409
    late = clin._correct(client, "manager", "injuries", injury, changes={"title": "Heel bruise"}, reason="x",
                         request_id=rid)
    assert (late.status_code, db.injuries.find_one({"id": injury})["title"]) == (409, clin.INJURY_TITLE)
    shown = clin._for_horse(client, "manager")
    assert shown.status_code == 200 and WHY not in shown.text and "Owner O" not in shown.text


def test_an_applied_correction_request_stays_whole(client, clinical):
    db = clinical
    injury = clin._injury(client)
    rid = clin._asked(client, injury)
    applied = clin._correct(client, "manager", "injuries", injury, changes={"title": "Heel bruise"},
                            reason="The owner is right", request_id=rid)
    assert applied.status_code == 200, applied.text
    before, entry = _row(db, ccr.COLLECTION, rid), db.injuries.find_one({"id": injury})
    assert (before["status"], before["requested_by_name"], before["reason"]) == (ccr.APPLIED, "Owner O", WHY)
    assert _delete(client, clin._as("owner_o")).status_code == 200
    assert (_row(db, ccr.COLLECTION, rid), db.injuries.find_one({"id": injury})) == (before, entry)


def test_a_declined_or_unresolved_correction_request_loses_the_name_and_reason_and_keeps_its_answer(client, clinical):
    db = clinical
    declined = clin._asked(client, clin._injury(client))
    assert clin._decline(client, "manager", declined).status_code == 200
    made = clin._ask(client, collection="vet_records", record_id=clin._vet(client), kind="finding", reason=WHY)
    assert made.status_code == 201, made.text
    finding = made.json()["request"]["id"]
    before = {rid: _row(db, ccr.COLLECTION, rid) for rid in (declined, finding)}
    assert [row["status"] for row in before.values()] == [ccr.DECLINED, ccr.UNRESOLVED]
    assert _delete(client, clin._as("owner_o")).status_code == 200
    for rid, row in before.items():
        assert _row(db, ccr.COLLECTION, rid) == {**row, "requested_by_name": NAME, "reason": None}
    assert "The photo shows the cut was there" in json.dumps(_row(db, ccr.COLLECTION, declined), default=str)


# ---- documents the barn asked for ------------------------------------------------------------------------------------

def _manager(db, bid):
    """The barn's other manager, by a name nobody else has."""
    db.users.insert_one({"id": "doc_manager", "email": "doc_manager@example.test", "full_name": "Mo Manager",
                         "role": "barn_manager", "barn_id": bid, "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    return {"Authorization": f"Bearer {create_token('doc_manager', 'barn_manager', bid)}", "X-Active-Barn": bid}


def _asks(client, world, headers, **body):  # noqa: F811
    asked = client.post(f"/api/horses/{world['hid']}/document-requests", headers=headers,
                        json={"kind": "cvi", "note": "Needed for the show", **body})
    assert asked.status_code == 201, asked.text
    return asked.json()["id"]


def _holding_the_name(db):
    return [name for name in (docs.COLLECTION, docs.REQUESTS_COLLECTION)
            if "Mo Manager" in json.dumps(list(db[name].find({})), default=str)]


def test_an_open_document_request_stays_open_with_its_note_and_can_still_be_answered(client, world):  # noqa: F811
    db, mo = world["db"], _manager(world["db"], world["bid"])
    rid = _asks(client, world, mo)
    before = _row(db, docs.REQUESTS_COLLECTION, rid)
    assert before["requested_by_name"] == "Mo Manager"
    assert _delete(client, mo).status_code == 200
    assert _row(db, docs.REQUESTS_COLLECTION, rid) == {**before, "requested_by_name": NAME}
    assert _upload(client, world["owner"], world["hid"], kind="cvi")["request_id"] == rid
    assert _row(db, docs.REQUESTS_COLLECTION, rid)["status"] == "fulfilled"


def _declined_in_the_editor(client, world, upload):  # noqa: F811
    """The barn declines the document that answered a request, on the page. That opens the request again, and the
    document keeps a copy of it as it was (core/document_editor_effects.py)."""
    done = client.post("/api/editor-commands/document_editor_reason/decline", headers=world["mgr"], json={
        "request_id": f"decline-{upload['id']}", "base_version": "new",
        "context": {"subject_id": world["hid"], "source_version": "everyday-editor:v1"},
        "data": {"document_id": upload["id"], "reason": "Illegible scan"}})
    assert done.status_code == 200, done.text
    stored = world["db"][docs.COLLECTION].find_one({"id": upload["id"]})
    [(key, plan)] = stored["document_editor_effects"].items()
    [step] = plan["steps"]
    return f"document_editor_effects.{key}", step


def _as_copied_before(db, upload, path, name):
    """The copy as it was made until December 2026, with the name of whoever asked."""
    db[docs.COLLECTION].update_one({"id": upload["id"]}, {"$set": {f"{path}.steps.0.before.requested_by_name": name}})
    return db[docs.COLLECTION].find_one({"id": upload["id"]})


def _run(db, work):
    """``work`` on the same database, the way the app calls it."""
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await work(mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(go())


def test_a_document_declined_on_the_page_keeps_a_copy_of_the_request_without_the_name(client, world):  # noqa: F811
    db, mo = world["db"], _manager(world["db"], world["bid"])
    rid = _asks(client, world, mo)
    upload = _upload(client, world["owner"], world["hid"], kind="cvi")
    _path, step = _declined_in_the_editor(client, world, upload)
    assert (step["before"]["id"], step["before"]["requested_by_user_id"]) == (rid, "doc_manager")
    assert "requested_by_name" not in step["before"]
    request = _row(db, docs.REQUESTS_COLLECTION, rid)
    assert (request["status"], request["requested_by_name"]) == ("open", "Mo Manager")
    assert _holding_the_name(db) == [docs.REQUESTS_COLLECTION]


def test_a_document_that_kept_a_copy_of_the_request_loses_the_name_in_it_and_nothing_else(
        client, world):  # noqa: F811
    db, hid, mo = world["db"], world["hid"], _manager(world["db"], world["bid"])
    rid = _asks(client, world, mo)
    upload = _upload(client, world["owner"], hid, kind="cvi")
    path, _step = _declined_in_the_editor(client, world, upload)
    before = _as_copied_before(db, upload, path, "Mo Manager")
    assert _holding_the_name(db) == [docs.COLLECTION, docs.REQUESTS_COLLECTION]
    assert _delete(client, mo).status_code == 200
    assert _holding_the_name(db) == []
    after = db[docs.COLLECTION].find_one({"id": upload["id"]})
    renamed = json.dumps(before, default=str, sort_keys=True).replace("Mo Manager", NAME)
    assert json.dumps(after, default=str, sort_keys=True) == renamed
    request = _row(db, docs.REQUESTS_COLLECTION, rid)
    assert (request["status"], request["requested_by_name"]) == ("open", NAME)
    assert _upload(client, world["owner"], hid, kind="cvi")["request_id"] == rid   # and it can be answered again


def test_another_managers_request_about_the_same_horse_keeps_their_name_and_every_copy(client, world):  # noqa: F811
    db, hid, mo = world["db"], world["hid"], _manager(world["db"], world["bid"])
    theirs = _asks(client, world, world["mgr"])
    name = _row(db, docs.REQUESTS_COLLECTION, theirs)["requested_by_name"]
    upload = _upload(client, world["owner"], hid, kind="cvi")
    path, _step = _declined_in_the_editor(client, world, upload)
    _as_copied_before(db, upload, path, name)
    _asks(client, world, mo, kind="vaccination_certificate")
    before = (list(db[docs.COLLECTION].find({})), _row(db, docs.REQUESTS_COLLECTION, theirs))
    assert name and name in json.dumps(before[0], default=str)
    assert _delete(client, mo).status_code == 200
    assert (list(db[docs.COLLECTION].find({})), _row(db, docs.REQUESTS_COLLECTION, theirs)) == before


@pytest.mark.parametrize("copied_name", [False, True], ids=["copied-without-the-name", "copied-with-it"])
def test_a_decline_that_was_not_finished_when_the_name_went_still_opens_the_request_again(
        client, world, monkeypatch, copied_name):  # noqa: F811
    """A step changes the request only while it is as it was copied. The name is no part of that."""
    from core import document_editor_effects as effects
    db, mo = world["db"], _manager(world["db"], world["bid"])
    rid = _asks(client, world, mo)
    upload = _upload(client, world["owner"], world["hid"], kind="cvi")
    real = effects.repair

    async def stopped(_db, _collection, row, key):   # the decline is saved, and none of its steps has run
        return row["document_editor_effects"][key]["result"]
    monkeypatch.setattr(effects, "repair", stopped)
    path, _step = _declined_in_the_editor(client, world, upload)
    monkeypatch.setattr(effects, "repair", real)
    if copied_name:
        _as_copied_before(db, upload, path, "Mo Manager")
    assert _row(db, docs.REQUESTS_COLLECTION, rid)["status"] == "fulfilled"
    assert _delete(client, mo).status_code == 200
    assert _holding_the_name(db) == []

    async def finish(store):
        row = await store[docs.COLLECTION].find_one({"id": upload["id"]})
        return await real(store, docs.COLLECTION, row, path.rsplit(".", 1)[1])
    assert _run(db, finish) == {"id": upload["id"], "status": "declined"}
    request = _row(db, docs.REQUESTS_COLLECTION, rid)
    assert (request["status"], request["requested_by_name"]) == ("open", NAME)


def test_if_a_copy_cannot_be_cleared_the_request_still_names_them_so_the_next_try_finds_it(
        client, world, monkeypatch):  # noqa: F811
    """The request is how the copies are found, so it is cleared last."""
    db, mo = world["db"], _manager(world["db"], world["bid"])
    _asks(client, world, mo)
    upload = _upload(client, world["owner"], world["hid"], kind="cvi")
    path, _step = _declined_in_the_editor(client, world, upload)
    _as_copied_before(db, upload, path, "Mo Manager")

    class _NoWrites:
        def __init__(self, real):
            self.real = real

        def __getattr__(self, name):
            return getattr(self.real, name)

        async def update_one(self, *args, **kwargs):
            raise RuntimeError("synthetic database failure")

    def forget():
        _run(db, lambda store: docs.forget_person(store, "doc_manager"))
    real = docs._coll
    monkeypatch.setattr(docs, "_coll", lambda handle: _NoWrites(real(handle)))
    with pytest.raises(RuntimeError, match="synthetic"):
        forget()
    assert _holding_the_name(db) == [docs.COLLECTION, docs.REQUESTS_COLLECTION]
    monkeypatch.setattr(docs, "_coll", real)
    forget()
    assert _holding_the_name(db) == []
