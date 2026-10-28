"""Website leads go to Attio, the external CRM (FF-45-R004, founder rows B9/B35).

EquineSync keeps no lead records: a lead is posted to Attio as a person
(matched on email), entered in the leads list, and given a note with what the
visitor wrote. Only a post that failed is held, in ``lead_outbox``, until a
retry succeeds or the row expires (a TTL index removes it after
OUTBOX_KEEP_DAYS even if no retry ever runs). The API key is read from the
environment and never logged; this module's frames are excluded from Sentry's
local variables (core/monitoring.py).

The list entry is created without a stage, so the list's default status
applies to a new lead (set it to "Lead" in Attio; the pipeline is Lead, Demo,
Pilot, Customer) and an existing contact's stage is never reset by a form post.

Configuration (all on the API service):
  ATTIO_API_KEY      workspace access token (vault)
  ATTIO_LEADS_LIST   slug or id of the leads list (pipeline)
"""
from __future__ import annotations

import logging
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Mapping, Optional

import httpx

logger = logging.getLogger(__name__)

API_BASE = "https://api.attio.com/v2"
OUTBOX = "lead_outbox"
OUTBOX_KEEP_DAYS = 7
OUTBOX_CAP = 500
MAX_ATTEMPTS = 8
TIMEOUT_SECONDS = 10.0
FLUSH_EVERY_SECONDS = 60
_last_flush = 0.0
_indexed: set = set()


class AttioError(Exception):
    """A lead could not be posted. The message names a step, never the key or the lead."""


def config(env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    e = env if env is not None else os.environ
    return {"key": (e.get("ATTIO_API_KEY") or "").strip(), "list": (e.get("ATTIO_LEADS_LIST") or "").strip()}


def configured(env: Optional[Mapping[str, str]] = None) -> bool:
    c = config(env)
    return bool(c["key"] and c["list"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _note(lead: Dict[str, Any]) -> str:
    lines = [f"Name: {lead.get('name')}", f"Role: {lead.get('role') or 'not given'}"]
    for label, key in (("Barn or business", "barn_name"), ("Horses", "horse_count"), ("Phone", "phone")):
        if lead.get(key) not in (None, ""):
            lines.append(f"{label}: {lead[key]}")
    if lead.get("message"):
        lines += ["", lead["message"]]
    return "\n".join(lines)


def _name(full: str) -> Dict[str, str]:
    first, _, last = full.partition(" ")
    value = {"first_name": first, "full_name": full}
    if last.strip():
        value["last_name"] = last.strip()
    return value


async def _call(http: httpx.AsyncClient, method: str, step: str, url: str, **kwargs) -> Dict[str, Any]:
    try:
        r = await http.request(method, url, **kwargs)
    except httpx.HTTPError as exc:
        raise AttioError(f"{step}:transport:{type(exc).__name__}") from None
    if r.status_code >= 300:
        raise AttioError(f"{step}:{r.status_code}")
    try:
        body = r.json()
    except ValueError:
        raise AttioError(f"{step}:bad_body") from None
    if not isinstance(body, dict):
        raise AttioError(f"{step}:bad_body")
    return body


async def post_lead(lead: Dict[str, Any], *, client: Optional[httpx.AsyncClient] = None,
                    env: Optional[Mapping[str, str]] = None) -> str:
    """Post one lead to Attio. Returns the person record id; raises only AttioError."""
    if not configured(env):
        raise AttioError("not_configured")
    c = config(env)
    own = client is None
    try:
        http = client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001
        raise AttioError("client") from None
    headers = {"Authorization": f"Bearer {c['key']}", "Content-Type": "application/json"}
    try:
        person = await _call(http, "PUT", "person", f"{API_BASE}/objects/people/records",
                             params={"matching_attribute": "email_addresses"}, headers=headers,
                             json={"data": {"values": {"name": [_name(lead["name"])],
                                                       "email_addresses": [{"email_address": lead["email"]}]}}})
        record_id = ((person.get("data") or {}).get("id") or {}).get("record_id") \
            if isinstance(person.get("data"), dict) else None
        if not record_id:
            raise AttioError("person:no_record_id")
        await _call(http, "PUT", "list_entry", f"{API_BASE}/lists/{c['list']}/entries", headers=headers,
                    json={"data": {"parent_record_id": record_id, "parent_object": "people", "entry_values": {}}})
        await _call(http, "POST", "note", f"{API_BASE}/notes", headers=headers,
                    json={"data": {"parent_object": "people", "parent_record_id": record_id, "title": "Website lead",
                                   "format": "plaintext", "content": _note(lead)}})
        return record_id
    except AttioError:
        raise
    except Exception as exc:  # noqa: BLE001 - never let a raw error (with the key in scope) escape
        raise AttioError(f"unexpected:{type(exc).__name__}") from None
    finally:
        if own:
            try:
                await http.aclose()
            except Exception:  # noqa: BLE001
                pass


async def _ensure_index(db) -> None:
    if db.name in _indexed:
        return
    await db[OUTBOX].create_index("expires_at", expireAfterSeconds=0)
    _indexed.add(db.name)


async def hold(db, lead: Dict[str, Any], error: str) -> bool:
    """Keep a failed lead only so it can be retried; it expires after
    OUTBOX_KEEP_DAYS. Returns False when the outbox is full (the lead is lost
    rather than letting a flood grow the store without bound)."""
    await _ensure_index(db)
    if await db[OUTBOX].count_documents({}) >= OUTBOX_CAP:
        logger.warning("lead outbox full; a lead was not held")
        return False
    now = _now()
    await db[OUTBOX].insert_one({"_id": uuid.uuid4().hex, "lead": lead, "attempts": 1, "last_error": error,
                                 "created_at": now, "next_attempt_at": now + timedelta(minutes=5),
                                 "expires_at": now + timedelta(days=OUTBOX_KEEP_DAYS)})
    return True


async def flush(db, *, limit: int = 5, client: Optional[httpx.AsyncClient] = None,
                env: Optional[Mapping[str, str]] = None, force: bool = False) -> int:
    """Retry due held leads, at most once a minute per process; delete each
    one that posts, and any that ran out of attempts (the TTL index removes
    expired ones). Returns how many were posted."""
    global _last_flush
    if not force and time.monotonic() - _last_flush < FLUSH_EVERY_SECONDS:
        return 0
    _last_flush = time.monotonic()
    await db[OUTBOX].delete_many({"$or": [{"expires_at": {"$lte": _now()}}, {"attempts": {"$gte": MAX_ATTEMPTS}}]})
    if not configured(env):
        return 0
    posted = 0
    for row in await db[OUTBOX].find({"next_attempt_at": {"$lte": _now()}}).sort("created_at", 1).to_list(limit):
        # Claim the row for this attempt so two flushes never post it twice.
        claimed = await db[OUTBOX].update_one(
            {"_id": row["_id"], "next_attempt_at": row["next_attempt_at"]},
            {"$set": {"next_attempt_at": _now() + timedelta(minutes=10)}, "$inc": {"attempts": 1}})
        if getattr(claimed, "matched_count", 0) != 1:
            continue
        try:
            await post_lead(row["lead"], client=client, env=env)
        except AttioError as exc:
            delay = timedelta(minutes=5 * (2 ** min(int(row.get("attempts") or 1), 6)))
            await db[OUTBOX].update_one({"_id": row["_id"]}, {"$set": {
                "last_error": str(exc), "next_attempt_at": _now() + delay}})
            continue
        await db[OUTBOX].delete_one({"_id": row["_id"]})
        posted += 1
    return posted
