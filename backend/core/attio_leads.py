"""Website leads go to Attio, the external CRM (FF-45-R004, founder rows B9/B35).

EquineSync keeps no lead records: a lead is posted to Attio as a person
(matched on email) and given a note with what the visitor wrote. A lead that
names a barn also gets a company, and that company is entered in the leads
list. The note comes before the company and the list, so neither can lose it.
Only a post that failed is held, in ``lead_outbox``, until a retry succeeds,
MAX_ATTEMPTS are used (a little over two days of growing waits), or the row
expires (a TTL index removes it after OUTBOX_KEEP_DAYS even if no retry ever
runs). The API key is read from the environment and never logged. Sentry gets
no request body and no local variables from these routes (core/monitoring.py).

The form proves nothing about who filled it in, so it only adds to a contact
Attio already has: their other email addresses stay, and their name is set only
when they have none. The name the visitor typed is always in the note.

A retry repeats nothing that landed. The steps that finished are kept on the
held row. Attio has no idempotency key, so a note also carries a short
reference, and a retry looks for it among the person's notes before it posts.
The company is created already linked to the person, so a retry whose first
answer was lost finds it through them. A person who already has a company keeps
it: a company is never looked up by its name, which two barns can share. Two
leads from one new person at the same moment can still make two companies.

The list entry is created without a stage, so the list's default status
applies to a new lead (set it to "Lead" in Attio; the pipeline is Lead, Demo,
Pilot, Customer) and an existing company's stage is never reset by a form post.

Configuration (all on the API service):
  ATTIO_API_KEY      workspace access token (vault)
  ATTIO_LEADS_LIST   slug or id of the leads list (pipeline), a list of companies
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
NOTE_PAGE = 50          # the most Attio returns in one page of notes
NOTE_PAGES_MAX = 20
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


def consent_time(now: Optional[datetime] = None) -> str:
    return (now or _now()).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _reference_line(ref: str) -> str:
    return f"Reference: {ref}"


def _note(lead: Dict[str, Any], ref: str) -> str:
    # A lead held before these were kept has none of them: its form showed the first wording.
    lines = ["These details were typed on the website and have not been verified.",
             f"Consent: yes, {lead.get('consent_at') or 'time not recorded'}, "
             f"consent wording {lead.get('consent_version') or '1'}",
             f"Source: website lead form, page {lead.get('source_page') or 'not recorded'}", "",
             f"Name: {lead.get('name')}", f"Role: {lead.get('role') or 'not given'}"]
    for label, key in (("Barn or business", "barn_name"), ("Horses", "horse_count"), ("Phone", "phone")):
        if lead.get(key) not in (None, ""):
            lines.append(f"{label}: {lead[key]}")
    if lead.get("message"):
        lines += ["", lead["message"]]
    lines += ["", _reference_line(ref)]
    return "\n".join(lines)


def _name(full: str) -> Any:
    """Attio's object form needs all three properties, so a one-word name goes as text, which it reads as a
    first name. It reads a comma in text as "last, first", so commas go; nothing left means no name to set."""
    first, _, last = full.partition(" ")
    if not last.strip():
        return " ".join(full.replace(",", " ").split()) or None
    return [{"first_name": first, "last_name": last.strip(), "full_name": full}]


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


def _record_id(body: Dict[str, Any], step: str) -> str:
    data = body.get("data")
    ids = data.get("id") if isinstance(data, dict) else None
    record_id = ids.get("record_id") if isinstance(ids, dict) else None
    if not record_id:
        raise AttioError(f"{step}:no_record_id")
    return record_id


async def _note_is_there(http: httpx.AsyncClient, headers: Dict[str, str], person_id: str, ref: str) -> bool:
    """Whether the note carrying ``ref`` is already on the person. An answer that cannot be read raises:
    not knowing is never taken as "not there"."""
    for page in range(NOTE_PAGES_MAX):
        body = await _call(http, "GET", "note_lookup", f"{API_BASE}/notes", headers=headers,
                           params={"parent_object": "people", "parent_record_id": person_id,
                                   "limit": NOTE_PAGE, "offset": page * NOTE_PAGE})
        notes = body.get("data")
        if not isinstance(notes, list):
            raise AttioError("note_lookup:bad_body")
        if any(_reference_line(ref) in str(n.get("content_plaintext") or "") for n in notes if isinstance(n, dict)):
            return True
        if len(notes) < NOTE_PAGE:
            return False
    raise AttioError("note_lookup:too_many")


async def _person_now(http: httpx.AsyncClient, headers: Dict[str, str], person_id: str) -> Dict[str, Any]:
    """The person's current values, without the ended ones Attio also returns."""
    body = await _call(http, "GET", "person_read", f"{API_BASE}/objects/people/records/{person_id}", headers=headers)
    data = body.get("data")
    values = data.get("values") if isinstance(data, dict) else None
    if not isinstance(values, dict):
        raise AttioError("person_read:bad_body")
    return {key: [v for v in values.get(key) or [] if v.get("active_until") is None] for key in ("name", "company")}


