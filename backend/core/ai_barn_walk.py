"""Barn walk notes to tickets (FF-38-R011, Barn Operations package B2), on the existing draft lanes.

Behind ``AI_FEATURES=assistant_barn_walk``; generation also needs the AI provider. Founder B24 (27 Oct
2026, docs/AI_ASSISTANT_PACKAGES.md) folds the Staff Barn Walk family into this one use case.

* Who: barn staff (``AI_OFFICIAL_SAVE_ALLOWED_ROLES`` of routes/ai_assistant), in their active barn.
* What the model sees: the person's own typed or dictated walk notes, with the name of every rider in the
  barn not known to be an adult replaced by "the rider" (core/ai_minor_names) before the notes are hashed,
  stored or sent, in a workflow command as well as the draft job.
* What comes back, one candidate per item: work tickets and inventory notes, which the person saves item
  by item through the existing review (``work_task_repair`` and ``inventory_supply``: a ticket is always
  open, and an inventory quantity starts unknown), and care observations.
* A care observation is a staff proposal, not a care record (lead, 31 Oct 2026). The person chooses the
  horse and sends the exact quoted words to the care editors for that horse (admin and barn manager, the
  ``MANAGERS`` of core/recovery_care_editors). Only when an editor records it, choosing whether it is fine
  or needs attention, does it reach the daily-care log, through the same daily-check writer as every other
  check, and so any alert and the owner's view. Recording never completes or advances a task.
  An editor may dismiss it instead, with a reason; dismissed proposals are kept, for staff only. Pending
  and dismissed proposals are read by nothing else: no owner view, digest or AI context.
* Never: a care-plan, medication or incident change, a task marked done, or a horse chosen by the model.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from pymongo.errors import DuplicateKeyError

from core import ai_workflows
from core.tenancy import resolve_barn_id

FEATURE = "assistant_barn_walk"
SOURCE_TYPE = "barn_walk"
PROPOSALS = "ai_barn_walk_care_proposals"
SCHEMA = "barn-walk-care-proposal:v1"
PRIVATE = {"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"}
SOURCE_MAX = 16000  # DraftJobCreateIn.source_text: the redacted notes must still fit
QUOTE_MAX = 500
CARE_COLLECTIONS = ("horse_daily_check_logs", "horse_ledger_audit", "horse_ledger_alerts", "horse_ledger_alert_events")


def enabled(env=None) -> bool:
    from core import ai_features
    return ai_features.enabled(FEATURE, env)


def fail(message, status=409):
    raise HTTPException(status, {"code": "barn_walk_unavailable", "message": message}, headers=PRIVATE)


def editors():
    from core.recovery_care_editors import MANAGERS
    return MANAGERS


def now():
    return datetime.now(timezone.utc).isoformat()


async def current_walk_actor(db, user, *, session=None):
    """Barn staff in their active barn, while the switch is on."""
    if not enabled():
        fail("Barn walk notes are not available.", 404)
    from routes.ai_assistant import AI_OFFICIAL_SAVE_ALLOWED_ROLES
    actor = await ai_workflows.current_actor(db, user, session=session)
    if str(actor.get("role") or "").lower() not in AI_OFFICIAL_SAVE_ALLOWED_ROLES:
        fail("Barn walk notes are for barn staff.", 403)
    return actor


async def redact(db, actor, text):
    """The notes with every young rider's name withheld, in full: never cut, so nothing after a name is lost."""
    from core.ai_minor_names import barn_minor_names, redactor
    words = redactor(await barn_minor_names(db, actor))(text, None)
    if len(words) > SOURCE_MAX:
        fail("These notes are too long once names are withheld. Shorten them.", 422)
    return words


def observations(result):
    """Untrusted model values cannot choose a horse or add fields: a quote and a horse-name hint only."""
    values = result.get("draft_care_observations") if isinstance(result, dict) else None
    out = []
    for index, value in enumerate(values[:25] if isinstance(values, list) else []):
        if not isinstance(value, dict):
            continue
        quote, hint = value.get("source_quote"), value.get("horse_name")
        if not isinstance(quote, str) or not quote.strip() or len(quote) > QUOTE_MAX:
            continue
        item = {"source_quote": quote, "horse_name": hint[:120] if isinstance(hint, str) else None}
        item["candidate_id"] = ai_workflows.digest({"index": index, **item})[:32]
        out.append(item)
    return out


