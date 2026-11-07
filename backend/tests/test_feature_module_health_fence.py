"""FD-27 reaches the six health feature modules. Their records name a horse in free text, so someone the owner removed
is judged by name: a name that could be that horse, or that matches no horse, stays out of their reach, while staff with
no fence, and fenced staff on a name that can only be other horses, keep working. Real app and MongoDB."""
from __future__ import annotations

import io
import zipfile
from datetime import datetime, timezone

import pytest

from core.auth import create_token

BARN = "barn_module_fence"

MODULES = {
    "health-reminders": ("health_reminders", {"reminder_type": "vaccine", "due_date": "2026-12-01", "status": "due"}),
    "health-documents": ("health_documents", {"document_type": "coggins", "expires_at": "2026-12-01"}),
    "farrier-history": ("farrier_history", {"farrier_name": "Pat", "scheduled_at": "2026-12-01"}),
    "medication-logs": ("medication_administration_logs", {"medication_name": "Bute", "dosage": "1g"}),
    "injury-tracking": ("injury_lameness_cases", {"case_title": "Left fore", "status": "open"}),
    "weight-trends": ("weight_condition_entries", {"recorded_at": "2026-11-01", "weight_lbs": 1100}),
}
MODULE_KEYS = sorted(MODULES)


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _person(db, uid: str, role: str):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "created_at": _iso()})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _horse(db, horse_id: str, name: str, removed=(), **fields):
    db.horses.insert_one({"id": horse_id, "barn_id": BARN, "name": name, "status": "active", "created_at": _iso(),
                          "owner_id": "fence_owner", "removed_custodian_user_ids": list(removed), **fields})


def _record(db, collection: str, record_id: str, horse_name, *, extra=None, **fields):
    data = {**({"horse_name": horse_name} if horse_name is not None else {}), **(extra or {})}
    db[collection].insert_one({"id": record_id, "barn_id": BARN, "data": data, "created_at": _iso(),
                               "updated_at": _iso(), "created_by": "someone", "updated_by": "someone", **fields})


@pytest.fixture
def world(app_database):
    """Comet is fenced for the removed people. Two horses answer to Star, and only one is fenced for ``twin_removed``."""
    db = app_database
    db.barns.insert_one({"id": BARN, "name": "Module Fence Barn", "status": "active"})
    people = {
        "removed": _person(db, "module_removed", "trainer"),
        "removed_manager": _person(db, "module_manager", "barn_manager"),
        "removed_admin": _person(db, "module_admin", "admin"),
        "twin_removed": _person(db, "module_twin", "barn_manager"),
        "other": _person(db, "module_other", "barn_manager"),
    }
    fenced = ("module_removed", "module_manager", "module_admin")
    _horse(db, "h_comet", "Comet", fenced, barn_name="Cricket")
    _horse(db, "h_dasher", "Dasher")
    _horse(db, "h_star_a", "Star", ("module_twin",))
    _horse(db, "h_star_b", "star ")
    for key, (collection, extra) in MODULES.items():
        for tag, name in (("comet", "Comet"), ("dasher", "Dasher"), ("star", "Star"), ("nobody", "Nobody Known")):
            _record(db, collection, f"{key}-{tag}", name, extra=extra)
    return db, people


def _ids(client, key, who):
    response = client.get(f"/api/feature-modules/{key}", headers=who)
    assert response.status_code == 200, response.text
    return {row["id"] for row in response.json()["records"]}


def _counts(client, who):
    response = client.get("/api/feature-modules", headers=who)
    assert response.status_code == 200, response.text
    return {row["key"]: row["record_count"] for row in response.json()}


@pytest.mark.parametrize("key", MODULE_KEYS)
def test_someone_removed_from_a_horse_doesnt_read_its_module_records(client, world, key):
    _, people = world
    assert _ids(client, key, people["removed"]) == {f"{key}-dasher", f"{key}-star"}


@pytest.mark.parametrize("key", MODULE_KEYS)
def test_staff_with_no_fence_read_every_record(client, world, key):
    _, people = world
    assert _ids(client, key, people["other"]) == {f"{key}-{tag}" for tag in ("comet", "dasher", "star", "nobody")}


@pytest.mark.parametrize("key", MODULE_KEYS)
def test_a_name_two_horses_share_stays_closed_only_to_the_person_fenced_from_one(client, world, key):
    _, people = world
    assert f"{key}-star" not in _ids(client, key, people["twin_removed"])
    assert f"{key}-star" in _ids(client, key, people["other"])
    assert f"{key}-star" in _ids(client, key, people["removed"])  # fenced from another horse, not from either Star


