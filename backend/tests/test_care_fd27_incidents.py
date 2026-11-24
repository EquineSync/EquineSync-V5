"""FD-27 on incidents (FF-41-R001 PR 1, plan #1700): a custodian the horse's owner removed sees nothing about that
horse's incidents and acts on none of them. That covers the list, the single read, every incident write, the incident
editor's source and save, and the escalation notice. An incident naming no horse, or another horse, reads as before,
and so does everyone the owner did not remove. A removed custodian can still report what they saw: a safety report is
never refused. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core.auth import create_token

BARN = "barn_fd27i"
USERS = {"mgr_removed": "barn_manager", "mgr_other": "barn_manager", "groom_removed": "groom",
         "groom_other": "groom", "owner_f": "horse_owner", "rider_removed": "rider"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Fence Barn I", "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "owner_user_id": "owner_f",
         "removed_custodian_user_ids": ["mgr_removed", "groom_removed", "rider_removed"]},
        {"id": "h_open", "barn_id": BARN, "name": "Open"}])
    now = datetime.now(timezone.utc).isoformat()
    db.incidents.insert_many([
        {"id": "i_fenced", "barn_id": BARN, "horse_id": "h_fenced", "horse_name": "Fenced", "type": "injury",
         "title": "Kick in the field", "description": "Swelling on the near hind", "status": "open",
         "occurred_at": now, "escalations": [], "reported_by_user_id": "mgr_other"},
        {"id": "i_open", "barn_id": BARN, "horse_id": "h_open", "horse_name": "Open", "type": "injury",
         "title": "Cut", "description": "Small cut", "status": "open", "occurred_at": now, "escalations": [],
         "reported_by_user_id": "mgr_other"},
        {"id": "i_yard", "barn_id": BARN, "horse_id": None, "type": "facility", "title": "Gate latch broken",
         "description": "Latch", "status": "open", "occurred_at": now, "escalations": [],
         "reported_by_user_id": "mgr_other"}])
    return db


def ids(rows):
    return sorted(r["id"] for r in rows)


@pytest.mark.parametrize("user", ["mgr_removed", "groom_removed"])
def test_a_removed_custodian_lists_no_incident_about_that_horse(client, db, user):
    r = client.get("/api/incidents", headers=h(user))
    assert r.status_code == 200, r.text
    assert ids(r.json()) == ["i_open", "i_yard"]
    assert "Kick" not in r.text and "h_fenced" not in r.text


@pytest.mark.parametrize("user", ["mgr_other", "groom_other"])
def test_everyone_the_owner_did_not_remove_lists_incidents_as_before(client, db, user):
    r = client.get("/api/incidents", headers=h(user))
    assert r.status_code == 200, r.text
    assert ids(r.json()) == ["i_fenced", "i_open", "i_yard"]


def test_someone_outside_the_staff_the_owner_removed_reads_none_they_reported_on_that_horse(client, db):
    now = datetime.now(timezone.utc).isoformat()
    db.incidents.insert_many([
        {"id": "i_rider_fenced", "barn_id": BARN, "horse_id": "h_fenced", "type": "injury", "title": "Stumble",
         "description": "Tripped", "status": "open", "occurred_at": now, "escalations": [],
         "reported_by_user_id": "rider_removed"},
        {"id": "i_rider_open", "barn_id": BARN, "horse_id": "h_open", "type": "injury", "title": "Scrape",
         "description": "Scraped", "status": "open", "occurred_at": now, "escalations": [],
         "reported_by_user_id": "rider_removed"}])
    r = client.get("/api/incidents", headers=h("rider_removed"))
    assert r.status_code == 200, r.text
    assert ids(r.json()) == ["i_rider_open"]  # their own report about another horse still reads as before
    assert client.get("/api/incidents/i_rider_fenced", headers=h("rider_removed")).status_code == 404
    assert client.get("/api/incidents/i_rider_open", headers=h("rider_removed")).status_code == 200


def test_the_owner_still_reads_their_own_horses_incident(client, db):
    r = client.get("/api/incidents", headers=h("owner_f"))
    assert r.status_code == 200, r.text
    assert ids(r.json()) == ["i_fenced"]
    one = client.get("/api/incidents/i_fenced", headers=h("owner_f"))
    assert one.status_code == 200 and one.json()["title"] == "Kick in the field", one.text


def test_a_removed_custodian_reads_no_incident_about_that_horse_by_id(client, db):
    r = client.get("/api/incidents/i_fenced", headers=h("mgr_removed"))
    assert r.status_code == 404 and r.json()["detail"] == "Incident not found", r.text
    assert "Kick" not in r.text
    assert client.get("/api/incidents/i_open", headers=h("mgr_removed")).status_code == 200
    assert client.get("/api/incidents/i_fenced", headers=h("mgr_other")).status_code == 200


WRITES = [
    ("escalate", {"level": "manager", "note": "Please look"}),
    ("evidence", {"kind": "statement", "text": "I saw it"}),
    ("preserve", None),
    ("resolve", {"resolution": "Vet seen"}),
]


@pytest.mark.parametrize("action,body", WRITES, ids=[w[0] for w in WRITES])
def test_a_removed_custodian_acts_on_no_incident_about_that_horse(client, db, action, body):
    before = db.incidents.find_one({"id": "i_fenced"}, {"_id": 0})
    kwargs = {"json": body} if body is not None else {}
    r = client.post(f"/api/incidents/i_fenced/{action}", headers=h("mgr_removed"), **kwargs)
    assert r.status_code == 404 and r.json()["detail"] == "Incident not found", r.text
    assert db.incidents.find_one({"id": "i_fenced"}, {"_id": 0}) == before
    assert db.incident_evidence.count_documents({"incident_id": "i_fenced"}) == 0
    assert db.notifications.count_documents({}) == 0
    # The same person acts on another horse's incident as before.
    ok = client.post(f"/api/incidents/i_open/{action}", headers=h("mgr_removed"), **kwargs)
    assert ok.status_code == 200, ok.text


def test_a_removed_custodian_records_no_care_exception_on_that_horses_incident(client, db):
    now = datetime.now(timezone.utc).isoformat()
    db.tasks.insert_one({"id": "t_open", "tenant_id": "default", "barn_id": BARN, "title": "Hay", "category": "feed",
                         "status": "scheduled", "scheduled_at": now, "window_start": now, "window_end": now,
                         "linked_horse_ids": ["h_open"]})
    r = client.post("/api/incidents/i_fenced/care-exceptions", headers=h("mgr_removed"),
                    json={"task_id": "t_open", "reason": "Stopped by the incident"})
    assert r.status_code == 404 and r.json()["detail"] == "Incident not found", r.text
    assert db.incident_care_exceptions.count_documents({}) == 0
    assert db.tasks.find_one({"id": "t_open"})["status"] == "scheduled"


def test_the_incident_editor_opens_no_source_for_that_horses_incident(client, db):
    path = "/api/editor-sources/care_editor_incident"
    refused = client.get(path, headers=h("mgr_removed"), params={"subject_id": "i_fenced", "review": True})
    assert refused.status_code == 404, refused.text
    assert "Kick" not in refused.text
    assert client.get(path, headers=h("mgr_removed"), params={"subject_id": "i_open"}).status_code == 200
    other = client.get(path, headers=h("mgr_other"), params={"subject_id": "i_fenced", "review": True})
    assert other.status_code == 200 and "Kick in the field" in other.text, other.text  # the review shows the words


def test_the_incident_editor_saves_nothing_on_that_horses_incident(client, db):
    from core.recovery_care_editors import SOURCE_VERSION
    now = datetime.now(timezone.utc).isoformat()
    db.tasks.insert_one({"id": "t_open", "tenant_id": "default", "barn_id": BARN, "title": "Hay", "category": "feed",
                         "status": "scheduled", "scheduled_at": now, "window_start": now, "window_end": now,
                         "linked_horse_ids": ["h_open"]})
    # The version the source gives a manager of this barn: the snapshot holds the role, the context and the
    # incident, so it is the one the removed manager would be given if the source were open to them.
    base = client.get("/api/editor-sources/care_editor_incident", headers=h("mgr_other"),
                      params={"subject_id": "i_fenced"}).json()["source_version"]

    def command(action, data, rid):
        return client.post(f"/api/editor-commands/care_editor_incident/{action}", headers=h("mgr_removed"), json={
            "request_id": rid, "context": {"subject_id": "i_fenced", "record_id": None,
                                           "source_version": SOURCE_VERSION},
            "base_version": base, "data": data})
    # Refused as unavailable, before anything about the incident's horse is compared or claimed.
    for action, data, rid in (("care_exception", {"task_id": "t_open", "reason": "Stopped by it"}, "fd27i-care-1"),
                              ("escalate", {"level": "manager", "note": "Look"}, "fd27i-esc-1")):
        r = command(action, data, rid)
        assert r.status_code == 404 and r.json()["detail"]["code"] == "care_editor_context_unavailable", r.text
        assert "horse" not in r.text
    assert db.incidents.find_one({"id": "i_fenced"})["escalations"] == []
    assert db.incident_care_exceptions.count_documents({}) == 0 and db.notifications.count_documents({}) == 0


def test_the_care_exception_preflight_refuses_that_horses_incident_as_not_there(client, db):
    """The preflight gives the route's own refusals before the editor's claim, so it reads the incident as the route
    does: for a removed custodian, a 404 before the task is compared with the incident's horse."""
    from fastapi import HTTPException
    from core.care_editor_commands import _care_exception_preflight
    from core.db import db as app_db
    now = datetime.now(timezone.utc).isoformat()
    db.tasks.insert_one({"id": "t_open", "tenant_id": "default", "barn_id": BARN, "title": "Hay", "category": "feed",
                         "status": "scheduled", "scheduled_at": now, "window_start": now, "window_end": now,
                         "linked_horse_ids": ["h_open"]})
    removed = {"id": "mgr_removed", "role": "barn_manager", "barn_id": BARN}
    other = {"id": "mgr_other", "role": "barn_manager", "barn_id": BARN}

    async def run(user):
        try:
            await _care_exception_preflight(app_db, user, "i_fenced", "t_open")
        except HTTPException as refusal:
            return refusal.status_code, refusal.detail
        return 200, None
    assert client.portal.call(run, removed) == (404, "Incident not found")
    assert client.portal.call(run, other) == (409, "That task isn't for this incident's horse")


