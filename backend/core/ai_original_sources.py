"""Encrypted, author-owned original inline input; no reconstruction or disposal.

This source envelope depends on the protected-recovery keyring and policy.
Retaining an old wrapping key permits reads after active-key rotation; the
recovery draft rewrap tool does not migrate this collection or retire its keys.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException

from core.input_recovery import configuration
from core.tenancy import resolve_barn_id

MAX_SOURCE_BYTES = 64_000  # Existing source_text maximum: 16,000 Unicode characters.
PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "Pragma": "no-cache",
                   "Vary": "Authorization, X-Active-Barn"}


def unavailable(status=409):
    raise HTTPException(status, {"code": "ai_original_source_unavailable", "message":
        "The original source text is unavailable. It has not been reconstructed from the draft."}, headers=PRIVATE_HEADERS)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _aad(source, envelope, purpose):
    return _canonical({"purpose": purpose, "version": envelope["version"],
        "job_id": envelope["job_id"], "retention_policy_id": envelope["retention_policy_id"],
        **{key: source.get(key) for key in ("id", "barn_id", "user_id", "source_type", "mime_type", "sha256", "byte_size")}})


def _encode(value):
    return base64.b64encode(value).decode("ascii")


def _decode(value, *, maximum, length=None):
    if not isinstance(value, str) or len(value) > ((maximum + 2) // 3) * 4:
        raise ValueError
    decoded = base64.b64decode(value, validate=True)
    if len(decoded) > maximum or (length is not None and len(decoded) != length):
        raise ValueError
    return decoded


def seal(source, job_id, text):
    """Before claim/usage/provider dispatch: configured custody or no extraction."""
    active, keys, policy = configuration()
    plaintext = text.encode("utf-8")
    if (not plaintext or len(plaintext) > MAX_SOURCE_BYTES or source["byte_size"] != len(plaintext)
            or source["sha256"] != hashlib.sha256(plaintext).hexdigest()):
        unavailable(422)
    envelope = {"version": 1, "job_id": job_id, "key_id": active, "retention_policy_id": policy}
    key, wrap_nonce, data_nonce = secrets.token_bytes(32), secrets.token_bytes(12), secrets.token_bytes(12)
    envelope.update(wrap_nonce=_encode(wrap_nonce), data_nonce=_encode(data_nonce),
        wrapped_key=_encode(AESGCM(keys[active]).encrypt(wrap_nonce, key, _aad(source, envelope, "inline-source-key"))),
        ciphertext=_encode(AESGCM(key).encrypt(data_nonce, plaintext, _aad(source, envelope, "inline-source-text"))))
    return envelope


def _open(source, job_id):
    envelope = source.get("inline_original")
    if not envelope or source.get("status") != "inline_ready" or source.get("mime_type") != "text/plain":
        unavailable()
    _, keys, policy = configuration()
    try:
        if (not isinstance(envelope, dict) or envelope.get("version") != 1 or envelope.get("job_id") != job_id
                or envelope.get("retention_policy_id") != policy):
            unavailable()
        master = keys.get(envelope.get("key_id"))
        if master is None:
            unavailable(503)
        key = AESGCM(master).decrypt(_decode(envelope["wrap_nonce"], maximum=12, length=12),
            _decode(envelope["wrapped_key"], maximum=48, length=48), _aad(source, envelope, "inline-source-key"))
        plaintext = AESGCM(key).decrypt(_decode(envelope["data_nonce"], maximum=12, length=12),
            _decode(envelope["ciphertext"], maximum=MAX_SOURCE_BYTES + 16), _aad(source, envelope, "inline-source-text"))
        if len(plaintext) != source["byte_size"] or hashlib.sha256(plaintext).hexdigest() != source["sha256"]:
            unavailable(503)
        return plaintext.decode("utf-8")
    except (KeyError, TypeError, ValueError, InvalidTag, UnicodeError):
        unavailable(503)


def _job_identity(job):
    return {key: job.get(key) for key in ("id", "user_id", "barn_id", "source_id", "source_sha256", "source_type", "care_checklist_context", "shift_briefing_context", "cited_summary_context", "agreement_explanation_context", "equipment_comparison_context", "training_log_context", "incident_report_context", "owner_message_context")}


def _removed(row):
    return row.get("deleted_at") or row.get("discarded_at") or row.get("status") in {"deleted", "discarded"}


SOURCE_STATE = {"_id": 0, "id": 1, "deleted_at": 1, "discarded_at": 1, "status": 1}


async def output_removed(db, job, *, sources=None, session=None):
    """FF-38-R014, one rule for every read of a job's draft (the workflow view's
    core/ai_workflows.removed_outputs): the job or its source document removed, a
    workflow job rejected, or the source row missing where there is a draft it would
    expose (a failed attempt whose source was never stored stays in the history).
    ``sources`` is an optional prefetched {source id: row} map."""
    if _removed(job) or (job.get("workflow_id") and job.get("review_status") == "rejected"):
        return True
    if not job.get("source_id"):
        return False
    if sources is not None:
        source = sources.get(job["source_id"])
    else:
        source = await db["ai_draft_sources"].find_one(
            {"id": job["source_id"], "barn_id": job.get("barn_id"), "user_id": job.get("user_id")}, SOURCE_STATE,
            **({"session": session} if session else {}))
    if source is None:
        return job.get("draft_result") is not None
    return bool(_removed(source))


async def original_source(db, actor, job_id):
    """Current-author read. No admin bypass and no snapshot-derived authority.