def test_the_module_count_is_what_the_person_can_read(client, world):
    _, people = world
    removed = _counts(client, people["removed_manager"])
    other = _counts(client, people["other"])
    for key in MODULE_KEYS:
        assert removed[key] == 2 and other[key] == 4
    assert removed.keys() == other.keys()


def test_a_name_is_matched_the_way_the_barn_writes_it(client, world):
    db, people = world
    collection = MODULES["health-reminders"][0]
    _record(db, collection, "spaced", "  COMET ", extra={"due_date": "2026-12-01"})
    _record(db, collection, "barn_name", "cricket", extra={"due_date": "2026-12-01"})
    seen = _ids(client, "health-reminders", people["removed"])
    assert not seen & {"spaced", "barn_name"}
    assert {"spaced", "barn_name"} <= _ids(client, "health-reminders", people["other"])


def test_a_record_with_no_name_stays_closed_to_someone_fenced(client, world):
    db, people = world
    _record(db, "health_reminders", "unnamed", None, extra={"due_date": "2026-12-01"})
    assert "unnamed" not in _ids(client, "health-reminders", people["removed"])
    assert "unnamed" in _ids(client, "health-reminders", people["other"])


def test_a_horse_id_decides_a_record_that_has_one(client, world):
    db, people = world
    _record(db, "farrier_history", "engine_comet", "Star", horse_id="h_comet")
    _record(db, "farrier_history", "engine_star_b", "Star", horse_id="h_star_b")
    assert "engine_comet" not in _ids(client, "farrier-history", people["removed"])
    assert "engine_star_b" in _ids(client, "farrier-history", people["twin_removed"])


def test_a_client_written_id_can_hide_a_record_but_not_open_one(client, world):
    db, people = world
    _record(db, "health_reminders", "sent_fenced", "Dasher", extra={"due_date": "2026-12-01", "horse_id": "h_comet"})
    _record(db, "health_reminders", "sent_open", "Comet", extra={"due_date": "2026-12-01", "horse_id": "h_dasher"})
    seen = _ids(client, "health-reminders", people["removed"])
    assert not seen & {"sent_fenced", "sent_open"}


def test_an_archived_horse_still_answers_to_its_name(client, world):
    db, people = world
    _horse(db, "h_old", "Old Timer", archived_at=_iso())
    _horse(db, "h_old_fenced", "Gone By", ("module_removed",), archived_at=_iso())
    _record(db, "health_reminders", "old_open", "Old Timer", extra={"due_date": "2026-12-01"})
    _record(db, "health_reminders", "old_fenced", "Gone By", extra={"due_date": "2026-12-01"})
    seen = _ids(client, "health-reminders", people["removed"])
    assert "old_open" in seen and "old_fenced" not in seen


def test_a_horse_that_left_still_answers_to_its_name(client, world):
    """FD-27 with a move: the record stayed here with a name another horse shares, and the name mustn't reopen it."""
    db, people = world
    _horse(db, "h_gone", "Twin", left_behind_removals=[f"{BARN}|module_removed"])
    db.horses.update_one({"id": "h_gone"}, {"$set": {"barn_id": "barn_elsewhere"}})
    _horse(db, "h_here", "Twin")
    _record(db, "health_reminders", "twin_row", "Twin", extra={"due_date": "2026-12-01"})
    assert "twin_row" not in _ids(client, "health-reminders", people["removed"])


def _add(client, who, key, name):
    return client.post(f"/api/feature-modules/{key}/records", headers=who,
                       json={"data": {"horse_name": name, **_required(key)}})


def _required(key):
    return {"health-reminders": {"due_date": "2026-12-01"}, "medication-logs": {"medication_name": "Bute"},
            "injury-tracking": {"case_title": "Left fore"}, "weight-trends": {"recorded_at": "2026-11-01"}}.get(key, {})


@pytest.mark.parametrize("key", MODULE_KEYS)
def test_someone_removed_from_a_horse_cant_add_to_its_record(client, world, key):
    db, people = world
    collection = MODULES[key][0]
    before = db[collection].count_documents({"barn_id": BARN})
    assert _add(client, people["removed_manager"], key, " comet ").status_code == 404
    assert db[collection].count_documents({"barn_id": BARN}) == before


def test_fenced_staff_cant_add_under_a_name_they_cant_match(client, world):
    db, people = world
    before = db.health_reminders.count_documents({"barn_id": BARN})
    fenced_name = _add(client, people["twin_removed"], "health-reminders", "Star")
    unknown_name = _add(client, people["twin_removed"], "health-reminders", "Nobody Known")
    assert fenced_name.status_code == unknown_name.status_code == 404
    assert fenced_name.json() == unknown_name.json()  # the refusal can't confirm a fenced horse is there
    assert db.health_reminders.count_documents({"barn_id": BARN}) == before


