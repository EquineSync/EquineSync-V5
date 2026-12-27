"""FF-21-R005 PR 2: Today's read says which record speaks for a task and whether this reader may correct it.

The ``recorded`` block is set only with CARE_TASK_OUTCOMES_ENABLED on, when the correction routes are mounted. Its
``can_correct`` is the route's own rule (care_task_outcomes.correction_refusal). For each role one test reads Today
and another sends the correction, each against the same expected answer, so a fault in the shared rule is caught on
both sides (Care and Safety review, 24 Dec 2026). ``corrected_by`` names how the record is put right: "correction",
"own_record" (turnout, vet, farrier) or "dose". For "own_record", ``corrected_where`` is the line that says where the
record is corrected, or that it isn't corrected here, and the route refuses with the same line (review 8029153504 and
8029664425). The vet line names the Health tab only to a reader the clinical rule lets correct that vet record;
another reader gets no line, and the route tells them that rule's words (review 8030257152). A dose is corrected here
(product answer of 24 Dec 2026, #2268 8030986118): ``correct_to`` lists what this reader may correct it to, by C59
and the C58 amount rule the route applies. Fake DB, no Mongo.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import (care_dose_outcomes as doses, care_task_outcomes as outcomes, clinical_corrections,
                  dose_corrections, hlc_features)
from routes.care_task_corrections import build_router as build_corrections_router
from task_engine import CompleteBody, TaskEngine, build_router as build_task_router

from .test_care_task_outcomes import claim_index  # noqa: F401  (autouse: the fake enforces the claim index)
from .test_community_help import ADMIN, GROOM, MANAGER, TRAINER, _capture_audit, _seeded_db, _task, _user

GROOM_2 = _user("groom-2", "groom")
BARN_OWNER = _user("barn-owner-1", "barn_owner")
# Who may correct a recorded outcome that is not a dose (the groom recorded it): the recorder, barn management and a
# trainer; another groom may not.
ROLES = [("recorder", GROOM, True), ("another-groom", GROOM_2, False), ("barn-manager", MANAGER, True),
         ("barn-owner", BARN_OWNER, True), ("admin", ADMIN, True), ("trainer", TRAINER, True)]


@pytest.fixture
def honest(monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "1")
    _capture_audit(monkeypatch)


def _client(db, user):
    async def current():
        return dict(user)

    async def active():
        return None

    app = FastAPI()
    app.include_router(build_task_router(db, current, require_active_facility=active), prefix="/api")
    app.include_router(build_corrections_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


def _db():
    db = _seeded_db()
    db.seed("users", [GROOM_2, BARN_OWNER])
    return db


def _record(db, task_id, ccid, outcome, user=GROOM, reason=None):
    body = {"payload_actual": {"reason": reason}} if reason else {}
    return asyncio.run(TaskEngine(db).complete_task(
        task_id, CompleteBody(client_completion_id=ccid, outcome=outcome, **body), user))["completion"]["id"]


def _board(db, user, task_id="task-feed"):
    day = next(t for t in db.tasks.rows if t["id"] == task_id)["scheduled_at"]
    r = _client(db, user).get("/api/tasks/today", params={"date": day})
    assert r.status_code == 200, r.text[:300]
    return {t["id"]: t for group in r.json()["groups"].values() for t in group}[task_id]


def _correct(db, user, task_id, completion_id, outcome, ccid="fix-000001"):
    return _client(db, user).post(f"/api/tasks/{task_id}/outcome-corrections", json={
        "client_correction_id": ccid, "completion_id": completion_id, "outcome": outcome,
        "reason": "Recorded the wrong outcome"})


def test_the_block_names_the_record_how_it_is_put_right_and_whether_this_reader_may(honest):
    db = _db()
    cid = _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    assert _board(db, GROOM)[outcomes.RECORDED_BLOCK] == {"completion_id": cid, "outcome": "issue", "can_correct": True,
                                                          "corrected_by": "correction", "corrected_where": None}


@pytest.mark.parametrize("who,user,may", ROLES, ids=[r[0] for r in ROLES])
def test_today_offers_a_correction_by_role(honest, who, user, may):
    db = _db()
    _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    assert _board(db, user)[outcomes.RECORDED_BLOCK]["can_correct"] is may


@pytest.mark.parametrize("who,user,may", ROLES, ids=[r[0] for r in ROLES])
def test_the_route_decides_the_same_by_role(honest, who, user, may):
    db = _db()
    cid = _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    r = _correct(db, user, "task-feed", cid, "done")
    assert r.status_code == (200 if may else 403), r.text[:300]


def test_the_block_is_read_for_the_readers_barn_only(honest):
    db = _db()
    cid = _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    # Another barn's live record under the same task id, received earlier, never speaks for this barn's task.
    db.seed("task_completions", [{"id": "c-other-barn", "task_id": "task-feed", "barn_id": "barn-2",
                                  "tenant_id": "default", "outcome": "skipped", "completed_by_user_id": "groom-1",
                                  "voided": False, "server_received_at": "2000-01-01T00:00:00Z"}])
    block = _board(db, MANAGER)[outcomes.RECORDED_BLOCK]
    assert (block["completion_id"], block["outcome"]) == (cid, "issue")
    # And a reader in another barn is given no block for this barn's task.
    other = _user("admin-other", "admin", barn_id="barn-2")
    assert _client(db, other).get("/api/tasks/task-feed/outcome-corrections").json() == {"items": [], "recorded": None}


def test_an_open_partial_names_its_progress_record_and_that_record_can_be_corrected(honest):
    db = _db()
    _record(db, "task-feed", "groom-partial-1", "partial", reason="Fed two of three")
    later = _record(db, "task-feed", "groom-partial-2", "partial", reason="Fed the third half")
    block = _board(db, GROOM)[outcomes.RECORDED_BLOCK]
    assert (block["completion_id"], block["outcome"], block["can_correct"]) == (later, "partial", True)
    assert _correct(db, GROOM, "task-feed", later, "skipped").status_code == 200


def _own(db, task_id, outcome="done", category=None):
    task = next(t for t in db.tasks.rows if t["id"] == task_id)
    task["status"] = "completed"
    if category:
        task["category"] = category
    db.seed("task_completions", [{"id": "c-own", "task_id": task_id, "barn_id": "barn-1", "tenant_id": "default",
                                  "outcome": outcome, "completed_by_user_id": "groom-1", "voided": False,
                                  "server_received_at": "2026-12-01T08:00:00Z"}])
    return db


def _line_and_refusal(db, task_id):
    """The block's line and the route's refusal for the same record, each read as barn management."""
    block = _board(db, MANAGER, task_id)[outcomes.RECORDED_BLOCK]
    assert (block["can_correct"], block["corrected_by"]) == (False, "own_record")
    r = _correct(db, MANAGER, task_id, "c-own", "skipped")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_correction_not_supported"
    assert r.json()["detail"]["message"] == block["corrected_where"]   # the card and the route say the same
    return block["corrected_where"]


# Where each kind is put right on main (checked 24 Dec 2026): no screen corrects or voids a turnout or farrier record;
# a vet record this outcome made is corrected on the horse's Health tab while clinical corrections are on.
@pytest.mark.parametrize("task_id,category,line", [
    ("task-turnout", None, "A turnout record isn't corrected here."),
    ("task-turnout", "turnout_in", "A turnout record isn't corrected here."),
    ("task-vet", "farrier", "A farrier record isn't corrected here."),
], ids=["turnout-out", "turnout-in", "farrier"])
def test_a_task_that_keeps_its_own_record_says_where_and_is_never_offered_a_correction(honest, monkeypatch, task_id,
                                                                                         category, line):
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)   # never moves these lines
    assert _line_and_refusal(_own(_seeded_db(), task_id, category=category), task_id) == line


def _vet(db, user=GROOM):
    """A vet visit recorded done as Today records one: the Task Engine writes the vet record, stamped with its
    recorder."""
    cid = _record(db, "task-vet", "vet-000001", "done", user=user)
    assert [(r["linked_completion_id"], r["created_by_user_id"]) for r in db.vet_records.rows] == [(cid, user["id"])]
    return cid


def _vet_line(db, user, cid):
    """The vet line Today gives this reader, and what the route tells the same reader."""
    block = _board(db, user, "task-vet")[outcomes.RECORDED_BLOCK]
    assert (block["can_correct"], block["corrected_by"]) == (False, "own_record")
    r = _correct(db, user, "task-vet", cid, "skipped")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_correction_not_supported"
    return block["corrected_where"], r.json()["detail"]["message"]


HEALTH_TAB = ("Correct the vet record on the horse's Health tab.",) * 2
NOWHERE = ("A vet visit isn't corrected here.",) * 2
# Who corrects a vet record on the Health tab (core/clinical_corrections.refusal): its recorder, barn management or the
# horse's own trainer. Bella (horse-2) has no trainer, so trainer-1 may not.
VET_ROLES = [("recorder", GROOM, True), ("another-groom", GROOM_2, False), ("barn-manager", MANAGER, True),
             ("barn-owner", BARN_OWNER, True), ("admin", ADMIN, True), ("trainer", TRAINER, False)]


@pytest.mark.parametrize("who,user,may", VET_ROLES, ids=[r[0] for r in VET_ROLES])
def test_today_names_the_health_tab_only_to_whom_the_clinical_rule_lets_correct_it(honest, monkeypatch, who, user, may):
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    db = _db()
    line, told = _vet_line(db, user, _vet(db))
    if may:
        assert (line, told) == HEALTH_TAB
    else:   # the record can be corrected, just not by them: no line, never "isn't corrected here"
        assert line is None
        assert told == clinical_corrections.NOT_YOURS == (
            "Only the person who recorded this, or the barn's owner, manager or the horse's trainer, can correct it.")


def test_a_vet_visit_that_made_a_vet_record_names_the_horses_health_tab(honest, monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    db = _db()
    assert _vet_line(db, MANAGER, _vet(db)) == HEALTH_TAB


def test_a_partial_vet_visit_has_no_vet_record_while_its_task_is_open_so_is_corrected_nowhere(honest, monkeypatch):
    # With task outcomes on, a partial keeps the task open, and the engine writes the vet record only when it closes.
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    db = _db()
    cid = _record(db, "task-vet", "vet-000001", "partial", reason="Half done")
    assert db.vet_records.rows == []
    assert _board(db, MANAGER, "task-vet")["status"] == outcomes.OPEN_STATUS
    assert _vet_line(db, MANAGER, cid) == NOWHERE


def test_an_open_partial_beside_a_vet_record_on_the_same_horse_is_still_corrected_nowhere(honest, monkeypatch):
    # One read holds two vet visits for Bella: one recorded done, so the engine wrote its vet record, and one left open
    # as a partial, with no vet record yet. Read as barn management, whom the clinical rule lets correct Bella's vet
    # records, the open one must not borrow the other's horse and send them to the Health tab for a record that does
    # not exist (Care and Safety review, 27 Dec 2026, on planted fault V11).
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    db = _db()
    db.seed("tasks", [_task("task-vet-2", "vet", ["horse-2"])])
    _record(db, "task-vet", "vet-000001", "partial", reason="Half done")
    done = _record(db, "task-vet-2", "vet-000002", "done")
    assert [(r["linked_completion_id"], r["horse_id"]) for r in db.vet_records.rows] == [(done, "horse-2")]
    day = next(t for t in db.tasks.rows if t["id"] == "task-vet")["scheduled_at"]
    r = _client(db, MANAGER).get("/api/tasks/today", params={"date": day})
    assert r.status_code == 200, r.text[:300]
    read = {t["id"]: t for group in r.json()["groups"].values() for t in group}
    lines = {tid: read[tid][outcomes.RECORDED_BLOCK]["corrected_where"] for tid in ("task-vet", "task-vet-2")}
    assert lines == {"task-vet": NOWHERE[0], "task-vet-2": HEALTH_TAB[0]}


def test_the_horses_own_trainer_is_named_the_health_tab(honest, monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    db = _db()
    next(h for h in db.horses.rows if h["id"] == "horse-2")["trainer_id"] = TRAINER["id"]
    assert _vet_line(db, TRAINER, _vet(db)) == HEALTH_TAB


@pytest.mark.parametrize("state", ["entered_in_error", "duplicate", "wrong_horse"])
def test_a_vet_record_already_marked_is_corrected_nowhere(honest, monkeypatch, state):
    # The Health tab offers nothing on a marked record (clinical_corrections.with_can_correct), so no one is sent there.
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    db = _db()
    cid = _vet(db)
    db.vet_records.rows[0]["correction_state"] = state
    for user in (MANAGER, GROOM):
        assert _vet_line(db, user, cid) == NOWHERE


def test_a_vet_record_whose_horse_moved_barns_is_corrected_nowhere(honest, monkeypatch):
    # The clinical rule wants the horse at the barn that entered the record, so no one at either barn may correct it.
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    db = _db()
    cid = _vet(db)
    next(h for h in db.horses.rows if h["id"] == "horse-2")["barn_id"] = "barn-2"
    assert _vet_line(db, MANAGER, cid) == NOWHERE


def test_a_vet_visit_whose_vet_record_was_never_written_is_corrected_nowhere(honest, monkeypatch):
    # The engine's hooks never block a completion, so a done visit can stand without its vet record.
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    db = _db()
    cid = _vet(db)
    db.vet_records.rows.clear()
    assert _vet_line(db, MANAGER, cid) == NOWHERE


def test_with_clinical_corrections_off_no_screen_corrects_the_vet_record(honest, monkeypatch):
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    db = _db()
    assert _vet_line(db, MANAGER, _vet(db)) == NOWHERE


@pytest.mark.parametrize("outcome", ["skipped", "refused", "issue"])   # Not Done is stored as "skipped"
def test_a_vet_visit_that_made_no_vet_record_is_not_sent_to_the_health_tab(honest, monkeypatch, outcome):
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    assert _line_and_refusal(_own(_seeded_db(), "task-vet", outcome), "task-vet") == "A vet visit isn't corrected here."


def test_a_vet_visit_with_no_horse_is_not_sent_to_the_health_tab(honest, monkeypatch):
    # The vet record then names no horse, and clinical corrections let nobody correct it (core/clinical_corrections).
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    db = _own(_seeded_db(), "task-vet")
    next(t for t in db.tasks.rows if t["id"] == "task-vet")["linked_horse_ids"] = []
    assert _line_and_refusal(db, "task-vet") == "A vet visit isn't corrected here."


# ---------------- a dose, corrected here under C58 and C59 (product answer of 24 Dec 2026, #2268 8030986118) ----------

# Who may correct a dose a groom recorded (founder C59): the recorder within 24 hours, or barn management at any time.
# A trainer is a barn lead but not management, so not here; another groom never.
DOSE_ROLES = [("recorder", GROOM, True), ("another-groom", GROOM_2, False), ("barn-manager", MANAGER, True),
              ("barn-owner", BARN_OWNER, True), ("admin", ADMIN, True), ("trainer", TRAINER, False)]


@pytest.fixture
def dosing(honest, monkeypatch):
    monkeypatch.setenv(doses.ENV, "1")


def _dose(db, outcome="done", *, horses=("horse-2",), user=GROOM, task_id="task-dose"):
    """A dose recorded as the Medications screen records one: a Task Engine completion with its amount (C58) and a
    reason where the word needs one."""
    db.seed("tasks", [_task(task_id, "medication", list(horses), payload={"med_name": "Bute", "dose": 2, "unit": "g"})])
    payload = {"amount": "2 g"} if outcome in doses.WITH_AMOUNT else {}
    if outcome in doses.WITH_REASON:
        payload["reason"] = "Spat some out"
    return asyncio.run(TaskEngine(db).complete_task(task_id, CompleteBody(
        client_completion_id=f"dose-{outcome}", outcome=outcome, payload_actual=payload), user))["completion"]["id"]


def _dose_block(db, user, task_id="task-dose"):
    return _board(db, user, task_id)[outcomes.RECORDED_BLOCK]


def _received_ago(db, completion_id, **ago):
    """Time passing since the dose was recorded: the server's own receipt time, which C59's 24 hours run from."""
    row = next(r for r in db.task_completions.rows if r["id"] == completion_id)
    row["server_received_at"] = (datetime.now(timezone.utc) - timedelta(**ago)).isoformat()


@pytest.mark.parametrize("who,user,may", DOSE_ROLES, ids=[r[0] for r in DOSE_ROLES])
def test_today_offers_a_dose_correction_only_to_whom_c59_allows(dosing, who, user, may):
    db = _db()
    _dose(db)
    block = _dose_block(db, user)
    # A dose has its own kind and no line: corrected here, or nothing shows. can_correct stays false, so a copy of the
    # app that knows only "correction" offers nothing for a dose.
    assert (block["corrected_by"], block["can_correct"], block["corrected_where"]) == ("dose", False, None)
    assert block["correct_to"] == (["issue"] if may else [])


@pytest.mark.parametrize("who,user,may", DOSE_ROLES, ids=[r[0] for r in DOSE_ROLES])
def test_the_route_corrects_a_dose_for_the_same_people(dosing, who, user, may):
    db = _db()
    cid = _dose(db)
    r = _correct(db, user, "task-dose", cid, "issue")
    assert r.status_code == (200 if may else 403), r.text[:300]


def test_after_24_hours_the_recorder_is_offered_nothing_and_management_still_is(dosing):
    db = _db()
    cid = _dose(db)
    _received_ago(db, cid, hours=25)
    assert _dose_block(db, GROOM)["correct_to"] == []
    refused = _correct(db, GROOM, "task-dose", cid, "issue")
    assert refused.status_code == 403 and refused.json()["detail"] == dose_corrections.WINDOW_PASSED
    assert _dose_block(db, MANAGER)["correct_to"] == ["issue"]
    assert _correct(db, MANAGER, "task-dose", cid, "issue", ccid="fix-000002").status_code == 200


def test_within_24_hours_the_recorder_corrects_their_own_dose(dosing):
    db = _db()
    cid = _dose(db)
    _received_ago(db, cid, hours=23)
    assert _dose_block(db, GROOM)["correct_to"] == ["issue"]
    assert _correct(db, GROOM, "task-dose", cid, "issue").status_code == 200


@pytest.mark.parametrize("before,after", [("skipped", "refused"), ("refused", "skipped")])
def test_not_given_and_refused_swap_and_read_back(dosing, before, after):
    db = _db()
    cid = _dose(db, before)
    assert _dose_block(db, MANAGER)["correct_to"] == [after]
    assert _correct(db, MANAGER, "task-dose", cid, after).status_code == 200
    block = _dose_block(db, MANAGER)
    assert (block["outcome"], block["correct_to"]) == (after, [before])   # the record now says the other, and may swap back


@pytest.mark.parametrize("before", ["done", "partial"])
def test_an_administered_or_partial_dose_offers_only_error(dosing, before):
    db = _db()
    _dose(db, before)
    assert _dose_block(db, MANAGER)["correct_to"] == ["issue"]


def test_an_error_offers_no_correction_since_it_is_voided_and_recorded_again(dosing):
    db = _db()
    _dose(db, "issue")
    assert _dose_block(db, MANAGER)["correct_to"] == []


def test_every_outcome_offered_is_one_the_route_accepts(dosing):
    for before in outcomes.OUTCOMES:
        for after in outcomes.OUTCOMES:
            if after == before:
                continue
            db = _db()
            cid = _dose(db, before)
            offered = after in _dose_block(db, MANAGER)["correct_to"]
            r = _correct(db, MANAGER, "task-dose", cid, after)
            assert (r.status_code == 200) == offered, (before, after, r.text[:200])


def test_the_dose_words_come_with_the_block_only_while_dose_outcomes_are_on(dosing, monkeypatch):
    db = _db()
    _dose(db)
    assert _dose_block(db, MANAGER)["words"] == {"done": "administered", "partial": "partial", "skipped": "not given",
                                                 "refused": "refused", "issue": "error"}
    monkeypatch.delenv(doses.ENV)
    block = _dose_block(db, MANAGER)
    # With them off the amount rule doesn't apply, so a dose may be corrected to any other outcome, in the usual words.
    assert (block["words"], block["correct_to"]) == (None, ["partial", "skipped", "refused", "issue"])


def test_a_dose_corrected_to_an_error_from_today_reaches_the_c58_notice_and_a_swap_does_not(dosing, monkeypatch):
    # Who is told, and in what words, is care_dose_outcomes.after_record's, tested on MongoDB in
    # test_care_dose_outcomes.py (the fake's cursor can't be iterated asynchronously). Here: what Today sends reaches it.
    told = []

    async def after_record(db, task, completion, user):
        told.append((task["id"], completion["id"], completion["outcome"], user["id"]))
        return []
    db = _db()
    given = _dose(db)
    not_given = _dose(db, "skipped", task_id="task-dose-2")
    monkeypatch.setattr(doses, "after_record", after_record)
    assert _correct(db, MANAGER, "task-dose", given, "issue").status_code == 200
    assert told == [("task-dose", given, "issue", MANAGER["id"])]
    assert _correct(db, MANAGER, "task-dose-2", not_given, "refused", ccid="fix-000002").status_code == 200
    assert len(told) == 1   # a swap between not given and refused tells no one more


def test_a_shared_dose_on_a_horse_whose_owner_removed_the_reader_is_not_on_their_today(dosing):
    db = _db()
    _dose(db, horses=("horse-1", "horse-2"))   # one dose task for two families' horses
    next(h for h in db.horses.rows if h["id"] == "horse-2")["removed_custodian_user_ids"] = ["groom-1"]
    day = next(t for t in db.tasks.rows if t["id"] == "task-dose")["scheduled_at"]
    board = _client(db, GROOM).get("/api/tasks/today", params={"date": day}).json()
    assert "task-dose" not in {t["id"] for group in board["groups"].values() for t in group}   # so no control, no panel
    assert _dose_block(db, MANAGER)["correct_to"] == ["issue"]   # management, not removed, may correct it


def test_a_voided_record_gets_no_block(honest):
    db = _seeded_db()
    _record(db, "task-feed", "groom-issue-1", "issue", reason="Wrong horse")
    asyncio.run(TaskEngine(db).void_completion("task-feed", "Recorded on the wrong task", MANAGER))
    assert outcomes.RECORDED_BLOCK not in _board(db, MANAGER)


def test_with_the_switch_off_there_is_no_block(honest, monkeypatch):
    db = _seeded_db()
    _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    monkeypatch.delenv(outcomes.ENV)
    task = _board(db, GROOM)
    assert task[outcomes.RECORDED_FIELD] == "issue"   # #2243's field stays whatever the switch says
    assert outcomes.RECORDED_BLOCK not in task


def test_the_history_route_keeps_items_and_adds_the_same_block(honest):
    db = _seeded_db()
    cid = _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    assert _correct(db, GROOM, "task-feed", cid, "done").status_code == 200
    body = _client(db, GROOM).get("/api/tasks/task-feed/outcome-corrections").json()
    assert [(i["before"]["outcome"], i["after"]["outcome"]) for i in body["items"]] == [("issue", "done")]
    assert body["recorded"] == _board(db, GROOM)[outcomes.RECORDED_BLOCK]
    assert body["recorded"]["outcome"] == "done"
    assert _client(db, GROOM).get("/api/tasks/no-such-task/outcome-corrections").json() == {"items": [], "recorded": None}
