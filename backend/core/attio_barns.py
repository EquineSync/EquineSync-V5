"""Barn accounts go one way to Attio, the external CRM. Nothing is read back into EquineSync.

Off unless ENABLE_ATTIO_BARN_SYNC is on. While it is on, each pass compares what Attio should hold for every barn
that may be sent with what was last sent, and settles the difference. No billing or admin request waits for Attio.

Who is sent. A barn classified as a customer (core/recurring_revenue.derive_population), or one whose id is in
ATTIO_BARN_INCLUDE. A person's own account is never sent, and neither is a barn with an excluding marker, an
excluding label or a conflict: the list cannot override those.

What is sent is FIELDS below and the barn's name, one line each. The company holds them as text, number and date
fields; no person is created. Addresses, phone numbers, notes, horses, riders, staff and payment ids are not read.

The row in ``attio_barns`` is the outbox and the link: the barn's id, the Attio record's id, what is owed, the tries
and a keyed digest of the last values sent. It holds no name and no email address. ``reached`` is set before the first
write, so a create whose answer was lost still counts as sent.

Taking back. When a barn is gone or may no longer be sent, our fields on its company are cleared and its billing
status reads GONE. When the contact's account is deleted, the contact is cleared, before anything else is sent. Both
stay owed until Attio's own answer shows the fields empty, and both still run with the switch off, as long as a key
is set. The company itself is never deleted or archived, and never taken off a list.

Matching is by the text field ``equinesync_barn_id``. Nothing is sent to two companies with one barn's id: a person
has to merge them. Taking back clears both. When a person moves the id to another company, the next send first empties
our fields on the company the row names, then names the new one, then writes to it. So a send never writes to a known
company before the row names it, and the row does not drop one until Attio shows it empty or answers 404. If the old
company now carries another barn's id, that id is left, our other fields on it are emptied, and that barn is sent
again if it may be. Moving an id starts nothing by itself: all this waits for the barn's next send.

Known limit. Attio merges two companies into a new one with a new id, and the old ids stop working. A merged company
that keeps the barn's id is found by it. One merged after a person took the id off cannot be found, so what it holds
has to be cleared in Attio by hand. One merged into another barn's company can keep this barn's contact until that
barn is next sent or taken back.

One pass runs at a time, under a lease (``attio_barn_pass``).

Configuration (all on the API service):
  ENABLE_ATTIO_BARN_SYNC   true to send; off when unset
  ATTIO_API_KEY            workspace access token (vault), shared with core/attio_leads.py
  ATTIO_CUSTOMERS_LIST     slug or id of the customers list, a list of companies with a ``stage``
  ATTIO_BARN_INCLUDE       barn ids to send although nobody has classified them, separated by commas
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

import httpx
from pymongo.errors import DuplicateKeyError

from core.attio_leads import API_BASE, TIMEOUT_SECONDS, AttioError, _record_id
from core.background_jobs import TRUE_VALUES
from core.billing_access import is_minor_account
from core.billing_workspace import is_personal_row
from core.recurring_revenue import WORKSPACE_POPULATION_FIELDS, derive_population

logger = logging.getLogger(__name__)

ROWS = "attio_barns"
PASS = "attio_barn_pass"
COMPANIES = f"{API_BASE}/objects/companies/records"
LEASE = timedelta(minutes=15)       # longer than one barn's calls can take; renewed before each barn
CALL_GAP_SECONDS = 0.05             # at most 20 calls a second; Attio allows 25 writes
MAX_WAIT = timedelta(hours=1)

BARN_ID, CONTACT, STATUS, GONE = ("equinesync_barn_id", "equinesync_contact_email", "equinesync_billing_status",
                                  "No longer on EquineSync")
# Attio field -> our value. To stop sending one, delete its line (and clear it in Attio by hand).
FIELDS: Tuple[Tuple[str, str], ...] = (
    (BARN_ID, "barn_id"),
    ("equinesync_plan", "plan"),
    (STATUS, "billing_status"),
    ("equinesync_price", "price"),
    ("equinesync_currency", "currency"),
    ("equinesync_billing_cycle", "cycle"),
    ("equinesync_trial_ends", "trial_end"),
    ("equinesync_period_ends", "period_end"),
    ("equinesync_signed_up", "signed_up"),
    ("equinesync_horses_used", "horses_used"),
    ("equinesync_horses_limit", "horses_limit"),
    ("equinesync_people_used", "people_used"),
    ("equinesync_people_limit", "people_limit"),
    (CONTACT, "contact_email"),
    # ("equinesync_contact_name", "contact_name"),   # built (contact_name below); not sent until it is approved
)
_BARN_FIELDS = {**WORKSPACE_POPULATION_FIELDS, "name": 1, "billing_scope": 1, "account_type": 1,
                "subscription_id": 1, "contact_email": 1, "created_at": 1}
_PLAN_FIELDS = {**WORKSPACE_POPULATION_FIELDS, "barn_id": 1, "owner_user_id": 1, "status": 1, "plan_tier_code": 1,
                "amount_cents": 1, "currency": 1, "billing_cycle": 1, "trial_end": 1, "current_period_end": 1,
                "entitlements_snapshot": 1}
_ACCOUNT_FIELDS = {"_id": 0, "id": 1, "deleted_at": 1, "minor_status": 1, "birthdate": 1}
# The list can send a barn nobody has classified. It cannot overrule a label, a marker or a conflict.
_LISTABLE = ("no_evidence", "row_label_only", "classified_unknown")


class _Held(Exception):
    """Attio asked us to wait, or another pass took over. The rest of this pass is left for the next one."""


def config(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    e = env if env is not None else os.environ
    return {"on": (e.get("ENABLE_ATTIO_BARN_SYNC") or "").strip().lower() in TRUE_VALUES,
            "key": (e.get("ATTIO_API_KEY") or "").strip(), "list": (e.get("ATTIO_CUSTOMERS_LIST") or "").strip(),
            "include": {i.strip() for i in (e.get("ATTIO_BARN_INCLUDE") or "").split(",") if i.strip()}}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _day(value: Any) -> Optional[str]:
    """The UTC date of a stored time (ISO text, a Stripe second count or a datetime), or None."""
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = datetime.fromtimestamp(value, tz=timezone.utc)
        elif not isinstance(value, datetime):
            value = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return _utc(value).astimezone(timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


# ---- who may be sent ---------------------------------------------------------------------------------------------

async def _standing(db, barn: Dict[str, Any], include: Set[str]) -> Tuple[str, Optional[Dict[str, Any]]]:
    """``("send", subscription)``, or why not. "unread" means not knowing: nothing is sent and nothing is cleared."""
    if is_personal_row(barn):
        return "personal", None
    sub, unread = None, False
    if barn.get("subscription_id"):
        sub = await db.subscriptions.find_one({"id": barn["subscription_id"]}, _PLAN_FIELDS)
        if not sub or sub.get("barn_id") != barn["id"]:
            sub, unread = None, True
    found = derive_population(sub or {}, barn)
    if found["state"] == "excluded":
        return "excluded", None
    if found["basis"] == "conflict":
        return "conflict", None
    if unread:
        return "unread", None
    if found["state"] == "included" or (barn["id"] in include and found["basis"] in _LISTABLE):
        return "send", sub
    return "unclassified", None


async def _account_gone(db, user_id: str) -> bool:
    """Whether that account was deleted. One that is not there at all counts as deleted."""
    user = await db.users.find_one({"id": user_id}, {"_id": 0, "deleted_at": 1})
    return user is None or bool(user.get("deleted_at"))


async def _contact(db, barn: Dict[str, Any]) -> Tuple[Optional[str], Optional[str], bool]:
    """The barn's contact address, the account it belongs to, and whether an address was held back.

    Only a live adult account's address is sent. Deleting an account takes the address off the account but not off
    the barn, so a deleted person's address then matches nobody, exactly as a shared one (info@...) does. The two
    cannot be told apart, so both are held back."""
    email = str(barn.get("contact_email") or "").strip()
    if not email:
        return None, None, False
    user = await db.users.find_one({"email": email.lower()}, _ACCOUNT_FIELDS)
    if not user or user.get("deleted_at") or is_minor_account(user):
        return None, None, True
    return email, user["id"], False


async def _contact_owed_back(db, row: Dict[str, Any]) -> bool:
    """Whether Attio may hold the address of an account that is now gone."""
    if not row.get("has_contact"):
        return False
    for user_id in row.get("contact_user_ids") or []:
        if await _account_gone(db, user_id):
            return True
    return False


async def contact_name(db, barn: Dict[str, Any], sub: Optional[Dict[str, Any]]) -> Optional[str]:
    """The plan owner's name, only when that person owns this barn. Not in FIELDS, so nothing reads it yet."""
    owner = await db.users.find_one({"id": (sub or {}).get("owner_user_id") or "", "barn_id": barn["id"],
                                     "role": "barn_owner", "deleted_at": {"$in": [None, ""]}},
                                    {**_ACCOUNT_FIELDS, "full_name": 1})
    return None if not owner or is_minor_account(owner) else owner.get("full_name") or None


