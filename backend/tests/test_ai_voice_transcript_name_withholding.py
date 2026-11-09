"""Voice transcripts withhold young riders' names at intake, as barn walk notes do (Care's review, 31 Oct 2026).

A named rider not known to be an adult never reaches the provider, a stored source, a draft, a workflow
receipt or a saved ticket. A transcript is typed or dictated text, never an uploaded file, because a file
reaches private storage before anything could be withheld. Care's exact-passage check still works: the kept
transcript and the model's quotes are both the redacted text, so a quote naming the rider is refused."""
import asyncio
import json
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from core.ai_original_sources import _open
from _name_withholding_helpers import assert_name_withheld
from routes.horse_ledger import build_router as ledger_router
from services.ai_draft_extractor import normalize_draft_payload
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_day_plan import DB
from test_ai_draft_pipeline import app_for

TRANSCRIPT = "Mia Lowe left the arena gate open. The latch on stall three is loose. Mia noticed a cut on Clover's leg."
REDACTED = "the rider left the arena gate open. The latch on stall three is loose. the rider noticed a cut on Clover's leg."
MANAGER = {"id": "manager", "barn_id": "barn", "role": "barn_manager", "email_verified": True}
MINOR = {"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11}


class Extractor:
    """Builds its candidates from the text it receives, so any name that reached it would show downstream."""
    def __init__(self, quotes=None):
        self.calls, self.quotes = [], quotes

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        text = kwargs.get("text") or ""
        first = text.split(".")[0]
        return normalize_draft_payload({
            "draft_work_ticket_candidates": [{"title": first[:120], "details": text[:400], "category": "repair"}],
            "draft_care_candidates": [{"kind": "observation", "horse_name": "Clover", "source_quote": q} for q in (self.quotes or [])],
        }, source_type="voice_transcript")


def setup(extractor=None):
    db = DB()
    db.users.rows = [deepcopy(MANAGER)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.horses.rows = [{"id": "clover", "name": "Clover", "barn_id": "barn"}]
    db.riders.rows = [deepcopy(MINOR), {"id": "r-adult", "barn_id": "barn", "full_name": "Dana Adult", "minor_status": "adult", "birthdate": "1990-01-01"}]
    extractor = extractor or Extractor()
    app = app_for(db, deepcopy(MANAGER), extractor=extractor)

    async def current():
        return deepcopy(MANAGER)
    app.include_router(ledger_router(db=db, get_current_user=current), prefix="/api")
    return db, extractor, TestClient(app)


def transcript_job(client, text=TRANSCRIPT, **extra):
    made = client.post("/api/ai/draft-jobs", json={"source_type": "voice_transcript", "source_text": text,
                                                   "idempotency_key": "voice-request-1", **extra})
    assert made.status_code == 201, made.text
    return made.json()["job"]


def test_a_named_young_rider_never_reaches_the_provider_or_anything_kept():
    db, extractor, client = setup()
    job = transcript_job(client, prompt="Mia Lowe asked me to log these")
    sent = extractor.calls[0]
    assert sent["text"] == REDACTED and sent["prompt"] == "the rider asked me to log these"
    for collection in ("ai_draft_jobs", "ai_draft_sources"):
        assert_name_withheld("Mia", db[collection].rows, collection)
    source = db.ai_draft_sources.rows[0]
    assert _open(source, job["id"]) == REDACTED  # the kept original is the redacted text
    ticket = job["draft_result"]["draft_work_ticket_candidates"][0]
    assert ticket["title"] == "the rider left the arena gate open" and "Mia" not in str(job["draft_result"])


def test_an_adult_riders_name_is_kept():
    db, extractor, client = setup()
    transcript_job(client, text="Dana Adult fixed the gate.")
    assert extractor.calls[0]["text"] == "Dana Adult fixed the gate."


def test_a_transcript_is_never_an_uploaded_file():
    db, extractor, client = setup()
    intent = client.post("/api/ai/draft-jobs/upload-intents", json={"source_type": "voice_transcript", "filename": "note.txt",
                                                                    "mime_type": "text/plain", "byte_size": 80, "prompt_hint": "Mia"})
    assert intent.status_code == 422 and "typed or dictated" in intent.text
    made = client.post("/api/ai/draft-jobs", json={"source_type": "voice_transcript", "source_id": "ai_src_x", "idempotency_key": "voice-file-1"})
    assert made.status_code == 422 and extractor.calls == [] and not db.ai_draft_sources.rows


def test_a_retry_of_the_same_transcript_replays_the_same_job():
    db, extractor, client = setup()
    first = transcript_job(client)
    again = transcript_job(client)
    assert again["id"] == first["id"] and len(extractor.calls) == 1


# ---------------- Care's exact-passage check ----------------

SCHEMA = "ai-care-handoff:v1"


def handoff(client, job, index, horse="clover"):
    view = client.get(f"/api/ai/care-handoffs/{job['id']}").json()
    item = view["candidates"][index]
    return client.get(f"/api/ai/care-handoffs/{job['id']}/{item['candidate_id']}/{horse}")


def record(client, job, preview, request_id):
    return client.post("/api/editor-commands/ai_care_handoff/record", json={
        "request_id": request_id, "base_version": preview["source_version"],
        "context": {"subject_id": preview["horse"]["id"], "record_id": job["id"] + "~" + preview["candidate"]["candidate_id"],
                    "source_version": SCHEMA},
        "data": {"expected_output_version": preview["output_version"], "confirm_exact_item": True}})


def test_a_redacted_quote_still_records_and_a_quote_naming_the_rider_is_refused():
    db, extractor, client = setup(Extractor(quotes=["the rider noticed a cut on Clover's leg", "Mia noticed a cut on Clover's leg"]))
    job = transcript_job(client)
    kept = handoff(client, job, 0)
    assert kept.status_code == 200, kept.text
    done = record(client, job, kept.json(), "care-command-1")
    assert done.status_code == 200, done.text
    check = db.horse_daily_check_logs.rows[0]
    assert check["notes"] == "the rider noticed a cut on Clover's leg" and "Mia" not in str(check)
    named = handoff(client, job, 1)
    assert named.status_code == 422  # not an exact passage of the kept (redacted) transcript
    assert len(db.horse_daily_check_logs.rows) == 1


# ---------------- through a workflow, to a saved ticket ----------------

def test_a_workflow_transcript_saves_a_ticket_with_no_young_riders_name():
    """The coordinator needs real transactions: the per-test Mongo harness of test_ai_workflow_coordinator."""
    from test_ai_workflow_coordinator import Harness

    async def run():
        async with Harness() as h:
            await h.db.riders.insert_one({**MINOR, "barn_id": "barn-a"})
            extractor = Extractor()
            h.extractor.extract = extractor.extract
            await h.create(source_type="voice_transcript")
            slot = h.w["sources"][0]
            await h.cmd("generate", {"source_slot_id": slot["id"], "expected_source_version": slot["version"],
                                     "source_text": TRANSCRIPT, "prompt": "Mia Lowe asked me to log these"})
            assert extractor.calls and "Mia" not in str(extractor.calls)
            await h.review()
            confirmed = await h.cmd("confirm", h.selection())
            assert confirmed["command"]["state"] == "completed"
            tickets = await h.db.ai_work_repair_tickets.find({}).to_list(None)
            assert tickets and tickets[0]["title"] == "the rider left the arena gate open"
            for collection in ("ai_work_repair_tickets", "ai_workflow_commands", "ai_workflows", "ai_draft_jobs", "ai_draft_sources"):
                rows = await h.db[collection].find({}).to_list(None)
                assert_name_withheld("Mia", rows, collection)
            command = await h.db.ai_workflow_commands.find_one({"action": "generate"})
            assert command["draft_body"]["source_text"] == REDACTED
            assert command["draft_body"]["prompt"] == "the rider asked me to log these"
    asyncio.run(run())


def test_a_workflow_cannot_take_a_transcript_file():
    """A confirmed, uploaded transcript file in the barn is refused by the intake rule (422), not by a missing
    source (404): without the rule, this source would be read and sent as it is."""
    from test_ai_workflow_coordinator import Harness

    async def run():
        async with Harness() as h:
            await h.db.ai_draft_sources.insert_one({
                "id": "ai_src_voice_file", "barn_id": "barn-a", "user_id": "author", "source_type": "voice_transcript",
                "status": "uploaded", "mime_type": "text/plain", "filename": "note.txt", "byte_size": 40,
                "confirmed_byte_size": 40, "storage_key": "private/voice/note.txt", "sha256": "0" * 64})
            await h.create(source_type="voice_transcript")
            slot = h.w["sources"][0]
            ran = await h.http.post("/api/ai/workflows/" + h.w["id"] + "/commands", json={
                "request_id": "voice_file_generate_1", "action": "generate",
                "payload": {"source_slot_id": slot["id"], "expected_source_version": slot["version"], "source_id": "ai_src_voice_file"}})
            command = next(x for x in ran.json()["workflow"]["commands"] if x["request_id"] == "voice_file_generate_1")
            assert command["state"] == "rejected" and command["error_code"] == "generation_admission_refused"
            assert await h.db.ai_draft_jobs.count_documents({}) == 0
            # The same confirmed source on the plain route: refused by the intake rule itself, not as missing.
            plain = await h.http.post("/api/ai/draft-jobs", json={"source_type": "voice_transcript", "source_id": "ai_src_voice_file",
                                                                  "idempotency_key": "voice-file-plain-1"})
            assert plain.status_code == 422 and "typed or dictated" in plain.text, plain.text
            assert await h.db.ai_draft_jobs.count_documents({}) == 0
    asyncio.run(run())


def test_redacted_instructions_must_still_fit_their_own_limit():
    """The redacted model is copied without being validated again, so the 1200-character prompt limit is
    checked on the redacted text: "Mia" becoming "the rider" cannot carry a prompt past it."""
    db, extractor, client = setup()
    prompt = ("Mia " * 300)[:1199]  # 1199 characters, under the limit; redacted, far over it
    made = client.post("/api/ai/draft-jobs", json={"source_type": "voice_transcript", "source_text": TRANSCRIPT,
                                                   "idempotency_key": "voice-long-prompt-1", "prompt": prompt})
    assert made.status_code == 422 and "intake_too_long" in made.text
    assert extractor.calls == [] and not db.ai_draft_jobs.rows and not db.ai_draft_sources.rows