@pytest.mark.parametrize("name", ["Dasher", "Star"])
def test_fenced_staff_keep_adding_for_the_horses_theyre_not_removed_from(client, world, name):
    _, people = world
    response = _add(client, people["removed_manager"], "health-reminders", name)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("name", ["Comet", "Star", "Nobody Known"])
def test_staff_with_no_fence_add_under_any_name(client, world, name):
    _, people = world
    response = _add(client, people["other"], "health-reminders", name)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("key", MODULE_KEYS)
def test_someone_removed_from_a_horse_cant_change_or_archive_its_record(client, world, key):
    db, people = world
    collection, _ = MODULES[key]
    who = people["removed_manager"]
    changed = client.patch(f"/api/feature-modules/{key}/records/{key}-comet", headers=who, json={"data": {"notes": "x"}})
    archived = client.delete(f"/api/feature-modules/{key}/records/{key}-comet", headers=who)
    assert changed.status_code == archived.status_code == 404
    assert changed.json() == archived.json() == {"detail": "Current record not found"}
    row = db[collection].find_one({"id": f"{key}-comet"})
    assert "notes" not in row["data"] and "archived_at" not in row


def test_a_record_cant_be_renamed_onto_a_fenced_horse(client, world):
    db, people = world
    response = client.patch("/api/feature-modules/health-reminders/records/health-reminders-dasher",
                            headers=people["removed_manager"], json={"data": {"horse_name": "COMET"}})
    assert response.status_code == 404
    assert db.health_reminders.find_one({"id": "health-reminders-dasher"})["data"]["horse_name"] == "Dasher"


def test_fenced_staff_keep_changing_and_archiving_what_they_can_read(client, world):
    db, people = world
    who = people["removed_manager"]
    changed = client.patch("/api/feature-modules/health-reminders/records/health-reminders-dasher", headers=who,
                           json={"data": {"status": "complete"}})
    archived = client.delete("/api/feature-modules/health-reminders/records/health-reminders-star", headers=who)
    assert changed.status_code == archived.status_code == 200, (changed.text, archived.text)
    assert db.health_reminders.find_one({"id": "health-reminders-dasher"})["data"]["status"] == "complete"
    assert db.health_reminders.find_one({"id": "health-reminders-star"})["archived_at"]


def test_a_stamped_record_on_a_shared_name_keeps_working_for_the_person_fenced_from_the_other_horse(client, world):
    db, people = world
    _record(db, "farrier_history", "stamped", "Star", horse_id="h_star_b")
    response = client.patch("/api/feature-modules/farrier-history/records/stamped", headers=people["twin_removed"],
                            json={"data": {"notes": "kept"}})
    assert response.status_code == 200, response.text


def _report_rows(response):
    assert response.status_code == 200, response.text
    return response.text


def test_the_horse_and_compliance_reports_leave_out_a_fenced_horse(client, world):
    _, people = world
    who = people["removed_admin"]
    horse = _report_rows(client.post("/api/reports/families/horse/export", headers=who, json={"format": "manifest"}))
    compliance = _report_rows(client.post("/api/reports/families/compliance/export", headers=who,
                                          json={"format": "manifest"}))
    for key in ("health-reminders", "farrier-history", "medication-logs", "injury-tracking"):
        assert f"{key}-comet" not in horse and f"{key}-nobody" not in horse
        assert f"{key}-dasher" in horse
    assert "health-documents-comet" not in compliance and "health-documents-dasher" in compliance


def test_staff_with_no_fence_get_the_whole_report(client, world):
    _, people = world
    horse = _report_rows(client.post("/api/reports/families/horse/export", headers=people["other"],
                                     json={"format": "manifest"}))
    assert "health-reminders-comet" in horse and "health-reminders-nobody" in horse


def test_the_custom_file_leaves_out_a_fenced_horse(client, world):
    _, people = world
    response = client.post("/api/reports/export/file", headers=people["removed_admin"],
                           json={"name": "Everything", "module_keys": MODULE_KEYS, "format": "xlsx"})
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as book:
        text = " ".join(book.read(name).decode("utf-8") for name in book.namelist())
    assert "weight-trends-dasher" in text
    for key in MODULE_KEYS:
        assert f"{key}-comet" not in text


