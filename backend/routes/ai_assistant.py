"""AI intake, extraction, and tightly-gated review workflows.

Default extraction remains draft-only. Official-save behavior is intentionally
limited to Founder-approved lanes and requires an explicit human review action.
It never creates horse-health scores, invoices/payment state, signatures,
messages, schedules, notifications, or access-control records.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, FiniteFloat, field_validator
from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core.ai_review_provenance import OBSERVED_INVENTORY_SOURCES
from core.tenancy import resolve_barn_id
from services.ai_draft_extractor import (
    AIStorageClient,
    OpenAIDraftExtractor,
    AIProviderOutcomeUnknown,
    AIProviderResultNotReady,
    AI_PROVIDER_FAILURE_CATEGORIES,
    AI_TEXT_MIME,
    DEFAULT_MODEL,
    build_extractor,
    normalize_source_type,
    private_ai_storage_key,
    validate_ai_source,
    image_request_text,
)

from services.ai_model_shapes import GPT_41_MINI, shape_for
from services.ai_usage_estimator import estimate_image_usage, supports_image_estimate
from services import ai_provider_calls
from services.ai_file_cleanup import (
    JobFileCleanup, cleanup_projection, PERSISTENCE_POLICY,
    AIFileCleanupStateError, AIFileCleanupConflict,
)


logger = logging.getLogger(__name__)

AI_SAVE_LOCK_COLLECTION = "ai_official_save_locks"
AI_SOURCE_COLLECTION = "ai_draft_sources"
AI_JOB_COLLECTION = "ai_draft_jobs"
AI_REVIEW_COLLECTION = "ai_draft_reviews"
AI_USAGE_COLLECTION = "ai_usage_daily"
AI_OFFICIAL_SAVE_COLLECTIONS = {
    "inventory_supply": "inventory",
    "work_task_repair": "ai_work_repair_tickets",
}
AI_OFFICIAL_SAVE_SOURCE_TYPES = {
    "inventory_supply": {"invoice", "service_invoice", "photo_inventory", "voice_transcript", "barn_walk"},
    "work_task_repair": {"training_note", "voice_transcript", "barn_walk"},
}

TERMINAL_REVIEW_STATES = {"approved_no_save", "rejected"}
CERTIFICATE_ANSWER_OFFER_DAYS = 30
CERTIFICATE_ANSWER_OFFERS = 5
AI_DRAFT_ALLOWED_ROLES = {
    "admin",
    "barn_owner",
    "barn_manager",
    "trainer",
    "horse_owner",
    "groom",
    "working_student",
}
AI_OFFICIAL_SAVE_ALLOWED_ROLES = {"admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"}
AI_OFFICIAL_SAVE_LANE_ROLES = {
    "inventory_supply": AI_OFFICIAL_SAVE_ALLOWED_ROLES,
    "work_task_repair": AI_OFFICIAL_SAVE_ALLOWED_ROLES,
}
AI_OFFICIAL_SAVE_MIN_CONFIDENCE = 0.60
AI_DEFAULT_DAILY_JOB_LIMIT = 50
AI_DEFAULT_DAILY_ESTIMATED_TOKEN_LIMIT = 200_000
AI_DEFAULT_DAILY_SOURCE_BYTE_LIMIT = 50 * 1024 * 1024
AI_OUTPUT_TOKEN_BUDGET = (shape_for(DEFAULT_MODEL) or GPT_41_MINI).max_output_tokens


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today_key() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(str(raw).strip())
    except ValueError:
        return default


def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() not in {"0", "false", "no", "off"}


def _ai_budget_config() -> Dict[str, Any]:
    return {
        "enforcement_enabled": _env_bool("AI_BUDGET_ENFORCEMENT_ENABLED", True),
        "daily_job_limit": max(0, _env_int("AI_DAILY_JOB_LIMIT", AI_DEFAULT_DAILY_JOB_LIMIT)),
        "daily_estimated_token_limit": max(
            0,
            _env_int("AI_DAILY_ESTIMATED_TOKEN_LIMIT", AI_DEFAULT_DAILY_ESTIMATED_TOKEN_LIMIT),
        ),
        "daily_source_byte_limit": max(
            0,
            _env_int("AI_DAILY_SOURCE_BYTE_LIMIT", AI_DEFAULT_DAILY_SOURCE_BYTE_LIMIT),
        ),
        "per_request_output_token_budget": AI_OUTPUT_TOKEN_BUDGET,
    }


def _hash_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _private_text_metadata(field: str, value: Optional[str]) -> Dict[str, Any]:
    clean = (value or "").strip()
    return {
        f"{field}_present": bool(clean),
        f"{field}_sha256": _hash_text(clean) if clean else None,
        f"{field}_length": len(clean),
    }


def _filename_extension(value: Optional[str], *, mime_type: Optional[str] = None) -> Optional[str]:
    filename = (value or "").strip()
    if "." in filename:
        raw_extension = filename.rsplit(".", 1)[-1].lower()
        safe_extension = "".join(c for c in raw_extension if c.isalnum())[:12]
        if safe_extension:
            return safe_extension
    subtype = (mime_type or "").split("/")[-1].strip().lower()
    if subtype:
        safe_subtype = "".join(c for c in subtype if c.isalnum())[:12]
        return safe_subtype or None
    return None


def _generic_source_filename(original: Optional[str], *, mime_type: Optional[str] = None) -> str:
    extension = _filename_extension(original, mime_type=mime_type)
    return f"source.{extension}" if extension else "source"


def _require_ai_draft_role(user: Dict[str, Any]) -> None:
    if (user or {}).get("role") not in AI_DRAFT_ALLOWED_ROLES:
        raise HTTPException(status_code=403, detail="AI draft review access required")


def _require_ai_official_save_role(user: Dict[str, Any], lane: str) -> None:
    if (user or {}).get("role") not in AI_OFFICIAL_SAVE_LANE_ROLES.get(lane, set()):
        raise HTTPException(status_code=403, detail="AI official-save access required")


def _normalized_text(value: Any) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _confidence_value(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number / 100 if number > 1 else number
    label = _normalized_text(value)
    if label in {"high", "certain"}:
        return 0.9
    if label in {"medium", "moderate"}:
        return 0.7
    if label in {"low", "uncertain"}:
        return 0.4
    try:
        number = float(label.replace("%", ""))
        return number / 100 if number > 1 else number
    except ValueError:
        return None


def _require_save_ready_item(item: Dict[str, Any], *, index: int) -> None:
    review_status = _normalized_text(item.get("review_status"))
    if review_status not in {"reviewed", "corrected", "approved"}:
        raise HTTPException(422, f"Item {index + 1} must be reviewed before official save")
    confidence = _confidence_value(item.get("source_confidence", item.get("confidence")))
    if confidence is not None and confidence < AI_OFFICIAL_SAVE_MIN_CONFIDENCE and review_status != "corrected":
        raise HTTPException(422, f"Item {index + 1} needs correction before official save")


def _output_version(job: Dict[str, Any]) -> str:
    """A content token also works for jobs created before versioned review."""
    output = {key: job.get(key) for key in (
        "id", "source_id", "source_type", "source_sha256", "draft_result",
    )}
    return _hash_text(json.dumps(output, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


def _require_output_version(job: Dict[str, Any], expected: str) -> None:
    if expected != _output_version(job):
        raise HTTPException(409, {
            "code": "output_version_conflict",
            "message": "This draft changed. Reload and review the current output before confirming.",
        })


async def _review_transaction(db, callback, *, collections=(AI_REVIEW_COLLECTION,)):
    """Never fall back to sequential writes when atomic commits are unavailable.

    MongoDB's transaction retry handles write conflicts and uncertain commit
    replies. A durable receipt makes a later HTTP retry safe even if the final
    commit reply could not be obtained. No provider call belongs in callback.
    """
    try:
        # Prepare only empty namespaces outside the transaction. Concurrent
        # first writes must not race to create a collection at commit time.
        # All domain rows, lock revisions, reviews, and receipts remain atomic.
        for name in collections:
            try:
                await db.create_collection(name, check_exists=False)
            except CollectionInvalid:
                pass  # Motor's already-existing collection path
            except OperationFailure as exc:
                if exc.code != 48:  # NamespaceExists
                    raise
        async with await db.client.start_session() as session:
            return await session.with_transaction(
                callback, read_concern=ReadConcern("snapshot"),
                write_concern=WriteConcern("majority"), max_commit_time_ms=10000,
            )
    except PyMongoError as exc:
        logger.warning("AI atomic review unavailable (%s)", type(exc).__name__)
        raise HTTPException(503, {
            "code": "atomic_review_unavailable",
            "message": "Save confirmation is unavailable. Reload the draft to check its receipt, then retry the same reviewed request. No new confirmation is needed for an exact retry.",
        }) from exc


async def _legacy_saved_records(db, job, *, session=None):
    """Detect historical effects without inventing a receipt or backfilling rows."""
    if job.get("save_receipt"):
        return []
    records = []
    for collection in AI_OFFICIAL_SAVE_COLLECTIONS.values():
        cursor = db[collection].find(
            {"barn_id": job["barn_id"], "source_draft_job_id": job["id"], "ai_assisted": True},
            {"_id": 0, "id": 1, "name": 1, "title": 1, "deleted_at": 1}, session=session,
        ).limit(100)
        for row in await cursor.to_list(length=100):
            records.append({
                "id": row.get("id"), "collection": collection,
                "name": row.get("name") or row.get("title"), "deleted": bool(row.get("deleted_at")),
            })
    return records


def _legacy_reconciliation(records):
    return {
        "code": "legacy_save_reconciliation_required",
        "message": "This draft has existing official records without a complete save receipt. Review those records before any further save or rejection; no automatic repair was performed.",
        "existing_records": records,
        "official_records_written": True,
    }


def _save_response(job: Dict[str, Any]) -> Dict[str, Any]:
    receipt = job["save_receipt"]
    return {
        "job": _job_projection(job),
        "review": receipt["review"],
        "saved_records": receipt["saved_records"],
        "duplicates_detected": receipt["duplicates_detected"],
        "save_receipt": receipt,
        "official_records_written": receipt["official_records_written"],
        "autonomous_mutation_enabled": False,
    }


def _estimate_ai_usage(*, source_text: Optional[str], source_doc: Dict[str, Any]) -> Dict[str, int]:
    if source_text is not None:
        source_bytes = len((source_text or "").encode("utf-8"))
    else:
        source_bytes = int(source_doc.get("confirmed_byte_size") or source_doc.get("byte_size") or 0)
    estimated_input_tokens = max(1, (source_bytes + 3) // 4)
    return {
        "source_bytes": source_bytes,
        "estimated_input_tokens": estimated_input_tokens,
        "estimated_output_tokens": AI_OUTPUT_TOKEN_BUDGET,
        "estimated_total_tokens": estimated_input_tokens + AI_OUTPUT_TOKEN_BUDGET,
    }


def _empty_usage_doc(*, barn_id: str, date_key: str) -> Dict[str, Any]:
    now = _now_iso()
    return {
        "id": f"ai_usage_{barn_id}_{date_key}",
        "barn_id": barn_id,
        "date": date_key,
        "draft_jobs_created": 0,
        "estimated_tokens_used": 0,
        "source_bytes_processed": 0,
        "by_source_type": {},
        "created_at": now,
        "updated_at": now,
    }


async def _load_ai_usage(db, *, barn_id: str, date_key: str) -> Dict[str, Any]:
    row = await db[AI_USAGE_COLLECTION].find_one(
        {"barn_id": barn_id, "date": date_key},
        {"_id": 0},
    )
    return row or _empty_usage_doc(barn_id=barn_id, date_key=date_key)


def _budget_exceeded_message(limit_name: str) -> str:
    labels = {
        "daily_job_limit": "Daily AI draft job limit reached",
        "daily_estimated_token_limit": "Daily AI estimated token budget reached",
        "daily_source_byte_limit": "Daily AI source processing budget reached",
    }
    return labels.get(limit_name, "Daily AI budget reached")


def _budget_refusal(limit_name: str) -> Dict[str, Any]:
    """FF-38-R013: an exact, actionable state; the provider was never called."""
    label = _budget_exceeded_message(limit_name)
    return {
        "code": "ai_budget_exhausted", "limit": limit_name,
        "message": f"{label}. Nothing was sent to the AI provider. Enter the details manually, or try again after the daily reset.",
        "provider_called": False, "manual_entry_available": True,
    }


def _detail_message(detail: Any) -> str:
    if isinstance(detail, dict):
        return str(detail.get("message") or detail.get("code") or "")
    return str(detail)


class AISourceMismatch(ValueError):
    """Stored bytes do not match the confirmed upload; no provider call."""


def _check_ai_budget_capacity(
    *,
    usage: Dict[str, Any],
    estimate: Dict[str, int],
    config: Dict[str, Any],
) -> None:
    if not config["enforcement_enabled"]:
        return
    checks = [
        ("daily_job_limit", int(usage.get("draft_jobs_created") or 0) + 1),
        (
            "daily_estimated_token_limit",
            int(usage.get("estimated_tokens_used") or 0) + estimate["estimated_total_tokens"],
        ),
        (
            "daily_source_byte_limit",
            int(usage.get("source_bytes_processed") or 0) + estimate["source_bytes"],
        ),
    ]
    for key, projected_value in checks:
        limit = int(config.get(key) or 0)
        if limit > 0 and projected_value > limit:
            raise HTTPException(status_code=429, detail=_budget_refusal(key))


async def _record_ai_usage(
    db,
    *,
    barn_id: str,
    user_id: Optional[str],
    source_type: str,
    estimate: Dict[str, int],
) -> Dict[str, Any]:
    date_key = _today_key()
    usage = await _load_ai_usage(db, barn_id=barn_id, date_key=date_key)
    by_source_type = dict(usage.get("by_source_type") or {})
    source_bucket = dict(by_source_type.get(source_type) or {})
    source_bucket["draft_jobs_created"] = int(source_bucket.get("draft_jobs_created") or 0) + 1
    source_bucket["estimated_tokens_used"] = (
        int(source_bucket.get("estimated_tokens_used") or 0) + estimate["estimated_total_tokens"]
    )
    by_source_type[source_type] = source_bucket
    update = {
        "draft_jobs_created": int(usage.get("draft_jobs_created") or 0) + 1,
        "estimated_tokens_used": int(usage.get("estimated_tokens_used") or 0) + estimate["estimated_total_tokens"],
        "source_bytes_processed": int(usage.get("source_bytes_processed") or 0) + estimate["source_bytes"],
        "last_user_id": user_id,
        "by_source_type": by_source_type,
        "updated_at": _now_iso(),
    }
    if await db[AI_USAGE_COLLECTION].find_one({"barn_id": barn_id, "date": date_key}, {"_id": 0}):
        await db[AI_USAGE_COLLECTION].update_one(
            {"barn_id": barn_id, "date": date_key},
            {"$set": update},
        )
        usage.update(update)
    else:
        usage.update(update)
        await db[AI_USAGE_COLLECTION].insert_one(usage)
    return usage


def _usage_projection(usage: Dict[str, Any], config: Dict[str, Any]) -> Dict[str, Any]:
    tokens_used = int(usage.get("estimated_tokens_used") or 0)
    jobs_used = int(usage.get("draft_jobs_created") or 0)
    bytes_used = int(usage.get("source_bytes_processed") or 0)
    return {
        "date": usage.get("date"),
        "enforcement_enabled": bool(config["enforcement_enabled"]),
        "draft_jobs_created": jobs_used,
        "estimated_tokens_used": tokens_used,
        "source_bytes_processed": bytes_used,
        "daily_job_limit": config["daily_job_limit"],
        "daily_estimated_token_limit": config["daily_estimated_token_limit"],
        "daily_source_byte_limit": config["daily_source_byte_limit"],
        "remaining_jobs": max(0, config["daily_job_limit"] - jobs_used) if config["daily_job_limit"] else None,
        "remaining_estimated_tokens": (
            max(0, config["daily_estimated_token_limit"] - tokens_used)
            if config["daily_estimated_token_limit"]
            else None
        ),
        "remaining_source_bytes": (
            max(0, config["daily_source_byte_limit"] - bytes_used)
            if config["daily_source_byte_limit"]
            else None
        ),
        "by_source_type": usage.get("by_source_type") or {},
        "policy": {
            "draft_only_default": True,
            "human_review_required": True,
            "autonomous_mutation_enabled": False,
            "higher_risk_lanes_separately_gated": True,
            "official_save_lanes_enabled": sorted(AI_OFFICIAL_SAVE_COLLECTIONS),
        },
    }


def _source_projection(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": doc["id"],
        "source_type": doc["source_type"],
        "status": doc["status"],
        "filename_present": bool(doc.get("filename_present", doc.get("filename"))),
        "filename_extension": doc.get("filename_extension") or _filename_extension(
            doc.get("filename"),
            mime_type=doc.get("mime_type"),
        ),
        "mime_type": doc.get("mime_type"),
        "byte_size": doc.get("byte_size"),
        "sha256": doc.get("verified_sha256") or doc.get("sha256"),
        "created_at": doc.get("created_at"),
        "uploaded_at": doc.get("uploaded_at"),
    }


def _official_record_projection(doc: Dict[str, Any], lane: str) -> Dict[str, Any]:
    """G1 A15 (V5F-143, AI-012): a reviewed official record with its
    provenance, and nothing private (the reviewer note is stored only as
    presence, hash and length; even those stay off this projection)."""
    row = {
        "id": doc.get("id"),
        "lane": lane,
        "name": doc.get("name") or doc.get("title"),
        "status": doc.get("status"),
        "review_status": doc.get("review_status"),
        "provenance": {
            "ai_assisted": bool(doc.get("ai_assisted")),
            "source_draft_job_id": doc.get("source_draft_job_id"),
            "source_id": doc.get("source_id"),
            "source_type": doc.get("source_type"),
            "source_hash": doc.get("source_hash"),
            "reviewed_output_version": doc.get("reviewed_output_version"),
            "reviewed_request_sha256": doc.get("reviewed_request_sha256"),
            "reviewed_item_index": doc.get("reviewed_item_index"),
            "reviewer_role": doc.get("reviewer_role"),
            "reviewed_at": doc.get("created_at"),
        },
        "created_at": doc.get("created_at"),
        "updated_at": doc.get("updated_at"),
    }
    if lane == "inventory_supply":
        row.update({"category": doc.get("category"), "quantity": doc.get("quantity"), "unit": doc.get("unit"),
                    "storage_location": doc.get("storage_location")})
    else:
        row.update({"title": doc.get("title"), "type": doc.get("type"), "details": doc.get("details"),
                    "priority": doc.get("priority"), "due_date": doc.get("due_date"),
                    "assigned_role": doc.get("assigned_role"), "assigned_user_id": doc.get("assigned_user_id"),
                    # FF-38-R006: a captured work item is planned work, never a record that it was done.
                    "work_timing": doc.get("work_timing"), "performance_recorded": doc.get("performance_recorded")})
    return row


def _provider_call_fields(calls, job_id: str) -> Dict[str, Any]:
    """FF-38-R013: redacted provider-call record stored on the job.

    Also one log line per call: identifiers, model, status, latency and token
    counts only. Never prompts, source text, file names or keys."""
    if calls is None:
        return {}
    records = ai_provider_calls.summary(calls)
    for record in records:
        logger.info(
            "AI provider call job=%s op=%s model=%s status=%s latency_ms=%s usage_total=%s outcome=%s",
            job_id, record.get("operation"), record.get("model_reported") or record.get("model_requested"),
            record.get("http_status"), record.get("latency_ms"),
            (record.get("usage") or {}).get("total_tokens"), record.get("outcome"),
        )
    return {"provider_calls": records, "provider_model": ai_provider_calls.reported_model(calls)}


def _job_projection(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {"workflow_id": doc.get("workflow_id"), "workflow_source_slot_id": doc.get("workflow_source_slot_id"),
        "id": doc["id"],
        "source_id": doc.get("source_id"),
        "source_type": doc["source_type"],
        "status": doc["status"],
        "draft_only": True,
        "review_required": True,
        "requested_output": doc.get("requested_output"),
        "draft_result": doc.get("draft_result"),
        "review_status": doc.get("review_status"),
        "created_at": doc.get("created_at"),
        "updated_at": doc.get("updated_at"),
        "completed_at": doc.get("completed_at"),
        "error_code": doc.get("error_code"),
        "failure_category": (doc.get("failure_category")
                             if isinstance(doc.get("failure_category"), str)
                             and doc["failure_category"] in AI_PROVIDER_FAILURE_CATEGORIES else None),
        "output_version": _output_version(doc),
        "save_receipt": doc.get("save_receipt"),
        "official_save_status": doc.get("official_save_status"),
        "official_records_written": bool(doc.get("official_records_written")),
        "provider_persistence_policy": doc.get("provider_persistence_policy", "not_recorded"),
        "provider_file_cleanup": cleanup_projection(doc),
        **({"capture_origin": doc["capture_origin"]} if doc.get("capture_origin") else {}),
        **({"certificate_answer": doc["certificate_answer"]} if doc.get("certificate_answer") else {}),
        **({"certificate_filed": doc["certificate_filed"]} if doc.get("certificate_filed") else {}),
    }


async def _default_audit_record(**kwargs) -> None:
    from core import audit

    await audit.record(**kwargs)


class UploadIntentIn(BaseModel):
    source_type: str = Field(..., max_length=64)
    filename: str = Field(..., min_length=1, max_length=180)
    mime_type: str = Field(..., max_length=120)
    byte_size: int = Field(..., gt=0)
    prompt_hint: Optional[str] = Field(default=None, max_length=500)

    @field_validator("source_type")
    @classmethod
    def valid_source_type(cls, value):  # noqa: N805
        return normalize_source_type(value)

    @field_validator("filename", "mime_type", "prompt_hint", mode="before")
    @classmethod
    def trim_text(cls, value):  # noqa: N805
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Input should be a valid string")
        return value.strip()


class UploadConfirmIn(BaseModel):
    source_id: str = Field(..., min_length=8, max_length=80)
    sha256: Optional[str] = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    byte_size: Optional[int] = Field(default=None, gt=0)


class DraftJobCreateIn(BaseModel):
    # Optional for older clients; the mounted intake always supplies a durable
    # key before submission. This is command identity, never provider retry.
    idempotency_key: Optional[str] = Field(default=None, min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    source_type: str = Field(..., max_length=64)
    requested_output: str = Field(default="draft_extraction", max_length=80)
    prompt: Optional[str] = Field(default=None, max_length=1200)
    source_id: Optional[str] = Field(default=None, max_length=80)
    source_text: Optional[str] = Field(default=None, max_length=16000)
    # FF-48-R002/R006: typed text that came from iOS on-device dictation. Provenance only.
    capture_origin: Optional[Literal["ios_on_device_dictation"]] = None
    receipt_review_version: Optional[str] = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    def model_dump(self, **kwargs):
        # Omit absent provenance and review fields so legacy command fingerprints still replay.
        data = super().model_dump(**kwargs)
        if data.get("receipt_review_version") is None:
            data.pop("receipt_review_version", None)
        if data.get("capture_origin") is None:
            data.pop("capture_origin", None)
        return data

    @field_validator("source_type")
    @classmethod
    def valid_source_type(cls, value):  # noqa: N805
        return normalize_source_type(value)

    @field_validator("requested_output", "prompt", "source_id", "source_text", mode="before")
    @classmethod
    def trim_text(cls, value):  # noqa: N805
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Input should be a valid string")
        return value.strip()


class CertificateVetNameIn(BaseModel):
    expected_output_version: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    veterinarian_name: str = Field(..., max_length=160)

    @field_validator("veterinarian_name")
    @classmethod
    def clean_name(cls, value):  # noqa: N805
        name = " ".join(value.split())
        if not name or not name.isprintable():
            raise ValueError("Give the veterinarian's name as written on the certificate")
        return name


class DraftReviewIn(BaseModel):
    expected_output_version: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    action: str = Field(..., max_length=32)
    note: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("action")
    @classmethod
    def valid_action(cls, value):  # noqa: N805
        normalized = (value or "").strip().lower()
        if normalized not in TERMINAL_REVIEW_STATES:
            raise ValueError("Review action must be approved_no_save or rejected")
        return normalized

    @field_validator("note", mode="before")
    @classmethod
    def trim_note(cls, value):  # noqa: N805
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Input should be a valid string")
        return value.strip() or None


class CleanupRetryIn(BaseModel):
    request_id: str = Field(..., min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")


class OfficialSaveItemIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=180)
    category: Optional[str] = Field(default=None, max_length=80)
    quantity: Optional[FiniteFloat] = Field(default=None, ge=0)
    unit: Optional[str] = Field(default=None, max_length=40)
    storage_location: Optional[str] = Field(default=None, max_length=160)
    horse_or_barn_assignment: Optional[str] = Field(default=None, max_length=160)
    title: Optional[str] = Field(default=None, max_length=180)
    details: Optional[str] = Field(default=None, max_length=1200)
    priority: Literal["critical", "standard", "informational"] = "standard"
    due_date: Optional[str] = Field(default=None, max_length=40)
    assigned_user_id: Optional[str] = Field(default=None, max_length=80)
    assigned_role: Optional[str] = Field(default=None, max_length=80)
    source_confidence: Optional[Any] = None
    review_status: str = Field(..., max_length=40)
    notes: Optional[List[str] | str] = None
    # FF-05-R007: the reviewer counted this current quantity themselves (it is not the source's purchased or seen count).
    current_quantity_verified: bool = False

    @field_validator(
        "name",
        "category",
        "unit",
        "storage_location",
        "horse_or_barn_assignment",
        "title",
        "details",
        "due_date",
        "assigned_user_id",
        "assigned_role",
        "review_status",
        mode="before",
    )
    @classmethod
    def trim_text(cls, value):  # noqa: N805
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Input should be a valid string")
        return value.strip() or None

    @field_validator("review_status")
    @classmethod
    def require_review_status(cls, value):  # noqa: N805
        if not value:
            raise ValueError("review_status is required")
        return value


class OfficialSaveIn(BaseModel):
    expected_output_version: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    idempotency_key: str = Field(..., min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    lane: Literal["inventory_supply", "work_task_repair"]
    items: List[OfficialSaveItemIn] = Field(..., min_length=1, max_length=25)
    reviewer_note: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("reviewer_note", mode="before")
    @classmethod
    def trim_note(cls, value):  # noqa: N805
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Input should be a valid string")
        return value.strip() or None


def build_router(*, db, get_current_user, extractor=None, storage_client=None, audit_record=None, create_invoice=None) -> APIRouter:
    router = APIRouter(prefix="/ai/draft-jobs", tags=["ai-draft-jobs"])
    extractor = extractor if extractor is not None else build_extractor()
    storage_client = storage_client if storage_client is not None else AIStorageClient()
    audit_record = audit_record if audit_record is not None else _default_audit_record

    async def _extraction_audit(**kwargs):
        # The job is the durable command receipt. An auxiliary audit outage
        # must not relabel a completed, paid extraction as failed.
        try:
            await audit_record(**kwargs)
        except Exception as exc:
            logger.warning("AI extraction auxiliary audit unavailable (%s)", type(exc).__name__)

    def _create_receipt_id(user, key):
        identity = [resolve_barn_id(user), user.get("id"), key]
        return "ai_create_" + _hash_text(json.dumps(identity, separators=(",", ":")))

    async def _create_receipt(user, key):
        # The built-in unique _id index arbitrates concurrent requests, without
        # a second receipt write or a startup-index migration window.
        return await db[AI_JOB_COLLECTION].find_one({
            "_id": _create_receipt_id(user, key),
            "barn_id": resolve_barn_id(user), "user_id": user.get("id"),
        }, {"_id": 0})

    async def _create_replay(job, fingerprint):
        if job.get("create_request_sha256") != fingerprint:
            raise HTTPException(409, {
                "code": "create_request_conflict",
                "message": "This extraction request already belongs to different input. Check its receipt; do not submit it again.",
            })
        # Running and failed attempts remain held. Neither replay nor receipt
        # lookup may resume an extractor whose outcome could already be paid.
        return {"job": await _receipt_view(job), "create_replayed": True}

    @router.get("/create-receipts/{request_id}")
    async def get_create_receipt(request_id: str, response: Response, user=Depends(get_current_user)):
        _require_ai_draft_role(user)
        response.headers["Cache-Control"] = "no-store, private"
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", request_id):
            raise HTTPException(422, "Invalid extraction request identifier")
        job = await _create_receipt(user, request_id)
        if not job or job.get("source_type") in {"billing_context", "care_checklist", "shift_briefing", "cited_summary", "agreement_explanation", "equipment_comparison", "training_log", "incident_report", "owner_message"}:
            # Absence is not proof that an earlier network request cannot
            # still arrive. The client must retain its unresolved command.
            raise HTTPException(404, "Extraction receipt is not available; keep this request for reconciliation")
        return {"job": await _receipt_view(job)}

    @router.post("/upload-intents", status_code=201)
    async def create_upload_intent(
        body: UploadIntentIn,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_ai_draft_role(user)
        if body.source_type in {"billing_context", "care_checklist", "shift_briefing", "cited_summary", "agreement_explanation", "equipment_comparison", "training_log", "incident_report", "owner_message"}:
            raise HTTPException(403, "Use the owning preparation workspace")
        from core.ai_minor_names import INTAKE_REDACTED
        if body.source_type in INTAKE_REDACTED:
            # Barn walk notes and voice transcripts are typed or dictated text, redacted before they are kept;
            # an uploaded file would reach storage before any young rider's name could be withheld.
            raise HTTPException(422, "Barn walk notes and voice transcripts are typed or dictated text")
        try:
            mime_type = validate_ai_source(
                source_type=body.source_type,
                mime_type=body.mime_type,
                byte_size=body.byte_size,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not storage_client.configured():
            raise HTTPException(503, "Private AI storage is not configured")
        barn_id = resolve_barn_id(user)
        # Advisory admission: no reservation and no trusted image dimensions yet.
        # Known job/byte limits and a minimum token allowance can refuse before
        # a private upload is signed. Full admission runs again at job creation.
        usage = await _load_ai_usage(db, barn_id=barn_id, date_key=_today_key())
        try:
            _check_ai_budget_capacity(
                usage=usage,
                estimate={"source_bytes": body.byte_size, "estimated_total_tokens": AI_OUTPUT_TOKEN_BUDGET + 1},
                config=_ai_budget_config(),
            )
        except HTTPException as exc:
            await _extraction_audit(
                action="ai.source.upload_intent.budget_refused", user=user, request=request,
                resource_type="ai_draft_source", resource_id=None, status_code=exc.status_code,
                metadata={"budget_outcome": "refused", "reason": _detail_message(exc.detail),
                          "source_bytes": body.byte_size, "usage_date": usage.get("date")},
            )
            raise
        source_id = f"ai_src_{uuid.uuid4()}"
        now = _now_iso()
        storage_key = private_ai_storage_key(
            barn_id=barn_id,
            source_id=source_id,
            filename=body.filename,
        )
        generic_filename = _generic_source_filename(body.filename, mime_type=mime_type)
        upload_url = storage_client.presigned_put(key=storage_key, mime_type=mime_type)
        doc = {
            "id": source_id,
            "barn_id": barn_id,
            "user_id": user.get("id"),
            "source_type": body.source_type,
            "filename": generic_filename,
            "filename_present": True,
            "filename_sha256": _hash_text(body.filename),
            "filename_extension": _filename_extension(body.filename, mime_type=mime_type),
            "mime_type": mime_type,
            "byte_size": body.byte_size,
            "storage_key": storage_key,
            "status": "upload_pending",
            **_private_text_metadata("prompt_hint", body.prompt_hint),
            "created_at": now,
            "updated_at": now,
            "uploaded_at": None,
        }
        await db[AI_SOURCE_COLLECTION].insert_one(doc)
        await audit_record(
            action="ai.source.upload_intent.create",
            user=user,
            request=request,
            resource_type="ai_draft_source",
            resource_id=source_id,
            status_code=201,
            metadata={
                "source_type": body.source_type,
                "mime_type": mime_type,
                "byte_size": body.byte_size,
                "storage_key_present": True,
                "filename_present": True,
                "filename_extension": _filename_extension(body.filename, mime_type=mime_type),
                **_private_text_metadata("prompt_hint", body.prompt_hint),
            },
        )
        return {
            "source": _source_projection(doc),
            "upload": {
                "method": "PUT",
                "url": upload_url,
                "headers": {"Content-Type": mime_type},
                "expires_in_seconds": 900,
            },
        }

    @router.post("/upload-intents/{source_id}/confirm")
    async def confirm_upload(
        source_id: str,
        body: UploadConfirmIn,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_ai_draft_role(user)
        if source_id != body.source_id:
            raise HTTPException(400, "source_id mismatch")
        source = await db[AI_SOURCE_COLLECTION].find_one(
            {"id": source_id, "barn_id": resolve_barn_id(user), "user_id": user.get("id")},
            {"_id": 0},
        )
        if not source or source.get("source_type") in {"billing_context", "care_checklist", "shift_briefing", "cited_summary", "agreement_explanation", "equipment_comparison", "training_log", "incident_report", "owner_message"}:
            raise HTTPException(404, "AI source not found")
        if source.get("status") != "upload_pending":
            if source.get("status") == "uploaded" and (not body.sha256 or source.get("sha256") == body.sha256.lower()) and (not body.byte_size or source.get("confirmed_byte_size") == body.byte_size):
                return {"source": _source_projection(source)}
            raise HTTPException(409, "Confirmed or inline source metadata cannot be replaced")
        try:
            validate_ai_source(
                source_type=source["source_type"], mime_type=source["mime_type"],
                byte_size=body.byte_size or source.get("confirmed_byte_size") or source.get("byte_size") or 0,
            )
        except ValueError:
            raise HTTPException(400, "AI source size or type is invalid") from None
        now = _now_iso()
        update = {
            "status": "uploaded",
            "updated_at": now,
            "uploaded_at": now,
        }
        if body.sha256:
            update["sha256"] = body.sha256.lower()
        if body.byte_size:
            update["confirmed_byte_size"] = body.byte_size
        result = await db[AI_SOURCE_COLLECTION].update_one(
            {"id": source_id, "barn_id": resolve_barn_id(user), "user_id": user.get("id"), "status": "upload_pending"},
            {"$set": update},
        )
        if not result.matched_count:
            raise HTTPException(409, "Source confirmation changed; reload before retrying")
        source.update(update)
        await audit_record(
            action="ai.source.upload.confirm",
            user=user,
            request=request,
            resource_type="ai_draft_source",
            resource_id=source_id,
            status_code=200,
            metadata={"sha256_present": bool(body.sha256), "byte_size_present": bool(body.byte_size)},
        )
        return {"source": _source_projection(source)}

    async def _create_draft_job(
        body: DraftJobCreateIn,
        request: Request,
        user,
        *, workflow_context=None, billing_context=None, care_context=None, briefing_context=None, summary_context=None, explanation_context=None, comparison_context=None, training_log_context=None, incident_report_context=None, owner_message_context=None,
    ):
        _require_ai_draft_role(user)
        if body.source_type == "billing_context":
            from core.ai_invoice_drafts import current_actor
            user = await current_actor(db, user)
            if not billing_context or body.source_id or body.requested_output != "billing_invoice_preparation":
                raise HTTPException(403, "Use the scoped Billing preparation workflow")
        elif billing_context:
            raise HTTPException(400, "Invalid billing extraction context")
        if body.source_type == "care_checklist":
            from core.ai_care_checklists import current_care_actor
            if not care_context or body.source_id or body.requested_output != "private_care_checklist":
                raise HTTPException(403, "Use the horse Care checklist workspace")
            user = await current_care_actor(db, user, care_context.get("horse_id"))
        elif care_context:
            raise HTTPException(400, "Invalid care extraction context")
        if body.source_type == "shift_briefing":
            from core.ai_shift_briefings import OUTPUT, current_briefing_actor
            if not briefing_context or body.source_id or body.requested_output != OUTPUT:
                raise HTTPException(403, "Use the shift briefing on the handoff reports page")
            user = await current_briefing_actor(db, user)
        elif briefing_context:
            raise HTTPException(400, "Invalid shift briefing context")
        if body.source_type == "cited_summary":
            from core.ai_cited_summaries import OUTPUT as SUMMARY_OUTPUT, current_summary_actor
            if not summary_context or body.source_id or body.requested_output != SUMMARY_OUTPUT:
                raise HTTPException(403, "Use the summary on its own page")
            _spec, user = await current_summary_actor(db, user, summary_context.get("kind"))
        elif summary_context:
            raise HTTPException(400, "Invalid summary context")
        if body.source_type == "agreement_explanation":
            from core.agreement_explanations import OUTPUT as EXPLANATION_OUTPUT, current_explanation_actor
            if not explanation_context or body.source_id or body.requested_output != EXPLANATION_OUTPUT:
                raise HTTPException(403, "Use the agreement explanation on the document templates page")
            user = await current_explanation_actor(db, user, explanation_context.get("version_id"))
        elif explanation_context:
            raise HTTPException(400, "Invalid agreement explanation context")
        if body.source_type == "equipment_comparison":
            from core.ai_equipment_comparison import OUTPUT as COMPARISON_OUTPUT, current_comparison_actor
            if not comparison_context or body.source_id or body.requested_output != COMPARISON_OUTPUT:
                raise HTTPException(403, "Use the equipment comparison beside the horse's tack setups")
            user = await current_comparison_actor(db, user, comparison_context.get("horse_id"))
        elif comparison_context:
            raise HTTPException(400, "Invalid equipment comparison context")
        if body.source_type == "training_log":
            from core.ai_training_log import OUTPUT as TRAINING_LOG_OUTPUT, current_training_log_actor
            if not training_log_context or body.source_id or body.requested_output != TRAINING_LOG_OUTPUT:
                raise HTTPException(403, "Use the training log draft on the training form")
            user = await current_training_log_actor(db, user, training_log_context.get("horse_id"))
        elif training_log_context:
            raise HTTPException(400, "Invalid training log context")
        if body.source_type == "incident_report":
            from core.ai_incident_draft import OUTPUT as INCIDENT_OUTPUT, current_incident_actor
            if not incident_report_context or body.source_id or body.requested_output != INCIDENT_OUTPUT:
                raise HTTPException(403, "Use the incident draft on the incident form")
            user = await current_incident_actor(db, user, incident_report_context.get("horse_id"))
        elif incident_report_context:
            raise HTTPException(400, "Invalid incident draft context")
        if body.source_type == "owner_message":
            from core.ai_owner_message import OUTPUT as OWNER_MESSAGE_OUTPUT, current_message_actor
            if not owner_message_context or body.source_id or body.requested_output != OWNER_MESSAGE_OUTPUT:
                raise HTTPException(403, "Use the message draft in the compose box")
            user = await current_message_actor(db, user, owner_message_context.get("horse_id"))
        elif owner_message_context:
            raise HTTPException(400, "Invalid message draft context")
        if body.source_type == "barn_walk":
            # FF-38-R011 B2: barn staff's own typed or dictated walk notes, with young riders' names withheld
            # before anything is hashed, stored or sent.
            from core.ai_barn_walk import current_walk_actor, redact as redact_walk
            from core.ai_minor_names import INTAKE_PROMPT_MAX, redact_intake
            if body.source_id or not body.source_text:
                raise HTTPException(422, "Barn walk notes are typed or dictated text")
            user = await current_walk_actor(db, user)
            body = body.model_copy(update={"source_text": await redact_walk(db, user, body.source_text),
                                           "prompt": await redact_intake(db, user, body.prompt, INTAKE_PROMPT_MAX) if body.prompt else body.prompt})
        elif body.source_type == "voice_transcript":
            # Young riders' names in a transcript (typed or dictated) are withheld before the text is hashed,
            # stored or sent, as for barn walk notes; a transcript is never an uploaded file.
            from core.ai_minor_names import INTAKE_PROMPT_MAX, redact_intake
            if body.source_id or not body.source_text:
                raise HTTPException(422, "A voice transcript is typed or dictated text")
            body = body.model_copy(update={"source_text": await redact_intake(db, user, body.source_text),
                                           "prompt": await redact_intake(db, user, body.prompt, INTAKE_PROMPT_MAX) if body.prompt else body.prompt})
        from core.ai_minor_names import LANE_MASKED, withheld_draft, withheld_upload
        if body.source_type not in LANE_MASKED:
            source_text, prompt, requested_output = await withheld_draft(db, user, body.source_text, body.prompt, body.requested_output)
            body = body.model_copy(update={"source_text": source_text, "prompt": prompt, "requested_output": requested_output})
        if body.capture_origin:
            from core import ai_features
            if not ai_features.enabled(ai_features.VOICE_CAPTURE) or body.source_type not in {"voice_transcript", "barn_walk"} or body.source_id:
                raise HTTPException(422, "A dictation origin applies only to a typed voice transcript or barn walk notes")
        if bool(body.source_id) == bool(body.source_text):
            raise HTTPException(400, "Provide exactly one of source_id or source_text")
        barn_id = resolve_barn_id(user)
        fingerprint = _hash_text(json.dumps(
            body.model_dump(exclude={"idempotency_key"}), sort_keys=True,
            separators=(",", ":"), ensure_ascii=False,
        ))
        if body.idempotency_key:
            previous = await _create_receipt(user, body.idempotency_key)
            if previous:
                return await _create_replay(previous, fingerprint)
        configured = getattr(extractor, "configured", None)
        if callable(configured) and not configured():
            if body.source_id and body.source_type in {"invoice", "service_invoice"}:
                from routes.receipt_intake import receipt_source, unavailable
                retained = await db[AI_SOURCE_COLLECTION].find_one(
                    {"id": body.source_id, "barn_id": barn_id, "user_id": user["id"]},
                    {"origin.kind": 1, "mime_type": 1, "source_type": 1})
                if retained and receipt_source(retained):
                    unavailable()
            # FF-38-R013: say so before a job, usage or source is recorded.
            raise HTTPException(503, {
                "code": "ai_provider_not_configured",
                "message": "AI extraction is not configured here. Nothing was sent to a provider. Enter the details manually.",
                "provider_called": False, "manual_entry_available": True,
            })
        now = _now_iso()
        job_id = f"ai_job_{uuid.uuid4()}"
        source_doc = None
        source_text = body.source_text
        file_bytes = None
        verified_receipt = False
        mime_type = "text/plain"
        filename = "source.txt"
        inline_source_doc = None
        if body.source_id:
            source_doc = await db[AI_SOURCE_COLLECTION].find_one(
                {"id": body.source_id, "barn_id": barn_id, "user_id": user.get("id")},
                {"_id": 0},
            )
            if not source_doc:
                raise HTTPException(404, "AI source not found")
            if source_doc.get("status") != "uploaded":
                raise HTTPException(409, "AI source upload is not confirmed")
            if source_doc.get("source_type") != body.source_type:
                raise HTTPException(400, "source_type mismatch")
            from routes.receipt_intake import receipt_source
            if receipt_source(source_doc):
                file_bytes = await require_receipt_confirmation(user, source_doc, body.receipt_review_version)
                verified_receipt = True
            mime_type = source_doc["mime_type"]
            filename = source_doc.get("filename") or _generic_source_filename(None, mime_type=mime_type)
        else:
            source_hash = _hash_text(source_text or "")
            inline_source_doc = {
                "id": f"ai_src_{uuid.uuid4()}",
                "barn_id": barn_id,
                "user_id": user.get("id"),
                "source_type": body.source_type,
                "filename": "inline-source.txt",
                "filename_present": False,
                "filename_extension": "txt",
                "mime_type": "text/plain",
                "byte_size": len((source_text or "").encode("utf-8")),
                "sha256": source_hash,
                "status": "inline_ready",
                "storage_key": None,
                "created_at": now,
                "updated_at": now,
                "uploaded_at": now,
            }
            from core.ai_original_sources import seal
            inline_source_doc["inline_original"] = seal(inline_source_doc, job_id, source_text)
            source_doc = inline_source_doc
        job = {
            "id": job_id,
            "barn_id": barn_id,
            "user_id": user.get("id"),
            "source_id": source_doc["id"],
            "source_sha256": source_doc.get("sha256"),
            "source_type": body.source_type,
            "requested_output": body.requested_output,
            **_private_text_metadata("prompt", body.prompt),
            "status": "running",
            "draft_only": True,
            "review_required": True,
            "review_status": "pending_review",
            "draft_result": None,
            "error_code": None,
            "created_at": now,
            "updated_at": now,
            "completed_at": None,
        }
        if care_context:
            job["care_checklist_context"] = dict(care_context)
        if briefing_context:
            job["shift_briefing_context"] = dict(briefing_context)
        if summary_context:
            job["cited_summary_context"] = dict(summary_context)
        if explanation_context:
            job["agreement_explanation_context"] = dict(explanation_context)
        if comparison_context:
            job["equipment_comparison_context"] = dict(comparison_context)
        if training_log_context:
            job["training_log_context"] = dict(training_log_context)
        if incident_report_context:
            job["incident_report_context"] = dict(incident_report_context)
        if owner_message_context:
            job["owner_message_context"] = dict(owner_message_context)
        if body.capture_origin:
            job["capture_origin"] = body.capture_origin
        if body.idempotency_key:
            job.update({"_id": _create_receipt_id(user, body.idempotency_key),
                        "create_request_sha256": fingerprint})
        if isinstance(extractor, OpenAIDraftExtractor):
            job["provider_persistence_policy"] = PERSISTENCE_POLICY
            if mime_type != "application/pdf" or source_text is not None:
                job["provider_file_cleanup"] = {"status": "not_applicable", "attempts": []}
        image_estimate_enabled = source_text is None and supports_image_estimate(
            model=getattr(extractor, "model", None), mime_type=mime_type,
        )
        async def image_admission_refusal(error):
            # Validation/capacity can race a same-key winner after the first
            # receipt read. A 400/429 would let the UI clear its pending request;
            # reconcile the exact command first, including fingerprint conflicts.
            if body.idempotency_key:
                previous = await _create_receipt(user, body.idempotency_key)
                if previous:
                    return await _create_replay(previous, fingerprint)
                # Absence is not a durable negative receipt: a concurrent winner
                # may appear after this read. Keep the UI's request identity held.
                reason = _detail_message(error.detail)
                raise HTTPException(error.status_code, {
                    "code": "image_admission_requires_reconciliation",
                    "message": f"{reason.rstrip('.')}. This image attempt stopped before extraction. Check the retained request receipt before retrying.",
                    "reason": reason,
                    "provider_started_by_this_attempt": False,
                })
            raise error

        usage_estimate = _estimate_ai_usage(source_text=source_text, source_doc=source_doc)
        if image_estimate_enabled:
            # Binary encoding length is not an image-token estimate. This lower
            # bound permits only the storage read needed for final verification.
            usage_estimate = {"source_bytes": usage_estimate["source_bytes"],
                              "estimated_total_tokens": AI_OUTPUT_TOKEN_BUDGET + 1}
        budget_config = _ai_budget_config()
        usage = await _load_ai_usage(db, barn_id=barn_id, date_key=_today_key())
        try:
            _check_ai_budget_capacity(
                usage=usage,
                estimate=usage_estimate,
                config=budget_config,
            )
        except HTTPException as exc:
            if verified_receipt and exc.status_code == 429 and isinstance(exc.detail, dict) and exc.detail.get("code") == "ai_budget_exhausted":
                from routes.receipt_intake import receipt_budget_refusal
                receipt_budget_refusal(exc)
            if image_estimate_enabled:
                return await image_admission_refusal(exc)
            raise
        if image_estimate_enabled:
            # Read/verify before claiming a new job. Same-key concurrent reads are
            # harmless; the unique job claim still gates provider calls and usage.
            declared_size = int(source_doc.get("confirmed_byte_size") or source_doc.get("byte_size") or 0)
            try:
                # Confirmation metadata is caller-supplied; the existing file cap
                # still bounds this read when daily enforcement is disabled.
                validate_ai_source(source_type=body.source_type, mime_type=mime_type, byte_size=declared_size)
                stored = storage_client.read_bytes(
                    key=source_doc["storage_key"], mime_type=mime_type, max_bytes=declared_size,
                )
            except ValueError:
                return await image_admission_refusal(HTTPException(400, "Uploaded image exceeds its confirmed size"))
            file_bytes = stored.bytes_value
            if len(file_bytes) != declared_size or stored.mime_type != mime_type:
                return await image_admission_refusal(HTTPException(400, "Uploaded image does not match its confirmed size or type"))
            try:
                validate_ai_source(source_type=body.source_type, mime_type=mime_type, byte_size=len(file_bytes))
                usage_estimate = estimate_image_usage(
                    file_bytes=file_bytes, mime_type=mime_type, model=extractor.model,
                    request_text=image_request_text(body.source_type, body.prompt or body.requested_output),
                    output_token_budget=AI_OUTPUT_TOKEN_BUDGET,
                )
            except ValueError:
                return await image_admission_refusal(HTTPException(400, "Uploaded image could not be verified for extraction"))
            usage = await _load_ai_usage(db, barn_id=barn_id, date_key=_today_key())
            try:
                _check_ai_budget_capacity(usage=usage, estimate=usage_estimate, config=_ai_budget_config())
            except HTTPException as exc:
                return await image_admission_refusal(exc)
            job["usage_estimate"] = usage_estimate
        try:
            if workflow_context:
                await workflow_context["coordinator"].insert_job(workflow_context, job, user)
            else:
                await db[AI_JOB_COLLECTION].insert_one(job)
        except DuplicateKeyError:
            if not body.idempotency_key:
                raise
            previous = await _create_receipt(user, body.idempotency_key)
            if previous is None:
                raise HTTPException(503, "Extraction receipt is unavailable. Keep this request for reconciliation.")
            return await _create_replay(previous, fingerprint)
        result_publication_started = False
        calls = None
        try:
            if inline_source_doc is not None:
                await db[AI_SOURCE_COLLECTION].insert_one(inline_source_doc)
            if body.source_id:
                if file_bytes is None:
                    declared_size = int(source_doc.get("confirmed_byte_size") or source_doc.get("byte_size") or 0)
                    validate_ai_source(
                        source_type=body.source_type, mime_type=mime_type, byte_size=declared_size,
                    )
                    try:
                        stored = storage_client.read_bytes(
                            key=source_doc["storage_key"],
                            mime_type=mime_type,
                            max_bytes=declared_size,
                        )
                    except ValueError as exc:  # stored object exceeds its confirmed size
                        raise AISourceMismatch("Uploaded source exceeds its confirmed size") from exc
                    file_bytes = stored.bytes_value
                    if len(file_bytes) != declared_size or stored.mime_type != mime_type:
                        raise AISourceMismatch("Uploaded source does not match its confirmed size or type")
                    validate_ai_source(
                        source_type=body.source_type, mime_type=mime_type, byte_size=len(file_bytes),
                    )
                # Pin the bytes actually sent to the extractor, independently of
                # the caller-supplied upload checksum.
                job["source_sha256"] = hashlib.sha256(file_bytes).hexdigest()
                await db[AI_SOURCE_COLLECTION].update_one(
                    {"id": source_doc["id"], "barn_id": barn_id, "user_id": user.get("id")},
                    {"$set": {"verified_sha256": job["source_sha256"]}},
                )
            usage_after = await _record_ai_usage(
                db,
                barn_id=barn_id,
                user_id=user.get("id"),
                source_type=body.source_type,
                estimate=usage_estimate,
            )
            calls = ai_provider_calls.start()
            lifecycle_kwargs = {}
            if isinstance(extractor, OpenAIDraftExtractor) and mime_type == "application/pdf" and source_text is None:
                lifecycle_kwargs["file_lifecycle"] = JobFileCleanup(db, job)
            draft = await extractor.extract(
                source_type=body.source_type,
                prompt=body.prompt or body.requested_output,
                text=source_text,
                file_bytes=await withheld_upload(db, user, file_bytes) if file_bytes is not None and mime_type in AI_TEXT_MIME else file_bytes,
                mime_type=mime_type,
                filename=filename,
                **lifecycle_kwargs,
            )
            draft["draft_only"] = True
            draft["review_required"] = True
            completed = _now_iso()
            job_status = (
                "draft_needs_manual_review"
                if draft.get("extraction_status") == "manual_review_required"
                else "draft_ready"
            )
            update = {
                "status": job_status,
                "draft_result": draft,
                "source_sha256": job.get("source_sha256"),
                "updated_at": completed,
                "completed_at": completed,
                **_provider_call_fields(calls, job_id),
            }
            result_publication_started = True
            if workflow_context:
                update = await workflow_context["coordinator"].finish_job(workflow_context, job, update, user)
            else:
                await db[AI_JOB_COLLECTION].update_one({"id": job_id}, {"$set": update})
            job.update(update)
            # Lifecycle writes are independent of extraction/result bookkeeping.
            if lifecycle_kwargs:
                job["provider_file_cleanup"] = lifecycle_kwargs["file_lifecycle"].state
            await _extraction_audit(
                action="ai.draft_job.extract",
                user=user,
                request=request,
                resource_type="ai_draft_job",
                resource_id=job_id,
                status_code=201,
                metadata={
                    "source_type": body.source_type,
                    "source_id": source_doc["id"],
                    "draft_ready": job_status == "draft_ready",
                    "manual_review_required": job_status == "draft_needs_manual_review",
                    "ai_usage_date": usage_after.get("date"),
                    "estimated_total_tokens": usage_estimate["estimated_total_tokens"],
                    "daily_estimated_tokens_used": usage_after.get("estimated_tokens_used"),
                    "provider_calls": update.get("provider_calls", []),
                    "official_records_written": False,
                },
            )
            return {"job": _job_projection(job)}
        except AIProviderOutcomeUnknown as exc:
            update = {
                "status": "extraction_outcome_unknown",
                "error_code": "provider_outcome_unknown",
                "updated_at": _now_iso(),
                **_provider_call_fields(calls, job_id),
            }
            # Keep the claimed key and consumed allowance. A receipt read or
            # exact command replay may observe this state, never restart work.
            if workflow_context:
                update = await workflow_context["coordinator"].finish_job(workflow_context, job, update, user)
            else:
                await db[AI_JOB_COLLECTION].update_one({"id": job_id}, {"$set": update})
            job.update(update)
            await _extraction_audit(
                action="ai.draft_job.extract",
                user=user,
                request=request,
                resource_type="ai_draft_job",
                resource_id=job_id,
                outcome="unknown",
                status_code=502,
                metadata={
                    "source_type": body.source_type,
                    "error_type": exc.__class__.__name__,
                    "provider_operation": exc.operation,
                    "provider_calls": update.get("provider_calls", []),
                    "estimated_total_tokens": usage_estimate["estimated_total_tokens"],
                    "official_records_written": False,
                },
            )
            raise HTTPException(502, {
                "code": "provider_outcome_unknown",
                "message": "The provider outcome is unknown. Keep the original request and check its receipt; do not create another extraction.",
            }) from exc
        except Exception as exc:  # noqa: BLE001 - error is converted to job state
            if result_publication_started:
                # A successful provider result may have committed while its
                # acknowledgment was lost. Preserve the original claim; do not
                # relabel it failed or authorize another generation.
                message = (
                    "Workflow result needs receipt reconciliation" if workflow_context
                    else "Extraction result needs receipt reconciliation"
                )
                raise HTTPException(503, message) from exc
            failed = _now_iso()
            failure_category = (
                exc.failure_category if isinstance(exc, AIProviderResultNotReady)
                else "source_mismatch" if isinstance(exc, AISourceMismatch) else None
            )
            update = {
                "status": "extraction_failed",
                "error_code": "extractor_failed",
                "failure_category": failure_category,
                "updated_at": failed,
                "completed_at": failed,
                **_provider_call_fields(calls, job_id),
            }
            if workflow_context:
                update = await workflow_context["coordinator"].finish_job(workflow_context, job, update, user)
            else:
                await db[AI_JOB_COLLECTION].update_one({"id": job_id}, {"$set": update})
            job.update(update)
            await _extraction_audit(
                action="ai.draft_job.extract",
                user=user,
                request=request,
                resource_type="ai_draft_job",
                resource_id=job_id,
                outcome="failure",
                status_code=502,
                metadata={
                    "source_type": body.source_type,
                    "error_type": exc.__class__.__name__,
                    "failure_category": failure_category,
                    "provider_calls": update.get("provider_calls", []),
                    "estimated_total_tokens": usage_estimate["estimated_total_tokens"],
                    "official_records_written": False,
                },
            )
            raise HTTPException(502, {
                "code": "extraction_failed", "failure_category": failure_category,
                "message": "AI draft extraction failed. No usable suggestion is available and nothing is retried automatically. Enter verified details manually.",
                "manual_entry_available": True,
            }) from exc

    @router.post("", status_code=201)
    async def create_draft_job(body: DraftJobCreateIn, request: Request, user=Depends(get_current_user)):
        return await _create_draft_job(body, request, user)

    @router.get("/usage-policy")
    async def get_ai_usage_policy(user=Depends(get_current_user)):
        _require_ai_draft_role(user)
        barn_id = resolve_barn_id(user)
        config = _ai_budget_config()
        usage = await _load_ai_usage(db, barn_id=barn_id, date_key=_today_key())
        return {"usage": _usage_projection(usage, config)}

    @router.get("")
    async def list_draft_jobs(
        status: Optional[str] = Query(default=None, max_length=40),
        review_status: Optional[str] = Query(default=None, max_length=40),
        limit: int = Query(default=25, ge=1, le=100),
        user=Depends(get_current_user),
    ):
        _require_ai_draft_role(user)
        query = {"barn_id": resolve_barn_id(user), "user_id": user.get("id"), "workflow_id": {"$exists": False}}
        if status:
            query["status"] = status.strip()
        if review_status:
            query["review_status"] = review_status.strip()
        # Lane-private jobs are read past and dropped, so they do not use up the list's slots.
        cursor = db[AI_JOB_COLLECTION].find(query, {"_id": 0, "prompt": 0}).sort("created_at", -1).limit(limit * 4)
        jobs = [job for job in await cursor.to_list(length=limit * 4)
                if job.get("source_type") not in {"billing_context", "care_checklist", "shift_briefing", "cited_summary", "agreement_explanation", "equipment_comparison", "training_log", "incident_report", "owner_message"}]
        from core.ai_original_sources import SOURCE_STATE
        ids = sorted({job["source_id"] for job in jobs if job.get("source_id")})
        rows = await db[AI_SOURCE_COLLECTION].find(
            {"id": {"$in": ids}, "barn_id": resolve_barn_id(user), "user_id": user.get("id")}, SOURCE_STATE).to_list(length=len(ids)) if ids else []
        sources = {row["id"]: row for row in rows}
        jobs = [job for job in jobs if not await _output_removed(job, sources)][:limit]
        return {"jobs": [await _with_source(job) for job in jobs]}

    async def _output_removed(job: Dict[str, Any], sources: Optional[Dict[str, Any]] = None) -> bool:
        from core.ai_original_sources import output_removed
        return await output_removed(db, job, sources=sources)

    async def _receipt_view(job: Dict[str, Any]) -> Dict[str, Any]:
        """A create receipt stays readable for reconciliation (absence would read as
        "may never have arrived"), but never carries a removed output's draft."""
        out = _job_projection(job)
        if await _output_removed(job):
            out.update(draft_result=None, output_removed=True)
            out.pop("certificate_answer", None)
        return out

    async def _with_source(job: Dict[str, Any]) -> Dict[str, Any]:
        """G1 A15 (V5F-137): the job carries its source's provenance (type,
        file extension, size, sha256, upload time; never the filename or
        the text) so the page can show where a draft came from."""
        out = _job_projection(job)
        source = None
        if job.get("source_id"):
            source = await db[AI_SOURCE_COLLECTION].find_one(
                {"id": job["source_id"], "barn_id": job["barn_id"], "user_id": job["user_id"]}, {"_id": 0},
            )
        out["source"] = _source_projection(source) if source else None
        legacy_records = [] if job.get("workflow_id") else await _legacy_saved_records(db, job)
        if legacy_records:
            out["official_records_written"] = True
            out["save_reconciliation"] = _legacy_reconciliation(legacy_records)
        return out

    @router.get("/official-records")
    async def list_official_records(
        lane: str = Query(..., max_length=40),
        limit: int = Query(default=50, ge=1, le=200),
        user=Depends(get_current_user),
    ):
        """G1 A15 (V5F-143): the reviewed records an official save wrote
        (work, task and repair tickets; inventory) were written and never
        read. Barn-scoped: anyone who may review drafts sees the barn's."""
        _require_ai_draft_role(user)
        if lane not in AI_OFFICIAL_SAVE_COLLECTIONS:
            raise HTTPException(422, "Unknown official-save lane")
        collection = AI_OFFICIAL_SAVE_COLLECTIONS[lane]
        cursor = db[collection].find(
            {"barn_id": resolve_barn_id(user), "ai_assisted": True, "deleted_at": None},
            {"_id": 0},
        ).sort("created_at", -1).limit(limit)
        rows = await cursor.to_list(length=limit)
        return {"lane": lane, "collection": collection, "records": [_official_record_projection(r, lane) for r in rows]}

    @router.get("/{job_id}/original-source")
    async def get_original_source(job_id: str, response: Response, user=Depends(get_current_user)):
        from core.ai_original_sources import original_source, PRIVATE_HEADERS
        response.headers.update(PRIVATE_HEADERS)
        try:
            return await original_source(db, user, job_id)
        except HTTPException as exc:
            exc.headers = {**(exc.headers or {}), **PRIVATE_HEADERS}
            raise

    async def _certificate_filed(job: Dict[str, Any]) -> bool:
        """A document holds this certificate's typed name (core/document_editor_commands marks every draft of it)."""
        from core.document_editor_commands import certificate_of
        return bool(await db[AI_JOB_COLLECTION].find_one(
            {**certificate_of(job), "certificate_filed": {"$exists": True}}, {"_id": 1}))

    @router.get("/certificate-answers")
    async def unused_certificate_answers(user=Depends(get_current_user)):
        """The vet's names this person typed on drafts and hasn't used, for the horse documents form to offer. Anyone may ask
        and sees only their own, so the form needn't know who holds an AI role. One row per certificate: a follow-up is a new
        draft of the same source, and the latest answer stands."""
        since = (datetime.now(timezone.utc) - timedelta(days=CERTIFICATE_ANSWER_OFFER_DAYS)).isoformat()
        rows = await db[AI_JOB_COLLECTION].find(
            {"user_id": user.get("id"), "barn_id": resolve_barn_id(user), "source_type": "care_evidence",
             "certificate_answer": {"$exists": True}}, {"_id": 0, "prompt": 0},
        ).sort("updated_at", -1).limit(50).to_list(length=50)
        rows = sorted(rows, key=lambda row: row["certificate_answer"]["typed_at"], reverse=True)
        latest: Dict[Any, Dict[str, Any]] = {}
        for job in rows:
            latest.setdefault(job.get("source_id") or job["id"], job)
        answers = []
        for job in latest.values():
            answer = job["certificate_answer"]
            # A rejected draft keeps its offer: rejecting the draft says nothing against the name typed on it.
            if answer["typed_at"] < since or await _certificate_filed(job) or await _output_removed(job):
                continue
            kind = job["draft_result"]["care_evidence"]["certificate"]["type"]
            answers.append({"job_id": job["id"], "veterinarian_name": answer["veterinarian_name"],
                            "certificate_type": kind, "typed_at": answer["typed_at"]})
        return {"answers": answers[:CERTIFICATE_ANSWER_OFFERS]}

    @router.get("/{job_id}")
    async def get_draft_job(job_id: str, user=Depends(get_current_user)):
        _require_ai_draft_role(user)
        job = await db[AI_JOB_COLLECTION].find_one(
            {"id": job_id, "barn_id": resolve_barn_id(user), "user_id": user.get("id")},
            {"_id": 0, "prompt": 0},
        )
        if not job or job.get("source_type") in {"billing_context", "care_checklist", "shift_briefing", "cited_summary", "agreement_explanation", "equipment_comparison", "training_log", "incident_report", "owner_message"}:
            raise HTTPException(404, "AI draft job not found")
        if await _output_removed(job):
            # FF-38-R014: a removed job, or one whose source document was removed, is
            # not readable here either (the workflow and original-source reads refuse too).
            raise HTTPException(404, "AI draft job not found")
        return {"job": await _with_source(job)}

    @router.post("/{job_id}/review")
    async def review_draft_job(
        job_id: str,
        body: DraftReviewIn,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_ai_draft_role(user)
        query = {"id": job_id, "barn_id": resolve_barn_id(user), "user_id": user.get("id")}

        async def review_transaction(session):
            job = await db[AI_JOB_COLLECTION].find_one(query, {"_id": 0}, session=session)
            if not job or job.get("source_type") in {"billing_context", "care_checklist", "shift_briefing", "cited_summary", "agreement_explanation", "equipment_comparison", "training_log", "incident_report", "owner_message"}:
                raise HTTPException(404, "AI draft job not found")
            if job.get("workflow_id"):
                raise HTTPException(409, {"code": "workflow_review_required", "message": "Review this job through its private workflow."})
            _require_output_version(job, body.expected_output_version)
            if job.get("status") not in {"draft_ready", "draft_needs_manual_review"}:
                raise HTTPException(409, "AI draft job is not ready for review")
            legacy_records = await _legacy_saved_records(db, job, session=session)
            if legacy_records:
                raise HTTPException(409, _legacy_reconciliation(legacy_records))
            if job.get("official_records_written") or job.get("save_receipt") or job.get("review_status") == "official_saved":
                raise HTTPException(409, "Officially saved records cannot be rejected or marked unsaved")
            note_metadata = _private_text_metadata("note", body.note)
            previous = job.get("review_receipt")
            if job.get("review_status") in TERMINAL_REVIEW_STATES:
                if previous and previous["action"] == body.action and all(previous.get(k) == v for k, v in note_metadata.items()):
                    return job, previous, False
                raise HTTPException(409, "AI draft job has already been terminally reviewed")
            now = _now_iso()
            review = {
                "id": f"ai_review_{uuid.uuid4()}", "job_id": job_id,
                "barn_id": query["barn_id"], "user_id": user.get("id"),
                "action": body.action, **note_metadata,
                "output_version": body.expected_output_version,
                "official_records_written": False, "created_at": now,
            }
            # Saving and terminal review both write this job in a transaction;
            # Mongo retries a contender against the winning terminal state.
            update = {"review_status": body.action, "review_receipt": review, "updated_at": now}
            await db[AI_JOB_COLLECTION].update_one(query, {"$set": update}, session=session)
            await db[AI_REVIEW_COLLECTION].insert_one(dict(review), session=session)
            job.update(update)
            return job, review, True

        job, review, newly_reviewed = await _review_transaction(db, review_transaction)
        try:
            if newly_reviewed:
                await audit_record(
                    action="ai.draft_job.review", user=user, request=request,
                    resource_type="ai_draft_job", resource_id=job_id, status_code=200,
                    metadata={
                        "review_action": body.action, "review_id": review["id"],
                        **_private_text_metadata("note", body.note),
                        "output_version": body.expected_output_version,
                        "official_records_written": False,
                    },
                )
        except Exception as exc:
            logger.warning("AI auxiliary audit unavailable (%s)", type(exc).__name__)
        return {"job": _job_projection(job), "review": {
            "id": review["id"], "action": review["action"], "official_records_written": False,
            "output_version": review["output_version"],
        }}

    @router.post("/{job_id}/certificate-vet-name")
    async def answer_certificate_vet_name(
        job_id: str,
        body: CertificateVetNameIn,
        request: Request,
        user=Depends(get_current_user),
    ):
        """The user's answer to the founder's vet-name question (6 Nov). It stays beside draft_result, never in it: every
        later prompt is built from draft_result, and the answer is not to go back to the model. Typing it again replaces it."""
        _require_ai_draft_role(user)
        query = {"id": job_id, "barn_id": resolve_barn_id(user), "user_id": user.get("id"), "source_type": "care_evidence"}
        job = await db[AI_JOB_COLLECTION].find_one(query, {"_id": 0, "prompt": 0})
        if not job or await _output_removed(job):
            raise HTTPException(404, "AI draft job not found")
        _require_output_version(job, body.expected_output_version)
        certificate = ((job.get("draft_result") or {}).get("care_evidence") or {}).get("certificate") or {}
        if certificate.get("veterinarian_name_clear") is not False:
            raise HTTPException(409, "This draft did not ask for a veterinarian's name")
        if job.get("review_status") == "rejected":
            raise HTTPException(409, "This draft was rejected")
        if await _certificate_filed(job):
            raise HTTPException(409, "This certificate's vet's name is already on the horse's documents. Correct it there.")
        answer = {"veterinarian_name": body.veterinarian_name, "entry": "typed", "typed_at": _now_iso()}
        written = await db[AI_JOB_COLLECTION].update_one(  # a rejection in between takes it, and nothing is kept
            {**query, "review_status": job.get("review_status")},
            {"$set": {"certificate_answer": answer, "updated_at": answer["typed_at"]}})
        if written.matched_count != 1:
            raise HTTPException(409, "This draft changed. Reload it and try again.")
        job.update(certificate_answer=answer, updated_at=answer["typed_at"])
        try:
            await audit_record(
                action="ai.draft_job.certificate_vet_name", user=user, request=request,
                resource_type="ai_draft_job", resource_id=job_id, status_code=200,
                # No hash: a vet's name is a short list to guess from, and this log is kept for years.
                metadata={"veterinarian_name_present": True, "official_records_written": False},
            )
        except Exception as exc:
            logger.warning("AI auxiliary audit unavailable (%s)", type(exc).__name__)
        return {"job": await _with_source(job)}

    @router.post("/{job_id}/provider-file-cleanup")
    async def retry_provider_file_cleanup(
        job_id: str, body: CleanupRetryIn, response: Response,
        user=Depends(get_current_user),
    ):
        _require_ai_draft_role(user)
        response.headers["Cache-Control"] = "no-store, private"
        job = await db[AI_JOB_COLLECTION].find_one({
            "id": job_id, "barn_id": resolve_barn_id(user), "user_id": user.get("id"),
        }, {"_id": 0})
        if not job or job.get("source_type") in {"billing_context", "care_checklist", "shift_briefing", "cited_summary", "agreement_explanation", "equipment_comparison", "training_log", "incident_report", "owner_message"}:
            raise HTTPException(404, "AI draft job not found")
        if job.get("workflow_id"):
            raise HTTPException(409, {"code": "workflow_cleanup_required", "message": "This File is governed by its workflow cleanup journal."})
        if not isinstance(extractor, OpenAIDraftExtractor) or not extractor.can_delete():
            raise HTTPException(503, "Provider cleanup is unavailable; existing state is retained")
        try:
            current = await JobFileCleanup(db, job).attempt(body.request_id, extractor.delete_remote_file)
        except AIFileCleanupConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except AIFileCleanupStateError as exc:
            raise HTTPException(503, "Cleanup outcome needs reconciliation; refresh this job before another attempt") from exc
        return {"job": await _with_source(current)}

    @router.post("/{job_id}/official-save")
    async def official_save_draft_job(
        job_id: str,
        body: OfficialSaveIn,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_ai_draft_role(user)
        _require_ai_official_save_role(user, body.lane)
        barn_id = resolve_barn_id(user)
        query = {"id": job_id, "barn_id": barn_id, "user_id": user.get("id")}
        # Validate the entire batch before any official write, including later
        # items. Pydantic validates field shape; this enforces review readiness.
        items = [item.model_dump() for item in body.items]
        for index, item in enumerate(items):
            _require_save_ready_item(item, index=index)
        hashed = body.model_dump(exclude={"idempotency_key"})
        for item in hashed["items"]:
            # FF-05-R007: an unticked mark is how every request read before it existed, so a retry of a save made
            # before this change still matches its receipt.
            if not item.get("current_quantity_verified"):
                item.pop("current_quantity_verified", None)
        request_hash = _hash_text(json.dumps(
            hashed, sort_keys=True,
            separators=(",", ":"), ensure_ascii=False,
        ))

        async def save_transaction(session):
            job = await db[AI_JOB_COLLECTION].find_one(query, {"_id": 0}, session=session)
            if not job or job.get("source_type") in {"billing_context", "care_checklist", "shift_briefing", "cited_summary", "agreement_explanation", "equipment_comparison", "training_log", "incident_report", "owner_message"}:
                raise HTTPException(404, "AI draft job not found")
            if job.get("workflow_id"):
                raise HTTPException(409, {"code": "workflow_review_required", "message": "Review this job through its private workflow."})
            receipt = job.get("save_receipt")
            if receipt:
                if receipt.get("request_sha256") == request_hash:
                    return _save_response(job), False
                raise HTTPException(409, {
                    "code": "official_save_already_completed",
                    "message": "This draft was already saved with a different reviewed request.",
                    "save_receipt": receipt,
                })
            _require_output_version(job, body.expected_output_version)
            legacy_records = await _legacy_saved_records(db, job, session=session)
            if legacy_records:
                raise HTTPException(409, _legacy_reconciliation(legacy_records))
            if job.get("status") != "draft_ready":
                raise HTTPException(409, "AI draft job must be draft_ready before official save")
            if job.get("review_status") in TERMINAL_REVIEW_STATES or job.get("review_status") == "official_saved" or job.get("official_records_written"):
                raise HTTPException(409, "AI draft job has already been terminally reviewed")
            if job.get("source_type") not in AI_OFFICIAL_SAVE_SOURCE_TYPES[body.lane]:
                raise HTTPException(422, "AI draft source type is not approved for this official-save lane")
            # FF-05-R007: a photo count, a purchased quantity or a walk note is not stock on hand. A quantity from such a
            # source is saved only when the reviewer says they counted it themselves; otherwise it is refused, never
            # taken as stock. The purchase stays with its source draft (source_draft_job_id), apart from the stock.
            observed = body.lane == "inventory_supply" and job.get("source_type") in OBSERVED_INVENTORY_SOURCES
            if observed:
                for index, item in enumerate(items):
                    if item.get("quantity") is not None and not item.get("current_quantity_verified"):
                        # The request's place for the row, and its storage place: the browser leaves rejected cards
                        # out, so two rows of one name are told apart by where they are kept.
                        where = ", ".join(v for v in (item.get("name"), item.get("storage_location")) if v)
                        raise HTTPException(422, {
                            "code": "current_quantity_unverified", "index": index,
                            "message": f"Item {index + 1} ({where}): tick “I verified this current quantity”, or "
                                       "leave the quantity blank. A receipt, a photo or a walk note is not stock on hand.",
                        })
            source = await db[AI_SOURCE_COLLECTION].find_one(
                {"id": job.get("source_id"), "barn_id": barn_id, "user_id": user.get("id")},
                {"_id": 0}, session=session,
            )
            from core.ai_original_sources import _removed as _source_removed
            if not source or _source_removed(source):  # FF-38-R014: a removed source is not saveable
                raise HTTPException(409, "The draft source is unavailable; official save requires source provenance")
            # Legacy inline checksums were computed server-side. A legacy
            # binary upload checksum was only asserted by the uploader; require
            # a verified extraction digest instead of elevating that assertion.
            source_hash = job.get("source_sha256") or source.get("verified_sha256")
            if not source_hash and source.get("status") == "inline_ready":
                source_hash = source.get("sha256")
            if not isinstance(source_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", source_hash):
                raise HTTPException(409, "The draft source checksum is unavailable; official save requires source provenance")

            # Legacy saves use the same current assignment boundary as the
            # workflow coordinator. Validate the whole selected group before
            # any official write; untrusted extracted IDs grant no authority.
            # Completed exact receipts replay above without rewriting history.
            from core.ai_workflows import Coordinator

            assignment_validator = Coordinator(db)
            for item in items:
                await assignment_validator.resolve_assignment(
                    item, user, lane=body.lane, session=session,
                )

            now = _now_iso()
            target_collection = AI_OFFICIAL_SAVE_COLLECTIONS[body.lane]
            # All AI writers in the same barn/lane contend on this document.
            # Snapshot duplicate checks alone would permit concurrent distinct
            # jobs to insert the same candidate (write skew).
            await db[AI_SAVE_LOCK_COLLECTION].update_one(
                {"_id": f"{barn_id}:{body.lane}"},
                {"$set": {"updated_at": now}, "$inc": {"revision": 1}},
                upsert=True, session=session,
            )
            saved_records, duplicate_records = [], []
            for index, item in enumerate(items):
                duplicate_key = "|".join([
                    body.lane, _normalized_text(item.get("name") or item.get("title")),
                    _normalized_text(item.get("category")),
                    _normalized_text(item.get("storage_location") or item.get("due_date")),
                ])
                # An archived inventory item no longer blocks saving it again (FF-24-R006).
                live = {"archived_at": {"$exists": False}} if target_collection == "inventory" else {}
                duplicate = await db[target_collection].find_one(
                    {"barn_id": barn_id, "ai_duplicate_key": duplicate_key, "deleted_at": None, **live},
                    {"_id": 0, "id": 1, "name": 1, "title": 1}, session=session,
                )
                if duplicate:
                    duplicate_records.append({
                        "index": index, "existing_record_id": duplicate.get("id"),
                        "name": duplicate.get("name") or duplicate.get("title"),
                    })
                    continue
                base = {
                    "id": f"ai_save_{uuid.uuid4()}", "barn_id": barn_id,
                    "ai_assisted": True, "ai_official_save_lane": body.lane,
                    "ai_duplicate_key": duplicate_key, "source_draft_job_id": job_id,
                    "source_id": job.get("source_id"), "source_type": job.get("source_type"),
                    "source_hash": source_hash, "reviewed_output_version": body.expected_output_version,
                    "reviewed_request_sha256": request_hash, "reviewed_item_index": index,
                    "reviewer_user_id": user.get("id"), "reviewer_role": user.get("role"),
                    **_private_text_metadata("reviewer_note", body.reviewer_note),
                    "created_at": now, "updated_at": now, "deleted_at": None,
                    "notes": item.get("notes") or [], "review_status": "official_saved",
                }
                if body.lane == "inventory_supply":
                    record = {
                        **base, "name": item.get("name"), "category": item.get("category") or "uncategorized",
                        "quantity": item.get("quantity"), "unit": item.get("unit"),
                        "location": item.get("storage_location"), "storage_location": item.get("storage_location"),
                        "horse_or_barn_assignment": item.get("horse_or_barn_assignment"),
                    }
                    if observed:   # FF-05-R007: where the stock figure came from, as the workflow path records it
                        record["quantity_basis"] = "unknown" if item.get("quantity") is None else "entered_in_review"
                else:
                    record = {
                        **base, "title": item.get("title") or item.get("name"), "name": item.get("name"),
                        "type": item.get("category") or "repair", "details": item.get("details") or item.get("name"),
                        "priority": item.get("priority") or "standard", "due_date": item.get("due_date"),
                        "assigned_user_id": item.get("assigned_user_id"), "assigned_role": item.get("assigned_role"),
                        "status": "open",
                    }
                if isinstance(record["notes"], str):
                    record["notes"] = [record["notes"]]
                await db[target_collection].insert_one(record, session=session)
                saved_records.append({
                    "id": record["id"], "collection": target_collection,
                    "name": record.get("name") or record.get("title"), "index": index,
                })
            if not saved_records:
                raise HTTPException(409, {
                    "code": "all_items_duplicate", "message": "No new official records were saved",
                    "duplicates_detected": duplicate_records, "official_records_written": False,
                })
            review = {
                "id": f"ai_review_{uuid.uuid4()}", "job_id": job_id, "barn_id": barn_id,
                "user_id": user.get("id"), "action": "official_save", "lane": body.lane,
                "output_version": body.expected_output_version,
                "official_records_written": True, "saved_record_count": len(saved_records),
                "duplicate_record_count": len(duplicate_records), "created_at": now,
            }
            receipt = {
                "id": f"ai_receipt_{uuid.uuid4()}", "idempotency_key": body.idempotency_key,
                "request_sha256": request_hash, "output_version": body.expected_output_version,
                "lane": body.lane, "saved_records": saved_records,
                "duplicates_detected": duplicate_records, "review": review,
                "official_records_written": True, "completed_at": now,
            }
            update = {
                "review_status": "official_saved", "official_save_status": body.lane,
                "official_records_written": True, "save_receipt": receipt, "updated_at": now,
            }
            await db[AI_REVIEW_COLLECTION].insert_one(dict(review), session=session)
            await db[AI_JOB_COLLECTION].update_one(query, {"$set": update}, session=session)
            job.update(update)
            return _save_response(job), True

        result, newly_saved = await _review_transaction(
            db, save_transaction,
            collections=(AI_REVIEW_COLLECTION, AI_SAVE_LOCK_COLLECTION, AI_OFFICIAL_SAVE_COLLECTIONS[body.lane]),
        )
        if not newly_saved:
            return result
        # The durable review is committed with the records. An auxiliary audit
        # outage must not turn a confirmed save into a misleading HTTP failure.
        try:
            await audit_record(
                action=f"ai.official_save.{body.lane}", user=user, request=request,
                resource_type="ai_draft_job", resource_id=job_id, status_code=200,
                metadata={
                    "lane": body.lane, "receipt_id": result["save_receipt"]["id"],
                    "saved_record_count": len(result["saved_records"]),
                    "duplicate_record_count": len(result["duplicates_detected"]),
                    "official_records_written": True, "autonomous_mutation_enabled": False,
                    "human_review_required": True,
                },
            )
        except Exception as exc:  # durable review remains the receipt of authority
            logger.warning("AI auxiliary audit unavailable (%s)", type(exc).__name__)
        return result

    from routes.ai_workflows import build_router as build_workflow_router
    combined = APIRouter()
    combined.include_router(router)
    combined.include_router(build_workflow_router(db=db, get_current_user=get_current_user, create_job=_create_draft_job))
    from routes.ai_invoice_drafts import build_router as build_invoice_drafts_router
    combined.include_router(build_invoice_drafts_router(db=db, get_current_user=get_current_user,
        create_job=_create_draft_job, create_invoice=create_invoice,
        provider_configured=extractor.configured() if callable(getattr(extractor, "configured", None)) else not isinstance(extractor, OpenAIDraftExtractor)))
    from routes.ai_lanes import build_router as build_lanes_router

    async def _lane_usage(lane_user):
        if (lane_user or {}).get("role") not in AI_DRAFT_ALLOWED_ROLES:
            return None
        usage = await _load_ai_usage(db, barn_id=resolve_barn_id(lane_user), date_key=_today_key())
        return _usage_projection(usage, _ai_budget_config())

    from routes.receipt_intake import build_router as receipt_intake_router
    receipt_router, require_receipt_confirmation = receipt_intake_router(db=db, get_current_user=get_current_user, storage=storage_client,
        configured=lambda: extractor.configured() if callable(getattr(extractor, "configured", None))
        else not isinstance(extractor, OpenAIDraftExtractor), load_usage=_lane_usage)
    combined.include_router(receipt_router)

    combined.include_router(build_lanes_router(db=db, get_current_user=get_current_user,
        provider_configured=extractor.configured() if callable(getattr(extractor, "configured", None)) else not isinstance(extractor, OpenAIDraftExtractor),
        # Instance metadata only: never a provider attribute lookup.
        model=vars(extractor).get("model") if hasattr(extractor, "__dict__") else None, load_usage=_lane_usage))
    from routes.ai_shift_briefings import build_router as build_briefing_router
    combined.include_router(build_briefing_router(db=db, get_current_user=get_current_user, create_job=_create_draft_job,
        configured=extractor.configured() if callable(getattr(extractor, "configured", None)) else not isinstance(extractor, OpenAIDraftExtractor)))
    from routes.ai_summaries import build_router as build_summary_router
    combined.include_router(build_summary_router(db=db, get_current_user=get_current_user, create_job=_create_draft_job,
        configured=extractor.configured() if callable(getattr(extractor, "configured", None)) else not isinstance(extractor, OpenAIDraftExtractor)))
    from routes.agreement_explanations import build_router as build_explanation_router
    combined.include_router(build_explanation_router(db=db, get_current_user=get_current_user, create_job=_create_draft_job,
        configured=extractor.configured() if callable(getattr(extractor, "configured", None)) else not isinstance(extractor, OpenAIDraftExtractor)))
    from routes.ai_equipment_comparison import build_router as build_comparison_router
    combined.include_router(build_comparison_router(db=db, get_current_user=get_current_user, create_job=_create_draft_job,
        configured=extractor.configured() if callable(getattr(extractor, "configured", None)) else not isinstance(extractor, OpenAIDraftExtractor)))
    from routes.ai_training_log import build_router as build_training_log_router
    combined.include_router(build_training_log_router(db=db, get_current_user=get_current_user, create_job=_create_draft_job,
        configured=extractor.configured() if callable(getattr(extractor, "configured", None)) else not isinstance(extractor, OpenAIDraftExtractor)))
    from routes.ai_incident_draft import build_router as build_incident_draft_router
    combined.include_router(build_incident_draft_router(db=db, get_current_user=get_current_user, create_job=_create_draft_job,
        configured=extractor.configured() if callable(getattr(extractor, "configured", None)) else not isinstance(extractor, OpenAIDraftExtractor)))
    from routes.ai_owner_message import build_router as build_owner_message_router
    combined.include_router(build_owner_message_router(db=db, get_current_user=get_current_user, create_job=_create_draft_job,
        configured=extractor.configured() if callable(getattr(extractor, "configured", None)) else not isinstance(extractor, OpenAIDraftExtractor)))
    from routes.ai_voice_capture import build_router as build_voice_capture_router
    combined.include_router(build_voice_capture_router(get_current_user=get_current_user))
    from routes.ai_care_checklists import build_router as build_care_router
    combined.include_router(build_care_router(db=db, get_current_user=get_current_user, create_job=_create_draft_job,
        configured=extractor.configured() if callable(getattr(extractor, "configured", None)) else not isinstance(extractor, OpenAIDraftExtractor)))
    return combined
