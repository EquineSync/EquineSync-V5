"""FF-06-R008-A: the barn corrects a vet record or an injury it entered, keeping every earlier version.

Behind HLC_FEATURES=clinical_corrections (core/clinical_corrections.py). Founder 14c and 14d (2026-11-09T01:54:27Z) and
answer 19 (2026-11-09T12:08:37Z); the lead's rulings Q1-Q4 and four conditions, 22 Nov 2026:
1. a row on the wrong horse reaches only barn staff with care access;
2. the AI week reads current values only;
3. provider reads show current values and the label, never the history's people or reasons;
4. with the switch off, today's create-only behaviour is unchanged.
A move, a sale or a share carries the label, kind, values and date, never the typed reason or any person.
Real app and Mongo.
"""
from __future__ import annotations

import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import clinical_corrections as cc, hlc_features
from core.auth import create_token

BARN = "barn_r008"
OTHER = "barn_r008_b"
VET = {"type": "exam", "title": "Lameness exam", "date": "2026-11-02", "vet_name": "Dr Ames",
       "notes": "Left fore", "document_url": "https://files.example.test/exam.pdf", "cost": 120}
INJURY = {"title": "Heel cut", "description": "Small cut", "status": "active", "severity": "mild"}


def _headers(uid, role, barn=BARN):
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


def _person(uid, role, barn=BARN):
    return {"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(), "role": role,
            "barn_id": barn, "email_verified": True, "account_status": "active", "role_status": "active",
            "minor_status": "adult"}


PEOPLE = {"manager": "barn_manager", "barn_owner": "barn_owner", "trainer_t": "trainer", "trainer_u": "trainer",
          "groom_g": "groom", "groom_h": "groom", "owner_o": "horse_owner", "vet_p": "veterinarian"}


@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")


