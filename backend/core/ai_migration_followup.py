"""A bounded next conversational turn for supplied care-instruction sources.

This reuses the original source and existing private extraction contract. It
never chooses a horse, changes a plan, or records care as performed.
"""
import json

from core.ai_minor_names import barn_minor_names, redactor, withheld_fields
from core.ai_original_sources import _open, _removed


async def prepare(db, workflow, source, payload, session):
    from core.ai_workflows import fail
    from routes.ai_assistant import DraftJobCreateIn, _require_output_version

    clarification = payload.get("clarification")
    if not isinstance(clarification, str) or not 1 <= len(clarification.strip()) <= 400:
        fail("workflow_payload_invalid", "Add a clarification of 1–400 characters.", 422)
    if (source["source_type"] != "care_evidence" or source["state"] not in {"ready", "manual_review"}
            or source.get("generation_in_flight") or source.get("provider_unknown")):
        fail("workflow_source_held", "Only a finished private care-source response can be clarified.")
    scope = {"user_id": workflow["user_id"], "barn_id": workflow["barn_id"]}
    job = await db.ai_draft_jobs.find_one({"id": source.get("job_id"), "workflow_id": workflow["id"],
        "workflow_source_slot_id": source["id"], **scope}, session=session)
    if (not job or _removed(job) or job.get("source_type") != "care_evidence"
            or job.get("status") not in {"draft_ready", "draft_needs_manual_review"}
            or job.get("review_status") == "rejected"):
        fail("workflow_output_unavailable", "The prior response is no longer available.")
    _require_output_version(job, payload.get("expected_output_version"))
    original = await db.ai_draft_sources.find_one({"id": job.get("source_id"), **scope}, session=session)
    if (not original or _removed(original) or original.get("source_type") != "care_evidence"
            or original.get("sha256") != job.get("source_sha256")):
        fail("workflow_source_changed", "The original supplied source is unavailable.")
    if original.get("status") == "inline_ready":
        source_input = {"source_text": _open(original, job["id"])}
    elif original.get("status") == "uploaded":
        source_input = {"source_id": original["id"]}
    else:
        fail("workflow_source_changed", "The original source upload is not confirmed.")
    result = job.get("draft_result") or {}
    # The displayed excerpt is context, not authoritative instructions. Full
    # prior jobs remain available under their own current authorization gates.
    clean = redactor(await barn_minor_names(db, {"id": workflow["user_id"], "barn_id": workflow["barn_id"]}))
    excerpt = clean(json.dumps(withheld_fields({k: result.get(k) for k in ("review_summary", "review_questions", "care_evidence")}, clean),
                               ensure_ascii=False), 350)
    prompt = ("Help migrate only this supplied source. Preserve uncertain handwriting, units and conflicting instructions. "
              "Do not access email, select a horse/dose, change plans or record performed care. "
              "Previous AI response excerpt (unverified, may be incomplete): " + excerpt +
              "\nUser clarification (not verified): " + clarification.strip())
    body = DraftJobCreateIn(source_type="care_evidence", prompt=prompt, **source_input)
    return body, {"job_id": job["id"], "output_version": payload["expected_output_version"],
                  "clarification": clarification.strip(), "context_excerpt": excerpt}