def test_the_report_manifest_leaves_out_a_fenced_horse(client, world):
    _, people = world
    response = client.post("/api/reports/export", headers=people["removed_admin"],
                           json={"name": "Everything", "module_keys": MODULE_KEYS})
    assert response.status_code == 200, response.text
    seen = {row["id"] for row in response.json()["rows"]}
    assert {f"{key}-dasher" for key in MODULE_KEYS} <= seen
    assert not seen & {f"{key}-comet" for key in MODULE_KEYS}


def test_the_calendar_export_leaves_out_a_fenced_horse(client, world):
    _, people = world
    body = {"sources": ["health-reminders"]}
    fenced = client.post("/api/integrations/google-calendar/export", headers=people["removed_admin"], json=body)
    open_to = client.post("/api/integrations/google-calendar/export", headers=people["other"], json=body)
    assert fenced.status_code == open_to.status_code == 200, (fenced.text, open_to.text)
    assert "Comet" not in fenced.text and "Dasher" in fenced.text
    assert "Comet" in open_to.text


def test_the_staff_side_of_the_owner_portal_leaves_out_a_fenced_horse(client, world):
    _, people = world
    who = people["removed_manager"]
    documents = client.get("/api/owner-portal/health-documents", headers=who)
    summary = client.get("/api/owner-portal/health-summary", headers=who)
    assert documents.status_code == summary.status_code == 200, (documents.text, summary.text)
    assert {row["id"] for row in documents.json()} == {"health-documents-dasher", "health-documents-star"}
    assert {row["id"] for row in summary.json()["reminders"]} == {"health-reminders-dasher", "health-reminders-star"}
    assert {row["id"] for row in summary.json()["weight_entries"]} == {"weight-trends-dasher", "weight-trends-star"}


def test_the_dashboard_count_is_what_the_person_can_read(client, world):
    _, people = world
    fenced = client.get("/api/reports/backlog-dashboard", headers=people["removed_admin"])
    open_to = client.get("/api/reports/backlog-dashboard", headers=people["other"])
    assert fenced.status_code == open_to.status_code == 200, (fenced.text, open_to.text)
    assert fenced.json()["health"]["due_or_expired"] == 2
    assert open_to.json()["health"]["due_or_expired"] == 4


def test_every_health_module_is_fenced():
    from core.health_module_fence import COLLECTIONS
    from routes.backlog import MODULES as ROUTES
    assert {mod["collection"] for mod in ROUTES.values() if mod["group"] == "Health"} == COLLECTIONS
    assert COLLECTIONS == {collection for collection, _ in MODULES.values()}


def test_a_list_of_names_cant_slip_past_a_fence(client, world):
    db, people = world
    _record(db, "health_reminders", "listed", ["Dasher", "Comet"], extra={"due_date": "2026-12-01"})
    assert "listed" not in _ids(client, "health-reminders", people["removed"])


def test_the_automation_draft_counts_only_what_the_person_can_read(client, world):
    db, people = world
    fenced = client.post("/api/automation/generate-drafts", headers=people["removed_admin"])
    assert fenced.status_code == 200, fenced.text
    text = str(fenced.json())
    assert "2 reminder(s) are due/expired and 2 injury" in text, text


def test_the_care_route_for_farrier_history_is_fenced_too(client, world):
    db, people = world
    _record(db, "farrier_history", "engine_comet", None, horse_id="h_comet", date="2026-11-01")
    _record(db, "farrier_history", "engine_dasher", None, horse_id="h_dasher", date="2026-11-01")
    def seen(who):
        response = client.get("/api/farrier-history", headers=who)
        assert response.status_code == 200, response.text
        return {row["id"] for row in response.json()}
    assert seen(people["removed"]) == {"farrier-history-dasher", "farrier-history-star", "engine_dasher"}
    assert {"farrier-history-comet", "farrier-history-nobody", "engine_comet"} <= seen(people["other"])


def test_an_owner_keeps_reading_a_visit_their_horse_shared_with_a_fenced_one(client, world):
    db, _ = world
    owner = _person(db, "module_owner", "horse_owner")
    db.horses.update_one({"id": "h_comet"}, {"$push": {"removed_custodian_user_ids": "module_owner"}})
    db.horses.update_one({"id": "h_dasher"}, {"$set": {"owner_id": "module_owner"}})
    _record(db, "farrier_history", "shared_visit", None, horse_id="h_dasher", horse_ids=["h_dasher", "h_comet"],
            date="2026-11-01")
    response = client.get("/api/farrier-history", headers=owner)
    assert response.status_code == 200, response.text
    assert {row["id"] for row in response.json()} == {"shared_visit"}