def _seed(db):
    db.barns.insert_many([{"id": BARN, "name": "R008 Barn", "status": "active", "timezone": "America/Denver"},
                          {"id": OTHER, "name": "Other Barn", "status": "active", "timezone": "America/Denver"}])
    db.users.insert_many([_person(uid, role) for uid, role in PEOPLE.items()] + [_person("manager_x", "barn_manager", OTHER)])
    db.horses.insert_many([
        {"id": "h1", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": "owner_o", "trainer_id": "trainer_t"},
        {"id": "h2", "barn_id": BARN, "name": "Dasher", "status": "active", "owner_id": "owner_o"}])


def _as(uid):
    return _headers(uid, PEOPLE.get(uid, "barn_manager"))


def _vet(client, uid="groom_g", horse="h1", **over):
    made = client.post("/api/vet-records", headers=_as(uid), json={"horse_id": horse, **VET, **over})
    assert made.status_code == 200, made.text
    return made.json()["id"]


def _injury(client, uid="groom_g", horse="h1", **over):
    made = client.post("/api/injuries", headers=_as(uid), json={"horse_id": horse, **INJURY, **over})
    assert made.status_code == 200, made.text
    return made.json()["id"]


def _correct(client, uid, kind, rid, *, version=0, **body):
    return client.post(f"/api/{kind}/{rid}/correction", headers=_as(uid), json={"version": version, **body})


def _mark(client, uid, kind, rid, state, *, version=0, **body):
    return client.post(f"/api/{kind}/{rid}/marking", headers=_as(uid), json={"state": state, "version": version, **body})


# ---------------- Who may correct ----------------

@pytest.mark.parametrize("uid,allowed", [
    ("groom_g", True),        # recorded it
    ("manager", True),        # barn management
    ("barn_owner", True),     # barn management (answer 19)
    ("trainer_t", True),      # the horse's trainer (answer 19)
    ("groom_h", False),       # staff, but neither the recorder nor a care manager
    ("trainer_u", False),     # a trainer, not this horse's
    ("owner_o", False),       # owners never correct
    ("vet_p", False),         # a provider
])
def test_the_recorder_or_a_care_manager_corrects_a_vet_record_and_nobody_else(client, isolated_app_database,
                                                                             switched_on, uid, allowed):
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    answer = _correct(client, uid, "vet-records", rid, changes={"title": "Lameness re-check"},
                      reason="Typed the wrong visit name", evidence_on_file=True)
    if allowed:
        assert answer.status_code == 200, answer.text
        assert db.vet_records.find_one({"id": rid})["title"] == "Lameness re-check"
    else:
        assert answer.status_code in (403, 404), answer.text
        assert db.vet_records.find_one({"id": rid})["title"] == "Lameness exam"


def test_staff_at_another_barn_never_correct(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    answer = client.post(f"/api/vet-records/{rid}/correction", headers=_headers("manager_x", "barn_manager", OTHER),
                         json={"version": 0, "changes": {"title": "X"}, "reason": "x", "evidence_on_file": True})
    assert answer.status_code == 404, answer.text
    assert db.vet_records.find_one({"id": rid})["title"] == "Lameness exam"


def test_a_row_with_no_recorded_author_is_corrected_by_a_care_manager_only():
    row = {"id": "v1", "barn_id": BARN, "horse_id": "h1"}
    horse = {"id": "h1", "barn_id": BARN, "trainer_id": "trainer_t"}
    groom = {"id": "groom_g", "role": "groom", "barn_id": BARN}
    assert cc.refusal(groom, row, horse) == cc.NOT_YOURS
    assert cc.refusal({**groom, "id": None}, {**row, "created_by_user_id": None}, horse) == cc.NOT_YOURS
    assert cc.refusal({"id": "manager", "role": "barn_manager", "barn_id": BARN}, row, horse) is None
    assert cc.refusal({"id": "trainer_t", "role": "trainer", "barn_id": BARN}, row, horse) is None
    # a row another barn entered stays that barn's, even for this barn's management
    assert cc.refusal({"id": "manager", "role": "barn_manager", "barn_id": BARN}, {**row, "barn_id": OTHER}, horse) \
        == cc.NOT_YOURS


# ---------------- A correction ----------------

def test_a_correction_keeps_the_version_it_replaces_with_its_reason_evidence_and_who(client, isolated_app_database,
                                                                                     switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    answer = _correct(client, "manager", "vet-records", rid, changes={"date": "2026-11-03", "cost": 140},
                      reason="The invoice says the 3rd", evidence_on_file=True)
    assert answer.status_code == 200, answer.text
    row = db.vet_records.find_one({"id": rid}, {"_id": 0})
    assert (row["date"], row["cost"], row["correction_state"], row["correction_version"]) == ("2026-11-03", 140, "corrected", 1)
    entry = row["corrections"][0]
    assert entry["kind"] == "corrected"
    assert entry["before"] == {"date": "2026-11-02", "cost": 120} and entry["after"] == {"date": "2026-11-03", "cost": 140}
    assert entry["reason"] == "The invoice says the 3rd"
    assert (entry["evidence"], entry["evidence_url"]) == ("on_file", VET["document_url"])
    assert (entry["corrected_by_user_id"], entry["corrected_by_role"]) == ("manager", "barn_manager")
    assert entry["corrected_at"]
    assert (row["created_by_user_id"], row["created_by_name"]) == ("groom_g", "Groom G")   # the author stays
    # a second correction is kept as well, made from the version the person saw
    again = _correct(client, "groom_g", "vet-records", rid, version=1, changes={"vet_name": "Dr Amos"},
                     reason="Misspelt", evidence_url="https://files.example.test/invoice.pdf")
    assert again.status_code == 200, again.text
    row = db.vet_records.find_one({"id": rid}, {"_id": 0})
    assert [e["after"] for e in row["corrections"]] == [{"date": "2026-11-03", "cost": 140}, {"vet_name": "Dr Amos"}]
    assert row["correction_version"] == 2


def test_a_vet_record_correction_needs_the_original_document_and_an_injury_one_doesnt(client, isolated_app_database,
                                                                                       switched_on):
    db = isolated_app_database
    _seed(db)
    no_file = _vet(client, document_url=None)
    refused = _correct(client, "manager", "vet-records", no_file, changes={"title": "Re-check"}, reason="Typo",
                       evidence_on_file=True)
    assert refused.status_code == 422 and refused.json()["detail"] == cc.EVIDENCE_REQUIRED, refused.text
    for bad in ("javascript:alert(1)", "//evil.example/x", "data:text/html,x"):
        refused = _correct(client, "manager", "vet-records", no_file, changes={"title": "Re-check"}, reason="Typo",
                           evidence_url=bad)
        assert refused.status_code == 422 and refused.json()["detail"] == cc.EVIDENCE_LINK, bad
    assert db.vet_records.find_one({"id": no_file}).get("corrections") is None
    iid = _injury(client)
    fixed = _correct(client, "groom_g", "injuries", iid, changes={"severity": "moderate"}, reason="Picked the wrong level")
    assert fixed.status_code == 200, fixed.text
    assert db.injuries.find_one({"id": iid})["severity"] == "moderate"


@pytest.mark.parametrize("body,status,detail", [
    ({"changes": {"title": "Re-check"}, "evidence_on_file": True}, 422, cc.REASON_REQUIRED),
    ({"changes": {"title": "Re-check"}, "reason": "   ", "evidence_on_file": True}, 422, cc.REASON_REQUIRED),
    ({"changes": {"title": "Re-check"}, "reason": "x" * 501, "evidence_on_file": True}, 422, cc.REASON_TOO_LONG),
    ({"changes": {"title": "Lameness exam"}, "reason": "Same", "evidence_on_file": True}, 422, cc.NOTHING_CHANGED),
    ({"changes": {"horse_id": "h2"}, "reason": "Wrong horse", "evidence_on_file": True}, 422, "Only these can be corrected"),
    ({"changes": {"title": "Re-check"}, "reason": "Typo", "evidence_on_file": True, "version": 3}, 409, cc.CHANGED),
])
def test_a_correction_needs_a_reason_a_change_a_known_field_and_the_version_seen(client, isolated_app_database,
                                                                                  switched_on, body, status, detail):
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    body = {"version": 0, **body}
    answer = client.post(f"/api/vet-records/{rid}/correction", headers=_as("manager"), json=body)
    assert answer.status_code == status, answer.text
    if detail:
        assert answer.json()["detail"].startswith(detail)
    row = db.vet_records.find_one({"id": rid})
    assert row["title"] == "Lameness exam" and row["horse_id"] == "h1" and row.get("corrections") is None


def test_two_corrections_from_the_same_version_never_stack(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    assert _correct(client, "manager", "injuries", rid, changes={"title": "Heel cut, left hind"}, reason="Which leg").status_code == 200
    late = _correct(client, "groom_g", "injuries", rid, changes={"title": "Heel graze"}, reason="Smaller than written")
    assert late.status_code == 409 and late.json()["detail"] == cc.CHANGED, late.text
    row = db.injuries.find_one({"id": rid})
    assert row["title"] == "Heel cut, left hind" and len(row["corrections"]) == 1


# ---------------- Marking ----------------

@pytest.mark.parametrize("state", ["entered_in_error", "duplicate", "wrong_horse"])
def test_a_marked_entry_stays_labelled_with_its_replacement_and_cant_be_changed_again(client, isolated_app_database,
                                                                                    switched_on, state):
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    replacement = _vet(client, horse="h2" if state == "wrong_horse" else "h1")
    marked = _mark(client, "groom_g", "vet-records", rid, state, reason="Recorded twice by mistake", replaced_by=replacement)
    assert marked.status_code == 200, marked.text
    row = db.vet_records.find_one({"id": rid}, {"_id": 0})
    assert (row["correction_state"], row["replaced_by"], row["title"]) == (state, replacement, "Lameness exam")
    assert row["corrections"][0]["kind"] == state and row["corrections"][0]["reason"] == "Recorded twice by mistake"
    again = _correct(client, "manager", "vet-records", rid, version=1, changes={"title": "X"}, reason="x", evidence_on_file=True)
    assert again.status_code == 409 and "can't be corrected or marked again" in again.json()["detail"], again.text
    assert _mark(client, "manager", "vet-records", rid, "duplicate", version=1, reason="x").status_code == 409


def test_a_replacement_is_another_entry_in_use_at_this_barn(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    other_barn = "vet_other_barn"
    db.vet_records.insert_one({"id": other_barn, "barn_id": OTHER, "horse_id": "hx", "title": "There"})
    marked_one = _vet(client)
    assert _mark(client, "manager", "vet-records", marked_one, "duplicate", reason="Twice").status_code == 200
    for bad in (rid, other_barn, marked_one, "nothing_here", 7):
        refused = _mark(client, "manager", "vet-records", rid, "duplicate", reason="Twice", replaced_by=bad)
        assert refused.status_code == 422 and refused.json()["detail"] == cc.NOT_A_REPLACEMENT, (bad, refused.text)
    assert _mark(client, "manager", "vet-records", rid, "struck", reason="x").status_code == 422
    assert db.vet_records.find_one({"id": rid}).get("correction_state") is None


# ---------------- Readers ----------------

def _corrected_and_marked(client, db):
    """h1 has a corrected vet record, a vet record marked as on the wrong horse, and a corrected injury."""
    fixed = _vet(client)
    assert _correct(client, "manager", "vet-records", fixed, changes={"title": "Lameness re-check"},
                    reason="Typed the wrong visit, per Dr Ames", evidence_on_file=True).status_code == 200
    wrong = _vet(client, title="Dental float")
    right = _vet(client, horse="h2", title="Dental float")
    assert _mark(client, "groom_g", "vet-records", wrong, "wrong_horse", reason="This was Dasher's float",
                 replaced_by=right).status_code == 200
    injury = _injury(client)
    assert _correct(client, "trainer_t", "injuries", injury, changes={"status": "monitoring"},
                    reason="Groom Hal saw it was healing").status_code == 200
    return fixed, wrong, right, injury


def test_staff_read_the_current_entry_its_label_and_its_whole_history_with_what_they_may_do(client, isolated_app_database,
                                                                                           switched_on):
    db = isolated_app_database
    _seed(db)
    fixed, wrong, _right, injury = _corrected_and_marked(client, db)
    rows = {r["id"]: r for r in client.get("/api/vet-records?horse_id=h1", headers=_as("groom_g")).json()}
    assert rows[fixed]["title"] == "Lameness re-check" and rows[fixed]["correction_state"] == "corrected"
    assert rows[fixed]["corrections"][0]["reason"] == "Typed the wrong visit, per Dr Ames"
    assert rows[fixed]["corrections"][0]["corrected_by_name"] == "Manager"
    assert rows[wrong]["correction_state"] == "wrong_horse" and rows[wrong]["title"] == "Dental float"
    assert (rows[fixed]["can_correct"], rows[wrong]["can_correct"]) == (True, False)
    other_groom = {r["id"]: r for r in client.get("/api/vet-records?horse_id=h1", headers=_as("groom_h")).json()}
    assert other_groom[fixed]["can_correct"] is False
    injuries = {r["id"]: r for r in client.get("/api/injuries?horse_id=h1", headers=_as("manager")).json()}
    assert injuries[injury]["status"] == "monitoring" and injuries[injury]["can_correct"] is True


def test_the_owner_reads_the_current_entry_its_reasons_and_who_and_only_that_one_was_removed(client, isolated_app_database,
                                                                                            switched_on):
    db = isolated_app_database
    _seed(db)
    fixed, wrong, _right, _injury_id = _corrected_and_marked(client, db)
    rows = {r["id"]: r for r in client.get("/api/vet-records?horse_id=h1", headers=_as("owner_o")).json()}
    assert rows[fixed]["title"] == "Lameness re-check" and rows[fixed]["correction_state"] == "corrected"
    entry = rows[fixed]["corrections"][0]
    assert entry["reason"] == "Typed the wrong visit, per Dr Ames" and entry["before"] == {"title": "Lameness exam"}
    assert (entry["by_name"], entry["by_role"]) == ("Manager", "barn_manager")   # 14d
    assert "corrected_by_user_id" not in entry and "evidence_url" not in entry and "can_correct" not in rows[fixed]
    assert rows[wrong] == {"id": wrong, "horse_id": "h1", "correction_state": "wrong_horse"}   # condition 1
    summary = client.get("/api/horse-ledger/h1/owner-summary", headers=_as("owner_o"))
    assert summary.status_code == 200, summary.text
    assert "Dental float" not in summary.text and "This was Dasher" not in summary.text
    shown = {r["id"]: r for r in summary.json()["visible_sections"]["health"]["vet_records_recent"]}
    assert shown[fixed]["corrections"][0]["reason"] == "Typed the wrong visit, per Dr Ames"
    assert shown[wrong] == {"id": wrong, "horse_id": "h1", "correction_state": "wrong_horse"}


def test_without_historical_attribution_the_owner_reads_the_history_without_who(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections")
    db = isolated_app_database
    _seed(db)
    fixed, _wrong, _right, _injury_id = _corrected_and_marked(client, db)
    rows = {r["id"]: r for r in client.get("/api/vet-records?horse_id=h1", headers=_as("owner_o")).json()}
    entry = rows[fixed]["corrections"][0]
    assert entry["reason"] == "Typed the wrong visit, per Dr Ames" and "by_name" not in entry


def _granted(db, horse_id):
    from core import horse_ledger_grants as hlg

    async def view():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            horse = await mongo[db.name].horses.find_one({"id": horse_id}, {"_id": 0})
            return await hlg.compose_granted_view(mongo[db.name], horse, {"id": "g1", "category": "provider", "redactions": []})
        finally:
            mongo.close()
    return asyncio.run(view())


def test_a_share_carries_the_label_and_values_never_the_reason_or_who_and_nothing_on_the_wrong_horse(
        client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    fixed, wrong, _right, injury = _corrected_and_marked(client, db)
    shared = _granted(db, "h1")
    vets = {r["id"]: r for r in shared["health"]["vet_records"]}
    assert wrong not in vets and "Dental float" not in str(shared)
    assert vets[fixed]["title"] == "Lameness re-check" and vets[fixed]["correction_state"] == "corrected"
    when = db.vet_records.find_one({"id": fixed})["corrections"][0]["corrected_at"]
    assert when and vets[fixed]["corrections"] == [{"kind": "corrected", "at": when,
                                                    "before": {"title": "Lameness exam"}, "after": {"title": "Lameness re-check"}}]
    text = str(shared)
    for private in ("Typed the wrong visit", "Groom Hal", "Manager", "corrected_by", "evidence", "replaced_by"):
        assert private not in text, private
    assert {r["id"]: r for r in shared["health"]["injuries"]}[injury]["status"] == "monitoring"


def test_a_move_carries_the_label_and_values_never_the_reason_or_who_and_not_the_wrong_horse_row(
        client, isolated_app_database, switched_on):
    from core import horse_moves
    db = isolated_app_database
    _seed(db)
    fixed, wrong, _right, injury = _corrected_and_marked(client, db)

    async def move():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await horse_moves.carry_health_history(mongo[db.name], "h1", BARN, OTHER, now="2026-11-23T00:00:00+00:00",
                                                          stamp={"carried_from_move_id": "mv1"})
        finally:
            mongo.close()
    carried = asyncio.run(move())
    assert carried["vet_records"] == 1 and carried["injuries"] == 1
    there = db.vet_records.find_one({"barn_id": OTHER, "carried_origin_id": fixed}, {"_id": 0})
    assert there["title"] == "Lameness re-check" and there["correction_state"] == "corrected"
    when = db.vet_records.find_one({"id": fixed})["corrections"][0]["corrected_at"]
    assert when and there["corrections"] == [{"kind": "corrected", "at": when,
                                              "before": {"title": "Lameness exam"}, "after": {"title": "Lameness re-check"}}]
    assert db.vet_records.count_documents({"barn_id": OTHER, "carried_origin_id": wrong}) == 0
    moved_injury = db.injuries.find_one({"barn_id": OTHER, "carried_origin_id": injury}, {"_id": 0})
    for row in (there, moved_injury):
        text = str(row)
        for private in ("Typed the wrong visit", "Groom Hal", "corrected_by", "evidence", "replaced_by"):
            assert private not in text, private


def test_the_ai_week_reads_current_values_only_and_no_marked_entry(client, isolated_app_database, switched_on):
    from core import ai_horse_week
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    db = isolated_app_database
    _seed(db)
    fixed, wrong, _right, injury = _corrected_and_marked(client, db)
    # Yesterday in the barn's own zone: inside the week however close to midnight the test runs.
    yesterday = (datetime.now(ZoneInfo("America/Denver")).date() - timedelta(days=1)).isoformat()
    db.vet_records.update_many({"horse_id": "h1"}, {"$set": {"date": yesterday}})
    error = _injury(client, title="Kicked rail")
    assert _mark(client, "manager", "injuries", error, "entered_in_error", reason="No injury").status_code == 200
    owner = db.users.find_one({"id": "owner_o"}, {"_id": 0})

    async def week():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await ai_horse_week.sources(mongo[db.name], owner, "h1")
        finally:
            mongo.close()
    found = asyncio.run(week())
    ids = {r["id"] for r in found["sources"]}
    assert f"vet:{fixed}" in ids and f"injury:{injury}" in ids
    assert f"vet:{wrong}" not in ids and f"injury:{error}" not in ids
    text = str(found)
    for private in ("Dental float", "Kicked rail", "Typed the wrong visit", "Groom Hal", "corrections", "Lameness exam"):
        assert private not in text, private


def _provider_grant(db):
    db.horse_provider_assignments.insert_one({"id": "pa1", "status": "active", "provider_user_id": "vet_p",
                                              "horse_id": "h1", "barn_id": BARN, "category": "vet"})


def test_a_provider_reads_current_values_and_the_label_never_the_history_and_nothing_on_the_wrong_horse(
        client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    fixed, wrong, _right, _injury_id = _corrected_and_marked(client, db)
    _provider_grant(db)
    listed = client.get("/api/vet-records?horse_id=h1", headers=_as("vet_p"))
    assert listed.status_code == 200, listed.text
    rows = {r["id"]: r for r in listed.json()}
    assert wrong not in rows and rows[fixed]["title"] == "Lameness re-check" and rows[fixed]["correction_state"] == "corrected"
    assert "corrections" not in rows[fixed]
    center = client.get("/api/service-provider/operating-center", headers=_as("vet_p"))
    assert center.status_code == 200, center.text
    assert "Dental float" not in center.text and "Typed the wrong visit" not in center.text
    recent = {r["id"]: r for r in center.json()["recent_vet_records"]}
    assert recent[fixed]["correction_state"] == "corrected" and "corrections" not in recent[fixed]
    from core import provider_reports
    assert "correction_state" in provider_reports.CARE_COLUMNS


def test_a_sales_critical_items_and_the_barns_injury_count_leave_out_marked_injuries(client, isolated_app_database,
                                                                                     switched_on):
    from core import horse_transfer_continuity as htc
    db = isolated_app_database
    _seed(db)
    kept = _injury(client)
    error = _injury(client, title="Kicked rail")
    assert _mark(client, "manager", "injuries", error, "entered_in_error", reason="No injury").status_code == 200
    horse = db.horses.find_one({"id": "h1"}, {"_id": 0})

    async def items():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await htc.critical_items(mongo[db.name], horse)
        finally:
            mongo.close()
    labels = {i["id"] for i in asyncio.run(items())}
    assert f"injury:{kept}" in labels and f"injury:{error}" not in labels


def test_a_merge_leaves_authorship_and_corrections_alone():
    from core.horse_merge_run import rewrite_row
    row = {"id": "v1", "horse_id": "h_dup", "created_by_user_id": "groom_g", "created_by_name": "Groom G",
           "correction_state": "corrected", "corrections": [{"kind": "corrected", "corrected_by_user_id": "manager"}]}
    changes = rewrite_row(row, ("horse_id", "horse_ids"), "h_dup", "h_keep")
    assert [c["path"] for c in changes] == ["horse_id"]   # only the reference; nothing else on the row is read or rewritten


# ---------------- Switch off ----------------

def test_with_the_switch_off_records_are_create_only_and_read_as_before(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "historical_attribution")
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    iid = _injury(client)
    for kind, row_id in (("vet-records", rid), ("injuries", iid)):
        assert _correct(client, "manager", kind, row_id, changes={"title": "X"}, reason="x", evidence_on_file=True).status_code == 404
        assert _mark(client, "manager", kind, row_id, "duplicate", reason="x").status_code == 404
    rows = client.get("/api/vet-records?horse_id=h1", headers=_as("manager")).json()
    assert [r["title"] for r in rows] == ["Lameness exam"] and "can_correct" not in rows[0]
    assert "correction_state" not in rows[0] and "corrections" not in rows[0]


def test_the_staff_ledger_shows_staff_the_whole_row_and_the_owner_only_that_one_was_removed(client, isolated_app_database,
                                                                                          switched_on):
    db = isolated_app_database
    _seed(db)
    fixed, wrong, _right, _injury_id = _corrected_and_marked(client, db)
    staff = {r["id"]: r for r in client.get("/api/horse-ledger/h1", headers=_as("manager")).json()["health"]["vet_records_recent"]}
    assert staff[wrong]["title"] == "Dental float" and staff[wrong]["corrections"][0]["reason"] == "This was Dasher's float"
    page = client.get("/api/horse-ledger/h1", headers=_as("owner_o"))
    assert page.status_code == 200, page.text
    owner = {r["id"]: r for r in page.json()["health"]["vet_records_recent"]}
    assert owner[wrong] == {"id": wrong, "horse_id": "h1", "correction_state": "wrong_horse"}
    assert owner[fixed]["corrections"][0]["reason"] == "Typed the wrong visit, per Dr Ames"
    assert "Dental float" not in page.text and "corrected_by_user_id" not in page.text


def test_the_barns_active_injury_count_leaves_out_an_injury_marked_as_never_real(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    _injury(client)
    error = _injury(client, title="Kicked rail")
    counted = client.get("/api/dashboard/summary", headers=_as("manager"))
    assert counted.status_code == 200, counted.text
    assert counted.json()["active_injuries"] == 2
    assert _mark(client, "manager", "injuries", error, "entered_in_error", reason="No injury").status_code == 200
    assert client.get("/api/dashboard/summary", headers=_as("manager")).json()["active_injuries"] == 1


def test_a_providers_care_report_leaves_out_the_wrong_horse_row_and_carries_the_label(client, isolated_app_database,
                                                                                     switched_on):
    from core import provider_reports
    db = isolated_app_database
    _seed(db)
    fixed, wrong, _right, _injury_id = _corrected_and_marked(client, db)
    _provider_grant(db)
    provider = db.users.find_one({"id": "vet_p"}, {"_id": 0})

    async def sheets():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await provider_reports.build_family_sheets(mongo[db.name], provider, "care")
        finally:
            mongo.close()
    built, _meta = asyncio.run(sheets())
    vets = next(s for s in built if "vet" in str(s).lower())
    text = str(vets)
    assert fixed in text and wrong not in text and "Dental float" not in text
    assert "corrected" in text and "Typed the wrong visit" not in text and "corrections" not in text


# ---------------- Feature modules (lead ruling L4) ----------------

def _case(client, uid="groom_g", module="injury-tracking", **data):
    body = {"horse_name": "Comet", "case_title": "Heel", "status": "open", **data} if module == "injury-tracking" else \
        {"horse_name": "Comet", "document_type": "vet_report", "notes": "Annual", **data}
    made = client.post(f"/api/feature-modules/{module}/records", headers=_as(uid), json={"data": body})
    assert made.status_code in (200, 201), made.text
    return made.json()


def _patch(client, uid, record, module="injury-tracking", **body):
    return client.patch(f"/api/feature-modules/{module}/records/{record['id']}", headers=_as(uid), json=body)


@pytest.mark.parametrize("module", ["injury-tracking", "health-documents"])
def test_a_health_module_change_is_a_correction_by_the_recorder_or_a_care_manager_with_a_reason(
        client, isolated_app_database, switched_on, module):
    db = isolated_app_database
    _seed(db)
    collection = "injury_lameness_cases" if module == "injury-tracking" else "health_documents"
    record = _case(client, module=module)
    change = {"notes": "Healing well"}
    refused = _patch(client, "groom_h", record, module, data=change, reason="x", seen_updated_at=record["updated_at"])
    assert refused.status_code == 403 and refused.json()["detail"] == cc.NOT_YOURS, refused.text
    assert _patch(client, "trainer_u", record, module, data=change, reason="x",
                  seen_updated_at=record["updated_at"]).status_code == 403
    no_reason = _patch(client, "groom_g", record, module, data=change, seen_updated_at=record["updated_at"])
    assert no_reason.status_code == 422 and no_reason.json()["detail"] == cc.REASON_REQUIRED, no_reason.text
    unseen = _patch(client, "groom_g", record, module, data=change, reason="Update")
    assert unseen.status_code == 409 and unseen.json()["detail"] == cc.CHANGED, unseen.text
    assert db[collection].find_one({"id": record["id"]}).get("corrections") is None
    done = _patch(client, "groom_g", record, module, data=change, reason="It's healing",
                  seen_updated_at=record["updated_at"])
    assert done.status_code == 200, done.text
    row = db[collection].find_one({"id": record["id"]}, {"_id": 0})
    assert row["data"]["notes"] == "Healing well" and row["correction_state"] == "corrected"
    entry = row["corrections"][0]
    assert (entry["kind"], entry["after"], entry["reason"], entry["corrected_by_user_id"]) == \
        ("corrected", {"notes": "Healing well"}, "It's healing", "groom_g")
    assert entry["before"] == {"notes": record["data"].get("notes")}
    # the horse's trainer and barn management may too, from the version they saw
    for uid in ("trainer_t", "manager"):
        current = db[collection].find_one({"id": record["id"]}, {"_id": 0})
        assert _patch(client, uid, record, module, data={"notes": f"Seen by {uid}"}, reason="Checked",
                      seen_updated_at=current["updated_at"]).status_code == 200, uid
    assert len(db[collection].find_one({"id": record["id"]})["corrections"]) == 3
    listed = client.get(f"/api/feature-modules/{module}", headers=_as("groom_h")).json()
    assert listed["corrections_enabled"] is True
    assert {r["id"]: r["can_correct"] for r in listed["records"]}[record["id"]] is False


def test_with_the_switch_off_a_health_module_record_is_overwritten_in_place_as_before(client, isolated_app_database,
                                                                                    monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "historical_attribution")
    db = isolated_app_database
    _seed(db)
    record = _case(client)
    changed = _patch(client, "groom_h", record, data={"status": "resolved"})
    assert changed.status_code == 200, changed.text
    row = db.injury_lameness_cases.find_one({"id": record["id"]})
    assert row["data"]["status"] == "resolved" and "corrections" not in row and "correction_state" not in row
    listed = client.get("/api/feature-modules/injury-tracking", headers=_as("groom_h")).json()
    assert "corrections_enabled" not in listed and "can_correct" not in listed["records"][0]


def test_a_correction_that_meets_another_one_landing_first_is_refused_and_nothing_stacks(client, isolated_app_database,
                                                                                       switched_on):
    """Two people read the same version; one saves first. The other's write finds the version moved and is refused,
    however late it read the row."""
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    stale = db.injuries.find_one({"id": rid}, {"_id": 0})
    assert _correct(client, "manager", "injuries", rid, changes={"title": "Heel cut, left hind"}, reason="Which leg").status_code == 200
    manager = db.users.find_one({"id": "manager"}, {"_id": 0})
    horse = db.horses.find_one({"id": "h1"}, {"_id": 0})
    from fastapi import HTTPException

    async def late():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await cc.correct(mongo[db.name], manager, "injuries", stale, horse, values={"title": "Heel graze"},
                                    reason="Smaller", expected_version=0, now="2026-11-23T00:00:00+00:00")
        finally:
            mongo.close()
    with pytest.raises(HTTPException) as refused:
        asyncio.run(late())
    assert refused.value.status_code == 409 and refused.value.detail == cc.CHANGED
    row = db.injuries.find_one({"id": rid})
    assert row["title"] == "Heel cut, left hind" and len(row["corrections"]) == 1


def test_a_reader_who_isnt_the_owner_side_reads_the_history_without_reasons_or_people(client, isolated_app_database,
                                                                                    switched_on):
    """Barn management previewing the owner's page doesn't read as the owner, so the history it shows carries values
    and dates only, as a lessee's or a rider's would."""
    db = isolated_app_database
    _seed(db)
    fixed, wrong, _right, _injury_id = _corrected_and_marked(client, db)
    preview = client.get("/api/horse-ledger/h1/owner-summary", headers=_as("manager"))
    assert preview.status_code == 200, preview.text
    shown = {r["id"]: r for r in preview.json()["visible_sections"]["health"]["vet_records_recent"]}
    when = db.vet_records.find_one({"id": fixed})["corrections"][0]["corrected_at"]
    assert when and shown[fixed]["corrections"] == [{"kind": "corrected", "at": when,
                                                     "before": {"title": "Lameness exam"}, "after": {"title": "Lameness re-check"}}]
    assert shown[wrong] == {"id": wrong, "horse_id": "h1", "correction_state": "wrong_horse"}


def test_a_trainer_corrects_a_module_record_only_where_its_horse_name_is_theirs_alone(client, isolated_app_database,
                                                                                     switched_on):
    """A module record names its horse by text. Where two live horses at the barn share that name, the record can't be
    tied to the trainer's horse, so the trainer isn't its care manager there."""
    db = isolated_app_database
    _seed(db)
    record = _case(client)
    db.horses.insert_one({"id": "h3", "barn_id": BARN, "name": "comet", "status": "active", "owner_id": "owner_o"})
    refused = _patch(client, "trainer_t", record, data={"notes": "x"}, reason="x", seen_updated_at=record["updated_at"])
    assert refused.status_code == 403, refused.text
    db.horses.update_one({"id": "h3"}, {"$set": {"lifecycle_state": "merged"}})   # a merged profile isn't a live horse
    assert _patch(client, "trainer_t", record, data={"notes": "x"}, reason="x",
                  seen_updated_at=record["updated_at"]).status_code == 200


def test_a_carried_copy_keeps_each_versions_date_wherever_it_is_read_after(client, isolated_app_database, switched_on):
    """A corrected record moved to another barn: its copy's history is read again by a share there, by the owner there
    and by a second move, and each still shows when every earlier version was replaced."""
    from core import horse_moves
    db = isolated_app_database
    _seed(db)
    fixed, _wrong, _right, _injury_id = _corrected_and_marked(client, db)
    when = db.vet_records.find_one({"id": fixed})["corrections"][0]["corrected_at"]

    async def move(source, destination, stamp):
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await horse_moves.carry_health_history(mongo[db.name], "h1", source, destination, now="2026-11-23T00:00:00+00:00",
                                                   stamp=stamp)
        finally:
            mongo.close()
    asyncio.run(move(BARN, OTHER, {"carried_from_move_id": "mv1"}))
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": OTHER}})
    copy = db.vet_records.find_one({"barn_id": OTHER, "carried_origin_id": fixed}, {"_id": 0})
    shared = {r["id"]: r for r in _granted(db, "h1")["health"]["vet_records"]}
    assert shared[copy["id"]]["corrections"][0]["at"] == when
    owner = cc.for_the_owner_side([copy], owner_side={"h1"}, names=True)[0]
    assert owner["corrections"][0]["at"] == when
    db.barns.insert_one({"id": "barn_r008_c", "name": "Third", "status": "active", "timezone": "America/Denver"})
    asyncio.run(move(OTHER, "barn_r008_c", {"carried_from_move_id": "mv2"}))
    again = db.vet_records.find_one({"barn_id": "barn_r008_c", "carried_origin_id": fixed}, {"_id": 0})
    assert again["corrections"][0]["at"] == when


def test_the_owner_portals_health_documents_carry_a_correction_without_its_reason_or_who(client, isolated_app_database,
                                                                                         switched_on):
    db = isolated_app_database
    _seed(db)
    record = _case(client, module="health-documents")
    db.health_documents.update_one({"id": record["id"]}, {"$set": {"horse_id": "h1"}})
    current = db.health_documents.find_one({"id": record["id"]}, {"_id": 0})
    assert _patch(client, "groom_g", record, "health-documents", data={"notes": "Renewed"}, reason="Owner disputed the date",
                  seen_updated_at=current["updated_at"]).status_code == 200
    portal = client.get("/api/owner-portal/health-documents", headers=_as("owner_o"))
    assert portal.status_code == 200, portal.text
    rows = {r["id"]: r for r in portal.json()}
    assert rows[record["id"]]["correction_state"] == "corrected"
    assert rows[record["id"]]["corrections"][0]["after"] == {"notes": "Renewed"}
    for private in ("Owner disputed", "corrected_by", "correction_version"):
        assert private not in portal.text, private
    assert set(rows[record["id"]]["corrections"][0]) == {"kind", "at", "before", "after"}   # no person, no reason
    staff = client.get("/api/owner-portal/health-documents", headers=_as("manager")).json()
    assert {r["id"]: r for r in staff}[record["id"]]["corrections"][0]["reason"] == "Owner disputed the date"


def test_archiving_a_health_module_record_needs_the_same_people_with_the_switch_on(client, isolated_app_database,
                                                                                  switched_on):
    db = isolated_app_database
    _seed(db)
    record = _case(client)
    refused = client.delete(f"/api/feature-modules/injury-tracking/records/{record['id']}", headers=_as("groom_h"))
    assert refused.status_code == 403 and refused.json()["detail"] == cc.NOT_YOURS, refused.text
    assert not db.injury_lameness_cases.find_one({"id": record["id"]}).get("archived_at")
    assert client.delete(f"/api/feature-modules/injury-tracking/records/{record['id']}", headers=_as("groom_g")).status_code == 200
    assert db.injury_lameness_cases.find_one({"id": record["id"]}).get("archived_at")


def test_with_the_switch_off_anyone_with_health_write_still_archives_a_module_record(client, isolated_app_database,
                                                                                     monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "historical_attribution")
    db = isolated_app_database
    _seed(db)
    record = _case(client)
    assert client.delete(f"/api/feature-modules/injury-tracking/records/{record['id']}", headers=_as("groom_h")).status_code == 200


def test_the_module_list_tells_the_horses_trainer_they_may_correct_its_records(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    record = _case(client)
    other = _case(client, horse_name="Dasher")
    listed = {r["id"]: r["can_correct"] for r in
              client.get("/api/feature-modules/injury-tracking", headers=_as("trainer_t")).json()["records"]}
    assert (listed[record["id"]], listed[other["id"]]) == (True, False)


def test_the_module_list_reads_the_barns_horses_once_for_a_trainer_whatever_its_length(client, isolated_app_database,
                                                                                      switched_on, monkeypatch):
    db = isolated_app_database
    _seed(db)
    for title in ("Heel", "Hock", "Back"):
        _case(client, case_title=title)
    real = cc.live_horses
    calls = []

    async def counted(db_, barn_id):
        calls.append(barn_id)
        return await real(db_, barn_id)
    monkeypatch.setattr(cc, "live_horses", counted)
    listed = client.get("/api/feature-modules/injury-tracking", headers=_as("trainer_t")).json()["records"]
    assert len(listed) == 3 and all(r["can_correct"] for r in listed)
    assert calls == [BARN]   # once for the list, never once per record


def test_a_module_reader_never_reads_a_correction_version():
    rows = cc.for_a_module_reader([{"id": "r1", "correction_version": 2, "data": {}},
                                   {"id": "r2", "correction_version": 1, "corrections": [{"kind": "corrected", "reason": "x"}]}])
    assert all("correction_version" not in r for r in rows)


def test_two_markings_naming_each_other_never_both_commit(client, isolated_app_database, switched_on):
    """A marked as a duplicate of B while B is marked as a duplicate of A: at most one commits, so an entry still in use
    always stands for the pair (CodeRabbit). The replacement is claimed in the marking's own transaction."""
    from fastapi import HTTPException
    db = isolated_app_database
    _seed(db)
    a, b = _vet(client), _vet(client, title="Dental float")
    rows = {rid: db.vet_records.find_one({"id": rid}, {"_id": 0}) for rid in (a, b)}
    manager = db.users.find_one({"id": "manager"}, {"_id": 0})
    horse = db.horses.find_one({"id": "h1"}, {"_id": 0})

    async def both():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            async def one(rid, other):
                try:
                    await cc.mark(mongo[db.name], manager, "vet_records", rows[rid], horse, state="duplicate",
                                  reason="Recorded twice", replaced_by=other, expected_version=0,
                                  now="2026-11-23T00:00:00+00:00")
                    return 200
                except HTTPException as exc:
                    return exc.status_code
            return await asyncio.gather(one(a, b), one(b, a))
        finally:
            mongo.close()
    answers = asyncio.run(both())
    marked = [rid for rid in (a, b) if db.vet_records.find_one({"id": rid}).get("correction_state") == "duplicate"]
    assert len(marked) == 1 and sorted(answers)[0] == 200 and sorted(answers)[1] in (409, 422), answers
    kept = ({a, b} - set(marked)).pop()
    assert db.vet_records.find_one({"id": kept})["replaces"] == marked   # the replacement names what it replaces


def test_what_a_replacement_replaces_stays_with_the_barns_staff(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    old, new = _vet(client), _vet(client, title="Lameness exam, again")
    assert _mark(client, "manager", "vet-records", old, "duplicate", reason="Twice", replaced_by=new).status_code == 200
    staff = {r["id"]: r for r in client.get("/api/vet-records?horse_id=h1", headers=_as("manager")).json()}
    assert staff[new]["replaces"] == [old]
    owner = {r["id"]: r for r in client.get("/api/vet-records?horse_id=h1", headers=_as("owner_o")).json()}
    assert "replaces" not in owner[new]
    assert "replaces" not in {r["id"]: r for r in _granted(db, "h1")["health"]["vet_records"]}[new]


def test_a_replacement_named_since_it_was_read_cant_be_marked_from_that_read(client, isolated_app_database, switched_on):
    """B was read at version 0; A was then marked as replaced by B. Marking B from the version read before the claim is
    refused as changed, so a pair is never left with both entries out of use by a marking made unseen."""
    db = isolated_app_database
    _seed(db)
    a, b = _vet(client), _vet(client, title="Dental float")
    assert _mark(client, "manager", "vet-records", a, "duplicate", reason="Twice", replaced_by=b).status_code == 200
    stale = _mark(client, "groom_g", "vet-records", b, "entered_in_error", version=0, reason="Never happened")
    assert stale.status_code == 409 and stale.json()["detail"] == cc.CHANGED, stale.text
    assert db.vet_records.find_one({"id": b}).get("correction_state") is None


def test_a_blank_and_nothing_are_the_same_so_neither_is_recorded_as_a_correction(client, isolated_app_database,
                                                                                   switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _vet(client, notes="")
    only_blank = _correct(client, "manager", "vet-records", rid, changes={"notes": None}, reason="Clear it",
                          evidence_on_file=True)
    assert only_blank.status_code == 422 and only_blank.json()["detail"] == cc.NOTHING_CHANGED, only_blank.text
    fixed = _correct(client, "manager", "vet-records", rid, changes={"notes": None, "title": "Re-check"}, reason="Typo",
                     evidence_on_file=True)
    assert fixed.status_code == 200, fixed.text
    assert db.vet_records.find_one({"id": rid})["corrections"][0]["after"] == {"title": "Re-check"}


def test_a_module_record_cleared_where_it_was_already_blank_records_no_correction(client, isolated_app_database,
                                                                                   switched_on):
    db = isolated_app_database
    _seed(db)
    record = _case(client)   # no notes, no care plan
    same = _patch(client, "groom_g", record, data={"notes": "", "care_plan": None}, reason="Tidy",
                  seen_updated_at=record["updated_at"])
    assert same.status_code == 200, same.text
    row = db.injury_lameness_cases.find_one({"id": record["id"]})
    assert "corrections" not in row and "correction_state" not in row


def test_a_replacement_whose_version_is_stored_as_null_can_still_be_claimed(client, isolated_app_database, switched_on):
    """version() and _at_version() read a null correction_version as 0, so the claim does too: it moves the version on
    from 0 instead of failing to add to a null. A null list of what it replaces starts empty."""
    db = isolated_app_database
    _seed(db)
    a, b = _vet(client), _vet(client, title="Dental float")
    db.vet_records.update_one({"id": b}, {"$set": {"correction_version": None, "replaces": None}})
    marked = _mark(client, "manager", "vet-records", a, "duplicate", reason="Twice", replaced_by=b)
    assert marked.status_code == 200, marked.text
    row = db.vet_records.find_one({"id": b})
    assert (row["replaces"], row["correction_version"]) == ([a], 1)


def test_a_replacement_keeps_every_entry_it_replaces(client, isolated_app_database, switched_on):
    """Two entries marked as duplicates of the same one: the replacement names both, in the order they were marked,
    and its version moves on once for each."""
    db = isolated_app_database
    _seed(db)
    a, c, b = _vet(client), _vet(client, title="Again"), _vet(client, title="Dental float")
    assert _mark(client, "manager", "vet-records", a, "duplicate", reason="Twice", replaced_by=b).status_code == 200
    assert _mark(client, "manager", "vet-records", c, "duplicate", reason="Three times", replaced_by=b).status_code == 200
    row = db.vet_records.find_one({"id": b})
    assert (row["replaces"], row["correction_version"]) == ([a, c], 2)


def test_a_replacement_claim_reads_the_stored_version_as_the_guard_does(client, isolated_app_database, switched_on):
    """Anything but a positive whole number is version 0 to version(), so the claim moves it on to 1; a whole number,
    however it's stored, moves on by one. The guard and the claim never disagree."""
    db = isolated_app_database
    _seed(db)
    for stored, after in ((True, 1), (-1, 1), (2.5, 1), ("3", 1), (4, 5), (2 ** 40, 2 ** 40 + 1)):
        a, b = _vet(client), _vet(client, title="Dental float")
        db.vet_records.update_one({"id": b}, {"$set": {"correction_version": stored}})
        assert cc.version(db.vet_records.find_one({"id": b})) == after - 1, stored
        marked = _mark(client, "manager", "vet-records", a, "duplicate", reason="Twice", replaced_by=b)
        assert marked.status_code == 200, (stored, marked.text)
        assert db.vet_records.find_one({"id": b})["correction_version"] == after, stored


def test_a_replacement_records_the_id_it_replaces_as_written(client, isolated_app_database, switched_on):
    """The id goes into the claim as a value: one that looks like a field name is never read as the replacement's own
    field."""
    db = isolated_app_database
    _seed(db)
    a, b = _vet(client), _vet(client, title="Dental float")
    db.vet_records.update_one({"id": a}, {"$set": {"id": "$title"}})
    marked = _mark(client, "manager", "vet-records", "$title", "duplicate", reason="Twice", replaced_by=b)
    assert marked.status_code == 200, marked.text
    assert db.vet_records.find_one({"id": b})["replaces"] == ["$title"]


def test_two_markings_of_one_entry_naming_one_replacement_claim_it_once(client, isolated_app_database, switched_on):
    """Both read A before either marks it. The later is refused as changed, and its claim on B rolls back with it, so B
    names A once and its version moves on once."""
    from fastapi import HTTPException
    db = isolated_app_database
    _seed(db)
    a, b = _vet(client), _vet(client, title="Dental float")
    row = db.vet_records.find_one({"id": a}, {"_id": 0})
    manager = db.users.find_one({"id": "manager"}, {"_id": 0})
    horse = db.horses.find_one({"id": "h1"}, {"_id": 0})

    async def both():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            async def one():
                try:
                    await cc.mark(mongo[db.name], manager, "vet_records", row, horse, state="duplicate",
                                  reason="Recorded twice", replaced_by=b, expected_version=0,
                                  now="2026-11-23T00:00:00+00:00")
                    return 200
                except HTTPException as exc:
                    return exc.status_code
            return await asyncio.gather(one(), one())
        finally:
            mongo.close()
    answers = asyncio.run(both())
    assert sorted(answers) == [200, 409], answers
    kept = db.vet_records.find_one({"id": b})
    assert (kept["replaces"], kept["correction_version"]) == ([a], 1)
    assert len(db.vet_records.find_one({"id": a})["corrections"]) == 1


def test_a_marking_names_only_a_replacement_the_person_marking_could_correct(client, isolated_app_database, switched_on):
    """CodeRabbit (security): claiming a replacement changes what it records and moves its version on, so whoever marks
    must be able to correct it too. Anything else is refused as an entry that isn't there would be, and left alone."""
    db = isolated_app_database
    _seed(db)
    a, b = _vet(client), _vet(client, uid="groom_h", title="Dental float")   # groom_g recorded a, groom_h recorded b
    refused = _mark(client, "groom_g", "vet-records", a, "duplicate", reason="Twice", replaced_by=b)
    assert refused.status_code == 422 and refused.json()["detail"] == cc.NOT_A_REPLACEMENT, refused.text
    left = db.vet_records.find_one({"id": b})
    assert "replaces" not in left and cc.version(left) == 0
    assert db.vet_records.find_one({"id": a}).get("correction_state") is None
    assert _mark(client, "manager", "vet-records", a, "duplicate", reason="Twice", replaced_by=b).status_code == 200


def test_a_duplicate_is_replaced_on_its_own_horse_and_a_wrong_horse_entry_on_another(client, isolated_app_database,
                                                                                    switched_on):
    """The replacement link reaches the entry's own readers, so it points to an entry on a horse they read: a duplicate
    or an entry made in error is replaced on the same horse, and one recorded on the wrong horse on another."""
    db = isolated_app_database
    _seed(db)
    a, same, other = _vet(client), _vet(client, title="Again"), _vet(client, horse="h2", title="Dental float")
    for state in ("duplicate", "entered_in_error"):
        r = _mark(client, "manager", "vet-records", a, state, reason="Why", replaced_by=other)
        assert r.status_code == 422 and r.json()["detail"] == cc.REPLACED_ON_THE_SAME_HORSE, (state, r.text)
    r = _mark(client, "manager", "vet-records", a, "wrong_horse", reason="Why", replaced_by=same)
    assert r.status_code == 422 and r.json()["detail"] == cc.REPLACED_ON_ANOTHER_HORSE, r.text
    t = _mark(client, "trainer_t", "vet-records", a, "wrong_horse", reason="Why", replaced_by=other)   # not Dasher's trainer
    assert t.status_code == 422 and t.json()["detail"] == cc.NOT_A_REPLACEMENT, t.text
    assert all("replaces" not in db.vet_records.find_one({"id": x}) for x in (same, other))
    assert db.vet_records.find_one({"id": a}).get("correction_state") is None
    ok = _mark(client, "manager", "vet-records", a, "wrong_horse", reason="Comet's, not Dasher's", replaced_by=other)
    assert ok.status_code == 200, ok.text
    assert db.vet_records.find_one({"id": other})["replaces"] == [a]


def test_a_replacement_on_a_horse_whose_owner_removed_the_person_marking_reads_as_not_there(client, isolated_app_database,
                                                                                          switched_on):
    """FD-27: the entry being marked is read through the care fence, so the replacement is too, before and in the
    claim. One on a horse whose owner removed the person marking is refused as one that isn't there, and left alone."""
    db = isolated_app_database
    _seed(db)
    a, other = _vet(client), _vet(client, horse="h2", title="Dental float")
    db.horses.update_one({"id": "h2"}, {"$set": {"removed_custodian_user_ids": ["manager"]}})
    r = _mark(client, "manager", "vet-records", a, "wrong_horse", reason="Dasher's", replaced_by=other)
    assert r.status_code == 422 and r.json()["detail"] == cc.NOT_A_REPLACEMENT, r.text
    left = db.vet_records.find_one({"id": other})
    assert "replaces" not in left and cc.version(left) == 0
    assert db.vet_records.find_one({"id": a}).get("correction_state") is None


def test_a_move_carries_only_the_fields_it_copies_in_each_earlier_version(client, isolated_app_database, switched_on):
    """CodeRabbit (security): a move or a sale copies a vet record's type, title, date, vet and notes, never its document
    link or its cost, so the versions it carries hold only those too. A version that changed nothing it carries keeps
    its kind and date."""
    from core import horse_moves
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    first = _correct(client, "manager", "vet-records", rid, reason="Typed from the wrong page", evidence_on_file=True,
                     changes={"title": "Lameness re-check", "document_url": "https://files.example.test/re-check.pdf", "cost": 95})
    assert first.status_code == 200, first.text
    second = _correct(client, "manager", "vet-records", rid, version=1, reason="Discount missed", evidence_on_file=True,
                      changes={"cost": 80})
    assert second.status_code == 200, second.text

    async def move():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await horse_moves.carry_health_history(mongo[db.name], "h1", BARN, OTHER, now="2026-11-23T00:00:00+00:00",
                                                          stamp={"carried_from_move_id": "mv2"})
        finally:
            mongo.close()
    asyncio.run(move())
    there = db.vet_records.find_one({"barn_id": OTHER, "carried_origin_id": rid}, {"_id": 0})
    assert [(e["kind"], e["before"], e["after"]) for e in there["corrections"]] == [
        ("corrected", {"title": "Lameness exam"}, {"title": "Lameness re-check"}), ("corrected", {}, {})]
    assert all(e["at"] for e in there["corrections"])
    assert "files.example.test" not in str(there) and "cost" not in str(there)


def test_a_module_correction_never_changes_which_horse_or_person_the_record_is_for(client, isolated_app_database,
                                                                                    switched_on):
    """CodeRabbit (security): who reads a module record and its history is set by the horse and the people it's linked
    to. A correction changes what the record says, never those links, so its earlier values never reach a new reader.
    How the horse's name is written is part of what it says."""
    db = isolated_app_database
    _seed(db)
    record = _case(client, module="health-documents")
    db.health_documents.update_one({"id": record["id"]}, {"$set": {"horse_id": "h1", "data.horse_id": "h1"}})
    for key, value in (("horse_id", "h2"), ("horse_ids", ["h2"]), ("owner_user_id", "owner_o"),
                       ("shared_user_ids", ["groom_h"]), ("primary_owner_id", "o2")):
        current = db.health_documents.find_one({"id": record["id"]}, {"_id": 0})
        r = _patch(client, "manager", record, "health-documents", data={key: value}, reason="Wrong horse",
                   seen_updated_at=current["updated_at"])
        assert r.status_code == 422 and r.json()["detail"] == cc.NOT_WHO_IT_IS_FOR, (key, r.text)
    row = db.health_documents.find_one({"id": record["id"]}, {"_id": 0})
    assert row["data"]["horse_id"] == "h1" and "corrections" not in row
    ok = _patch(client, "manager", record, "health-documents", data={"notes": "Renewed"}, reason="Owner disputed the date",
                seen_updated_at=row["updated_at"])
    assert ok.status_code == 200, ok.text
    typed = db.health_documents.find_one({"id": record["id"]}, {"_id": 0})   # the typed name is what it says
    renamed = _patch(client, "manager", record, "health-documents", data={"horse_name": "COMET"}, reason="Written oddly",
                     seen_updated_at=typed["updated_at"])
    assert renamed.status_code == 200, renamed.text
    assert db.health_documents.find_one({"id": record["id"]})["data"]["horse_id"] == "h1"


THIRD = "barn_r008_c"


def _v(db, rid, collection="vet_records"):
    return cc.version(db[collection].find_one({"id": rid}, {"_id": 0}))


def _carry(db, destination=OTHER):
    """A move or sale's copy of h1's health rows from this barn to ``destination`` (the horse not yet moved)."""
    from core import horse_moves

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await horse_moves.carry_health_history(mongo[db.name], "h1", BARN, destination, now="2026-11-23T00:00:00+00:00",
                                                   stamp={"carried_from_move_id": f"mv_{destination}"})
        finally:
            mongo.close()
    asyncio.run(go())


def test_a_wrong_horse_marking_labels_the_copies_already_carried_and_they_read_as_removed_there(
        client, isolated_app_database, switched_on):
    """The lead, 2026-11-23T07:26:07Z, option (b): a copy carried before its entry was found to be on the wrong horse is
    another horse's record at the barn it reached. The marking labels it in its own transaction, label only (no reason,
    no person), and it reads as removed there to everyone, staff included. The barn it came from keeps its history."""
    db = isolated_app_database
    _seed(db)
    db.barns.insert_one({"id": THIRD, "name": "Third Barn", "status": "active", "timezone": "America/Denver"})
    rid, kept = _vet(client), _vet(client, title="Dental float")   # kept: Comet's own, and its copies, stay as they are
    _carry(db, OTHER)
    _carry(db, THIRD)
    marked = _mark(client, "manager", "vet-records", rid, "wrong_horse", reason="Dasher's float, typed on Comet",
                   version=_v(db, rid))
    assert marked.status_code == 200, marked.text
    copies = list(db.vet_records.find({"carried_origin_id": rid}, {"_id": 0}))
    assert sorted(c["barn_id"] for c in copies) == [OTHER, THIRD]
    for copy in copies:
        assert copy["correction_state"] == "wrong_horse" and copy[cc.REMOVED_COPY] is True
        assert "corrections" not in copy and "Dasher" not in str(copy) and "corrected_by" not in str(copy)
    there = client.get("/api/vet-records", headers=_headers("manager_x", "barn_manager", OTHER))
    assert there.status_code == 200, there.text
    row = {r["id"]: r for r in there.json()}[next(c["id"] for c in copies if c["barn_id"] == OTHER)]
    assert {k: v for k, v in row.items() if k != "can_correct"} == cc.removed(row)
    assert "can_correct" not in row or row["can_correct"] is False
    owner = cc.for_the_owner_side(copies, owner_side={"h1"}, names=True)
    assert all(set(r) == {"id", "horse_id", "correction_state"} for r in owner)
    home = {r["id"]: r for r in client.get("/api/vet-records", headers=_as("manager")).json()}[rid]
    assert home["title"] == "Lameness exam" and home["corrections"][0]["reason"] == "Dasher's float, typed on Comet"
    for row in db.vet_records.find({"$or": [{"id": kept}, {"carried_origin_id": kept}]}, {"_id": 0}):
        assert "correction_state" not in row and cc.REMOVED_COPY not in row, row["barn_id"]


def test_with_the_switch_off_no_copy_is_labelled(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "historical_attribution")
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    _carry(db, OTHER)
    assert _mark(client, "manager", "vet-records", rid, "wrong_horse", reason="Dasher's").status_code == 404
    copy = db.vet_records.find_one({"carried_origin_id": rid}, {"_id": 0})
    assert "correction_state" not in copy and cc.REMOVED_COPY not in copy


def test_a_wrong_horse_marking_refused_in_its_transaction_leaves_the_copies_unlabelled(client, isolated_app_database,
                                                                                       switched_on):
    """The copies are labelled in the marking's own transaction: one refused there as changed labels nothing."""
    from fastapi import HTTPException
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    _carry(db, OTHER)
    stale = db.vet_records.find_one({"id": rid}, {"_id": 0})
    assert _correct(client, "manager", "vet-records", rid, changes={"title": "Lameness re-check"}, reason="Wrong page",
                    evidence_on_file=True, version=_v(db, rid)).status_code == 200
    manager = db.users.find_one({"id": "manager"}, {"_id": 0})
    horse = db.horses.find_one({"id": "h1"}, {"_id": 0})

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await cc.mark(mongo[db.name], manager, "vet_records", stale, horse, state="wrong_horse", reason="Dasher's",
                          expected_version=cc.version(stale), now="2026-11-23T00:00:00+00:00")
            return 200
        except HTTPException as exc:
            return exc.status_code
        finally:
            mongo.close()
    assert asyncio.run(go()) == 409
    copy = db.vet_records.find_one({"carried_origin_id": rid}, {"_id": 0})
    assert "correction_state" not in copy and cc.REMOVED_COPY not in copy


def test_a_copy_labelled_removed_cant_be_corrected_from_a_read_made_before(client, isolated_app_database, switched_on):
    """The label moves the copy's version on, so a correction at its barn made from an earlier read is refused as
    changed, and can never turn the copy back into a readable entry."""
    from fastapi import HTTPException
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    _carry(db, OTHER)
    before = db.vet_records.find_one({"carried_origin_id": rid}, {"_id": 0})
    assert _mark(client, "manager", "vet-records", rid, "wrong_horse", reason="Dasher's", version=_v(db, rid)).status_code == 200
    there = db.users.find_one({"id": "manager_x"}, {"_id": 0})
    horse = {**db.horses.find_one({"id": "h1"}, {"_id": 0}), "barn_id": OTHER}   # the horse arrived

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await cc.correct(mongo[db.name], there, "vet_records", before, horse, values={"title": "Lameness exam (copy)"},
                             reason="Typo", evidence_url="https://files.example.test/exam.pdf", expected_version=0,
                             now="2026-11-23T00:00:00+00:00")
            return 200
        except HTTPException as exc:
            return exc.status_code
        finally:
            mongo.close()
    assert asyncio.run(go()) == 409
    copy = db.vet_records.find_one({"carried_origin_id": rid}, {"_id": 0})
    assert copy["correction_state"] == "wrong_horse" and copy["title"] == "Lameness exam"


def test_a_module_correction_keeps_the_horse_its_name_names(client, isolated_app_database, switched_on):
    """CodeRabbit (Major, security): a module record names its horse in text, and the health fence (FD-27) and the
    trainer's rights read that name. A correction may change how the name is written, never which horse it names: the
    old and the new name must name the same live horse. One naming another horse, or none, is archived and recorded
    again."""
    db = isolated_app_database
    _seed(db)
    record = _case(client)   # "Comet": h1, whose trainer is trainer_t

    def rename(name):
        current = db.injury_lameness_cases.find_one({"id": record["id"]}, {"_id": 0})
        return _patch(client, "trainer_t", record, data={"horse_name": name}, reason="The name",
                      seen_updated_at=current["updated_at"])
    for other in ("Dasher", "Comet II"):
        refused = rename(other)
        assert refused.status_code == 422 and refused.json()["detail"] == cc.SAME_HORSE_ONLY, (other, refused.text)
    assert "corrections" not in db.injury_lameness_cases.find_one({"id": record["id"]})
    assert rename("COMET").status_code == 200
    row = db.injury_lameness_cases.find_one({"id": record["id"]})
    assert row["data"]["horse_name"] == "COMET" and len(row["corrections"]) == 1
    stray = _case(client, horse_name="Commet")   # names no horse: a correction can't point it at one either
    current = db.injury_lameness_cases.find_one({"id": stray["id"]}, {"_id": 0})
    pointed = _patch(client, "manager", stray, data={"horse_name": "Comet"}, reason="Misspelt",
                     seen_updated_at=current["updated_at"])
    assert pointed.status_code == 422 and pointed.json()["detail"] == cc.SAME_HORSE_ONLY, pointed.text


def test_a_duplicate_or_an_entry_made_in_error_leaves_the_copies_as_they_were_carried(client, isolated_app_database,
                                                                                      switched_on):
    """Only an entry on the wrong horse is another horse's record. A duplicate or an entry made in error is still this
    horse's, so its copies stay as they were carried, with a replacement named or without."""
    db = isolated_app_database
    _seed(db)
    a, b, kept = _vet(client), _vet(client, title="Twice"), _vet(client, title="Dental float")
    _carry(db, OTHER)
    assert _mark(client, "manager", "vet-records", a, "entered_in_error", reason="Never happened",
                 version=_v(db, a)).status_code == 200
    assert _mark(client, "manager", "vet-records", b, "duplicate", reason="Twice", replaced_by=kept,
                 version=_v(db, b)).status_code == 200
    for rid in (a, b, kept):
        copy = db.vet_records.find_one({"carried_origin_id": rid}, {"_id": 0})
        assert "correction_state" not in copy and cc.REMOVED_COPY not in copy, rid


def test_a_copy_found_on_the_wrong_horse_labels_the_other_copies_and_leaves_the_original(client, isolated_app_database,
                                                                                         switched_on):
    """A copy of a copy keeps the first entry's id as its origin. A copy marked as on the wrong horse at the barn it
    reached labels the other copies of the same entry; the original, at the barn that recorded it, is that barn's."""
    db = isolated_app_database
    _seed(db)
    db.barns.insert_one({"id": THIRD, "name": "Third Barn", "status": "active", "timezone": "America/Denver"})
    rid = _vet(client)
    _carry(db, OTHER)
    _carry(db, THIRD)
    here = db.vet_records.find_one({"carried_origin_id": rid, "barn_id": OTHER}, {"_id": 0})
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": OTHER}})   # the horse is at the barn whose copy is marked
    marked = client.post(f"/api/vet-records/{here['id']}/marking", headers=_headers("manager_x", "barn_manager", OTHER),
                         json={"state": "wrong_horse", "version": 0, "reason": "Dasher's float"})
    assert marked.status_code == 200, marked.text
    mine = db.vet_records.find_one({"id": here["id"]}, {"_id": 0})
    assert mine["correction_state"] == "wrong_horse" and cc.REMOVED_COPY not in mine   # its own barn's marking
    other = db.vet_records.find_one({"carried_origin_id": rid, "barn_id": THIRD}, {"_id": 0})
    assert other["correction_state"] == "wrong_horse" and other[cc.REMOVED_COPY] is True
    assert "correction_state" not in db.vet_records.find_one({"id": rid}, {"_id": 0})


def test_a_copy_is_never_made_from_an_entry_marked_on_the_wrong_horse_since_the_move_read_it(client, isolated_app_database,
                                                                                            switched_on):
    """CodeRabbit (Major): a move reads the entries, then copies them one by one. A copy is made in one transaction with
    a write on the entry it copies, which a wrong-horse marking also writes. A marking committed since the read leaves
    the entry marked, so nothing is copied from the stale read."""
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    read = db.vet_records.find_one({"id": rid}, {"_id": 0})   # what the move read
    assert _mark(client, "manager", "vet-records", rid, "wrong_horse", reason="Dasher's").status_code == 200
    def build(entry):
        return {"id": "vet_copy_from_the_read", "horse_id": "h1", "barn_id": OTHER, "title": entry["title"],
                "carried_origin_id": entry["id"]}

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await cc.carry_copy(mongo[db.name], "vet_records", read, build)
        finally:
            mongo.close()
    assert asyncio.run(go()) is False
    assert db.vet_records.count_documents({"carried_origin_id": rid}) == 0


def test_a_move_moves_each_entrys_version_on_so_a_marking_from_before_it_is_read_again(client, isolated_app_database,
                                                                                       switched_on):
    """The other order: a copy made since the marking's read moves the entry's version on, so that marking is refused
    as changed. Made again from the entry as it now stands, it sees the copy and labels it."""
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    _carry(db, OTHER)
    assert _v(db, rid) == 1
    stale = _mark(client, "manager", "vet-records", rid, "wrong_horse", reason="Dasher's", version=0)
    assert stale.status_code == 409 and stale.json()["detail"] == cc.CHANGED, stale.text
    assert _mark(client, "manager", "vet-records", rid, "wrong_horse", reason="Dasher's", version=1).status_code == 200
    assert db.vet_records.find_one({"carried_origin_id": rid}, {"_id": 0})[cc.REMOVED_COPY] is True


def test_with_the_switch_off_a_move_copies_as_before_and_leaves_each_entry_as_it_was(client, isolated_app_database,
                                                                                     monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "historical_attribution")
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    before = db.vet_records.find_one({"id": rid}, {"_id": 0})
    _carry(db, OTHER)
    assert db.vet_records.find_one({"id": rid}, {"_id": 0}) == before
    assert db.vet_records.count_documents({"carried_origin_id": rid, "barn_id": OTHER}) == 1


def test_a_copy_its_own_barn_marked_on_the_wrong_horse_is_still_labelled_when_the_entry_is(client, isolated_app_database,
                                                                                           switched_on):
    """CodeRabbit: a copy already marked as on the wrong horse at the barn it reached is still labelled when the entry
    it came from is, so that barn's staff read it as removed too."""
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    _carry(db, OTHER)
    here = db.vet_records.find_one({"carried_origin_id": rid, "barn_id": OTHER}, {"_id": 0})
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": OTHER}})
    assert client.post(f"/api/vet-records/{here['id']}/marking", headers=_headers("manager_x", "barn_manager", OTHER),
                       json={"state": "wrong_horse", "version": 0, "reason": "Not ours"}).status_code == 200
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": BARN}})   # back home
    assert _mark(client, "manager", "vet-records", rid, "wrong_horse", reason="Dasher's", version=_v(db, rid)).status_code == 200
    assert db.vet_records.find_one({"id": here["id"]}, {"_id": 0})[cc.REMOVED_COPY] is True
    there = {r["id"]: r for r in client.get("/api/vet-records", headers=_headers("manager_x", "barn_manager", OTHER)).json()}
    seen = there[here["id"]]   # CodeRabbit: what staff see, not only what's stored
    assert (seen["id"], seen["horse_id"], seen["correction_state"]) == (here["id"], "h1", "wrong_horse")
    assert set(seen) <= {"id", "horse_id", "correction_state", "can_correct"}
    assert "can_correct" not in seen or seen["can_correct"] is False   # CodeRabbit: exactly false, never a falsy value


def test_a_copy_is_made_from_the_entry_as_it_stands_when_copied_not_as_the_move_read_it(client, isolated_app_database,
                                                                                         switched_on):
    """The entry is read again inside the copy's own transaction, so a correction committed since the move read it is
    the version that travels, never the one it replaced (a concurrent one write-conflicts and the copy is made again)."""
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    read = db.vet_records.find_one({"id": rid}, {"_id": 0})   # what the move read
    assert _correct(client, "manager", "vet-records", rid, changes={"title": "Lameness re-check"}, reason="Wrong page",
                    evidence_on_file=True).status_code == 200

    def build(entry):
        return {"id": "vet_copy_as_it_stands", "horse_id": "h1", "barn_id": OTHER, "title": entry["title"],
                "carried_origin_id": entry["id"]}

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await cc.carry_copy(mongo[db.name], "vet_records", read, build)
        finally:
            mongo.close()
    assert asyncio.run(go()) is True
    assert db.vet_records.find_one({"id": "vet_copy_as_it_stands"})["title"] == "Lameness re-check"


def test_a_moved_entry_reads_on_the_owner_side_as_one_never_corrected(client, isolated_app_database, switched_on):
    """A move moves the entry's version on, but it has no history: the owner side reads it as before, with no empty
    history and no version."""
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    _carry(db, OTHER)
    row = db.vet_records.find_one({"id": rid}, {"_id": 0})
    assert cc.version(row) == 1
    owner = cc.for_the_owner_side([row], owner_side={"h1"}, names=True)[0]
    assert "corrections" not in owner and "correction_version" not in owner and owner["title"] == "Lameness exam"


def test_marking_a_copy_on_the_wrong_horse_moves_the_original_entrys_version_on(client, isolated_app_database,
                                                                                switched_on):
    """CodeRabbit (Major): a copy marked as on the wrong horse also writes the entry it was carried from (its version
    moves on, nothing else), so a move carrying that entry never interleaves with the marking. The entry's own barn
    keeps its row and history."""
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    _carry(db, OTHER)
    before = db.vet_records.find_one({"id": rid}, {"_id": 0})
    here = db.vet_records.find_one({"carried_origin_id": rid, "barn_id": OTHER}, {"_id": 0})
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": OTHER}})
    assert client.post(f"/api/vet-records/{here['id']}/marking", headers=_headers("manager_x", "barn_manager", OTHER),
                       json={"state": "wrong_horse", "version": 0, "reason": "Not ours"}).status_code == 200
    after = db.vet_records.find_one({"id": rid}, {"_id": 0})
    assert cc.version(after) == cc.version(before) + 1
    assert {k: v for k, v in after.items() if k != "correction_version"} == \
        {k: v for k, v in before.items() if k != "correction_version"}


def test_a_copy_made_after_another_copy_was_found_on_the_wrong_horse_is_made_removed(client, isolated_app_database,
                                                                                    switched_on):
    """A copy marked as on the wrong horse at one barn, then the horse goes home and on to a third: the entry it carries
    from home is another horse's record there too, so the new copy is made labelled and reads as removed to everyone
    there, staff included."""
    db = isolated_app_database
    _seed(db)
    db.barns.insert_one({"id": THIRD, "name": "Third Barn", "status": "active", "timezone": "America/Denver"})
    rid = _vet(client)
    _carry(db, OTHER)
    here = db.vet_records.find_one({"carried_origin_id": rid, "barn_id": OTHER}, {"_id": 0})
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": OTHER}})
    assert client.post(f"/api/vet-records/{here['id']}/marking", headers=_headers("manager_x", "barn_manager", OTHER),
                       json={"state": "wrong_horse", "version": 0, "reason": "Not ours"}).status_code == 200
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": BARN}})   # home, then on to the third barn
    _carry(db, THIRD)
    made = db.vet_records.find_one({"carried_origin_id": rid, "barn_id": THIRD}, {"_id": 0})
    assert made["correction_state"] == "wrong_horse" and made[cc.REMOVED_COPY] is True
    db.users.insert_one(_person("manager_c", "barn_manager", THIRD))
    seen = {r["id"]: r for r in client.get("/api/vet-records", headers=_headers("manager_c", "barn_manager", THIRD)).json()}
    assert set(seen[made["id"]]) <= {"id", "horse_id", "correction_state", "can_correct"}
    assert "correction_state" not in db.vet_records.find_one({"id": rid}, {"_id": 0})   # home keeps its own