# ---- what is sent ------------------------------------------------------------------------------------------------

async def _counts(db, barn_id: str, sub: Optional[Dict[str, Any]], stats: Dict[str, Any]) -> Dict[str, Any]:
    """Horses and people in use, counted as the barn's Billing page counts them. One that cannot be read is left
    out, so Attio keeps the last number rather than being told zero."""
    from routes.subscriptions import BILLABLE_OWNER_MANAGER_ROLES, BILLABLE_STAFF_ROLES
    people = {"barn_id": barn_id, "role_status": {"$ne": "rejected"}, "$or": [
        {"billing_seat_type": {"$in": ["staff", "owner_manager"]}},
        {"billing_seat_type": {"$in": [None, ""]}, "role": {"$in": [*BILLABLE_STAFF_ROLES,
                                                                    *BILLABLE_OWNER_MANAGER_ROLES]}}]}
    out: Dict[str, Any] = {}
    for key, rows, query in (("horses_used", db.horses, {"barn_id": barn_id}), ("people_used", db.users, people)):
        try:
            out[key] = await rows.count_documents(query)
        except Exception:  # noqa: BLE001 - a number that could not be read is never sent as zero
            stats["counts_unread"] += 1
    limits = (sub or {}).get("entitlements_snapshot") or {}
    for key, name in (("horses_limit", "horses"), ("people_limit", "users")):
        limit = limits.get(name)
        out[key] = limit if isinstance(limit, int) and not isinstance(limit, bool) else None
    return out