def proposal_id(job_id, output, candidate_id):
    return "bwcp_" + ai_workflows.digest({"job": job_id, "output": output, "candidate": candidate_id})[:40]


def stamp(row):
    row["version"] = ai_workflows.digest({k: row.get(k) for k in ("id", "status", "horse_id", "source_quote", "updated_at")})
    return row


def public(row):
    if not row:
        return None
    return {k: row.get(k) for k in ("id", "horse_id", "horse_name", "source_quote", "status", "version", "created_at",
                                    "proposer_user_id", "source_job_id", "recorded", "dismissed")}


class Propose(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(min_length=1, max_length=100)
    candidate_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    horse_id: str = Field(min_length=1, max_length=128)
    expected_output_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm_exact_item: StrictBool


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    # The editor's own judgement, with no default: "needs attention" raises an owner-visible alert, so a
    # good-news note ("coat shining") must not become one by inference (Care review, FF-21-R010).
    status: Literal["ok", "needs_attention"]
    confirm_exact_item: StrictBool


class Dismiss(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    reason: str = Field(min_length=3, max_length=500)


async def load_walk_job(db, user, job_id):
    """The person's own walk draft, while it is ready and its source is still kept."""
    actor = await current_walk_actor(db, user)
    from routes import ai_assistant as policy
    job = await db[policy.AI_JOB_COLLECTION].find_one({"id": job_id, "barn_id": resolve_barn_id(actor), "user_id": actor["id"]}, {"_id": 0})
    if not job or job.get("deleted_at") or job.get("discarded_at") or job.get("source_type") != SOURCE_TYPE:
        fail("Walk notes not found.", 404)
    from core.ai_original_sources import output_removed
    if await output_removed(db, job):  # FF-38-R014: a removed source or workflow output
        fail("Walk notes not found.", 404)
    if job.get("status") not in {"draft_ready", "draft_needs_manual_review"} or job.get("review_status") == "rejected":
        fail("These walk notes are not ready to review.")
    return actor, job


def register(router, *, db, get_current_user, load_horse, require_creator, experience_gate, record_check):
    """Mounted on the horse ledger router, which owns the daily-check writer an editor records through."""
    from core.ai_care_handoffs import SessionStore
    from routes import ai_assistant as policy

    async def notes_kept(store, row, *, session=None):
        """FF-38-R014: a proposal is read or acted on only while the walk notes behind it are kept."""
        from core.ai_original_sources import output_removed
        job = await store[policy.AI_JOB_COLLECTION].find_one({"id": row["source_job_id"], "barn_id": row["barn_id"]}, {"_id": 0})
        return bool(job and not job.get("deleted_at") and not job.get("discarded_at")
                    and not await output_removed(db, job, session=session))

    async def horse_for(store, actor, row):
        """The horse ledger's own gate: this barn, and not a custodian the owner removed."""
        try:
            return await load_horse(row["horse_id"], actor, store=store)
        except HTTPException:
            return None

    @router.get("/ai/barn-walk/capabilities")
    async def capabilities(response: Response, user=Depends(get_current_user)):
        response.headers.update(PRIVATE)
        on = enabled()
        try:
            actor = await current_walk_actor(db, user) if on else None  # fresh role in the active barn
        except HTTPException:
            actor = None
        role = str((actor or {}).get("role") or "").lower()
        return {"enabled": on, "may_walk": actor is not None, "may_review_care": bool(actor and role in editors()),
                "effect": "care_proposal_only" if on else None}

    @router.get("/ai/barn-walk/jobs/{job_id}/observations")
    async def view(job_id: str, response: Response, user=Depends(get_current_user)):
        response.headers.update(PRIVATE)
        actor, job = await load_walk_job(db, user, job_id)
        sent = await db[PROPOSALS].find({"barn_id": resolve_barn_id(actor), "source_job_id": job["id"]}, {"_id": 0}).to_list(50)
        by_candidate = {row["candidate_id"]: row for row in sent if row.get("source_output_version") == policy._output_version(job)}
        return {"job_id": job["id"], "output_version": policy._output_version(job),
                "observations": [{**item, "proposal": public(by_candidate.get(item["candidate_id"]))}
                                 for item in observations(job.get("draft_result"))]}

    @router.post("/ai/barn-walk/proposals")
    async def propose(body: Propose, response: Response, user=Depends(get_current_user)):
        response.headers.update(PRIVATE)
        actor, job = await load_walk_job(db, user, body.job_id)
        if body.confirm_exact_item is not True:
            fail("Review and confirm this exact observation.", 422)
        output = policy._output_version(job)
        if body.expected_output_version != output:
            fail("These walk notes changed. Review the current draft.")
        item = next((o for o in observations(job.get("draft_result")) if o["candidate_id"] == body.candidate_id), None)
        if not item:
            fail("This observation changed. Review the current draft.")
        barn = resolve_barn_id(actor)
        from core.horse_scope import horse_read_filter
        horse = await db.horses.find_one(horse_read_filter(actor, {"id": body.horse_id, "barn_id": barn}), {"_id": 0, "id": 1, "name": 1, "barn_name": 1})
        if not horse:
            fail("Horse not found.", 404)
        # The quote must be the person's own words, exactly as kept (already with young riders' names withheld).
        from core.ai_original_sources import _open, _removed
        source = await db.ai_draft_sources.find_one({"id": job.get("source_id"), "barn_id": barn, "user_id": actor["id"]})
        if not source or _removed(source) or source.get("source_type") != SOURCE_TYPE or source.get("sha256") != job.get("source_sha256"):
            fail("The original walk notes cannot be verified.")
        if item["source_quote"] not in _open(source, job["id"]):
            fail("The observation is not an exact passage of the walk notes.", 422)
        pid = proposal_id(job["id"], output, item["candidate_id"])

        async def sent():
            # One proposal per observation: a retry answers with it, whatever has happened to it since.
            existing = await db[PROPOSALS].find_one({"_id": pid, "barn_id": barn}, {"_id": 0})
            if existing and existing["horse_id"] != horse["id"]:
                fail("This observation was already sent for a different horse.")
            return existing and {"proposal": public(existing), "duplicate": True}
        if replay := await sent():
            return replay
        at = now()
        row = stamp({"_id": pid, "id": pid, "schema": SCHEMA, "barn_id": barn, "horse_id": horse["id"],
                     "horse_name": horse.get("barn_name") or horse.get("name"), "source_quote": item["source_quote"],
                     "proposer_user_id": actor["id"], "proposer_role": actor.get("role"), "source_job_id": job["id"],
                     "source_output_version": output, "source_sha256": job.get("source_sha256"),
                     "candidate_id": item["candidate_id"], "status": "pending", "created_at": at, "updated_at": at,
                     "recorded": None, "dismissed": None})
        try:
            await db[PROPOSALS].insert_one(row)
        except DuplicateKeyError:  # a concurrent first send
            if replay := await sent():
                return replay
            raise
        return {"proposal": public(row), "duplicate": False}

    @router.get("/ai/barn-walk/proposals")
    async def listing(response: Response, status: Literal["pending", "recorded", "dismissed"] = "pending",
                      user=Depends(get_current_user)):
        response.headers.update(PRIVATE)
        actor = await current_walk_actor(db, user)
        query = {"barn_id": resolve_barn_id(actor), "status": status}
        if str(actor.get("role") or "").lower() not in editors():
            query["proposer_user_id"] = actor["id"]  # staff see only what they sent
        rows = await db[PROPOSALS].find(query, {"_id": 0}).to_list(200)
        rows.sort(key=lambda row: row.get("created_at") or "", reverse=True)
        shown = []
        for row in rows:
            if len(shown) == 100:
                break
            if await horse_for(db, actor, row) and await notes_kept(db, row):
                shown.append(public(row))
        return {"status": status, "proposals": shown}

    async def decide(pid, user, body, apply):
        async def transaction(session):
            store = SessionStore(db, session)
            actor = await current_walk_actor(store, user, session=session)
            if str(actor.get("role") or "").lower() not in editors():
                fail("Only a care editor for this horse may record or dismiss a care observation.", 403)
            row = await store[PROPOSALS].find_one({"_id": pid, "barn_id": resolve_barn_id(actor)})
            if not row:
                fail("Care observation not found.", 404)
            return await apply(store, session, actor, row)
        return await policy._review_transaction(db, transaction, collections=(PROPOSALS, *CARE_COLLECTIONS))

    async def settle(store, row, status, decision):
        at = now()
        changed = await store[PROPOSALS].update_one(
            {"_id": row["_id"], "status": "pending", "version": row["version"]},
            {"$set": stamp({"id": row["id"], "horse_id": row["horse_id"], "source_quote": row["source_quote"],
                            "status": status, "updated_at": at, status: {**decision, "at": at}})})
        if changed.matched_count != 1:
            fail("This care observation changed. Review it again.")

    @router.post("/ai/barn-walk/proposals/{proposal}/record")
    async def record(proposal: str, body: Record, response: Response, user=Depends(get_current_user)):
        response.headers.update(PRIVATE)
        if body.confirm_exact_item is not True:
            fail("Review and confirm this exact observation.", 422)

        async def apply(store, session, actor, row):
            if row["status"] == "recorded":
                return {"ok": True, "id": row["recorded"]["check_id"], "duplicate": True}
            if row["status"] != "pending":
                fail("This care observation was dismissed.")
            if row["version"] != body.expected_version:
                fail("This care observation changed. Review it again.")
            horse = await load_horse(row["horse_id"], actor, store=store)
            require_creator(actor, horse)
            await experience_gate(actor, horse, "general", store=store)
            if not await notes_kept(store, row, session=session):
                fail("The walk notes behind this observation were removed.")
            check_id = "hdcl_bw_" + ai_workflows.digest({"proposal": row["id"]})[:32]
            daily = {"check_type": "general", "status": body.status, "notes": row["source_quote"],
                     "payload": {"general": {"observation": row["source_quote"]}}}
            provenance = {"kind": "barn_walk_observation", "proposal_id": row["id"], "source_job_id": row["source_job_id"],
                          "source_output_version": row["source_output_version"], "source_sha256": row.get("source_sha256"),
                          "candidate_id": row["candidate_id"], "proposed_by_user_id": row["proposer_user_id"],
                          "reviewed_by_user_id": actor["id"], "occurred_at": None,
                          "time_basis": "recorded_at_confirmation_actual_time_unspecified",
                          "task_completed": False, "medication_administered": False}
            result = await record_check(store, horse, actor, daily, check_id=check_id, provenance=provenance)
            await settle(store, row, "recorded", {"by_user_id": actor["id"], "check_id": check_id})
            return {"ok": True, "id": result["id"], "duplicate": False}
        return await decide(proposal, user, body, apply)

    @router.post("/ai/barn-walk/proposals/{proposal}/dismiss")
    async def dismiss(proposal: str, body: Dismiss, response: Response, user=Depends(get_current_user)):
        response.headers.update(PRIVATE)

        async def apply(store, session, actor, row):
            if row["status"] == "dismissed":
                return {"ok": True, "duplicate": True}
            if row["status"] != "pending":
                fail("This care observation was already recorded.")
            if row["version"] != body.expected_version:
                fail("This care observation changed. Review it again.")
            if not await horse_for(store, actor, row):
                fail("Horse not found.", 404)
            if not await notes_kept(store, row, session=session):
                fail("The walk notes behind this observation were removed.")
            await settle(store, row, "dismissed", {"by_user_id": actor["id"], "reason": body.reason.strip()})
            return {"ok": True, "duplicate": False}
        return await decide(proposal, user, body, apply)
