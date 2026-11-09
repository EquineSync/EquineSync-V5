"""FF-38-R011, Barn Operations package B2: barn walk notes to tickets, inventory notes and care observations
(AI_FEATURES=assistant_barn_walk). Actual draft-job, workflow and horse ledger routes over the in-memory DB of
the care checklist tests; no provider, network or Mongo.

A care observation is a staff proposal until a care editor records it (lead, 31 Oct 2026): nothing reaches
the daily-care log, or any alert, before that."""
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from core import ai_barn_walk as walk
from core import care_capability_matrix as matrix
from core.horse_scope import REMOVED_FIELD
from routes.horse_ledger import build_router as ledger_router
from services.ai_draft_extractor import normalize_draft_payload
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_day_plan import DB
from test_ai_draft_pipeline import app_for
from _name_withholding_helpers import assert_name_withheld

NOTES = ("Fence board loose by paddock 3 gate. Fly spray nearly out in the feed room. "
         "June has a small cut on her left fore. Mia left the arena gate open again.")
WALKER = {"id": "walker", "barn_id": "barn", "role": "groom", "email_verified": True}
EDITOR = {"id": "editor", "barn_id": "barn", "role": "barn_manager", "email_verified": True}
TRAINER = {"id": "coach", "barn_id": "barn", "role": "trainer", "email_verified": True}
OWNER = {"id": "owner", "barn_id": "barn", "role": "horse_owner", "email_verified": True}


class Extractor:
    def __init__(self, observations=None):
        self.calls = []
        self.observations = observations

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        return normalize_draft_payload({
            "draft_work_ticket_candidates": [{"title": "Fix loose fence board", "details": "Paddock 3 gate", "review_status": "approved"}],
            "draft_inventory_candidates": [{"item_name": "Fly spray", "quantity": 0, "unit": "bottles"}],
            "draft_care_observations": self.observations if self.observations is not None else [
                {"horse_name": "June", "source_quote": "June has a small cut on her left fore", "horse_id": "h-far"},
                {"horse_name": "June", "source_quote": "x" * 501},
                "not an observation"],
            # Lists a walk never carries to review, and a done task it must never record.
            "draft_tasks": [{"title": "Fence fixed", "status": "done"}],
            "draft_care_candidates": [{"kind": "feed_completed", "horse_name": "June", "source_quote": "Fence board"}],
        }, source_type="barn_walk")


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_barn_walk")