async def _values(db, barn: Dict[str, Any], sub: Optional[Dict[str, Any]], email: Optional[str],
                  stats: Dict[str, Any]) -> Dict[str, List[Any]]:
    cents = (sub or {}).get("amount_cents")
    ours = {"barn_id": barn["id"], "plan": (sub or {}).get("plan_tier_code"),
            "billing_status": (sub or {}).get("status") or "No plan",
            "price": cents / 100 if isinstance(cents, int) and not isinstance(cents, bool) else None,
            "currency": str((sub or {}).get("currency") or "").upper() or None,
            "cycle": (sub or {}).get("billing_cycle"), "trial_end": _day((sub or {}).get("trial_end")),
            "period_end": _day((sub or {}).get("current_period_end")), "signed_up": _day(barn.get("created_at")),
            "contact_email": email, **await _counts(db, barn["id"], sub, stats)}
    values = {slug: [] if ours[key] is None else [ours[key]] for slug, key in FIELDS if key in ours}
    if str(barn.get("name") or "").strip():
        values["name"] = [barn["name"].strip()]
    return values


def _digest(values: Dict[str, List[Any]], key: str) -> str:
    """Keyed, so the row cannot be used to check a guessed name or address. A new key sends every barn once more."""
    return hmac.new(key.encode(), json.dumps(values, sort_keys=True).encode(), hashlib.sha256).hexdigest()