def test_the_escalation_notice_never_tells_a_removed_custodian_about_that_horse(client, db):
    r = client.post("/api/incidents/i_fenced/escalate", headers=h("groom_other"),
                    json={"level": "manager", "note": "Swelling is worse"})
    assert r.status_code == 200, r.text
    told = sorted(n["user_id"] for n in db.notifications.find({"event_type": "incident.escalated"}, {"_id": 0}))
    assert told == ["mgr_other"], told
    assert r.json()["managers_notified"] == 1
    # Another horse's escalation still tells both managers.
    client.post("/api/incidents/i_open/escalate", headers=h("groom_other"), json={"level": "manager", "note": "Cut"})
    told = sorted(n["user_id"] for n in db.notifications.find({"event_type": "incident.escalated",
                                                                "event_id": "i_open"}, {"_id": 0}))
    assert told == ["mgr_other", "mgr_removed"], told


def test_a_removed_custodian_can_still_report_what_they_saw(client, db):
    r = client.post("/api/incidents", headers=h("mgr_removed"), json={
        "horse_id": "h_fenced", "type": "loose_horse", "title": "Loose horse", "description": "Out on the lane",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "loose_horse": {"last_seen_location": "Lane", "containment": "loose"}})
    assert r.status_code == 200, r.text
    assert r.json()["horse_name"] is None  # the report names no horse the reporter can't read
    stored = db.incidents.find_one({"id": r.json()["id"]}, {"_id": 0})
    assert stored["horse_id"] == "h_fenced" and stored["reported_by_user_id"] == "mgr_removed"
    # The record keeps the horse's name for those who read it, with that horse's own emergency contacts.
    assert stored["horse_name"] == "Fenced"
    assert client.get(f"/api/incidents/{r.json()['id']}", headers=h("mgr_other")).json()["horse_name"] == "Fenced"
    # It stands for everyone else; the removed custodian, like any reader of that horse's records, no longer sees it.
    assert r.json()["id"] in ids(client.get("/api/incidents", headers=h("mgr_other")).json())
    assert r.json()["id"] not in ids(client.get("/api/incidents", headers=h("mgr_removed")).json())