def setup(extractor=None):
    db = DB()
    db.users.rows = [deepcopy(u) for u in (WALKER, EDITOR, TRAINER, OWNER)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.horses.rows = [{"id": "h1", "barn_id": "barn", "name": "Juniper", "barn_name": "June"},
                      {"id": "h-fenced", "barn_id": "barn", "name": "Fenced", REMOVED_FIELD: ["walker"]},
                      {"id": "h-far", "barn_id": "elsewhere", "name": "Far"}]
    db.riders.rows = [{"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11},
                      {"id": "r-adult", "barn_id": "barn", "full_name": "Dana Adult", "minor_status": "adult", "birthdate": "1990-01-01"}]
    who = dict(WALKER)
    extractor = extractor or Extractor()
    app = app_for(db, who, extractor=extractor)

    async def current():
        return who
    app.include_router(ledger_router(db=db, get_current_user=current), prefix="/api")
    return db, extractor, who, TestClient(app)


def act_as(who, user):
    who.clear()
    who.update(deepcopy(user))


def walk_job(client, notes=NOTES, key="walk-request-1"):
    made = client.post("/api/ai/draft-jobs", json={"source_type": "barn_walk", "source_text": notes, "idempotency_key": key})
    assert made.status_code == 201, made.text
    return made.json()["job"]


def observed(client, job):
    response = client.get(f"/api/ai/barn-walk/jobs/{job['id']}/observations")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    return response.json()


def propose(client, view, index=0, horse_id="h1", **extra):
    item = view["observations"][index]
    return client.post("/api/ai/barn-walk/proposals", json={
        "job_id": view["job_id"], "candidate_id": item["candidate_id"], "horse_id": horse_id,
        "expected_output_version": view["output_version"], "confirm_exact_item": True, **extra})


def care_written(db):
    return [db[c].rows for c in walk.CARE_COLLECTIONS if db[c].rows]


# ---------------- off ----------------

def test_switch_off_refuses_the_walk_and_every_proposal_route():
    db, extractor, who, client = setup()
    made = client.post("/api/ai/draft-jobs", json={"source_type": "barn_walk", "source_text": NOTES, "idempotency_key": "walk-off-1"})
    assert made.status_code == 404 and extractor.calls == [] and not db.ai_draft_jobs.rows
    assert client.get("/api/ai/barn-walk/capabilities").json() == {"enabled": False, "may_walk": False,
                                                                     "may_review_care": False, "effect": None}
    assert client.get("/api/ai/barn-walk/proposals").status_code == 404
    assert client.post("/api/ai/barn-walk/proposals/x/dismiss", json={"expected_version": "0" * 64, "reason": "Not needed"}).status_code == 404
    from core.ai_lanes import registry
    draft = next(lane for lane in registry()["lanes"] if lane["id"] == "draft_extraction")
    assert "barn_walk" not in draft["source_types"]


def test_switch_on_offers_the_walk_on_the_existing_draft_lane(on):
    from core.ai_lanes import registry
    from routes.ai_assistant import AI_OFFICIAL_SAVE_SOURCE_TYPES
    lanes = {lane["id"]: lane for lane in registry()["lanes"]}
    assert "barn_walk" in lanes["draft_extraction"]["source_types"]
    assert "barn_walk" in AI_OFFICIAL_SAVE_SOURCE_TYPES["work_task_repair"] | AI_OFFICIAL_SAVE_SOURCE_TYPES["inventory_supply"]
    family = next(f for f in registry()["not_admitted"] if f["id"] == "staff_barn_walk_assistant")
    assert "replaced by Barn Operations B2" in family["missing"] and "not yet built" not in family["missing"]


# ---------------- the walk ----------------

def test_young_riders_names_are_withheld_before_anything_is_sent_or_kept(on):
    db, extractor, who, client = setup()
    job = walk_job(client)
    sent = extractor.calls[0]["text"]
    assert "Mia" not in sent and "the rider left the arena gate open" in sent and "June has a small cut" in sent
    assert_name_withheld("Mia", db.ai_draft_jobs.rows, "ai_draft_jobs"); assert_name_withheld("Mia", db.ai_draft_sources.rows, "ai_draft_sources")
    assert job["source_type"] == "barn_walk"


def test_only_barn_staff_may_walk_and_only_typed_text(on):
    db, extractor, who, client = setup()
    act_as(who, OWNER)
    made = client.post("/api/ai/draft-jobs", json={"source_type": "barn_walk", "source_text": NOTES, "idempotency_key": "walk-owner-1"})
    assert made.status_code == 403 and extractor.calls == []
    act_as(who, WALKER)
    made = client.post("/api/ai/draft-jobs", json={"source_type": "barn_walk", "source_id": "some-upload", "idempotency_key": "walk-file-1"})
    assert made.status_code == 422 and extractor.calls == []


def test_the_walk_offers_one_candidate_per_item_and_writes_nothing(on):
    db, extractor, who, client = setup()
    job = walk_job(client)
    result = job["draft_result"]
    assert [t["title"] for t in result["draft_work_ticket_candidates"]] == ["Fix loose fence board"]
    assert result["draft_work_ticket_candidates"][0]["review_status"] == "needs_review"  # never pre-approved
    assert [i["item_name"] for i in result["draft_inventory_candidates"]] == ["Fly spray"]
    # Only the walk's own lists: no task marked done, no direct care write.
    assert "draft_tasks" not in result and "draft_care_candidates" not in result
    assert {"task_completion", "care_plan_change", "medication_change", "incident_report", "care_record_write"} <= set(result["blocked_actions"])
    assert [o["source_quote"] for o in result["draft_care_observations"]] == ["June has a small cut on her left fore"]
    assert "horse_id" not in result["draft_care_observations"][0]  # the model never chooses a horse
    assert not care_written(db) and not db.tasks.rows and not db[walk.PROPOSALS].rows
    # A walk's inventory quantity is not stock on hand: it starts unknown until the reviewer verifies it.
    from core.ai_review_provenance import initial_fields
    assert initial_fields("barn_walk", "inventory_supply", {"quantity": 0, "unit": "bottles"})["quantity"] is None


def test_candidate_identities_are_stable_when_the_draft_is_read_again(on):
    db, extractor, who, client = setup()
    job = walk_job(client)
    stored = db.ai_draft_jobs.rows[0]["draft_result"]
    assert walk.observations(stored) == job["draft_result"]["draft_care_observations"]


# ---------------- proposing ----------------

def test_a_proposal_is_pending_and_reaches_no_care_record_or_alert(on):
    db, extractor, who, client = setup()
    view = observed(client, walk_job(client))
    assert view["observations"][0]["proposal"] is None
    sent = propose(client, view)
    assert sent.status_code == 200, sent.text
    proposal = sent.json()["proposal"]
    assert proposal["status"] == "pending" and proposal["horse_id"] == "h1" and proposal["horse_name"] == "June"
    assert proposal["source_quote"] == "June has a small cut on her left fore" and proposal["proposer_user_id"] == "walker"
    assert not care_written(db)
    assert observed(client, {"id": view["job_id"]})["observations"][0]["proposal"]["id"] == proposal["id"]
    again = propose(client, view)
    assert again.json() == {"proposal": proposal, "duplicate": True} and len(db[walk.PROPOSALS].rows) == 1
    assert propose(client, view, horse_id="h-fenced").status_code == 404  # a horse the walker may not read
    other = deepcopy(view)
    assert propose(client, other, horse_id="h-far").status_code == 404


def test_one_observation_is_sent_for_one_horse_only(on, monkeypatch):
    db, extractor, who, client = setup()
    db.horses.rows.append({"id": "h2", "barn_id": "barn", "name": "Clover"})
    view = observed(client, walk_job(client))
    assert propose(client, view).status_code == 200
    assert propose(client, view, horse_id="h2").status_code == 409 and len(db[walk.PROPOSALS].rows) == 1


def test_a_proposal_needs_the_current_draft_and_the_exact_kept_words(on):
    db, extractor, who, client = setup()
    view = observed(client, walk_job(client))
    assert propose(client, view, confirm_exact_item=False).status_code == 422
    stale = {**view, "output_version": "0" * 64}
    assert propose(client, stale).status_code == 409
    # A quote that is not in the kept notes (the model paraphrased) cannot become a proposal.
    db.ai_draft_jobs.rows[0]["draft_result"]["draft_care_observations"][0]["source_quote"] = "June is lame"
    view = observed(client, {"id": view["job_id"]})
    assert propose(client, view).status_code == 422 and not db[walk.PROPOSALS].rows


def test_only_the_walkers_own_draft_may_be_proposed_from(on):
    db, extractor, who, client = setup()
    view = observed(client, walk_job(client))
    act_as(who, TRAINER)
    assert client.get(f"/api/ai/barn-walk/jobs/{view['job_id']}/observations").status_code == 404
    assert propose(client, view).status_code == 404
    act_as(who, OWNER)
    assert propose(client, view).status_code == 403


# ---------------- the care editor ----------------

def pending(client):
    response = client.get("/api/ai/barn-walk/proposals")
    assert response.status_code == 200, response.text
    return response.json()["proposals"]


def test_staff_see_their_own_proposals_and_editors_see_the_barns(on):
    db, extractor, who, client = setup()
    view = observed(client, walk_job(client))
    propose(client, view)
    assert len(pending(client)) == 1
    act_as(who, TRAINER)
    assert pending(client) == []
    act_as(who, EDITOR)
    assert [p["source_quote"] for p in pending(client)] == ["June has a small cut on her left fore"]
    act_as(who, OWNER)
    assert client.get("/api/ai/barn-walk/proposals").status_code == 403


def test_a_care_editor_records_it_through_the_daily_check_writer(on):
    db, extractor, who, client = setup()
    propose(client, observed(client, walk_job(client)))
    proposal = db[walk.PROPOSALS].rows[0]
    body = {"expected_version": proposal["version"], "status": "needs_attention", "confirm_exact_item": True}
    assert client.post(f"/api/ai/barn-walk/proposals/{proposal['id']}/record", json=body).status_code == 403  # the walker
    act_as(who, TRAINER)
    assert client.post(f"/api/ai/barn-walk/proposals/{proposal['id']}/record", json=body).status_code == 403
    act_as(who, EDITOR)
    assert client.post(f"/api/ai/barn-walk/proposals/{proposal['id']}/record", json={**body, "confirm_exact_item": False}).status_code == 422
    assert client.post(f"/api/ai/barn-walk/proposals/{proposal['id']}/record", json={**body, "expected_version": "0" * 64}).status_code == 409
    assert not care_written(db)
    done = client.post(f"/api/ai/barn-walk/proposals/{proposal['id']}/record", json=body)
    assert done.status_code == 200, done.text
    check = db.horse_daily_check_logs.rows[0]
    assert check["horse_id"] == "h1" and check["check_type"] == "general" and check["status"] == "needs_attention"
    assert check["notes"] == "June has a small cut on her left fore" and check["checked_by_user_id"] == "editor"
    review = check["ai_care_review"]
    assert review["proposed_by_user_id"] == "walker" and review["reviewed_by_user_id"] == "editor"
    assert review["task_completed"] is False and review["medication_administered"] is False
    assert len(db.horse_ledger_alerts.rows) == 1 and db.horse_ledger_audit.rows  # the ordinary check's effects
    row = db[walk.PROPOSALS].rows[0]
    assert row["status"] == "recorded" and row["recorded"]["by_user_id"] == "editor" and row["recorded"]["check_id"] == check["id"]
    again = client.post(f"/api/ai/barn-walk/proposals/{proposal['id']}/record", json=body)
    assert again.json() == {"ok": True, "id": check["id"], "duplicate": True} and len(db.horse_daily_check_logs.rows) == 1
    for collection in ("tasks", "medication_logs", "horse_medications", "incidents", "notifications"):
        assert not db[collection].rows
    dismissed = client.post(f"/api/ai/barn-walk/proposals/{proposal['id']}/dismiss",
                            json={"expected_version": row["version"], "reason": "Already treated"})
    assert dismissed.status_code == 409


def test_the_editor_chooses_whether_it_needs_attention_and_a_good_note_raises_no_alert(on):
    """Care review of #839: "needs attention" raises an owner-visible alert, so it is never the default."""
    db, extractor, who, client = setup()
    propose(client, observed(client, walk_job(client)))
    proposal = db[walk.PROPOSALS].rows[0]
    act_as(who, EDITOR)
    path = f"/api/ai/barn-walk/proposals/{proposal['id']}/record"
    assert client.post(path, json={"expected_version": proposal["version"], "confirm_exact_item": True}).status_code == 422
    assert client.post(path, json={"expected_version": proposal["version"], "status": "missed", "confirm_exact_item": True}).status_code == 422
    assert not care_written(db)
    done = client.post(path, json={"expected_version": proposal["version"], "status": "ok", "confirm_exact_item": True})
    assert done.status_code == 200, done.text
    check = db.horse_daily_check_logs.rows[0]
    assert check["status"] == "ok" and check["check_type"] == "general"
    assert not db.horse_ledger_alerts.rows and not db.horse_ledger_alert_events.rows
    # Provenance names people by id only: the horse's direct owner reads the whole check row.
    review = check["ai_care_review"]
    assert {review["proposed_by_user_id"], review["reviewed_by_user_id"]} == {"walker", "editor"}
    assert not any(isinstance(v, str) and ("Walker" in v or "Editor" in v) for v in review.values())


def test_a_dismissed_proposal_is_kept_for_staff_with_who_and_why(on):
    db, extractor, who, client = setup()
    propose(client, observed(client, walk_job(client)))
    proposal = db[walk.PROPOSALS].rows[0]
    act_as(who, EDITOR)
    path = f"/api/ai/barn-walk/proposals/{proposal['id']}/dismiss"
    assert client.post(path, json={"expected_version": proposal["version"], "reason": "x"}).status_code == 422
    done = client.post(path, json={"expected_version": proposal["version"], "reason": "  Old scar, vet saw it  "})
    assert done.status_code == 200, done.text
    row = db[walk.PROPOSALS].rows[0]
    assert row["status"] == "dismissed" and row["dismissed"]["by_user_id"] == "editor"
    assert row["dismissed"]["reason"] == "Old scar, vet saw it" and not care_written(db)
    recorded = client.post(f"/api/ai/barn-walk/proposals/{proposal['id']}/record",
                           json={"expected_version": row["version"], "status": "needs_attention", "confirm_exact_item": True})
    assert recorded.status_code == 409 and not care_written(db)
    act_as(who, WALKER)
    mine = client.get("/api/ai/barn-walk/proposals?status=dismissed").json()["proposals"]
    assert mine[0]["dismissed"]["reason"] == "Old scar, vet saw it"


def test_removed_walk_notes_cannot_be_recorded(on):
    db, extractor, who, client = setup()
    propose(client, observed(client, walk_job(client)))
    proposal = db[walk.PROPOSALS].rows[0]
    db.ai_draft_jobs.rows[0]["deleted_at"] = "2026-10-31T00:00:00+00:00"
    act_as(who, EDITOR)
    done = client.post(f"/api/ai/barn-walk/proposals/{proposal['id']}/record",
                       json={"expected_version": proposal["version"], "status": "needs_attention", "confirm_exact_item": True})
    assert done.status_code == 409 and not care_written(db)


# ---------------- Care's matrix ----------------

def test_the_care_matrix_holds_the_lane_until_it_is_switched_on():
    row = matrix.action("ai_barn_walk_care_observation")
    assert matrix.state(row, {}) == matrix.HELD
    assert not set(row.switched_routes) & set(matrix.classified_routes({}))
    on = {"AI_FEATURES": "assistant_barn_walk"}
    assert matrix.state(row, on) == matrix.CURRENT
    assert set(row.switched_routes) <= set(matrix.classified_routes(on))
    router = ledger_router(db=None, get_current_user=lambda: None)
    mounted = {(m, "/api" + r.path) for r in router.routes if r.path.startswith("/ai/barn-walk") for m in r.methods - {"HEAD"}}
    assert set(row.switched_routes) == mounted
    assert walk.PROPOSALS in row.switched_writers and "horse_daily_check_logs" in row.switched_writers


# ---------------- through a workflow ----------------

def test_a_workflow_walk_keeps_only_the_redacted_notes_in_its_command(on):
    """The coordinator needs real transactions (as test_ai_workflow_coordinator): a per-test Mongo database."""
    import asyncio
    import os
    import uuid
    import httpx
    from fastapi import FastAPI
    from motor.motor_asyncio import AsyncIOMotorClient
    from routes.ai_assistant import build_router

    async def run():
        mongo = AsyncIOMotorClient(os.environ["INPUT_RECOVERY_TEST_MONGO_URL"], serverSelectionTimeoutMS=3000)
        db = mongo["es_b2_barn_walk_test_" + uuid.uuid4().hex]
        try:
            await db.users.insert_one(deepcopy(WALKER))
            await db.barns.insert_one({"id": "barn", "status": "active", "timezone": "UTC"})
            await db.riders.insert_one({"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11})
            extractor = Extractor()

            async def current():
                return deepcopy(WALKER)

            async def audit(**kwargs):
                return None
            app = FastAPI()
            app.include_router(build_router(db=db, get_current_user=current, extractor=extractor, audit_record=audit), prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as http:
                made = await http.post("/api/ai/workflows", json={"request_id": "walk_workflow_1", "title": "Morning walk",
                                       "sources": [{"client_id": "walk", "label": "Walk", "source_type": "barn_walk"}]})
                assert made.status_code == 201, made.text
                workflow = made.json()["workflow"]
                slot = workflow["sources"][0]
                ran = await http.post(f"/api/ai/workflows/{workflow['id']}/commands", json={
                    "request_id": "walk_generate_1", "action": "generate",
                    "payload": {"source_slot_id": slot["id"], "expected_source_version": slot["version"], "source_text": NOTES,
                                "prompt": "Mia Lowe asked me to log the gate"}})
                assert ran.status_code == 200, ran.text
            assert extractor.calls and "Mia" not in extractor.calls[0]["text"]
            for collection in ("ai_workflow_commands", "ai_workflows", "ai_draft_jobs", "ai_draft_sources"):
                rows = await db[collection].find({}).to_list(None)
                assert rows, collection; assert_name_withheld("Mia", rows, collection)
            command = await db.ai_workflow_commands.find_one({"action": "generate"})
            assert "the rider left the arena gate open" in command["draft_body"]["source_text"]
            assert command["draft_body"]["prompt"] == "the rider asked me to log the gate"
        finally:
            await mongo.drop_database(db.name)
            mongo.close()
    asyncio.run(run())


def test_a_workflow_cannot_open_a_walk_for_someone_who_is_not_barn_staff(on):
    db, extractor, who, client = setup()
    act_as(who, OWNER)
    made = client.post("/api/ai/workflows", json={"request_id": "walk_workflow_2", "title": "Walk",
                                                   "sources": [{"client_id": "walk", "label": "Walk", "source_type": "barn_walk"}]})
    assert made.status_code == 403 and not db.ai_workflows.rows



# ---------------- review of c490d585 ----------------

def test_the_persons_instructions_are_redacted_too(on):
    db, extractor, who, client = setup()
    made = client.post("/api/ai/draft-jobs", json={"source_type": "barn_walk", "source_text": NOTES, "idempotency_key": "walk-prompt-1",
                                                   "prompt": "Mia Lowe asked me to log the gate"})
    assert made.status_code == 201, made.text
    assert "Mia" not in str(extractor.calls); assert_name_withheld("Mia", db.ai_draft_jobs.rows, "ai_draft_jobs")
    assert "the rider asked me to log the gate" in str(extractor.calls[0])


@pytest.mark.parametrize("switched", [False, True])
def test_a_walk_is_never_a_stored_file(monkeypatch, switched):
    if switched:
        monkeypatch.setenv("AI_FEATURES", "assistant_barn_walk")
    db, extractor, who, client = setup()
    made = client.post("/api/ai/draft-jobs/upload-intents", json={"source_type": "barn_walk", "filename": "walk.txt",
                                                                  "mime_type": "text/plain", "byte_size": 120, "prompt_hint": "Mia's gate"})
    assert made.status_code == 422 and "typed or dictated" in made.text
    assert not db.ai_draft_sources.rows and not db.ai_upload_intents.rows


def test_the_model_never_chooses_who_does_a_job(on):
    result = normalize_draft_payload({"draft_work_ticket_candidates": [
        {"title": "Fix fence", "assigned_role": "groom", "assigned_user_id": "u-9", "assignee": "Sam"}]}, source_type="barn_walk")
    ticket = result["draft_work_ticket_candidates"][0]
    assert ticket["assigned_role"] is None and "assigned_user_id" not in ticket and "assignee" not in ticket


def test_an_editor_removed_from_the_horse_neither_sees_nor_dismisses_its_proposal(on):
    db, extractor, who, client = setup()
    propose(client, observed(client, walk_job(client)))
    proposal = db[walk.PROPOSALS].rows[0]
    next(h for h in db.horses.rows if h["id"] == "h1")[REMOVED_FIELD] = ["editor"]
    act_as(who, EDITOR)
    assert pending(client) == []
    body = {"expected_version": proposal["version"], "reason": "Not ours to judge"}
    assert client.post(f"/api/ai/barn-walk/proposals/{proposal['id']}/dismiss", json=body).status_code == 404
    record = {"expected_version": proposal["version"], "status": "ok", "confirm_exact_item": True}
    assert client.post(f"/api/ai/barn-walk/proposals/{proposal['id']}/record", json=record).status_code == 404
    assert db[walk.PROPOSALS].rows[0]["status"] == "pending" and not care_written(db)


def test_removed_walk_notes_hide_their_proposals_from_everyone(on):
    db, extractor, who, client = setup()
    propose(client, observed(client, walk_job(client)))
    proposal = db[walk.PROPOSALS].rows[0]
    db.ai_draft_jobs.rows[0]["deleted_at"] = "2026-10-31T00:00:00+00:00"
    assert pending(client) == []  # the walker
    act_as(who, EDITOR)
    assert pending(client) == []
    body = {"expected_version": proposal["version"], "reason": "Not needed now"}
    assert client.post(f"/api/ai/barn-walk/proposals/{proposal['id']}/dismiss", json=body).status_code == 409


def test_capabilities_read_the_current_role_not_the_session(on):
    db, extractor, who, client = setup()
    act_as(who, EDITOR)
    assert client.get("/api/ai/barn-walk/capabilities").json()["may_review_care"] is True
    next(u for u in db.users.rows if u["id"] == "editor")["role"] = "groom"  # demoted since signing in
    caps = client.get("/api/ai/barn-walk/capabilities").json()
    assert caps["may_review_care"] is False and caps["may_walk"] is True


def test_a_recorded_walk_check_carries_no_young_riders_name(on):
    """Lead, 1 Nov 2026: the owner and a grant recipient read a confirmed check's notes as the care fact, so the
    minor-name withholding must already be in the words the check stores. A quote can only be a passage of the
    redacted notes: the withheld name never reaches the check, and a quote still naming the rider is refused."""
    kept = "the rider left the arena gate open again"
    db, extractor, who, client = setup(Extractor([{"horse_name": "June", "source_quote": kept},
                                                  {"horse_name": "June", "source_quote": "Mia left the arena gate open again"}]))
    view = observed(client, walk_job(client))
    named = propose(client, view, index=1)  # the model's quote still names her: not a passage of the kept notes
    assert named.status_code == 422, named.text
    assert not db[walk.PROPOSALS].rows and not care_written(db)
    assert propose(client, view, index=0).status_code == 200
    proposal = db[walk.PROPOSALS].rows[0]
    act_as(who, EDITOR)
    done = client.post(f"/api/ai/barn-walk/proposals/{proposal['id']}/record",
                       json={"expected_version": proposal["version"], "status": "needs_attention", "confirm_exact_item": True})
    assert done.status_code == 200, done.text
    check = db.horse_daily_check_logs.rows[0]
    assert check["notes"] == kept and check["payload"]["general"]["observation"] == kept
    assert "Mia" not in str(check)