Rechecks catch changes during the read, but cannot lock every external account
writer atomically with HTTP delivery. Cancellation alone is not disposal.
"""
    from core.ai_workflows import current_actor
    user = await current_actor(db, actor)
    scope = {"barn_id": resolve_barn_id(user), "user_id": user["id"]}
    query = {"id": job_id, **scope}
    job = await db.ai_draft_jobs.find_one(query, {"_id": 0, "prompt": 0, "draft_result": 0})
    if not job or _removed(job) or job.get("source_type") == "billing_context":
        unavailable(404)
    if job.get("source_type") == "shift_briefing":
        from core.ai_shift_briefings import current_briefing_actor
        await current_briefing_actor(db, actor)
    if job.get("source_type") == "cited_summary":
        from core.ai_cited_summaries import current_summary_actor
        await current_summary_actor(db, actor, (job.get("cited_summary_context") or {}).get("kind"))
    if job.get("source_type") == "agreement_explanation":
        from core.agreement_explanations import current_explanation_actor
        explained = (job.get("agreement_explanation_context") or {}).get("version_id")
        await current_explanation_actor(db, actor, explained)
    if job.get("source_type") == "equipment_comparison":
        from core.ai_equipment_comparison import current_comparison_actor
        compared = (job.get("equipment_comparison_context") or {}).get("horse_id")
        await current_comparison_actor(db, actor, compared)
    if job.get("source_type") == "training_log":
        from core.ai_training_log import current_training_log_actor
        logged = (job.get("training_log_context") or {}).get("horse_id")
        await current_training_log_actor(db, actor, logged)
    if job.get("source_type") == "incident_report":
        from core.ai_incident_draft import current_incident_actor
        reported = (job.get("incident_report_context") or {}).get("horse_id")
        await current_incident_actor(db, actor, reported)
    if job.get("source_type") == "owner_message":
        from core.ai_owner_message import current_message_actor
        messaged = (job.get("owner_message_context") or {}).get("horse_id")
        await current_message_actor(db, actor, messaged)
    if job.get("source_type") == "care_checklist":
        from core.ai_care_checklists import current_care_actor, photo_evidence
        care = job.get("care_checklist_context") or {}
        await current_care_actor(db, actor, care.get("horse_id"))
        if care.get("photo_job_id"):
            await photo_evidence(db, user, care["photo_job_id"])
    source_query = {"id": job.get("source_id"), **scope}
    source = await db.ai_draft_sources.find_one(source_query, {"_id": 0})
    if not source or _removed(source):
        unavailable(404)
    if source.get("sha256") != job.get("source_sha256") or source.get("source_type") != job.get("source_type"):
        unavailable()
    text = _open(source, job_id)
    # Do not release content if source linkage/custody changed while it was read.
    latest_job = await db.ai_draft_jobs.find_one(query, {"_id": 0, "prompt": 0, "draft_result": 0})
    latest_source = await db.ai_draft_sources.find_one(source_query, {"_id": 0})
    if (not latest_job or not latest_source or _removed(latest_job) or _removed(latest_source)
            or _job_identity(latest_job) != _job_identity(job) or latest_source != source):
        unavailable()
    await current_actor(db, actor)
    if job.get("source_type") == "shift_briefing":
        await current_briefing_actor(db, actor)
    if job.get("source_type") == "cited_summary":
        await current_summary_actor(db, actor, (job.get("cited_summary_context") or {}).get("kind"))
    if job.get("source_type") == "agreement_explanation":
        await current_explanation_actor(db, actor, explained)
    if job.get("source_type") == "equipment_comparison":
        await current_comparison_actor(db, actor, compared)
    if job.get("source_type") == "training_log":
        await current_training_log_actor(db, actor, logged)
    if job.get("source_type") == "incident_report":
        await current_incident_actor(db, actor, reported)
    if job.get("source_type") == "owner_message":
        await current_message_actor(db, actor, messaged)
    if job.get("source_type") == "care_checklist":
        await current_care_actor(db, actor, care.get("horse_id"))
        if care.get("photo_job_id"):
            await photo_evidence(db, user, care["photo_job_id"])
    return {"source": {**{key: source[key] for key in ("id", "source_type", "mime_type", "sha256", "byte_size")},
                       "text": text, "read_only": True, "original": True}}