async def post_lead(lead: Dict[str, Any], *, client: Optional[httpx.AsyncClient] = None,
                    env: Optional[Mapping[str, str]] = None, progress: Optional[Dict[str, Any]] = None,
                    retry: bool = False) -> str:
    """Post one lead to Attio. Returns the person record id; raises only AttioError.

    ``progress`` is filled in as steps finish, so after a failure the caller can hold it with the lead and
    pass it back. ``retry`` says an earlier attempt may have posted the note without our knowing."""
    progress = progress if progress is not None else {}
    ref = progress.setdefault("ref", uuid.uuid4().hex[:12])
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
        person_id = progress.get("person_id")
        if not person_id:
            person_id = progress["person_id"] = _record_id(await _call(
                http, "PUT", "person", f"{API_BASE}/objects/people/records",
                # "add": Attio's default, "replace", deletes the person's other addresses.
                params={"matching_attribute": "email_addresses", "multiselect_values": "add"}, headers=headers,
                json={"data": {"values": {"email_addresses": [{"email_address": lead["email"]}]}}}), "person")
        if not progress.get("note_posted"):
            if not (retry and await _note_is_there(http, headers, person_id, ref)):
                await _call(http, "POST", "note", f"{API_BASE}/notes", headers=headers,
                            json={"data": {"parent_object": "people", "parent_record_id": person_id,
                                           "title": "Website lead", "format": "plaintext",
                                           "content": _note(lead, ref)}})
            progress["note_posted"] = True
        company_id, name_error = progress.get("company_id"), None
        if not progress.get("name_settled") or (lead.get("barn_name") and not company_id):
            # Read after the person step, because Attio can link a company itself from the address's domain.
            person = await _person_now(http, headers, person_id)
            name = _name(lead["name"])
            try:
                if name and not any(v.get("full_name") or v.get("first_name") for v in person["name"]):
                    await _call(http, "PATCH", "name", f"{API_BASE}/objects/people/records/{person_id}",
                                headers=headers, json={"data": {"values": {"name": name}}})
                progress["name_settled"] = True
            except AttioError as exc:
                name_error = exc      # tried again later; it does not keep the lead off the list
            company_id = company_id or next(
                (v["target_record_id"] for v in person["company"] if v.get("target_record_id")), None)
        if lead.get("barn_name"):      # the list holds companies: a lead with no barn is a person and a note
            if not company_id:
                company_id = _record_id(await _call(
                    http, "POST", "company", f"{API_BASE}/objects/companies/records", headers=headers,
                    json={"data": {"values": {"name": [{"value": lead["barn_name"]}],
                                              "team": [{"target_object": "people", "target_record_id": person_id}]}}}),
                    "company")
            progress["company_id"] = company_id
            await _call(http, "PUT", "list_entry", f"{API_BASE}/lists/{c['list']}/entries", headers=headers,
                        json={"data": {"parent_record_id": company_id, "parent_object": "companies",
                                       "entry_values": {}}})
        if name_error:
            raise name_error
        return person_id
    except AttioError as exc:
        # A saved record that is gone from Attio is found or made again next time, not asked for until the tries end.
        if str(exc) in ("note:404", "note_lookup:404"):
            progress.pop("person_id", None)
        elif str(exc) == "list_entry:404":
            progress.pop("company_id", None)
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


async def hold(db, lead: Dict[str, Any], error: str, progress: Optional[Dict[str, Any]] = None) -> bool:
    """Keep a failed lead, and which of its steps finished, only so it can be
    retried; it expires after OUTBOX_KEEP_DAYS. Returns False when the outbox
    is full (the lead is lost rather than letting a flood grow the store
    without bound)."""
    await _ensure_index(db)
    if await db[OUTBOX].count_documents({}) >= OUTBOX_CAP:
        logger.warning("lead outbox full; a lead was not held")
        return False
    now = _now()
    await db[OUTBOX].insert_one({"_id": uuid.uuid4().hex, "lead": lead, "attempts": 1, "last_error": error,
                                 "progress": dict(progress or {}),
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
    dropped = await db[OUTBOX].delete_many(
        # A row on its last try counts MAX_ATTEMPTS while that try runs: its time to wait protects it.
        {"$or": [{"expires_at": {"$lte": _now()}},
                 {"attempts": {"$gte": MAX_ATTEMPTS}, "next_attempt_at": {"$lte": _now()}}]})
    if dropped.deleted_count:
        logger.warning("%d held website lead(s) dropped; some of their steps may not have reached Attio",
                       dropped.deleted_count)
    if not configured(env):
        return 0
    posted = 0
    for row in await db[OUTBOX].find({"next_attempt_at": {"$lte": _now()}}).sort("created_at", 1).to_list(limit):
        progress = dict(row.get("progress") or {})
        progress.setdefault("ref", uuid.uuid4().hex[:12])
        # Claim the row for this attempt so two flushes never post it twice. The note's reference is saved
        # before the note is sent, so an attempt that dies half way can still be recognised.
        claimed = await db[OUTBOX].update_one(
            {"_id": row["_id"], "next_attempt_at": row["next_attempt_at"]},
            {"$set": {"next_attempt_at": _now() + timedelta(minutes=10), "progress": progress},
             "$inc": {"attempts": 1}})
        if getattr(claimed, "matched_count", 0) != 1:
            continue
        try:
            await post_lead(row["lead"], client=client, env=env, progress=progress, retry=True)
        except AttioError as exc:
            delay = timedelta(minutes=min(5 * 3 ** int(row.get("attempts") or 1), 24 * 60))
            await db[OUTBOX].update_one({"_id": row["_id"]}, {"$set": {
                "last_error": str(exc), "next_attempt_at": _now() + delay, "progress": progress}})
            continue
        await db[OUTBOX].delete_one({"_id": row["_id"]})
        posted += 1
    return posted
