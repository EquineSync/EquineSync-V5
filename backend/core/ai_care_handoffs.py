"""Individually reviewed transcript candidates into the owning daily-care log.

An observation is never task completion. The only performed-care candidate is
plain feeding; medication, instructions, scheduling and task writes are absent.
Each candidate has one immutable owning identity across request IDs and horses.
"""
from copy import deepcopy

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from core import ai_workflows, editor_commands
from core.tenancy import resolve_barn_id

SCHEMA = "ai-care-handoff:v1"
ADAPTER = "ai_care_handoff"
KINDS = {"feed_completed", "observation"}
COLLECTIONS = ("horse_daily_check_logs", "horse_ledger_audit", "horse_ledger_alerts", "horse_ledger_alert_events")


def planned_snapshot(horse, profile):
    """Only named care facts; no copied private/unknown profile fields."""
    from routes.horse_ledger import _project_schedule
    from core.care_ledger_turnout import project  # C72: turnout group read from the horse record
    feeding, turnout = profile.get("feeding") or {}, project("turnout", profile.get("turnout"), horse, ledger_barn_id=profile.get("barn_id")) or {}
    feeding = feeding if isinstance(feeding, dict) else {}
    turnout = turnout if isinstance(turnout, dict) else {}
    scalar = lambda row, keys: {k: deepcopy(row[k]) for k in keys if k in row and (row[k] is None or isinstance(row[k], (str, int, float, bool)))}
    feed = scalar(feeding, ("grain_feed_type", "amount_value", "amount_unit"))
    turn = scalar(turnout, ("pasture_paddock_assignment", "turnout_group"))
    for section, row, target in (("feeding", feeding, feed), ("turnout", turnout, turn)):
        if "schedule" in row:
            target["schedule"] = _project_schedule(section, row["schedule"]) if isinstance(row["schedule"], list) else row["schedule"] if isinstance(row["schedule"], str) else None
    apparel = turnout.get("required_apparel")
    if isinstance(apparel, str): turn["required_apparel"] = apparel
    elif isinstance(apparel, list): turn["required_apparel"] = [v for v in apparel if isinstance(v, str)]
    return {"feeding": feed or None, "turnout": turn or None,
            "legacy_feed_plan": horse.get("feed_plan") if isinstance(horse.get("feed_plan"), str) else None,
            "profile_updated_at": profile.get("updated_at")}


def candidates(result):
    """Untrusted model values cannot select a horse, authorize or add fields."""
    values = result.get("draft_care_candidates", []) if isinstance(result, dict) else []
    if not isinstance(values, list): return []
    out = []
    for index, value in enumerate(values[:25]):
        if not isinstance(value, dict): continue
        kind = value.get("kind")
        quote = value.get("source_quote")
        hint = value.get("horse_name")
        if not isinstance(quote, str) or not quote.strip() or len(quote) > 500: continue
        item = {"kind": kind if kind in KINDS else "unsupported", "source_quote": quote,
                "horse_name": hint[:120] if isinstance(hint, str) else None}
        item["candidate_id"] = ai_workflows.digest({"index": index, **item})[:32]
        out.append(item)
    return out


def split_record(record):
    parts = str(record or "").rsplit("~", 1)
    if len(parts) != 2 or not parts[0] or len(parts[1]) != 32:
        raise HTTPException(422, "Select a specific care candidate.")
    return parts


class Adopt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_output_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm_exact_item: StrictBool


class SessionCollection:
    def __init__(self, collection, session): self.collection, self.session = collection, session
    def __getattr__(self, name):
        method = getattr(self.collection, name)
        def call(*args, **kwargs):
            return method(*args, **{**kwargs, "session": self.session})
        return call


class SessionStore:
    """Explicit store passed only to the shared owning persistence helpers."""
    def __init__(self, db, session): self.db, self.session = db, session
    def __getitem__(self, name): return SessionCollection(self.db[name], self.session)
    def __getattr__(self, name): return self[name]


async def load_job(db, user, job_id, *, session=None):
    from routes import ai_assistant as policy
    actor_store = SessionStore(db, session) if session else db
    actor = await ai_workflows.current_actor(actor_store, user, session=session)
    job = await db[policy.AI_JOB_COLLECTION].find_one({"id": job_id, "barn_id": resolve_barn_id(actor),
        "user_id": actor["id"]}, {"_id": 0}, **({"session": session} if session else {}))
    if not job or job.get("deleted_at") or job.get("discarded_at") or job.get("source_type") != "voice_transcript": raise HTTPException(404, "Care draft unavailable.")
    from core.ai_original_sources import output_removed
    if await output_removed(db, job, session=session):  # FF-38-R014: a removed source or workflow output
        raise HTTPException(404, "Care draft unavailable.")
    if job.get("status") not in {"draft_ready", "draft_needs_manual_review"} or job.get("review_status") == "rejected":
        raise HTTPException(409, "This care draft is not available for confirmation.")
    return actor, job