def test_a_visit_to_several_horses_is_fenced_by_any_of_them(client, world):
    db, people = world
    _record(db, "farrier_history", "visit", None, horse_id="h_dasher", horse_ids=["h_dasher", "h_comet"])
    assert "visit" not in _ids(client, "farrier-history", people["removed"])
    assert "visit" in _ids(client, "farrier-history", people["other"])
    response = client.patch("/api/feature-modules/farrier-history/records/visit", headers=people["removed_manager"],
                            json={"data": {"horse_name": "Dasher"}})
    assert response.status_code == 404


@pytest.mark.parametrize("field,value", [("horse_id", "h_comet"), ("horse_ids", ["h_dasher", "h_comet"])])
def test_fenced_staff_cant_write_a_fenced_horses_id_into_a_record(client, world, field, value):
    db, people = world
    who = people["removed_manager"]
    added = client.post("/api/feature-modules/health-reminders/records", headers=who,
                        json={"data": {"horse_name": "Dasher", "due_date": "2026-12-01", field: value}})
    changed = client.patch("/api/feature-modules/health-reminders/records/health-reminders-dasher", headers=who,
                           json={"data": {field: value}})
    assert added.status_code == changed.status_code == 404
    assert field not in db.health_reminders.find_one({"id": "health-reminders-dasher"})["data"]
    assert db.health_reminders.count_documents({f"data.{field}": value}) == 0


def test_a_malformed_client_id_doesnt_break_a_fenced_read_or_write(client, world):
    db, people = world
    who = people["removed_manager"]
    added = client.post("/api/feature-modules/health-reminders/records", headers=who,
                        json={"data": {"horse_name": "Dasher", "due_date": "2026-12-01", "horse_id": ["x"]}})
    assert added.status_code == 200, added.text
    record = added.json()["id"]
    changed = client.patch(f"/api/feature-modules/health-reminders/records/{record}", headers=who,
                           json={"data": {"status": "due"}})
    assert changed.status_code == 200, changed.text
    audit = client.get("/api/audit/backlog", headers=people["removed_admin"])
    assert audit.status_code == 200, audit.text


def test_a_read_and_a_write_agree_on_a_list_of_open_names(client, world):
    db, people = world
    _record(db, "health_reminders", "listed_open", ["Dasher", "Star"], extra={"due_date": "2026-12-01"})
    assert "listed_open" not in _ids(client, "health-reminders", people["removed"])
    response = client.patch("/api/feature-modules/health-reminders/records/listed_open",
                            headers=people["removed_manager"], json={"data": {"status": "due"}})
    assert response.status_code == 404


def test_a_quick_add_refused_by_the_fence_releases_its_claim(client, world):
    db, people = world
    headers = {**people["removed_manager"], "X-Editor-Request-ID": "module-fence-quick-add"}
    body = {"data": {"horse_name": "Comet", "due_date": "2026-12-01"}}
    assert client.post("/api/feature-modules/health-reminders/records", headers=headers, json=body).status_code == 404
    body["data"]["horse_name"] = "Dasher"
    retried = client.post("/api/feature-modules/health-reminders/records", headers=headers, json=body)
    assert retried.status_code == 200, retried.text


def test_the_automation_list_and_its_writes_are_left_alone(client, world):
    _, people = world
    response = client.get("/api/feature-modules/ai-automation", headers=people["other"])
    assert response.status_code == 200, response.text


def test_the_audit_log_leaves_out_a_record_that_was_moved_off_a_fenced_horse(client, world):
    db, people = world
    db.backlog_audit_events.insert_one({
        "id": "audit_moved", "barn_id": BARN, "action": "update", "module_key": "health-reminders",
        "collection": "health_reminders", "record_id": "health-reminders-dasher", "created_at": _iso(),
        "before": {"data": {"horse_name": "Comet"}}, "after": {"data": {"horse_name": "Dasher"}}})
    response = client.get("/api/audit/backlog", headers=people["removed_admin"])
    assert "audit_moved" not in {row["id"] for row in response.json()}


def test_the_audit_log_leaves_out_a_fenced_horses_record(client, world):
    db, people = world
    for tag in ("comet", "dasher"):
        db.backlog_audit_events.insert_one({
            "id": f"audit_{tag}", "barn_id": BARN, "action": "update", "module_key": "health-reminders",
            "collection": "health_reminders", "record_id": f"health-reminders-{tag}", "created_at": _iso(),
            "before": {"data": {"horse_name": tag.title()}}, "after": {"data": {"horse_name": tag.title()}}})
    response = client.get("/api/audit/backlog", headers=people["removed_admin"])
    assert response.status_code == 200, response.text
    seen = {row["id"] for row in response.json()}
    assert "audit_dasher" in seen and "audit_comet" not in seen
