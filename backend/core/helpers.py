"""Generic, dependency-light helpers shared across routers (Phase 3G).

Pure time/id helpers plus thin Mongo listing utilities. No business logic.
Relocated verbatim from ``server.py`` during the app-assembly refactor.
"""
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import Request

from core.client_ip import client_ip
from core.db import db


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.isoformat()


def new_id() -> str:
    return str(uuid.uuid4())


def clean(doc):
    if not doc:
        return doc
    doc.pop("_id", None)
    doc.pop("_editor_command_proofs", None)
    return doc


# How many rows a list read returns (GET /messages among them). core.message_summary reads within the same bound.
LIST_LIMIT = 500


async def list_collection(coll, query=None, sort_field=None, limit=LIST_LIMIT):
    q = query or {}
    from core import retained_archive   # the clinical archive: what the old barn removed is out of every read
    if coll in retained_archive.COLLECTIONS:
        q = retained_archive.not_archived(q)
    cursor = db[coll].find(q, {"_id": 0})
    if sort_field:
        cursor = cursor.sort(sort_field, -1)
    return await cursor.to_list(limit)


# Every secret-bearing field a user document can carry. Any serializer that
# hands a user document to a client strips these first (Directive 24 finding
# DEV-24-01, 25 Sep 2026: the second-factor fields were reaching the browser on
# every sign-in because the two serializers stripped only the password hash).
# A field added here is stripped everywhere; a new secret field must be added
# here before anything writes it.
USER_SECRET_FIELDS = frozenset({
    "_id",
    "password_hash",
    "_google_account_key",
    "_google_link_generation",
    "mfa_secret",
    "mfa_pending_secret",
    "mfa_recovery_hashes",
    "mfa_trusted_devices",
    "session_version",
    "password_reset_session_version",
    "_editor_command_proofs",
    # P01-D (D-03): the per-request privileged-session verdict (carries the
    # session id); the admin shell gets a reduced copy from /auth/me instead.
    "_privileged_session",
    # Founder 21m (core/provider_brought_in): how an owner or barn brought a provider in, kept server-side.
    "provider_brought_in",
    "invited_via_grant_id",
    # #1587: the agreement receipt holds the IP it was given from; only the person's own account export returns it.
    "signup_consent",
    # #1587 PR 5a: an agreement given at sign-in holds the IP too, and is returned the same way.
    "terms_acceptance",
    # #1588: agreements to the emergency vet Authorization Record disclaimer hold the IP too, returned the same way.
    "emergency_vet_disclaimer_full",
    "emergency_vet_disclaimer_short",
    # FD-2026-12-18-01 step 1d-2: the permission for the AI assistant (core/assistant/permission.FIELD), which the
    # chat's own routes report.
    "assistant_permission",
    # #1587: the age of a login's linked profile, read for this request only (core.terms_prompt.load_linked_age).
    "_terms_linked_age",
})


def _user_safe(user: dict) -> dict:
    return {k: v for k, v in (user or {}).items() if k not in USER_SECRET_FIELDS}


async def _client_meta(request: Optional[Request]):
    ua = request.headers.get("user-agent") if request else None
    ip = client_ip(request)
    return ua, ip