async def authorize_recovery(db, user, context):
    if context.get("source_version") != SCHEMA: raise HTTPException(422, "Invalid care handoff context.")
    job_id, candidate_id = split_record(context.get("record_id"))
    actor, job = await load_job(db, user, job_id)
    from core.barn_scope import DAILY_CHECK_ROLES
    if actor.get("role") not in DAILY_CHECK_ROLES:
        raise HTTPException(403, "Insufficient role for daily checks.")
    horse = await db.horses.find_one({"id": context.get("subject_id"), "barn_id": resolve_barn_id(actor)})
    from core.horse_ledger_grants import is_removed_custodian
    if not horse or is_removed_custodian(actor, horse): raise HTTPException(404, "Horse not found.")
    item = next((c for c in candidates(job.get("draft_result")) if c["candidate_id"] == candidate_id), None)
    if not item:
        raise HTTPException(409, "This care candidate changed. Review the current draft.")
    if item["kind"] not in KINDS:
        raise HTTPException(422, "This action requires its separate qualified care workflow.")
    from core.input_recovery import _check_experience
    await _check_experience(db, actor, horse["id"], "feed" if item["kind"] == "feed_completed" else "general")


def register(router, *, db, get_current_user, load_horse, require_creator, experience_gate, record_check):
    from routes import ai_assistant as policy

    async def snapshot(user, context, session=None):
        if context.get("source_version") != SCHEMA: raise HTTPException(422, "Invalid care handoff context.")
        job_id, candidate_id = split_record(context.get("record_id"))
        actor, job = await load_job(db, user, job_id, session=session)
        store = SessionStore(db, session) if session else db
        horse = await load_horse(context.get("subject_id"), actor, store=store)
        require_creator(actor, horse)
        item = next((c for c in candidates(job.get("draft_result")) if c["candidate_id"] == candidate_id), None)
        if not item: raise HTTPException(409, "This care candidate changed. Review the current draft.")
        from core.ai_original_sources import _open, _removed
        source = await store.ai_draft_sources.find_one({"id": job.get("source_id"), "barn_id": resolve_barn_id(actor), "user_id": actor["id"]})
        if not source or _removed(source) or source.get("source_type") != "voice_transcript" or source.get("sha256") != job.get("source_sha256"):
            raise HTTPException(409, "The original transcript cannot be verified.")
        if item["source_quote"] not in _open(source, job["id"]):
            raise HTTPException(422, "The candidate is not an exact passage from the retained transcript.")
        if item["kind"] not in KINDS: raise HTTPException(422, "This action requires its separate qualified care workflow.")
        await experience_gate(actor, horse, "feed" if item["kind"] == "feed_completed" else "general", store=store)
        profile = await store.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 0}) or {}
        # No invented amount/time; the immutable plan is clearly separate from
        # the actual confirmed statement. Metadata fences are not plan changes.
        plan = planned_snapshot(horse, profile)
        output = policy._output_version(job)
        base = editor_commands.version({"output_version": output, "candidate": item,
            "horse_id": horse["id"], "horse_name": horse.get("name"), "barn_id": horse["barn_id"], "plan": plan,
            "handling": profile.get("handling_behavior"), "role": actor.get("role"), "experience": actor.get("experience_level")})
        return actor, job, horse, profile, item, plan, output, base

    @router.get("/ai/care-handoffs/{job_id}")
    async def view(job_id: str, response: Response, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "private, no-store"
        actor, job = await load_job(db, user, job_id)
        require_creator(actor, {})
        return {"job_id": job_id, "output_version": policy._output_version(job), "candidates": candidates(job.get("draft_result"))}

    @router.get("/ai/care-handoffs/{job_id}/{candidate_id}/{horse_id}")
    async def preview(job_id: str, candidate_id: str, horse_id: str, response: Response, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "private, no-store"
        context = {"subject_id": horse_id, "record_id": job_id + "~" + candidate_id, "source_version": SCHEMA}
        actor, job, horse, profile, item, plan, output, base = await snapshot(user, context)
        identity = "hdcl_ai_" + ai_workflows.digest({"job": job_id, "output": output, "candidate": candidate_id})
        existing = await db.horse_daily_check_logs.find_one({"_id": identity, "barn_id": horse["barn_id"], "checked_by_user_id": actor["id"]})
        return {"source_version": base, "output_version": output, "candidate": item,
                "horse": {"id": horse["id"], "name": horse.get("name")}, "planned": plan,
                "already_recorded": {"id": existing["id"], "horse_id": existing["horse_id"]} if existing else None}

    async def authorize(store, user, context): await authorize_recovery(store, user, context)

    async def preflight(body, user, context, base):
        state = await snapshot(user, context)
        if body.confirm_exact_item is not True: raise HTTPException(422, "Review and confirm this exact item.")
        if body.expected_output_version != state[6] or base != state[7]:
            raise HTTPException(409, "The draft or care information changed. Review the current item again.")
        # The barn's young riders are listed before the receipt is claimed: a barn too large to check names safely
        # is refused here, so no receipt is left pending by the same refusal inside the write (Care, 1 Nov 2026).
        from core.ai_minor_names import barn_minor_names
        await barn_minor_names(db, state[0])

    async def execute(body, request, user, context, base, request_id):
        async def transaction(session):
            actor, job, horse, profile, item, plan, output, version = await snapshot(user, context, session)
            if base != version or body.expected_output_version != output:
                raise HTTPException(409, "The draft or care information changed. Check the original action.")
            store = SessionStore(db, session)
            identity = "hdcl_ai_" + ai_workflows.digest({"job": job["id"], "output": output, "candidate": item["candidate_id"]})
            existing = await store.horse_daily_check_logs.find_one({"_id": identity})
            if existing:
                if existing["horse_id"] != horse["id"] or existing["checked_by_user_id"] != actor["id"]:
                    raise HTTPException(409, "This candidate was recorded for a different horse. Review the saved care log.")
                return {"ok": True, "id": existing["id"], "duplicate": True}
            # Write conflicts force a fresh retry of current source/authority.
            # These internal counters do not change any plan or reported work.
            for collection, query in (("users", {"id": actor["id"]}), ("horses", {"id": horse["id"], "barn_id": horse["barn_id"]}),
                                      (policy.AI_JOB_COLLECTION, {"id": job["id"], "user_id": actor["id"]}),
                                      ("ai_draft_sources", {"id": job["source_id"], "user_id": actor["id"]})):
                changed = await store[collection].update_one(query, {"$inc": {"_care_handoff_revision": 1}})
                if changed.matched_count != 1: raise HTTPException(409, "Care authority changed.")
            if actor.get("active_membership_id"):
                changed = await store.account_memberships.update_one({"id": actor["active_membership_id"],
                    "user_id": actor["id"], "membership_status": "active"}, {"$inc": {"_care_handoff_revision": 1}})
                if changed.matched_count != 1: raise HTTPException(409, "Care membership changed.")
            if await store.barns.find_one({"id": horse["barn_id"]}):
                changed = await store.barns.update_one({"id": horse["barn_id"]}, {"$inc": {"_care_handoff_revision": 1}})
                if changed.matched_count != 1: raise HTTPException(409, "Care facility access changed.")
            if profile:
                changed = await store.horse_care_profiles.update_one({"horse_id": horse["id"]}, {"$inc": {"_care_handoff_revision": 1}})
                if changed.matched_count != 1: raise HTTPException(409, "Care instructions changed.")
            kind = item["kind"]
            # Names are withheld on AI paths (founder B21; lead, 1 Nov 2026): the quote was verified against the
            # retained transcript above, and the check stores it with every young rider's name withheld, as a barn
            # walk does, because the owner and a grant recipient read a confirmed check's notes as the care fact.
            from core.ai_minor_names import barn_minor_names, redactor
            words = redactor(await barn_minor_names(db, actor))(item["source_quote"], None)
            daily = {"check_type": "feed" if kind == "feed_completed" else "general",
                     "status": "ok" if kind == "feed_completed" else "needs_attention", "notes": words,
                     "payload": {"feed": {"given": True}} if kind == "feed_completed" else {"general": {"observation": words}}}
            provenance = {"source_job_id": job["id"], "source_output_version": output, "source_sha256": job.get("source_sha256"),
                          "candidate_id": item["candidate_id"], "source_version": base, "reviewed_by_user_id": actor["id"],
                          "request_id": request_id, "kind": kind, "planned_snapshot": plan,
                          "actual_snapshot": deepcopy(daily), "occurred_at": None, "time_basis": "recorded_at_confirmation_actual_time_unspecified",
                          "task_completed": False, "medication_administered": False}
            return await record_check(store, horse, actor, daily, check_id=identity, provenance=provenance)
        return await policy._review_transaction(db, transaction, collections=COLLECTIONS)

    async def reconcile(user, context, receipt):
        # A lost acknowledgement is read from the exact original owning row.
        # No source re-generation, domain POST or automatic resend occurs.
        job_id, candidate_id = split_record(context["record_id"])
        row = await db.horse_daily_check_logs.find_one({"barn_id": receipt["barn_id"], "checked_by_user_id": user["id"],
            "ai_care_review.source_job_id": job_id, "ai_care_review.candidate_id": candidate_id,
            "ai_care_review.source_version": receipt["base_version"], "horse_id": context["subject_id"]}, {"_id": 0})
        return {"state": "completed", "result": {"ok": True, "id": row["id"]}} if row else None

    editor_commands.register_editor_command(router, db=db, get_current_user=get_current_user,
        adapter=ADAPTER, action="record", model=Adopt, authorize=authorize, preflight=preflight, execute=execute,
        reconcile=reconcile, project_result=lambda result: {k: result[k] for k in ("ok", "id", "duplicate") if k in result})