# ---- Attio -------------------------------------------------------------------------------------------------------

def _wait_until(header: Optional[str]) -> datetime:
    """Attio's Retry-After is a date; a count of seconds is read too. Never later than MAX_WAIT from now."""
    now = _now()
    try:
        until = now + timedelta(seconds=int(header)) if str(header).isdigit() else _utc(parsedate_to_datetime(header))
    except (TypeError, ValueError, OverflowError):
        until = now + timedelta(minutes=1)
    return min(max(until, now + timedelta(seconds=1)), now + MAX_WAIT)


class _Attio:
    def __init__(self, http: httpx.AsyncClient, key: str, customers: str) -> None:
        self.http, self.customers, self.last, self.wait_until = http, customers, 0.0, None
        self.headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    async def call(self, method: str, step: str, url: str, **kwargs) -> Dict[str, Any]:
        await asyncio.sleep(max(0.0, self.last + CALL_GAP_SECONDS - time.monotonic()))
        self.last = time.monotonic()
        try:
            r = await self.http.request(method, url, headers=self.headers, **kwargs)
        except httpx.HTTPError as exc:
            raise AttioError(f"{step}:transport:{type(exc).__name__}") from None
        if r.status_code == 429:
            self.wait_until = _wait_until(r.headers.get("retry-after"))
            raise _Held("rate_limit")
        if r.status_code >= 300:
            raise AttioError(f"{step}:{r.status_code}")
        try:
            body = r.json()
        except ValueError:
            raise AttioError(f"{step}:bad_body") from None
        if not isinstance(body, dict):
            raise AttioError(f"{step}:bad_body")
        return body

    async def with_barn_id(self, barn_id: str) -> List[str]:
        body = await self.call("POST", "company_lookup", f"{COMPANIES}/query",
                               json={"filter": {BARN_ID: barn_id}, "limit": 20})
        if not isinstance(body.get("data"), list):
            raise AttioError("company_lookup:bad_body")
        return [_record_id({"data": item}, "company_lookup") for item in body["data"]]

    async def barn_id_on(self, record_id: str) -> Optional[str]:
        """The barn id the company carries now, or None. A person may have typed another barn's."""
        try:
            body = await self.call("GET", "company_read", f"{COMPANIES}/{record_id}")
        except AttioError as exc:
            if str(exc) != "company_read:404":
                raise
            return None
        data = body.get("data")
        values = data.get("values") if isinstance(data, dict) else None
        if not isinstance(values, dict) or not isinstance(values.get(BARN_ID), list):
            raise AttioError("company_read:bad_body")
        return next((v.get("value") for v in values[BARN_ID] if v.get("active_until") is None), None)

    async def write(self, record_id: str, values: Dict[str, List[Any]]) -> None:
        """PUT, because PATCH only adds. Attio does not say how one value is cleared, so its answer is checked: a
        field we emptied must come back empty, or the write did not do its job."""
        body = await self.call("PUT", "company_write", f"{COMPANIES}/{record_id}", json={"data": {"values": values}})
        data = body.get("data")
        now = data.get("values") if isinstance(data, dict) else None
        if not isinstance(now, dict):
            raise AttioError("company_write:bad_body")
        for slug in (slug for slug, sent in values.items() if not sent):
            if not isinstance(now.get(slug), list) or any(v.get("active_until") is None for v in now[slug]):
                raise AttioError("company_write:not_cleared")

    async def write_unless_deleted(self, record_id: str, values: Dict[str, List[Any]]) -> bool:
        """False when Attio no longer has a company with this id."""
        try:
            await self.write(record_id, values)
        except AttioError as exc:
            if str(exc) != "company_write:404":
                raise
            return False
        return True

    async def on_list(self, record_id: str, stage: str, stats: Dict[str, Any]) -> None:
        """Put the company on the customers list once. An entry that is there is left as the team set it."""
        body = await self.call("GET", "list_lookup", f"{COMPANIES}/{record_id}/entries", params={"limit": 1000})
        if not isinstance(body.get("data"), list):
            raise AttioError("list_lookup:bad_body")
        if any(self.customers in (e.get("list_id"), e.get("list_api_slug")) for e in body["data"]):
            return
        url, entry = f"{API_BASE}/lists/{self.customers}/entries", {"parent_record_id": record_id,
                                                                    "parent_object": "companies"}
        try:
            await self.call("POST", "list_add", url, json={"data": {**entry, "entry_values": {"stage": [stage]}}})
        except AttioError as exc:
            if str(exc) != "list_add:400":
                raise
            await self.call("POST", "list_add", url, json={"data": {**entry, "entry_values": {}}})
            stats["stage_refused"] += 1


