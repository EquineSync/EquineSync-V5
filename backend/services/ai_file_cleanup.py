"""Private, prospective lifecycle for the one temporary provider File per job.

The journal is separate from source retention and official-save transactions.
A provider deletion acknowledgment is not proof of zero provider retention.
"""
from __future__ import annotations

from copy import deepcopy
import asyncio
from datetime import datetime, timedelta, timezone
import re


MAX_DELETE_ATTEMPTS = 3
DELETE_LEASE_SECONDS = 120
DELETE_TIMEOUT_SECONDS = 20
FILE_ID = re.compile(r"^file-[A-Za-z0-9_-]{1,160}$")
PERSISTENCE_POLICY = "responses-store-false-v1"


class AIFileCleanupStateError(RuntimeError):
    """Durable lifecycle state is unavailable; do not continue generation."""


class AIFileCleanupConflict(RuntimeError):
    """Cleanup needs a refreshed current job; no provider call was started."""


def _now():
    return datetime.now(timezone.utc)


def _lease_active(state, now):
    try:
        return datetime.fromisoformat(state["lease_until"]) > now
    except (KeyError, ValueError, TypeError):
        # An unreadable lease cannot safely authorize another attempt.
        return True


def cleanup_projection(job, *, now=None):
    """Allowlist only: no provider File/request identifiers or raw errors.

    Local cleanup request keys are private author receipts, not provider IDs.
    """
    state = job.get("provider_file_cleanup") or {}
    status = state.get("status", "not_recorded")
    attempts = state.get("attempts") or []
    can_retry = (
        job.get("status") != "running"
        and bool(FILE_ID.fullmatch(str(state.get("file_id", ""))))
        and len(attempts) < MAX_DELETE_ATTEMPTS
        and (status == "cleanup_pending" or (
            status == "cleanup_in_progress" and not _lease_active(state, now or _now())
        ))
    )
    return {
        "status": status,
        "attempt_count": len(attempts),
        "attempt_limit": MAX_DELETE_ATTEMPTS,
        "attempts": [{"request_id": row["request_id"], "outcome": row["outcome"]} for row in attempts],
        "retry_allowed": can_retry,
        "last_outcome": state.get("last_outcome"),
        "confirmed_at": state.get("confirmed_at"),
        "confirmation_basis": "provider_delete_acknowledgment" if status == "confirmed_deleted" else None,
    }


class JobFileCleanup:
    def __init__(self, db, job, *, clock=_now):
        self.collection = db["ai_draft_jobs"]
        self.scope = {key: job[key] for key in ("id", "barn_id", "user_id", "source_id")}
        self.clock = clock
        self.state = deepcopy(job.get("provider_file_cleanup"))

    async def _load(self):
        try:
            job = await self.collection.find_one(self.scope, {"_id": 0})
        except Exception as exc:
            raise AIFileCleanupStateError("Private cleanup record is unavailable") from exc
        if not job:
            raise AIFileCleanupStateError("Private cleanup record is unavailable")
        return job

    async def _replace(self, previous, state):
        state = deepcopy(state)
        state["revision"] = (previous or {}).get("revision", 0) + 1
        try:
            result = await self.collection.update_one(
                {**self.scope, "provider_file_cleanup": previous},
                {"$set": {"provider_file_cleanup": state}},
            )
            # Motor refuses matched_count on an unacknowledged result.
            matched = result.matched_count
        except Exception as exc:
            raise AIFileCleanupStateError("Private cleanup outcome needs reconciliation") from exc
        if matched != 1:
            raise AIFileCleanupConflict("Cleanup changed; refresh its current status")
        self.state = deepcopy(state)
        return state

    async def begin_upload(self):
        job = await self._load()
        if job.get("provider_file_cleanup") is not None:
            raise AIFileCleanupStateError("A provider upload was already recorded")
        await self._replace(None, {
            "status": "upload_outcome_unknown", "attempts": [],
            "started_at": self.clock().isoformat(),
        })

    async def register_file(self, file_id):
        if not isinstance(file_id, str) or not FILE_ID.fullmatch(file_id):
            raise AIFileCleanupStateError("Provider File identity is unavailable")
        job = await self._load()
        state = job.get("provider_file_cleanup") or {}
        if state.get("status") != "upload_outcome_unknown" or state.get("file_id"):
            raise AIFileCleanupStateError("Provider File identity cannot be replaced")
        await self._replace(state, {
            **state, "file_id": file_id, "status": "in_use",
            "registered_at": self.clock().isoformat(),
        })

    async def initial_cleanup(self, file_id, delete_file):
        job = await self._load()
        state = job.get("provider_file_cleanup") or {}
        if state.get("file_id") != file_id or state.get("status") != "in_use":
            raise AIFileCleanupStateError("Cleanup identity could not be verified")
        await self._replace(state, {**state, "status": "cleanup_pending"})
        return await self.attempt("initial_cleanup", delete_file, initial=True)

    async def attempt(self, request_id, delete_file, *, initial=False):
        job = await self._load()
        state = job.get("provider_file_cleanup") or {}
        attempts = deepcopy(state.get("attempts") or [])
        # Exact retries only reconcile the recorded attempt, never repeat DELETE.
        if any(row["request_id"] == request_id for row in attempts):
            return job
        if state.get("status") == "confirmed_deleted":
            return job
        if not initial and job.get("status") == "running":
            raise AIFileCleanupConflict("Extraction is still running; refresh before cleanup")
        if not FILE_ID.fullmatch(str(state.get("file_id", ""))):
            raise AIFileCleanupConflict("No verified provider File is available for cleanup")
        now = self.clock()
        if len(attempts) >= MAX_DELETE_ATTEMPTS:
            raise AIFileCleanupConflict("Cleanup attempt limit reached; support review is required")
        if state.get("status") not in {"cleanup_pending", "cleanup_in_progress"}:
            raise AIFileCleanupConflict("Provider File is not ready for cleanup")
        if state["status"] == "cleanup_in_progress" and _lease_active(state, now):
            raise AIFileCleanupConflict("Cleanup outcome is pending; refresh its status")
        attempt = {"request_id": request_id, "started_at": now.isoformat(), "outcome": "pending"}
        claimed = await self._replace(state, {
            **state, "status": "cleanup_in_progress", "attempts": [*attempts, attempt],
            "lease_until": (now + timedelta(seconds=DELETE_LEASE_SECONDS)).isoformat(),
        })
        try:
            outcome = await asyncio.wait_for(delete_file(state["file_id"]), timeout=DELETE_TIMEOUT_SECONDS)
        except Exception:
            outcome = "transport_outcome_unknown"
        if outcome not in {"provider_confirmed_deleted", "provider_file_not_found", "provider_response_unconfirmed", "transport_outcome_unknown"}:
            outcome = "provider_response_unconfirmed"
        finished = self.clock().isoformat()
        final = {
            **claimed,
            "status": "confirmed_deleted" if outcome == "provider_confirmed_deleted" else "cleanup_pending",
            "last_outcome": outcome, "lease_until": None,
            "attempts": [*attempts, {**attempt, "outcome": outcome, "finished_at": finished}],
            "confirmed_at": finished if outcome == "provider_confirmed_deleted" else None,
        }
        # A lost acknowledgment leaves a durable in-flight claim, never a false
        # terminal response. A GET can reconcile a commit that actually landed.
        await self._replace(claimed, final)
        return await self._load()