def _queued(**changes):
    body = {"horse_id": "h_fenced", "type": "injury", "title": "Limping in the field",
            "description": "Lame on the off fore", "occurred_at": datetime.now(timezone.utc).isoformat(),
            "client_write_id": "cw-fd27-000001", "queued_at": datetime.now(timezone.utc).isoformat()}
    body.update(changes)
    return body


def _recorded_and_worked_on(db, reporter):
    """A queued report already recorded, then escalated, preserved and resolved by others."""
    db.incidents.insert_one({**_queued(), "id": "i_queued", "barn_id": BARN, "horse_name": "Fenced",
                             "severity": "moderate", "status": "resolved", "reported_by": reporter.title(),
                             "reported_by_user_id": reporter, "created_at": "2026-11-23T08:00:00+00:00",
                             "escalations": [{"id": "e1", "level": "vet", "note": "Vet suspects a fracture",
                                              "by_user_id": "mgr_other", "by_name": "Mgr_Other",
                                              "at": "2026-11-23T08:10:00+00:00"}],
                             "escalation_level": "vet", "resolution": "Box rest on the vet's advice",
                             "resolved_by_name": "Mgr_Other", "resolved_by_user_id": "mgr_other",
                             "preserved_by_name": "Mgr_Other", "preserved_evidence_count": 2})


