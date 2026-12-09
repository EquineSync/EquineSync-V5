"""#1780, the third family (the acting lead's decision of 7 Dec on #1780): delegated authority reaches no further than
the delegator's own, for health writes.

With ``IDENTITY_FEATURES=delegated_reach``, creating, changing or archiving a record in one of the six health feature
modules needs ``health:write`` for every horse each version of the record may be about. These records name their horse
in free text, so the horses are read as the urgent hold on a dose reads them (``health_module_fence.horses_named_by``):
every horse in the barn that answers to the name, and any horse a client named by id. That is wider than the fence's
reading, so it fails toward refusing. The actor holds it for a horse by their own role, or by a live delegation whose
delegator holds it for that horse now (``core.delegation.holds_for_horse``, the first family's check). A record naming no
known horse still needs it from a source that holds it now.

Horse documents need nothing new: ``health:read`` can't be delegated, and every document write first resolves the horse
for a reader who holds it, so health:write held only by delegation never reaches one. Those are pinned here.

Real app and MongoDB, with synthetic people, horses and records."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_health_reach"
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


def test_a_record_naming_no_known_horse_still_needs_a_source_that_holds_it_now(client, db, reach):
    delegate(db, "mgr_removed", "bo_d")   # removal is from a horse: nothing fences a name that is no horse's
    assert create(client, "health-reminders", "bo_d", "Nobody Known").status_code == 200
    assert edit(client, "health-reminders", "health-reminders-nobody", "bo_d", notes="changed").status_code == 200
    db.delegations.delete_many({"to_user_id": "bo_d"})
    delegate(db, "tr_demoted", "bo_d")
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "barn_owner"}})   # demoted: passes on nothing
    for response in (create(client, "health-reminders", "bo_d", "Nobody Known"),
                     archive(client, "health-reminders", "health-reminders-nobody", "bo_d")):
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


def test_a_quick_add_is_refused_and_leaves_no_claim(client, db, reach):
    delegate(db, "mgr_removed", "bo_d")
    response = create(client, "health-reminders", "bo_d", "Comet", headers={"X-Editor-Request-ID": "reach-quick-1"})
    assert refused(response), response.text
    assert records_named(db, "health-reminders", "Comet") == 1
    assert db.quick_add_command_receipts.count_documents({}) == 0   # released, so it can be tried again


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
    monkeypatch.setattr(health_module_fence, "horses_named_by", unanswering)
    before = row(db, "health-reminders", "health-reminders-dasher")
    for response in (create(client, "health-reminders", "bo_d", "Dasher"),
                     edit(client, "health-reminders", "health-reminders-dasher", "bo_d", notes="changed"),
                     archive(client, "health-reminders", "health-reminders-dasher", "bo_d")):
        assert response.status_code == 503 and response.json()["detail"] == delegation.AUTHORITY_UNCHECKED, response.text
    assert records_named(db, "health-reminders", "Dasher") == 1
    assert row(db, "health-reminders", "health-reminders-dasher") == before


# ---------------- horse documents: health:write held only by delegation reaches no document write ----------------

def test_health_read_cannot_be_delegated():
    from core.delegation import DELEGABLE_CAPABILITIES
    from core.permissions import CAPABILITIES
    assert "health:read" not in DELEGABLE_CAPABILITIES and "health:write" in DELEGABLE_CAPABILITIES
    # Every role that writes health records by role reads them by role, so the document writes' reader check stands
    # between a delegate and a document.
    assert CAPABILITIES["health:write"] <= CAPABILITIES["health:read"]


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
