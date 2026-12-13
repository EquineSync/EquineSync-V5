"""#1780, the third family (the acting lead's decision of 7 Dec on #1780): delegated authority reaches no further than
the delegator's own, for health writes.

With ``IDENTITY_FEATURES=delegated_reach``, creating, changing or archiving a record in one of the six health feature
modules needs ``health:write`` for every horse each version of the record may be about. These records name their horse
in free text, so the horses are read as the fence reads them for someone the owner removed from a horse
(``health_module_fence``): a server-written horse_id decides, with any horse_ids beside it; otherwise every horse in the
barn that answers to the name, with any horse_ids the record holds;
a name that answers to no horse here (or no name, or one that isn't text) could be any horse, so every horse, here or in
another barn, that someone who delegates health:write here was removed from, as a delegator's own fence closes such a
name to them for a removal anywhere; a renamed record, the new name's horses too; and any horse a client named by id. The actor holds it for a
horse by their own role, or by a live delegation whose delegator holds it for that horse now
(``core.delegation.holds_for_horse``, the first family's check). So a delegate writes no record their delegator's own
fence would keep from them.

Horse documents need nothing new: ``health:read`` can't be delegated, and every document write about a horse first
resolves it for a reader who holds health:read, so health:write held only by delegation never reaches one. Those are
pinned here. The expiring-documents sweep names no horse and is unchanged, like the missed-care sweep.

Real app and MongoDB, with synthetic people, horses and records."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_health_reach"
BARN2 = "barn_health_reach_2"   # another barn, where a horse may be now
USERS = {"owner_f": "horse_owner", "mgr_removed": "barn_manager", "mgr_other": "barn_manager",
         "tr_demoted": "trainer", "groom_direct": "groom", "groom_removed": "groom", "bo_d": "barn_owner"}
REFUSED = "Insufficient permissions"   # core.permissions.require's refusal for health:write, word for word
MODULES = {
    "health-reminders": ("health_reminders", {"reminder_type": "vaccine", "due_date": "2026-12-01", "status": "due"}),
    "health-documents": ("health_documents", {"document_type": "coggins", "expires_at": "2026-12-01"}),
    "farrier-history": ("farrier_history", {"farrier_name": "Pat", "scheduled_at": "2026-12-01"}),
    "medication-logs": ("medication_administration_logs", {"medication_name": "Bute", "dosage": "1g"}),
    "injury-tracking": ("injury_lameness_cases", {"case_title": "Left fore", "status": "open"}),
    "weight-trends": ("weight_condition_entries", {"recorded_at": "2026-11-01", "weight_lbs": 1100}),
}
MODULE_KEYS = sorted(MODULES)


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


def _iso():
    return datetime.now(timezone.utc).isoformat()


@pytest.fixture
def db(isolated_app_database):
    """Comet is the horse mgr_removed and groom_removed were removed from. Two horses answer to Star."""
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": BARN, "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_fenced", "barn_id": BARN, "name": "Comet", "status": "active", "owner_user_id": "owner_f",
         "removed_custodian_user_ids": ["mgr_removed", "groom_removed"]},
        {"id": "h_open", "barn_id": BARN, "name": "Dasher", "status": "active", "owner_user_id": "owner_f"},
        {"id": "h_star_a", "barn_id": BARN, "name": "Star", "status": "active", "owner_user_id": "owner_f"},
        {"id": "h_star_b", "barn_id": BARN, "name": "star ", "status": "active", "owner_user_id": "owner_f"}])
    for key, (collection, extra) in MODULES.items():
        for tag, name in (("comet", "Comet"), ("dasher", "Dasher"), ("nobody", "Nobody Known")):
            add_record(db, collection, f"{key}-{tag}", name, extra)
    return db


def add_record(db, collection, record_id, horse_name, extra, **fields):
    db[collection].insert_one({"id": record_id, "barn_id": BARN, "data": {"horse_name": horse_name, **extra},
                               "created_at": _iso(), "updated_at": _iso(), "created_by": "someone",
                               "updated_by": "someone", **fields})


@pytest.fixture
def reach(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "delegated_reach")


def delegate(db, frm, to, caps=("health:write",), *, did=None):
    """A live delegation as core/delegation.grant stores it."""
    now = datetime.now(timezone.utc)
    db.delegations.insert_one({
        "id": did or f"dlg_{frm}_{to}", "barn_id": BARN, "status": "active", "from_user_id": frm,
        "from_role": USERS.get(frm), "to_user_id": to, "to_role": USERS.get(to), "capabilities": list(caps),
        "reason": "Away at a show", "starts_at": (now - timedelta(hours=1)).isoformat(),
        "ends_at": (now + timedelta(hours=24)).isoformat(), "created_at": now.isoformat()})


def create(client, key, uid, horse_name, *, headers=None, **data):
    return client.post(f"/api/feature-modules/{key}/records", headers={**h(uid), **(headers or {})},
                       json={"data": {"horse_name": horse_name, **MODULES[key][1], **data}})


def edit(client, key, record_id, uid, **data):
    return client.patch(f"/api/feature-modules/{key}/records/{record_id}", headers=h(uid), json={"data": data})


def archive(client, key, record_id, uid):
    return client.delete(f"/api/feature-modules/{key}/records/{record_id}", headers=h(uid))


def refused(response):
    return response.status_code == 403 and response.json()["detail"] == REFUSED


def records_named(db, key, name):
    return db[MODULES[key][0]].count_documents({"data.horse_name": name})


def row(db, key, record_id):
    return db[MODULES[key][0]].find_one({"id": record_id}, {"_id": 0})


# ---------------- the six modules' writes ----------------

@pytest.mark.parametrize("key", MODULE_KEYS)
def test_a_delegate_of_a_removed_manager_creates_no_record_for_that_horse_but_still_for_others(client, db, reach, key):
    delegate(db, "mgr_removed", "bo_d")
    before = records_named(db, key, "Comet")
    response = create(client, key, "bo_d", "Comet")
    assert refused(response), response.text
    assert records_named(db, key, "Comet") == before
    created = create(client, key, "bo_d", "Dasher")   # the manager still reaches this horse
    assert created.status_code == 200, created.text


@pytest.mark.parametrize("key", MODULE_KEYS)
def test_a_delegate_of_a_removed_manager_changes_and_archives_no_record_for_that_horse(client, db, reach, key):
    delegate(db, "mgr_removed", "bo_d")
    before = row(db, key, f"{key}-comet")
    for response in (edit(client, key, f"{key}-comet", "bo_d", notes="changed"),
                     archive(client, key, f"{key}-comet", "bo_d")):
        assert refused(response), response.text
    assert row(db, key, f"{key}-comet") == before
    assert edit(client, key, f"{key}-dasher", "bo_d", notes="changed").status_code == 200
    assert archive(client, key, f"{key}-dasher", "bo_d").status_code == 200


def test_a_record_is_moved_neither_onto_nor_off_a_horse_the_delegator_does_not_reach(client, db, reach):
    delegate(db, "mgr_removed", "bo_d")
    onto = edit(client, "farrier-history", "farrier-history-dasher", "bo_d", horse_name="Comet")
    off = edit(client, "farrier-history", "farrier-history-comet", "bo_d", horse_name="Dasher")
    assert refused(onto) and refused(off), (onto.text, off.text)
    assert row(db, "farrier-history", "farrier-history-dasher")["data"]["horse_name"] == "Dasher"
    assert row(db, "farrier-history", "farrier-history-comet")["data"]["horse_name"] == "Comet"


def test_a_name_two_horses_answer_to_needs_the_reach_for_both(client, db, reach):
    db.horses.update_one({"id": "h_star_a"}, {"$set": {"removed_custodian_user_ids": ["mgr_removed"]}})
    delegate(db, "mgr_removed", "bo_d")
    for name in ("Star", "  STAR "):   # read as the fence reads a name
        response = create(client, "health-reminders", "bo_d", name)
        assert refused(response), response.text
    assert db.health_reminders.count_documents({"data.horse_name": {"$in": ["Star", "  STAR "]}}) == 0


def test_a_different_delegator_may_reach_each_horse_a_name_answers_to(client, db, reach):
    db.horses.update_one({"id": "h_star_a"}, {"$set": {"removed_custodian_user_ids": ["mgr_removed"]}})
    db.horses.update_one({"id": "h_star_b"}, {"$set": {"removed_custodian_user_ids": ["mgr_other"]}})
    delegate(db, "mgr_removed", "bo_d")
    delegate(db, "mgr_other", "bo_d")
    response = create(client, "health-reminders", "bo_d", "Star")
    assert response.status_code == 200, response.text


def test_a_horse_a_client_names_by_id_must_be_reached_too(client, db, reach):
    delegate(db, "mgr_removed", "bo_d")
    response = create(client, "weight-trends", "bo_d", "Dasher", horse_id="h_fenced")
    assert refused(response), response.text
    assert records_named(db, "weight-trends", "Dasher") == 1   # only the one already on file


def test_another_current_delegator_who_reaches_the_horse_still_authorizes(client, db, reach):
    delegate(db, "mgr_removed", "bo_d")
    delegate(db, "mgr_other", "bo_d")
    assert create(client, "injury-tracking", "bo_d", "Comet").status_code == 200
    assert edit(client, "injury-tracking", "injury-tracking-comet", "bo_d", notes="changed").status_code == 200


def test_the_actors_own_role_is_not_fenced_by_a_removed_delegator(client, db, reach):
    delegate(db, "mgr_removed", "groom_direct")
    assert create(client, "medication-logs", "groom_direct", "Comet").status_code == 200
    assert archive(client, "medication-logs", "medication-logs-comet", "groom_direct").status_code == 200


def test_the_actors_own_removal_stays_the_fences_404(client, db, reach):
    delegate(db, "mgr_other", "groom_removed")
    response = create(client, "health-reminders", "groom_removed", "Comet")
    assert response.status_code == 404 and response.json()["detail"] == "Horse not found", response.text
    assert edit(client, "health-reminders", "health-reminders-comet", "groom_removed", notes="x").status_code == 404


def test_a_delegates_own_removal_stays_the_fences_404(client, db, reach):
    # The fence answers first, so a delegate removed from the horse learns no more than "Horse not found".
    db.horses.update_one({"id": "h_fenced"}, {"$push": {"removed_custodian_user_ids": "bo_d"}})
    delegate(db, "mgr_removed", "bo_d")   # nor does the delegator reach it
    for response in (create(client, "health-reminders", "bo_d", "Comet"),
                     edit(client, "health-reminders", "health-reminders-dasher", "bo_d", horse_name="Comet")):
        assert response.status_code == 404 and response.json()["detail"] == "Horse not found", response.text
    assert row(db, "health-reminders", "health-reminders-dasher")["data"]["horse_name"] == "Dasher"


def test_renaming_onto_a_horse_the_actor_was_removed_from_stays_the_fences_404(client, db, reach):
    delegate(db, "mgr_other", "groom_removed")   # the delegator reaches Comet; the actor was removed from it
    response = edit(client, "health-reminders", "health-reminders-dasher", "groom_removed", horse_name="Comet")
    assert response.status_code == 404 and response.json()["detail"] == "Horse not found", response.text
    assert row(db, "health-reminders", "health-reminders-dasher")["data"]["horse_name"] == "Dasher"


def test_a_delegator_demoted_to_a_role_without_it_passes_on_nothing_while_it_lasts(client, db, reach):
    delegate(db, "tr_demoted", "bo_d")
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "barn_owner"}})   # no health:write there
    for response in (create(client, "farrier-history", "bo_d", "Dasher"),
                     edit(client, "farrier-history", "farrier-history-dasher", "bo_d", notes="changed"),
                     archive(client, "farrier-history", "farrier-history-dasher", "bo_d")):
        assert refused(response), response.text
    grant = db.delegations.find_one({"id": "dlg_tr_demoted_bo_d"}, {"_id": 0})
    assert grant["status"] == "active" and grant["capabilities"] == ["health:write"]   # the grant itself is untouched
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "trainer"}})
    assert create(client, "farrier-history", "bo_d", "Dasher").status_code == 200


def test_a_record_naming_no_known_horse_is_closed_as_the_delegators_own_fence_closes_it(client, db, reach):
    # The fence keeps a name that answers to no horse from anyone removed from a horse here: it could be that horse.
    assert create(client, "health-reminders", "mgr_removed", "Nobody Known").status_code == 404
    delegate(db, "mgr_removed", "bo_d")
    for response in (create(client, "health-reminders", "bo_d", "Nobody Known"),
                     edit(client, "health-reminders", "health-reminders-nobody", "bo_d", notes="changed"),
                     archive(client, "health-reminders", "health-reminders-nobody", "bo_d")):
        assert refused(response), response.text
    assert row(db, "health-reminders", "health-reminders-nobody").get("archived_at") is None
    # A delegator removed from no horse reaches it, as their own fence does.
    delegate(db, "mgr_other", "bo_d")
    assert create(client, "health-reminders", "bo_d", "Nobody Known").status_code == 200


def test_a_record_naming_no_known_horse_still_needs_a_source_that_holds_it_now(client, db, reach):
    delegate(db, "tr_demoted", "bo_d")
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "barn_owner"}})   # demoted: passes on nothing
    db.horses.update_many({}, {"$set": {"removed_custodian_user_ids": []}})   # and nobody is removed from any horse
    for response in (create(client, "health-reminders", "bo_d", "Nobody Known"),
                     archive(client, "health-reminders", "health-reminders-nobody", "bo_d")):
        assert refused(response), response.text
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "trainer"}})
    assert create(client, "health-reminders", "bo_d", "Nobody Known").status_code == 200


def test_a_record_whose_horse_was_renamed_stays_that_horses_record(client, db, reach):
    db.horses.update_one({"id": "h_fenced"}, {"$set": {"name": "Comet II"}})   # its records still say Comet
    delegate(db, "mgr_removed", "bo_d")
    assert edit(client, "weight-trends", "weight-trends-comet", "mgr_removed", notes="x").status_code == 404
    for response in (edit(client, "weight-trends", "weight-trends-comet", "bo_d", notes="changed"),
                     archive(client, "weight-trends", "weight-trends-comet", "bo_d")):
        assert refused(response), response.text


def test_a_name_that_is_not_text_is_closed_too(client, db, reach):
    delegate(db, "mgr_removed", "bo_d")
    response = client.post("/api/feature-modules/injury-tracking/records", headers=h("bo_d"),
                           json={"data": {"horse_name": ["Comet"], "case_title": "Left fore", "status": "open"}})
    assert refused(response), response.text
    assert db.injury_lameness_cases.count_documents({"data.horse_name": ["Comet"]}) == 0


def test_a_record_with_a_server_written_horse_is_that_horses(client, db, reach):
    # A task's farrier visit is written with its horse's id, which decides the record's horse as the fence reads it.
    add_record(db, "farrier_history", "visit-comet", "Dasher", {"farrier_name": "Pat"}, horse_id="h_fenced")
    add_record(db, "farrier_history", "visit-dasher", "Dasher", {"farrier_name": "Pat"}, horse_id="h_open")
    add_record(db, "farrier_history", "visit-none", None, {"farrier_name": "Pat"}, horse_id=None)
    # A visit to several horses, stored as the task engine stores it (task_engine._build_farrier_record): its first
    # horse in horse_id, every horse in horse_ids. horse_id alone would say Dasher; horse_ids names Comet too.
    add_record(db, "farrier_history", "visit-both", "Dasher", {"farrier_name": "Pat"}, horse_id="h_open",
               horse_ids=["h_open", "h_fenced"])
    delegate(db, "mgr_removed", "bo_d")
    for response in (edit(client, "farrier-history", "visit-comet", "bo_d", notes="changed"),
                     archive(client, "farrier-history", "visit-comet", "bo_d"),
                     archive(client, "farrier-history", "visit-both", "bo_d"),   # a visit to several horses
                     archive(client, "farrier-history", "visit-none", "bo_d")):   # no horse at all: could be any
        assert refused(response), response.text
    # Renamed onto a horse the delegator doesn't reach, or onto a name that is no horse's: the new name counts too.
    for name in ("Comet", "Nobody Known"):
        response = edit(client, "farrier-history", "visit-dasher", "bo_d", horse_name=name)
        assert refused(response), response.text
    assert edit(client, "farrier-history", "visit-dasher", "bo_d", notes="changed").status_code == 200


def test_an_archived_horses_records_stay_its_own(client, db, reach):
    db.horses.insert_one({"id": "h_old", "barn_id": BARN, "name": "Old Timer", "status": "archived",
                          "owner_user_id": "owner_f", "removed_custodian_user_ids": ["mgr_other"]})
    add_record(db, "health_reminders", "reminder-old", "Old Timer", {"reminder_type": "vaccine", "due_date": "2026-12-01"})
    delegate(db, "mgr_other", "bo_d")   # removed from the archived horse only
    for response in (create(client, "health-reminders", "bo_d", "Old Timer"),
                     archive(client, "health-reminders", "reminder-old", "bo_d")):
        assert refused(response), response.text


def test_an_archived_horses_name_still_answers_to_it_and_opens_where_the_delegator_reaches_it(client, db, reach):
    # Read only by its name, an archived horse's record would answer to no horse here, and so could be Comet, which
    # mgr_removed was removed from. The fence reads archived horses too, so the manager's own fence opens it.
    db.horses.insert_one({"id": "h_old", "barn_id": BARN, "name": "Old Timer", "status": "archived",
                          "owner_user_id": "owner_f"})
    add_record(db, "health_reminders", "reminder-old", "Old Timer", {"reminder_type": "vaccine", "due_date": "2026-12-01"})
    assert create(client, "health-reminders", "mgr_removed", "Old Timer").status_code == 200   # their own fence: open
    delegate(db, "mgr_removed", "bo_d")
    assert create(client, "health-reminders", "bo_d", "Old Timer").status_code == 200
    assert archive(client, "health-reminders", "reminder-old", "bo_d").status_code == 200

def test_a_barn_name_is_that_horses_name(client, db, reach):
    db.horses.update_one({"id": "h_open"}, {"$set": {"barn_name": "Prancer"}})
    delegate(db, "mgr_removed", "bo_d")   # removed from Comet, not from Dasher, who goes by Prancer in the barn
    assert create(client, "health-reminders", "mgr_removed", "Prancer").status_code == 200   # their own fence: open
    assert create(client, "health-reminders", "bo_d", "Prancer").status_code == 200


def test_a_horse_a_client_named_by_id_counts_before_and_after_a_change(client, db, reach):
    add_record(db, "health_reminders", "reminder-tagged", "Dasher",
               {"reminder_type": "vaccine", "due_date": "2026-12-01", "horse_id": "h_fenced"})
    delegate(db, "mgr_removed", "bo_d")
    for response in (edit(client, "health-reminders", "health-reminders-dasher", "bo_d", horse_ids=["h_fenced"]),
                     edit(client, "health-reminders", "reminder-tagged", "bo_d", notes="changed"),
                     archive(client, "health-reminders", "reminder-tagged", "bo_d")):
        assert refused(response), response.text


def test_the_reach_refusal_comes_before_the_correction_rules(client, db, reach, monkeypatch):
    monkeypatch.setenv("HLC_FEATURES", "clinical_corrections")
    add_record(db, "medication_administration_logs", "dose-comet", "Comet",
               {"medication_name": "Bute", "dosage": "1g", "status": "administered", "administered_at": _iso()},
               recorded_by="someone", recorded_at=(datetime.now(timezone.utc) - timedelta(days=3)).isoformat())
    delegate(db, "mgr_removed", "bo_d")
    for response in (edit(client, "injury-tracking", "injury-tracking-comet", "bo_d", notes="changed"),
                     archive(client, "injury-tracking", "injury-tracking-comet", "bo_d"),
                     edit(client, "medication-logs", "dose-comet", "bo_d", dosage="2g")):
        assert refused(response), response.text


def test_the_reach_refusal_comes_before_the_correction_rules_for_a_delegate_outside_the_staff(
        client, db, reach, monkeypatch):
    # The correction rules lets barn management through, so only someone outside the barn's staff shows which comes
    # first: the reach refusal, never "not yours".
    monkeypatch.setenv("HLC_FEATURES", "clinical_corrections")
    delegate(db, "mgr_removed", "owner_f")
    for response in (archive(client, "injury-tracking", "injury-tracking-comet", "owner_f"),
                     edit(client, "injury-tracking", "injury-tracking-comet", "owner_f", notes="changed")):
        assert refused(response), response.text
    assert row(db, "injury-tracking", "injury-tracking-comet").get("archived_at") is None
    # Where the delegator does reach the horse, the delegation gets past the reach, and the correction rules answer.
    from core.clinical_corrections import NOT_YOURS
    response = archive(client, "injury-tracking", "injury-tracking-dasher", "owner_f")
    assert response.status_code == 403 and response.json()["detail"] == NOT_YOURS, response.text


def test_the_reach_refusal_comes_before_the_dose_hold(client, db, reach, monkeypatch):
    from fastapi import HTTPException
    import routes.backlog as backlog

    async def held(*args, **kwargs):
        raise HTTPException(409, {"code": "instruction_review_required"})
    monkeypatch.setattr(backlog, "_meet_the_dose_hold", held)
    delegate(db, "mgr_removed", "bo_d")
    for response in (create(client, "medication-logs", "bo_d", "Comet", status="administered", administered_at=_iso()),
                     edit(client, "medication-logs", "medication-logs-comet", "bo_d", status="administered",
                          administered_at=_iso())):
        assert refused(response), response.text


def test_the_other_feature_modules_are_unchanged(client, db, reach):
    # A facility owner writes the barn's operational modules by role, and holds no health:write.
    response = client.post("/api/feature-modules/supply-inventory/records", headers=h("bo_d"),
                           json={"data": {"name": "Shavings", "category": "bedding", "quantity": 40}})
    assert response.status_code == 200, response.text
    record_id = response.json()["id"]
    changed = client.patch(f"/api/feature-modules/supply-inventory/records/{record_id}", headers=h("bo_d"),
                           json={"data": {"quantity": 38}})
    assert changed.status_code == 200, changed.text
    assert client.delete(f"/api/feature-modules/supply-inventory/records/{record_id}", headers=h("bo_d")).status_code == 200



# ---------------- a name that answers to no horse here, wherever the horse is now (the lead's review of #1895) -------

def away(db, horse_id, name, removed):
    """A horse in another barn, with the people its owner removed from it."""
    db.barns.update_one({"id": BARN2}, {"$setOnInsert": {"id": BARN2, "name": BARN2, "status": "active",
                                                         "timezone": "UTC"}}, upsert=True)
    db.horses.insert_one({"id": horse_id, "barn_id": BARN2, "name": name, "status": "active",
                          "owner_user_id": "owner_f", "removed_custodian_user_ids": list(removed)})


def _unanswering_elsewhere(monkeypatch):
    from core import health_module_fence

    async def unanswering(*args, **kwargs):
        raise RuntimeError("the store cannot answer")
    monkeypatch.setattr(health_module_fence, "_removed_from_by_grantors", unanswering, raising=False)


@pytest.mark.parametrize("key", MODULE_KEYS)
def test_a_removed_horse_that_moved_barns_leaves_its_name_only_records_closed_to_the_delegate(client, db, reach, key):
    # Comet, which mgr_removed was removed from, moves to another barn. Its records here keep only its name, and no
    # horse here answers to it now. The manager's own fence keeps a name that answers to no horse from the manager (it
    # could be Comet), wherever Comet is, so it keeps it from the manager's delegate too.
    db.horses.update_one({"id": "h_fenced"}, {"$set": {"barn_id": BARN2}})
    assert create(client, key, "mgr_removed", "Comet").status_code == 404
    assert edit(client, key, f"{key}-comet", "mgr_removed", notes="x").status_code == 404
    delegate(db, "mgr_removed", "bo_d")
    before = row(db, key, f"{key}-comet")
    for response in (create(client, key, "bo_d", "Comet"),
                     edit(client, key, f"{key}-comet", "bo_d", notes="changed"),
                     archive(client, key, f"{key}-comet", "bo_d")):
        assert refused(response), response.text
    assert row(db, key, f"{key}-comet") == before
    assert records_named(db, key, "Comet") == 1
    # A horse here the manager still reaches is unaffected.
    assert create(client, key, "bo_d", "Dasher").status_code == 200


@pytest.mark.parametrize("key", MODULE_KEYS)
def test_a_delegator_removed_from_a_horse_in_a_second_barn_passes_on_no_name_that_answers_to_no_horse_here(
        client, db, reach, key):
    away(db, "h_away", "Vixen", ["mgr_other"])
    for name in ("Nobody Known", "Vixen"):   # neither answers to a horse here
        assert create(client, key, "mgr_other", name).status_code == 404   # the manager's own fence
    delegate(db, "mgr_other", "bo_d")
    before = row(db, key, f"{key}-nobody")
    for response in (create(client, key, "bo_d", "Nobody Known"),
                     create(client, key, "bo_d", "Vixen"),
                     edit(client, key, f"{key}-nobody", "bo_d", notes="changed"),
                     archive(client, key, f"{key}-nobody", "bo_d"),
                     edit(client, key, f"{key}-dasher", "bo_d", horse_name="Nobody Known")):   # renamed onto one
        assert refused(response), response.text
    assert row(db, key, f"{key}-nobody") == before
    assert row(db, key, f"{key}-dasher")["data"]["horse_name"] == "Dasher"
    # A name that answers to a horse here is that horse's, for the manager's fence and for the delegate alike.
    assert create(client, key, "mgr_other", "Comet").status_code == 200
    assert create(client, key, "bo_d", "Comet").status_code == 200


def test_a_record_with_no_name_or_a_name_that_is_not_text_is_closed_by_a_removal_in_another_barn(client, db, reach):
    away(db, "h_away", "Vixen", ["mgr_other"])
    add_record(db, "farrier_history", "visit-none", None, {"farrier_name": "Pat"}, horse_id=None)
    delegate(db, "mgr_other", "bo_d")
    unnamed = archive(client, "farrier-history", "visit-none", "bo_d")
    not_text = client.post("/api/feature-modules/injury-tracking/records", headers=h("bo_d"),
                           json={"data": {"horse_name": ["Vixen"], "case_title": "Left fore", "status": "open"}})
    for response in (unnamed, not_text):
        assert refused(response), response.text
    assert row(db, "farrier-history", "visit-none").get("archived_at") is None


def test_a_removal_in_another_barn_is_judged_per_horse_like_any_other(client, db, reach):
    # Each delegator was removed from a horse somewhere else, a different one each. A name that answers to no horse here
    # could be either horse, and each is reached through the other delegator: per horse, as a name two horses here
    # answer to is (test_a_different_delegator_may_reach_each_horse_a_name_answers_to).
    db.horses.update_one({"id": "h_fenced"}, {"$set": {"barn_id": BARN2}})   # mgr_removed's, moved away
    away(db, "h_away", "Vixen", ["mgr_other"])
    delegate(db, "mgr_removed", "bo_d")
    delegate(db, "mgr_other", "bo_d")
    assert create(client, "health-reminders", "bo_d", "Nobody Known").status_code == 200
    # Removed from the same horse, they pass on nothing for it.
    db.horses.update_one({"id": "h_away"}, {"$push": {"removed_custodian_user_ids": "mgr_removed"}})
    assert refused(create(client, "health-reminders", "bo_d", "Nobody Known"))


def test_a_removal_elsewhere_counts_only_for_someone_who_delegates_here(client, db, reach):
    # Someone removed from a horse in another barn who delegates nothing here can't close a name to this delegate.
    away(db, "h_away", "Vixen", ["groom_direct"])
    delegate(db, "mgr_other", "bo_d")
    assert create(client, "health-reminders", "bo_d", "Nobody Known").status_code == 200
    # Nor does a delegation that is not live: one offered and not yet accepted.
    delegate(db, "mgr_removed", "bo_d", did="dlg_pending")
    db.delegations.update_one({"id": "dlg_pending"}, {"$set": {"status": "pending"}})
    db.horses.update_one({"id": "h_fenced"}, {"$set": {"barn_id": BARN2}})
    assert create(client, "health-reminders", "bo_d", "Nobody Known").status_code == 200


def test_a_delegation_of_another_capability_brings_no_removal_elsewhere_into_it(client, db, reach):
    db.horses.update_one({"id": "h_fenced"}, {"$set": {"barn_id": BARN2}})   # mgr_removed's, moved away
    delegate(db, "mgr_removed", "bo_d", caps=("operations:write",))
    delegate(db, "mgr_other", "bo_d")
    assert create(client, "health-reminders", "bo_d", "Nobody Known").status_code == 200


def test_a_delegation_at_another_barn_brings_no_removal_elsewhere_into_it(client, db, reach):
    away(db, "h_away", "Vixen", ["mgr_other"])
    delegate(db, "mgr_removed", "bo_d", did="dlg_elsewhere")
    db.delegations.update_one({"id": "dlg_elsewhere"}, {"$set": {"barn_id": BARN2}})
    delegate(db, "tr_demoted", "bo_d")   # a trainer here, removed from no horse
    assert create(client, "health-reminders", "bo_d", "Nobody Known").status_code == 200


def test_a_delegators_own_delegator_removed_elsewhere_closes_a_name_that_answers_to_no_horse_here(client, db, reach):
    # The review of 000abe46: mgr_removed passes health:write to tr_demoted, who holds it only through that delegation
    # once demoted, and tr_demoted passes it on to bo_d. Comet, which mgr_removed was removed from, has moved away. bo_d
    # reaches a horse only through mgr_removed, whose own fence closes a name that answers to no horse here, so it is
    # closed to bo_d too: a delegator at any level of the search counts, not only the actor's own.
    db.horses.update_one({"id": "h_fenced"}, {"$set": {"barn_id": BARN2}})
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "barn_owner"}})   # no health:write by role
    delegate(db, "mgr_removed", "tr_demoted")
    delegate(db, "tr_demoted", "bo_d")
    assert create(client, "health-reminders", "mgr_removed", "Nobody Known").status_code == 404
    before = row(db, "health-reminders", "health-reminders-nobody")
    for response in (create(client, "health-reminders", "bo_d", "Nobody Known"),
                     edit(client, "health-reminders", "health-reminders-nobody", "bo_d", notes="changed"),
                     archive(client, "health-reminders", "health-reminders-nobody", "bo_d")):
        assert refused(response), response.text
    assert row(db, "health-reminders", "health-reminders-nobody") == before
    # Through a second delegator of tr_demoted's, removed from nothing, the chain reaches Comet: per horse, as ever.
    delegate(db, "mgr_other", "tr_demoted")
    assert create(client, "health-reminders", "bo_d", "Nobody Known").status_code == 200


def test_the_delegators_read_for_a_name_that_answers_to_no_horse_here_are_those_who_delegate_health_write_here(
        client, db, reach, monkeypatch):
    # The review of 000abe46: which delegations count changes no answer (each horse is judged on its own), only how much
    # is read, so it is pinned by whose removals are read. Every delegation of health:write here that is active and not
    # yet ended counts, whoever it is to (the search may reach any of them) and whether or not it has started; no other.
    from core import health_module_fence
    original, read = health_module_fence.fenced_horse_ids, []

    async def recorded(db_, person, *args, **kwargs):
        if not args and not kwargs:   # a delegator's removals anywhere; the route's own fence asks for one barn
            read.append(person["id"])
        return await original(db_, person, *args, **kwargs)
    monkeypatch.setattr(health_module_fence, "fenced_horse_ids", recorded)
    delegate(db, "mgr_other", "bo_d")                                         # counts
    delegate(db, "groom_removed", "tr_demoted")                               # counts: to someone else here
    delegate(db, "mgr_later", "bo_d", did="dlg_later")                        # counts: it starts later
    db.delegations.update_one({"id": "dlg_later"}, {"$set": {
        "starts_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}})
    delegate(db, "tr_demoted", "bo_d", caps=("operations:write",))            # another capability
    delegate(db, "mgr_removed", "bo_d", did="dlg_elsewhere")                  # at another barn
    db.delegations.update_one({"id": "dlg_elsewhere"}, {"$set": {"barn_id": BARN2}})
    delegate(db, "mgr_removed", "tr_demoted", did="dlg_revoked")              # revoked
    db.delegations.update_one({"id": "dlg_revoked"}, {"$set": {"status": "revoked"}})
    delegate(db, "groom_direct", "bo_d", did="dlg_pending")                   # offered, not accepted
    db.delegations.update_one({"id": "dlg_pending"}, {"$set": {"status": "pending"}})
    delegate(db, "owner_f", "bo_d", did="dlg_ended")                          # active, but its window has ended
    db.delegations.update_one({"id": "dlg_ended"}, {"$set": {
        "ends_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}})
    assert create(client, "health-reminders", "bo_d", "Nobody Known").status_code == 200
    assert read == ["groom_removed", "mgr_later", "mgr_other"]


def test_the_delegators_read_for_a_name_that_answers_to_no_horse_here_tells_the_time_as_the_search_does(
        client, db, reach, monkeypatch):
    # The review of f90db54b: a delegation counts until it has ended by the clock the search reads
    # (core.delegation._now), so the read is never narrower than the search it stands for. Here that clock is an hour
    # behind the wall: mgr_removed's delegation, ended half an hour ago by the wall, is live to the search, so its
    # removal from Comet closes the name to bo_d.
    from core import delegation
    wall = datetime.now(timezone.utc)
    monkeypatch.setattr(delegation, "_now", lambda: wall - timedelta(hours=1))
    delegate(db, "mgr_removed", "bo_d", did="dlg_clock")
    db.delegations.update_one({"id": "dlg_clock"}, {"$set": {
        "starts_at": (wall - timedelta(hours=2)).isoformat(), "ends_at": (wall - timedelta(minutes=30)).isoformat()}})
    assert refused(create(client, "health-reminders", "bo_d", "Nobody Known"))
    assert records_named(db, "health-reminders", "Nobody Known") == 1   # the seeded one alone
    # The positive control (the review of ac6dab2b): by the same clock the delegation is live to the capability gate,
    # so the refusal above is the reach's, not the gate's 403.
    assert create(client, "health-reminders", "bo_d", "Dasher").status_code == 200


def test_a_record_with_horse_ids_and_no_horse_id_is_read_by_its_name_too_as_the_fence_reads_it(client, db, reach):
    # The review of 000abe46: the fence lets only a server-written horse_id decide a record's horse alone. A record with
    # horse_ids and no horse_id is read by its name as well (Fence.hides), and so is the delegate's reach. No writer
    # stores that shape today (the task engine writes both); it is read the same way all the same.
    add_record(db, "farrier_history", "visit-ids-comet", "Comet", {"farrier_name": "Pat"}, horse_id=None,
               horse_ids=["h_open"])
    add_record(db, "farrier_history", "visit-ids-dasher", "Dasher", {"farrier_name": "Pat"}, horse_ids=["h_open"])
    add_record(db, "farrier_history", "visit-ids-fenced", "Dasher", {"farrier_name": "Pat"}, horse_id=None,
               horse_ids=["h_fenced"])   # and by its horse_ids too (the review of f90db54b)
    for record_id in ("visit-ids-comet", "visit-ids-fenced"):
        assert edit(client, "farrier-history", record_id, "mgr_removed", notes="x").status_code == 404
    delegate(db, "mgr_removed", "bo_d")
    for record_id in ("visit-ids-comet", "visit-ids-fenced"):
        before = row(db, "farrier-history", record_id)
        for response in (edit(client, "farrier-history", record_id, "bo_d", notes="changed"),
                         archive(client, "farrier-history", record_id, "bo_d")):
            assert refused(response), (record_id, response.text)
        assert row(db, "farrier-history", record_id) == before
    # Its name and its ids both reached: open, as the delegator's own fence leaves it open.
    assert edit(client, "farrier-history", "visit-ids-dasher", "mgr_removed", notes="x").status_code == 200
    assert edit(client, "farrier-history", "visit-ids-dasher", "bo_d", notes="changed").status_code == 200


def test_a_name_that_answers_to_a_horse_here_reads_nothing_about_other_barns(client, db, reach, monkeypatch):
    _unanswering_elsewhere(monkeypatch)
    delegate(db, "mgr_other", "bo_d")
    assert create(client, "health-reminders", "bo_d", "Dasher").status_code == 200
    assert edit(client, "health-reminders", "health-reminders-dasher", "bo_d", notes="changed").status_code == 200


def test_a_change_between_two_names_that_answer_to_no_horse_here_reads_other_barns_once(client, db, reach, monkeypatch):
    from core import health_module_fence
    original, calls = health_module_fence._removed_from_by_grantors, []

    async def counted(*args, **kwargs):
        calls.append(args[1:])
        return await original(*args, **kwargs)
    monkeypatch.setattr(health_module_fence, "_removed_from_by_grantors", counted)
    delegate(db, "mgr_other", "bo_d")
    response = edit(client, "health-reminders", "health-reminders-nobody", "bo_d", horse_name="Nobody Else")
    assert response.status_code == 200, response.text
    assert calls == [(BARN, "health:write")]

def test_a_store_that_cannot_say_where_the_delegators_were_removed_refuses_with_503_and_writes_nothing(
        client, db, reach, monkeypatch):
    from core import delegation
    _unanswering_elsewhere(monkeypatch)
    delegate(db, "mgr_other", "bo_d")
    before = row(db, "health-reminders", "health-reminders-nobody")
    for response in (create(client, "health-reminders", "bo_d", "Nobody Known"),
                     edit(client, "health-reminders", "health-reminders-nobody", "bo_d", notes="changed"),
                     archive(client, "health-reminders", "health-reminders-nobody", "bo_d"),
                     edit(client, "health-reminders", "health-reminders-dasher", "bo_d", horse_name="Nobody Known")):
        assert response.status_code == 503 and response.json()["detail"] == delegation.AUTHORITY_UNCHECKED, response.text
    assert row(db, "health-reminders", "health-reminders-nobody") == before
    assert records_named(db, "health-reminders", "Nobody Known") == 1

def _released(monkeypatch):
    from core import quick_add_commands
    original, calls = quick_add_commands.release_claim, []

    async def counted(request):
        calls.append(request.headers.get("X-Editor-Request-ID"))
        return await original(request)
    monkeypatch.setattr(quick_add_commands, "release_claim", counted)
    return calls


def test_a_quick_add_is_refused_and_releases_its_claim(client, db, reach, monkeypatch):
    released = _released(monkeypatch)
    delegate(db, "mgr_removed", "bo_d")
    response = create(client, "health-reminders", "bo_d", "Comet", headers={"X-Editor-Request-ID": "reach-quick-1"})
    assert refused(response), response.text
    assert records_named(db, "health-reminders", "Comet") == 1
    assert released == ["reach-quick-1"]   # claimed, then released, so it can be tried again
    assert db.quick_add_command_receipts.count_documents({}) == 0


@pytest.mark.parametrize("failing", ["the delegation search", "the horses"])
def test_a_quick_add_the_store_cannot_check_releases_its_claim(client, db, reach, monkeypatch, failing):
    from core import delegation, health_module_fence
    released = _released(monkeypatch)
    delegate(db, "mgr_other", "bo_d")

    async def unanswering(*args, **kwargs):
        raise RuntimeError("the store cannot answer")
    if failing == "the horses":
        monkeypatch.setattr(health_module_fence, "_barn_horses", unanswering, raising=False)
    else:
        monkeypatch.setattr(delegation, "holds_for_horse", unanswering)
    response = create(client, "health-reminders", "bo_d", "Comet", headers={"X-Editor-Request-ID": "reach-quick-2"})
    assert response.status_code == 503, response.text   # "Try again": true, as nothing is held
    assert released == ["reach-quick-2"]
    assert db.quick_add_command_receipts.count_documents({}) == 0
    assert records_named(db, "health-reminders", "Comet") == 1


def test_with_the_switch_off_nothing_changes(client, db, monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    delegate(db, "mgr_removed", "bo_d")
    assert create(client, "health-reminders", "bo_d", "Comet").status_code == 200
    assert edit(client, "health-reminders", "health-reminders-comet", "bo_d", notes="changed").status_code == 200
    assert archive(client, "health-reminders", "health-reminders-comet", "bo_d").status_code == 200


def test_with_the_switch_off_the_check_reads_nothing(client, db, monkeypatch):
    from core import delegation, health_module_fence
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)

    async def unanswering(*args, **kwargs):
        raise RuntimeError("the store cannot answer")
    monkeypatch.setattr(health_module_fence, "horses_named_by", unanswering)
    monkeypatch.setattr(health_module_fence, "_barn_horses", unanswering, raising=False)
    monkeypatch.setattr(health_module_fence, "_removed_from_by_grantors", unanswering, raising=False)
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering)
    delegate(db, "mgr_removed", "bo_d")
    assert create(client, "health-reminders", "bo_d", "Comet").status_code == 200
    assert edit(client, "health-reminders", "health-reminders-comet", "bo_d", notes="changed").status_code == 200
    assert archive(client, "health-reminders", "health-reminders-comet", "bo_d").status_code == 200


def test_a_store_that_cannot_answer_the_delegation_search_refuses_with_503_and_writes_nothing(
        client, db, reach, monkeypatch):
    from core import delegation
    delegate(db, "mgr_other", "bo_d")

    async def unanswering(*args, **kwargs):
        raise RuntimeError("the store cannot answer")
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering)
    before = row(db, "health-reminders", "health-reminders-comet")
    for response in (create(client, "health-reminders", "bo_d", "Comet"),
                     edit(client, "health-reminders", "health-reminders-comet", "bo_d", notes="changed"),
                     archive(client, "health-reminders", "health-reminders-comet", "bo_d")):
        assert response.status_code == 503 and response.json()["detail"] == delegation.REACH_UNCHECKED, response.text
    assert records_named(db, "health-reminders", "Comet") == 1
    assert row(db, "health-reminders", "health-reminders-comet") == before


def test_a_store_that_cannot_say_which_horses_a_record_names_refuses_with_503_and_writes_nothing(
        client, db, reach, monkeypatch):
    from core import delegation, health_module_fence
    delegate(db, "mgr_other", "bo_d")

    async def unanswering(*args, **kwargs):
        raise RuntimeError("the store cannot answer")
    monkeypatch.setattr(health_module_fence, "_barn_horses", unanswering, raising=False)
    before = row(db, "health-reminders", "health-reminders-dasher")
    for response in (create(client, "health-reminders", "bo_d", "Dasher"),
                     edit(client, "health-reminders", "health-reminders-dasher", "bo_d", notes="changed"),
                     archive(client, "health-reminders", "health-reminders-dasher", "bo_d")):
        assert response.status_code == 503 and response.json()["detail"] == delegation.AUTHORITY_UNCHECKED, response.text
    assert records_named(db, "health-reminders", "Dasher") == 1
    assert row(db, "health-reminders", "health-reminders-dasher") == before


def test_someone_who_writes_by_their_own_role_is_not_asked(client, db, reach, monkeypatch):
    # Their own removal from each horse is the fence's to judge, and it has: the reach check reads nothing for them.
    from core import delegation, health_module_fence

    async def unanswering(*args, **kwargs):
        raise RuntimeError("the store cannot answer")
    monkeypatch.setattr(health_module_fence, "_barn_horses", unanswering, raising=False)
    monkeypatch.setattr(health_module_fence, "_removed_from_by_grantors", unanswering, raising=False)
    monkeypatch.setattr(health_module_fence, "horses_named_by", unanswering)
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering)
    assert create(client, "health-reminders", "groom_direct", "Nobody Known").status_code == 200
    assert create(client, "health-reminders", "groom_direct", "Comet").status_code == 200
    assert edit(client, "health-reminders", "health-reminders-comet", "groom_direct", notes="changed").status_code == 200
    assert archive(client, "health-reminders", "health-reminders-comet", "groom_direct").status_code == 200


# ---------------- horse documents: health:write held only by delegation reaches no document write ----------------

def test_health_read_cannot_be_delegated():
    from core.delegation import DELEGABLE_CAPABILITIES
    from core.permissions import CAPABILITIES
    assert "health:read" not in DELEGABLE_CAPABILITIES and "health:write" in DELEGABLE_CAPABILITIES
    # Nobody reads health records by role without writing them by role, so someone holding health:write only by
    # delegation holds no health:read either, and the document writes' reader check stands between them and a document.
    assert CAPABILITIES["health:read"] <= CAPABILITIES["health:write"]


@pytest.mark.parametrize("delegator", ["mgr_other", "mgr_removed"])
def test_a_delegate_holding_health_write_only_by_delegation_reaches_no_document_write(client, db, reach, delegator):
    delegate(db, delegator, "bo_d")
    db.horse_documents.insert_one({"id": "doc_1", "barn_id": BARN, "horse_id": "h_open", "kind": "coggins",
                                   "status": "uploaded", "uploaded_by_user_id": "owner_f", "uploaded_by_role": "owner",
                                   "created_at": _iso()})
    db.horse_document_requests.insert_one({"id": "req_1", "barn_id": BARN, "horse_id": "h_open", "kind": "cvi",
                                           "status": "open", "created_at": _iso()})
    base = "/api/horses/h_open"
    attempts = [
        client.post(f"{base}/document-requests", headers=h("bo_d"), json={"kind": "cvi"}),
        client.post(f"{base}/document-requests/req_1/cancel", headers=h("bo_d"), json={"reason": "Not needed"}),
        client.post(f"{base}/documents/doc_1/decline", headers=h("bo_d"), json={"reason": "Blurry"}),
        client.post(f"{base}/documents/doc_1/revoke", headers=h("bo_d"), json={"reason": "Wrong horse"}),
        client.post(f"{base}/documents/upload-intent", headers=h("bo_d"),
                    json={"kind": "coggins", "filename": "c.pdf", "mime_type": "application/pdf", "byte_size": 100}),
    ]
    for response in attempts:
        assert response.status_code == 404 and response.json()["detail"] == "Horse not found", response.text
    assert db.horse_documents.find_one({"id": "doc_1"})["status"] == "uploaded"
    assert db.horse_document_requests.find_one({"id": "req_1"})["status"] == "open"