def test_a_replayed_report_gives_a_removed_custodian_back_only_what_they_sent(client, db):
    _recorded_and_worked_on(db, "groom_removed")
    r = client.post("/api/incidents", headers=h("groom_removed"), json=_queued())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["duplicate"] is True and body["id"] == "i_queued"
    assert body["title"] == "Limping in the field" and body["horse_name"] is None
    for word in ("fracture", "Box rest", "Mgr_Other", "escalat", "resol", "preserv", "Fenced"):
        assert word not in r.text, word
    assert db.incidents.count_documents({"client_write_id": "cw-fd27-000001"}) == 1  # still one record


def test_a_replay_for_everyone_else_returns_the_record_as_before(client, db):
    _recorded_and_worked_on(db, "groom_other")
    r = client.post("/api/incidents", headers=h("groom_other"), json=_queued())
    assert r.status_code == 200, r.text
    assert r.json()["duplicate"] is True and r.json()["resolution"] == "Box rest on the vet's advice"
    assert r.json()["escalations"][0]["note"] == "Vet suspects a fracture"


def test_a_queued_report_tells_a_removed_custodian_of_no_other_incident_about_that_horse(client, db):
    r = client.post("/api/incidents", headers=h("mgr_removed"), json=_queued(client_write_id="cw-fd27-000002"))
    assert r.status_code == 200, r.text
    assert "possible_duplicate_conflict_id" not in r.json() and "i_fenced" not in r.text
    # The possible duplicate is still held for staff review, as for any queued report.
    assert db.sync_conflicts.count_documents({"kind": "incident", "horse_id": "h_fenced"}) == 1
    other = client.post("/api/incidents", headers=h("mgr_other"), json=_queued(client_write_id="cw-fd27-000003"))
    assert other.status_code == 200 and other.json().get("possible_duplicate_conflict_id"), other.text