# ---- one pass ----------------------------------------------------------------------------------------------------

async def _take_pass(db) -> Optional[str]:
    """This pass's holder id, or None when another pass runs or Attio asked us to wait."""
    holder, now = uuid.uuid4().hex, _now()
    try:
        taken = await db[PASS].update_one({"_id": "pass", "until": {"$lte": now}},
                                          {"$set": {"holder": holder, "until": now + LEASE}}, upsert=True)
    except DuplicateKeyError:
        return None
    return holder if taken.matched_count or taken.upserted_id else None


async def _renew(db, holder: str) -> None:
    kept = await db[PASS].update_one({"_id": "pass", "holder": holder}, {"$set": {"until": _now() + LEASE}})
    if kept.matched_count != 1:
        raise _Held("lease_lost")


async def _work(db, barn_id: str, barn: Optional[Dict[str, Any]], c: Dict[str, Any],
                stats: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What is owed for this barn now: None, or the values to write and what the row says once Attio has them."""
    row = await db[ROWS].find_one({"_id": barn_id}) or {}
    why, sub = await _standing(db, barn, c["include"]) if barn else ("gone", None)
    if why != "send":
        if barn:
            stats["skipped"][why] += 1
        if barn_id in c["include"]:
            stats["include_problems"] += 1
        if why != "unread":
            if not row.get("reached"):
                if row:
                    await db[ROWS].delete_one({"_id": barn_id})      # queued and never sent: nothing to take back
                return None
            if row.get("state") == "cleared":
                return None
            return {"do": "clear", "row": row, "state": "cleared",
                    "values": {slug: [GONE] if slug == STATUS else [] for slug, _ in FIELDS}}
    email, user_id, held_back = await _contact(db, barn)
    stats["contacts_held_back"] += held_back
    # Its own step, before any send: a send can be refused (two companies, a plan that cannot be read, the switch
    # off) or be waiting for its next try, and none of that may keep a person's address in Attio.
    if row.get("has_contact") and (not email or await _contact_owed_back(db, row)):
        return {"do": "contact", "row": row, "state": row.get("state"), "values": {CONTACT: []}}
    if why == "unread" or not c["on"]:
        return None
    if not row.get("reached") and not str(barn.get("name") or "").strip():
        stats["skipped"]["no_name"] += 1
        return None
    values = await _values(db, barn, sub, email, stats)
    if row.get("state") == "sent" and row.get("listed") and row.get("digest") == _digest(values, c["key"]):
        return None
    return {"do": "send", "row": row, "state": "sent", "values": values, "digest": _digest(values, c["key"]),
            "email": email, "user_id": user_id,
            "stage": "In trial" if (sub or {}).get("status") == "trialing" else "Onboarding"}


async def _name_company(db, barn_id: str, record_id: Optional[str]) -> None:
    """The row names this company from now on. It is not known to be on the customers list until that is checked."""
    await db[ROWS].update_one({"_id": barn_id}, {"$set": {"company_id": record_id, "listed": False}})


async def _other_barn(db, attio: _Attio, barn_id: str, record_id: str) -> Optional[str]:
    """The other barn whose id this company carries now, or None. An id that is no barn's is a slip, not another barn."""
    carried = await attio.barn_id_on(record_id)
    if not carried or carried == barn_id or not await db.barns.find_one({"id": carried}, {"_id": 1}):
        return None
    return carried


async def _take_back(db, attio: _Attio, barn_id: str, record_id: str, values: Dict[str, List[Any]],
                     found: List[str]) -> None:
    """Empty our fields on one company. ``found`` holds the companies that carry this barn's id."""
    others = {slug: [] for slug in values if slug != BARN_ID}
    if record_id in found:
        if BARN_ID in values:             # the id goes last: without it, a company the row does not name is lost
            await attio.write_unless_deleted(record_id, others)
    else:
        other = await _other_barn(db, attio, barn_id, record_id)
        if other:                         # leave that barn's id, and send that barn again
            await db[ROWS].update_one({"_id": other}, {"$set": {"digest": None}})
            values = others
    await attio.write_unless_deleted(record_id, values)


async def _settle(db, attio: _Attio, barn_id: str, work: Dict[str, Any], stats: Dict[str, Any]) -> None:
    """Write one barn's work to Attio and then to its row. Raises AttioError with the work still owed."""
    saved, values = work["row"].get("company_id"), work["values"]
    found = await attio.with_barn_id(barn_id)
    targets = list(dict.fromkeys([*found, *([saved] if saved else [])]))
    if work["do"] == "send":
        if len(found) > 1:
            raise AttioError("company_lookup:duplicate")
        record_id, listed = found[0] if found else saved, bool(work["row"].get("listed"))
        if saved and not found and await _other_barn(db, attio, barn_id, saved):
            record_id = None              # ours no longer: this barn gets a company of its own
        if record_id != saved:
            if saved:                     # emptied first: the row can name only one company
                await _take_back(db, attio, barn_id, saved, {slug: [] for slug, _ in FIELDS}, found)
            await _name_company(db, barn_id, record_id)
            listed = False
        if not record_id or not await attio.write_unless_deleted(record_id, values):
            record_id = _record_id(await attio.call("POST", "company_create", COMPANIES,
                                                    json={"data": {"values": {k: v for k, v in values.items() if v}}}),
                                   "company_create")
            await _name_company(db, barn_id, record_id)
            listed = False
        if not listed:
            await attio.on_list(record_id, work["stage"], stats)
        done = {"listed": True, "digest": work["digest"], "has_contact": bool(work["email"]),
                "contact_user_ids": [work["user_id"]] if work["email"] else []}
    else:
        for record_id in targets:         # every company that may hold our fields, duplicates included
            await _take_back(db, attio, barn_id, record_id, values, found)
        done = {"digest": None, "has_contact": False, "contact_user_ids": []}
    await db[ROWS].update_one({"_id": barn_id}, {"$set": {**done, "state": work["state"], "owed": None, "attempts": 0,
                                                          "last_error": None, "settled_at": _now()},
                                                 "$unset": {"next_attempt_at": ""}})
    stats[{"send": "sent", "clear": "cleared", "contact": "contacts_cleared"}[work["do"]]] += 1


async def _one(db, attio: _Attio, barn_id: str, barn: Optional[Dict[str, Any]], c: Dict[str, Any],
               stats: Dict[str, Any]) -> None:
    work = await _work(db, barn_id, barn, c, stats)
    if not work:
        return
    row, now = work["row"], _now()
    # A send that failed waits longer each time. Taking something back never waits: it is tried on every pass.
    if work["do"] == row.get("owed") == "send" and row.get("next_attempt_at") and _utc(row["next_attempt_at"]) > now:
        stats["waiting"] += 1
        return
    tries = int(row.get("attempts") or 0) + 1 if row.get("owed") == work["do"] else 1
    await db[ROWS].update_one({"_id": barn_id}, {"$set": {
        "owed": work["do"], "reached": True, "attempts": tries,
        # From here until Attio confirms, nobody knows what it holds: neither "cleared" nor the last digest is true.
        "digest": None, **({"state": "sent"} if work["do"] == "send" else {}),
        "next_attempt_at": now + timedelta(minutes=min(5 * 3 ** min(tries, 6), 24 * 60)),
        # Before the send: if its answer is lost, Attio may hold this contact, or still the one before it.
        **({"has_contact": True} if work.get("email") else {})},
        **({"$addToSet": {"contact_user_ids": work["user_id"]}} if work.get("email") else {})}, upsert=True)
    try:
        await _settle(db, attio, barn_id, work, stats)
    except AttioError as exc:
        stats["failed"] += 1
        stats["duplicates"] += str(exc) == "company_lookup:duplicate"
        await db[ROWS].update_one({"_id": barn_id}, {"$set": {"last_error": str(exc)}})
    except _Held:
        await db[ROWS].update_one({"_id": barn_id}, {"$set": {"attempts": tries - 1, "next_attempt_at": now}})
        raise


async def run_pass(db, *, started_by: str, env: Optional[Mapping[str, str]] = None,
                   client: Optional[httpx.AsyncClient] = None) -> Dict[str, Any]:
    """One pass over every barn. Returns counts only: no barn, name or address."""
    c = config(env)
    stats: Dict[str, Any] = {"started_by": started_by, "switch": "on" if c["on"] else "off", "outcome": "done",
                             "sent": 0, "cleared": 0, "contacts_cleared": 0, "failed": 0, "duplicates": 0,
                             "waiting": 0, "stage_refused": 0, "counts_unread": 0, "contacts_held_back": 0,
                             "include_problems": 0, "skipped": dict.fromkeys(
                                 ("unclassified", "excluded", "conflict", "personal", "unread", "no_name"), 0)}
    if not c["key"] or (c["on"] and not c["list"]):
        return {**stats, "outcome": "not_configured", "failed": int(c["on"])}
    if not c["on"] and not await db[ROWS].find_one({"reached": True}, {"_id": 1}):
        return {**stats, "outcome": "nothing_to_do"}
    holder = await _take_pass(db)
    if not holder:
        return {**stats, "outcome": "held"}
    attio, until = None, _now()
    http = client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS)
    try:
        attio = _Attio(http, c["key"], c["list"])
        sent_before = {row["_id"] async for row in db[ROWS].find({}, {"_id": 1})}
        barns = [b["id"] async for b in db.barns.find({}, {"_id": 0, "id": 1}) if b.get("id")]
        stats["include_problems"] += len(c["include"] - set(barns) - sent_before)      # matches no barn
        for barn_id in dict.fromkeys([*sent_before, *(barns if c["on"] else [])]):
            await _renew(db, holder)
            try:
                barn = await db.barns.find_one({"id": barn_id}, _BARN_FIELDS)
                await _one(db, attio, barn_id, barn, c, stats)
            except _Held:
                raise
            except Exception as exc:  # noqa: BLE001 - one barn's trouble never stops the others, or shows its data
                stats["failed"] += 1
                logger.error("attio barn pass: one barn failed (%s)", type(exc).__name__)
    except _Held as exc:
        stats["outcome"] = str(exc)
        until = attio.wait_until or until
    finally:
        # Given back at once, or held until the time Attio named.
        await db[PASS].update_one({"_id": "pass", "holder": holder}, {"$set": {"until": until}})
        if client is None:
            await http.aclose()
    return stats
