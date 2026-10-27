"""Website leads go to Attio, the external CRM (FF-45-R004, founder rows B9/B35).

EquineSync keeps no lead records: a lead is posted to Attio as a person
(matched on email), entered in the leads list at its first pipeline stage, and
given a note with what the visitor wrote. Only a post that failed is held, in
``lead_outbox``, until a retry succeeds or the row expires; nothing else about a
lead is stored. The API key is read from the environment and never logged.

Configuration (all on the API service):
  ATTIO_API_KEY           workspace access token (vault)
  ATTIO_LEADS_LIST        slug or id of the leads list (pipeline)
  ATTIO_STAGE_ATTRIBUTE   status attribute on that list (default ``stage``)
  ATTIO_INITIAL_STAGE     its first status title (default ``Lead``); the list's
                          statuses are Lead, Demo, Pilot, Customer
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Mapping, Optional

import httpx

logger = logging.getLogger(__name__)

API_BASE = "https://api.attio.com/v2"
OUTBOX = "lead_outbox"
OUTBOX_KEEP_DAYS = 7
MAX_ATTEMPTS = 8
TIMEOUT_SECONDS = 10.0


class AttioError(Exception):
    """A lead could not be posted. The message names a step, never the key or the lead."""


def config(env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    e = env if env is not None else os.environ
    return {"key": (e.get("ATTIO_API_KEY") or "").strip(),
            "list": (e.get("ATTIO_LEADS_LIST") or "").strip(),
            "stage_attribute": (e.get("ATTIO_STAGE_ATTRIBUTE") or "stage").strip(),
            "initial_stage": (e.get("ATTIO_INITIAL_STAGE") or "Lead").strip()}


def configured(env: Optional[Mapping[str, str]] = None) -> bool:
    c = config(env)
    return bool(c["key"] and c["list"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _note(lead: Dict[str, Any]) -> str:
    lines = [f"Role: {lead.get('role') or 'not given'}"]
    for label, key in (("Barn or business", "barn_name"), ("Horses", "horse_count"), ("Phone", "phone")):
        if lead.get(key) not in (None, ""):
            lines.append(f"{label}: {lead[key]}")
    if lead.get("message"):
        lines += ["", lead["message"]]
    return "\n".join(lines)


async def post_lead(lead: Dict[str, Any], *, client: Optional[httpx.AsyncClient] = None,
                    env: Optional[Mapping[str, str]] = None) -> str:
    """Post one lead to Attio. Returns the person record id; raises AttioError."""
    c = config(env)
    if not configured(env):
        raise AttioError("not_configured")
    own = client is None
    http = client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS)
    headers = {"Authorization": f"Bearer {c['key']}", "Content-Type": "application/json"}
    first, _, last = lead["name"].partition(" ")
    person = {"data": {"values": {
        "name": [{"first_name": first, "last_name": last, "full_name": lead["name"]}],
        "email_addresses": [{"email_address": lead["email"]}]}}}
    try:
        r = await http.put(f"{API_BASE}/objects/people/records", params={"matching_attribute": "email_addresses"},
                           json=person, headers=headers)
        if r.status_code >= 300:
            raise AttioError(f"person:{r.status_code}")
        record_id = ((r.json().get("data") or {}).get("id") or {}).get("record_id")
        if not record_id:
            raise AttioError("person:no_record_id")
        entry = {"data": {"parent_record_id": record_id, "parent_object": "people",
                          "entry_values": {c["stage_attribute"]: c["initial_stage"]}}}
        r = await http.put(f"{API_BASE}/lists/{c['list']}/entries", json=entry, headers=headers)
        if r.status_code >= 300:
            raise AttioError(f"list_entry:{r.status_code}")
        note = {"data": {"parent_object": "people", "parent_record_id": record_id, "title": "Website lead",
                         "format": "plaintext", "content": _note(lead)}}
        r = await http.post(f"{API_BASE}/notes", json=note, headers=headers)
        if r.status_code >= 300:
            raise AttioError(f"note:{r.status_code}")
        return record_id
    except httpx.HTTPError as exc:
        raise AttioError(f"transport:{type(exc).__name__}") from None
    finally:
        if own:
            await http.aclose()


async def hold(db, lead: Dict[str, Any], error: str) -> None:
    """Keep a failed lead only so it can be retried; it expires after OUTBOX_KEEP_DAYS."""
    now = _now()
    await db[OUTBOX].insert_one({"_id": uuid.uuid4().hex, "lead": lead, "attempts": 1, "last_error": error,
                                 "created_at": now.isoformat(), "next_attempt_at": (now + timedelta(minutes=5)).isoformat(),
                                 "expires_at": (now + timedelta(days=OUTBOX_KEEP_DAYS)).isoformat()})


async def flush(db, *, limit: int = 5, client: Optional[httpx.AsyncClient] = None,
                env: Optional[Mapping[str, str]] = None) -> int:
    """Retry due held leads; delete each one that posts, and any that expired or
    ran out of attempts. Returns how many were posted."""
    now = _now().isoformat()
    await db[OUTBOX].delete_many({"$or": [{"expires_at": {"$lte": now}}, {"attempts": {"$gte": MAX_ATTEMPTS}}]})
    if not configured(env):
        return 0
    posted = 0
    for row in await db[OUTBOX].find({"next_attempt_at": {"$lte": now}}).sort("created_at", 1).to_list(limit):
        # Claim the row for this attempt so two flushes never post it twice.
        claimed = await db[OUTBOX].update_one(
            {"_id": row["_id"], "next_attempt_at": row["next_attempt_at"]},
            {"$set": {"next_attempt_at": (_now() + timedelta(minutes=10)).isoformat()}, "$inc": {"attempts": 1}})
        if getattr(claimed, "matched_count", 0) != 1:
            continue
        try:
            await post_lead(row["lead"], client=client, env=env)
        except AttioError as exc:
            delay = timedelta(minutes=5 * (2 ** min(int(row.get("attempts") or 1), 6)))
            await db[OUTBOX].update_one({"_id": row["_id"]}, {"$set": {
                "last_error": str(exc), "next_attempt_at": (_now() + delay).isoformat()}})
            continue
        await db[OUTBOX].delete_one({"_id": row["_id"]})
        posted += 1
    return posted