def test_a_care_exception_about_that_horse_is_not_shown_on_an_incident_with_no_horse(client, db):
    now = datetime.now(timezone.utc).isoformat()
    for tid, horse in (("t_fenced", "h_fenced"), ("t_open", "h_open")):
        db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "title": f"Hay {horse}",
                             "category": "feed", "status": "scheduled", "scheduled_at": now, "window_start": now,
                             "window_end": now, "linked_horse_ids": [horse]})
        r = client.post("/api/incidents/i_yard/care-exceptions", headers=h("mgr_other"),
                        json={"task_id": tid, "reason": "Gate broken, feeding held"})
        assert r.status_code == 200, r.text
    removed = client.get("/api/incidents/i_yard", headers=h("mgr_removed"))
    assert removed.status_code == 200, removed.text
    assert [row["task_id"] for row in removed.json()["care_exceptions"]] == ["t_open"]
    assert "t_fenced" not in removed.text and "h_fenced" not in removed.text
    other = client.get("/api/incidents/i_yard", headers=h("mgr_other")).json()
    assert sorted(row["task_id"] for row in other["care_exceptions"]) == ["t_fenced", "t_open"]


def test_the_reporters_own_export_shows_only_what_they_sent_about_that_horse(client, db):
    r = client.post("/api/incidents", headers=h("mgr_removed"), json={
        "horse_id": "h_fenced", "type": "injury", "title": "Limping", "description": "Off fore",
        "occurred_at": datetime.now(timezone.utc).isoformat()})
    assert r.status_code == 200, r.text
    db.incidents.update_one({"id": r.json()["id"]}, {"$set": {"status": "resolved", "updated_at": "2026-11-23T09:00Z"}})
    db.incidents.insert_one({"id": "i_mine_open", "barn_id": BARN, "horse_id": "h_open", "horse_name": "Open",
                             "type": "injury", "title": "Scrape", "description": "Scrape", "status": "resolved",
                             "occurred_at": "2026-11-23T08:00:00+00:00", "reported_by_user_id": "mgr_removed"})
    exported = client.get("/api/account/export", headers=h("mgr_removed"))
    assert exported.status_code == 200, exported.text
    rows = {row["id"]: row for row in exported.json()["incidents"]}
    fenced = rows[r.json()["id"]]
    assert fenced["title"] == "Limping" and fenced["horse_id"] == "h_fenced" and fenced["horse_name"] is None
    assert "status" not in fenced and "updated_at" not in fenced  # what others did since stays with the barn
    assert rows["i_mine_open"]["horse_name"] == "Open" and rows["i_mine_open"]["status"] == "resolved"  # as before


def test_the_fence_covers_every_horse_the_person_was_removed_from_past_a_thousand(client, db):
    """The shared fence (core/horse_scope.fenced_horse_ids) reads every such horse: a cap would leave the rest open."""
    from core.db import db as app_db
    from core.horse_scope import fenced_horse_ids
    db.horses.insert_many([{"id": f"h_many_{i:04d}", "barn_id": BARN, "name": f"Many {i}",
                            "removed_custodian_user_ids": ["groom_removed"]} for i in range(1001)])
    db.incidents.insert_one({"id": "i_last", "barn_id": BARN, "horse_id": "h_many_1000", "type": "injury",
                             "title": "The last one", "description": "Last", "status": "open",
                             "occurred_at": datetime.now(timezone.utc).isoformat(), "escalations": []})

    async def run():
        return await fenced_horse_ids(app_db, {"id": "groom_removed", "role": "groom", "barn_id": BARN})
    fenced = client.portal.call(run)
    assert len(fenced) == 1002 and "h_many_1000" in fenced and "h_fenced" in fenced  # 1001 here, plus the fixture's
    assert client.get("/api/incidents/i_last", headers=h("groom_removed")).status_code == 404
    assert "i_last" not in ids(client.get("/api/incidents", headers=h("groom_removed")).json())
