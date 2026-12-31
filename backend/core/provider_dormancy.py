"""Provider dormancy, part A of FF-46-R009, behind ``PROVIDER_FEATURES=dormancy``.

Founder decision 27 Oct 2026 (B17, "Approve, 365-day dormancy"; the Providers
draft PROVIDERS_SUCCESSION_DORMANCY_RULE_DRAFT_2026-10-27.md, section A):

* **When.** A current provider account with no sign-in and no recorded
  provider activity for 365 days. Activity is read from the records that
  already exist: a refresh token issued (every sign-in and every session
  refresh), a visit, a visit note, an invoice or a message they sent. An
  account younger than 365 days is never dormant.
* **What happens automatically** (``run_pass``, a daily platform job):
  - the directory listing is withdrawn (``provider_directory.withdraw``, every
    version kept, reason ``provider_dormant``);
  - open service openings the account created close to new interest (reason
    ``provider_dormant``). Provider roles cannot create openings today, so this
    reaches only openings made before a role change;
  - each adult owner (account current) of a horse that carries the provider's
    own grant (their FD-27 provider ledger grant, or an assignment row naming
    them whose catalogue entry, if any, is linked to them) is told, once per
    dormancy, and offered a one-step revoke. For a minor owner, their verified
    guardians are told and decide instead (founder, 29 Oct 2026, as B7-5): a
    minor and its guardians are those core/minor_communication resolves, through
    an active guardian link, never an account link. Anyone else is refused. Unaccepted offers expire under
    their own deadlines; nothing here touches them.
* **What does not happen.** No grant is revoked by the pass: a grant stays until
  the owner acts or the account ends. Records stay readable to the owner and the
  barn; invoices stay collectible under Finance's rules.
* **The owner's revoke** (``revoke_for_owner``) ends, on the horses the owner
  owns now (or, for a guardian, the horses their minor owns now), the dormant provider's own ledger grants (``horse_ledger_grants.revoke``,
  non-retroactive, as ``may_revoke`` allows) and the assignment rows naming
  them as the provider. Practice-level rows (``provider_id``,
  ``provider_user_ids``) are left to section D (G8), as the succession pass does.
* **Coming back.** The next activity ends dormancy at once for owners (their
  view and revoke read it live) and on the record at the following pass; the
  provider is told their listing was withdrawn. Re-listing goes through
  directory review again (a withdrawn listing returns only when submitted).

Not here: account-end effects (section B).
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import audit
from core import horse_ledger_grants as hlg
from core import provider_features
from core.account_memberships import (PRINCIPAL_STATUS_PROJECTION, principal_is_current,
                                      without_terminated_principals)
from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
from core.minor_communication import resolve_minor_recipients
from core.provider_access import PROVIDER_ROLES, is_provider_user

logger = logging.getLogger(__name__)

FEATURE = "dormancy"
COLLECTION = "provider_dormancy"
DORMANT_DAYS = 365
DORMANT = "dormant"
ENDED = "ended"
REASON = "provider_dormant"
OWNER_REVOKE_REASON = "owner_revoked_dormant_provider"
GUARDIAN_REVOKE_REASON = "guardian_revoked_dormant_provider"
SYSTEM_ACTOR = {"id": None, "full_name": "EquineSync", "role": "system"}   # as core/account_lifecycle.py
# (collection, the field naming the provider) for each kind of activity; each row carries created_at.
ACTIVITY = (("refresh_tokens", "user_id"), ("provider_visits", "provider_user_id"),
            ("provider_visit_notes", "provider_user_id"), ("provider_invoices", "provider_user_id"),
            ("messages", "from_user_id"))
_PROVIDER = {**PRINCIPAL_STATUS_PROJECTION, "role": 1, "full_name": 1, "email": 1, "barn_id": 1, "created_at": 1,
             "last_login_at": 1}


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index("id", unique=True, name="provider_dormancy_id")
    # One open dormancy per provider; an ended one clears its key.
    await db[COLLECTION].create_index("dormant_key", unique=True, name="provider_dormancy_one_open",
                                      partialFilterExpression={"dormant_key": {"$type": "string"}})
    await db[COLLECTION].create_index([("status", 1), ("entered_at", 1)], name="provider_dormancy_by_status")
    await db[COLLECTION].create_index([("provider_user_id", 1), ("status", 1)], name="provider_dormancy_by_provider")
    for collection, field in ACTIVITY[2:]:   # refresh_tokens and provider_visits are indexed by their owners
        await db[collection].create_index([(field, 1), ("created_at", -1)],
                                          name=f"provider_dormancy_{collection}_by_{field}")


async def active_since(db, user: Dict[str, Any], since: datetime) -> bool:
    """Whether the account was created, or did anything that counts, at or after ``since``."""
    created = _parse(user.get("created_at"))
    if created is None or created >= since:   # an account with no creation time is never called dormant
        return True
    last_login = _parse(user.get("last_login_at"))
    if last_login and last_login >= since:
        return True
    # Rows store created_at as ISO text or as a date; match either.
    when = {"$or": [{"created_at": {"$gte": since.isoformat()}}, {"created_at": {"$gte": since}}]}
    for collection, field in ACTIVITY:
        if await db[collection].find_one({field: user["id"], **when}, {"_id": 1}):
            return True
    return False


async def _owned_horses(db, horse_ids: List[str]) -> List[Dict[str, Any]]:
    if not horse_ids:
        return []
    return await db.horses.find({"id": {"$in": sorted(set(horse_ids))}}, {"_id": 0}).to_list(2000)


def _owner_ids(horse: Dict[str, Any]) -> List[str]:
    ids = [horse.get(f) for f in OWNER_FIELDS] + [i for f in OWNER_LIST_FIELDS for i in (horse.get(f) or [])]
    return sorted({i for i in ids if isinstance(i, str) and i})


async def _own_grants(db, provider: Dict[str, Any], now: datetime,
                      horse_ids: Optional[List[str]] = None) -> Dict[str, List[Dict[str, Any]]]:
    """The provider's own live grants by horse: FD-27 provider ledger grants and assignment rows naming them."""
    only = {"horse_id": {"$in": horse_ids}} if horse_ids is not None else {}
    ledger = await db[hlg.COLLECTION].find(
        {"grant_type": hlg.GRANT_TYPE, "grantee_user_id": provider["id"], "category": hlg.CATEGORY_PROVIDER,
         "status": hlg.STATUS_ACTIVE, **only}, {"_id": 0}).to_list(2000)
    rows = await db.horse_provider_assignments.find(
        {"provider_user_id": provider["id"], "status": "active", **only}, {"_id": 0}).to_list(2000)
    # A row also naming a catalogue entry (provider_id) is theirs only when that entry is linked to them alone
    # (every link provider_access.provider_service_provider_ids reads); one that someone else, or a practice,
    # also reaches is section D's (G8) and is left as it is.
    catalogue = sorted({r.get("provider_id") for r in rows if r.get("provider_id")})
    entries = await db.service_providers.find({"id": {"$in": catalogue}}, {"_id": 0}).to_list(2000) \
        if catalogue else []
    own_entries = {e["id"] for e in entries if _linked_only_to(e, provider)}
    rows = [r for r in rows if not r.get("provider_id") or r["provider_id"] in own_entries]
    out: Dict[str, List[Dict[str, Any]]] = {}
    for g in ledger:
        if g.get("horse_id") and hlg.effective_status(g, now) == hlg.STATUS_ACTIVE:
            out.setdefault(g["horse_id"], []).append({"kind": "ledger", "row": g})
    for r in rows:
        if r.get("horse_id"):
            out.setdefault(r["horse_id"], []).append({"kind": "assignment", "row": r})
    return out


def _linked_only_to(entry: Dict[str, Any], provider: Dict[str, Any]) -> bool:
    ids = [entry.get(f) for f in ("provider_user_id", "user_id", "linked_user_id") if entry.get(f)]
    email = (entry.get("email") or "").strip().lower()
    mine = (provider.get("email") or "").strip().lower()
    if any(i != provider["id"] for i in ids) or (email and email != mine):
        return False
    return bool(ids) or bool(email)


# An owner record's own people. Its account_user_id counts only on an adult's record, as Care's
# speaks_for_horse reads it: on a minor's record a payer or account link is never the owner (B7-5), and only
# the minor's verified guardians decide (lead, 29 Oct 2026, matching Care).
OWNER_RECORD_PEOPLE = ("user_id", "owner_user_id", "linked_user_id")


def _record_own(rec: Dict[str, Any]) -> set:
    return {v for v in [rec.get(f) for f in OWNER_RECORD_PEOPLE] + list(rec.get("user_ids") or [])
            if isinstance(v, str) and v}


async def _owner_people(db, horse: Dict[str, Any]) -> List[str]:
    """The user ids who own the horse. A horse's owner fields hold user ids or ids of owner records
    (``owners``, wherever the record was written: a horse that moved keeps its records in the barn they
    were made in, as Care's _minor_owners in core/care_item_instructions.py reads them); a record stands
    for its own people, and an adult's record also for its account holder."""
    named = _owner_ids(horse)
    if not named:
        return []
    records = await db.owners.find({"id": {"$in": named}},
                                   {"_id": 0, "id": 1, "user_ids": 1, "account_user_id": 1,
                                    **{f: 1 for f in OWNER_RECORD_PEOPLE}}).to_list(50)
    people = set(named) - {r.get("id") for r in records}
    own_of = {r.get("id"): _record_own(r) for r in records}
    accounts = {r.get("account_user_id") for r in records if isinstance(r.get("account_user_id"), str)} - {""}
    everyone = sorted(set().union(accounts, *own_of.values())) if own_of else []
    minors = {m.get("user_id") for m in await resolve_minor_recipients(
        db, barn_id=horse.get("barn_id") or "", user_ids=everyone)} if everyone else set()
    stopped = minors
    from core import hlc_features
    if hlc_features.known_minors_only():     # an account holder as Care reads them
        from core.leasee_grants import known_minor
        stopped = {i for i in accounts if await known_minor(db, i, horse.get("barn_id") or "")}
    for rec in records:
        own = own_of[rec.get("id")]
        people.update(own)
        account = rec.get("account_user_id")
        # An adult's record, held by an adult account (Care's rule). A minor account holder has no say, and
        # neither do their guardians: Care's speaks_for_horse and _require_owner_side refuse both.
        if not (own & minors) and isinstance(account, str) and account and account not in stopped:
            people.add(account)
    # Only accounts decide: an id that names neither an owner record nor a user is nobody's to be told.
    return sorted(await db.users.distinct("id", {"id": {"$in": sorted(people)}})) if people else []


async def _deciders(db, horse: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """Who decides for this horse, each mapped to whom they act for: a current adult owner for themselves
    (None); for a minor owner, each of the minor's verified guardians (the minor's id). A minor and its
    guardians are those the message path's resolver lists with no scope asked (core/minor_communication): a
    current account, not withheld by an open protected report; never an account or paying link (founder,
    29 Oct 2026, as B7-5), whose own link to the minor still stands (lead, 1 Nov 2026). Owners named
    through an owner record are that record's own people and, on an adult's record, its adult account
    holder (``_owner_people``)."""
    ids = await without_terminated_principals(db, await _owner_people(db, horse))
    from core.minor_communication import guardians_judged_by_the_caller
    with guardians_judged_by_the_caller():   # each guardian is judged below, with no scope
        minors = await resolve_minor_recipients(db, barn_id=horse.get("barn_id") or "", user_ids=ids) if ids else []
    young = {m.get("user_id"): m for m in minors}
    alone = [i for i in ids if i not in young]
    from core import hlc_features
    if hlc_features.known_minors_only():     # as the owner side reads it: one parent gets one answer
        from core.care_item_instructions import _wards_who_count
        from core.leasee_grants import known_minor
        barn_id = horse.get("barn_id") or ""
        alone = [i for i in ids if not await known_minor(db, i, barn_id)]
        young = {m.get("user_id"): m for m in await _wards_who_count(db, minors, barn_id)}
    out: Dict[str, Optional[str]] = {i: None for i in alone}
    # The list asked no scope of the guardians' links (the block above); a decider's link must also stand (not
    # suspended, disputed, expired, restricted or unscoped: lead, 1 Nov 2026), checked as Care's owner side checks it.
    from core.care_item_instructions import guardian_stands_for_minor  # read when used: harnesses stub core modules
    for minor_id, item in sorted(young.items()):
        for guardian_id in item.get("guardian_user_ids") or []:
            if guardian_id not in out and await guardian_stands_for_minor(db, guardian_id, item):
                out[guardian_id] = minor_id   # an adult co-owner acts for themselves first
    return out


# Who decides for a horse (adult owners, a minor owner's verified guardians); also read by
# core/provider_service_closure.py.
deciders = _deciders


async def _notify(db, user_id: str, row: Dict[str, Any], title: str, summary: str, *, event: str, link: str,
                  horse_ids: List[str], label: str = "Review") -> None:
    now = _now().isoformat()
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    await in_app_notices.insert_one(db, {
        "id": str(uuid.uuid4()), "user_id": user_id, "event_id": row["id"], "event_type": event,
        "category": "providers", "title": title, "summary": summary, "link": link, "link_label": label,
        "task_id": None, "subject_horse_ids": horse_ids, "occurred_at": now, "read_at": None, "created_at": now})


# --- the daily pass -----------------------------------------------------------------------------------

async def run_pass(db, now: Optional[datetime] = None) -> Dict[str, int]:
    """End dormancy for anyone active again, then mark every provider quiet for 365 days dormant."""
    current = now or _now()
    counts = {"entered": 0, "ended": 0, "owners_told": 0, "error": 0}
    await ensure_indexes(db)
    open_rows = await db[COLLECTION].find({"status": DORMANT}, {"_id": 0}).to_list(5000)
    for row in open_rows:
        try:
            if await _maybe_end(db, row, current):
                counts["ended"] += 1
            elif not row.get("effects_done"):   # an interrupted entry: finish its effects (each is idempotent)
                counts["owners_told"] += await _apply_effects(db, row, current)
        except Exception:   # one provider's failure is recorded and the pass carries on (retried next pass)
            logger.exception("Provider dormancy row %s failed", row.get("id"))
            counts["error"] += 1
    dormant = {r["provider_user_id"] for r in open_rows}
    cutoff = current - timedelta(days=DORMANT_DAYS)
    providers = await db.users.find({"role": {"$in": sorted(PROVIDER_ROLES)}}, _PROVIDER).to_list(20000)
    for provider in providers:
        if provider.get("id") in dormant or not principal_is_current(provider):
            continue
        try:
            if await active_since(db, provider, cutoff):
                continue
            row = await _enter(db, provider, current)
            if row:
                counts["entered"] += 1
                counts["owners_told"] += await _apply_effects(db, row, current)
        except Exception:
            logger.exception("Provider dormancy check for %s failed", provider.get("id"))
            counts["error"] += 1
    return counts


async def _enter(db, provider: Dict[str, Any], now: datetime) -> Optional[Dict[str, Any]]:
    row = {"id": f"pdo_{uuid.uuid4().hex[:24]}", "provider_user_id": provider["id"],
           "provider_name": provider.get("full_name"), "status": DORMANT, "dormant_key": provider["id"],
           "entered_at": now.isoformat(), "inactive_since": (now - timedelta(days=DORMANT_DAYS)).isoformat(),
           "listing_withdrawn": False, "closed_opening_ids": [], "notified_owner_ids": [], "horse_ids": [],
           "effects_done": False, "ended_at": None, "end_reason": None}
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:   # an overlapping pass entered it first
        return None
    await audit.record(action="provider_dormancy.entered", user=SYSTEM_ACTOR, resource_type="provider_dormancy",
                       resource_id=row["id"], metadata={"provider_user_id": provider["id"], "days": DORMANT_DAYS})
    return row


async def _apply_effects(db, row: Dict[str, Any], now: datetime) -> int:
    """Withdraw the listing, close openings, tell owners. Safe to repeat: each step checks what is done."""
    if not await db[COLLECTION].find_one({"id": row["id"], "status": DORMANT}, {"_id": 1}):
        return 0   # a concurrent pass ended it: the provider is back, or their account ended
    provider = await db.users.find_one({"id": row["provider_user_id"]}, {"_id": 0, **_PROVIDER})
    if not provider or not principal_is_current(provider) or not is_provider_user(provider):
        return 0   # the next pass ends the row
    from core import provider_directory
    listing = await db[provider_directory.LISTINGS].find_one({"provider_user_id": provider["id"]}, {"_id": 0})
    withdrawn = False
    if listing and not listing.get("withdrawn"):
        try:
            await provider_directory.withdraw(db, provider, reason=REASON)
            withdrawn = True
        except HTTPException as exc:   # withdrawn or changed meanwhile; read again
            if exc.status_code != 409:
                raise
            fresh = await db[provider_directory.LISTINGS].find_one({"id": listing["id"]}, {"_id": 0, "withdrawn": 1})
            withdrawn = bool(fresh and fresh.get("withdrawn"))
            if not withdrawn:
                raise
    if withdrawn:
        await db[COLLECTION].update_one({"id": row["id"]}, {"$set": {"listing_withdrawn": True}})
    from core import service_openings
    opening_ids = await db[service_openings.OPENINGS].distinct(
        "id", {"created_by": provider["id"], "status": "open"})
    if opening_ids:
        await db[service_openings.OPENINGS].update_many(
            {"id": {"$in": opening_ids}, "status": "open"},
            {"$set": {"status": "closed", "closed_at": now.isoformat(), "closed_by": None, "closed_reason": REASON}})
        await db[COLLECTION].update_one({"id": row["id"]},
                                        {"$addToSet": {"closed_opening_ids": {"$each": opening_ids}}})
    grants = await _own_grants(db, provider, now)
    horses = await _owned_horses(db, list(grants))
    by_owner: Dict[str, List[Dict[str, Any]]] = {}
    minor_names: Dict[str, str] = {}
    for horse in horses:
        for owner_id, for_minor in (await _deciders(db, horse)).items():
            if owner_id != provider["id"]:
                by_owner.setdefault(owner_id, []).append({**horse, "_for": for_minor})
                if for_minor and for_minor not in minor_names:
                    minor = await db.users.find_one({"id": for_minor}, {"_id": 0, "full_name": 1})
                    minor_names[for_minor] = (minor or {}).get("full_name") or "the rider you are guardian for"
    name = provider.get("full_name") or "A provider"
    told = 0
    for owner_id, owned in sorted(by_owner.items()):
        # Claim the owner first, so overlapping or retried passes tell each owner once (at most once: a
        # crash between the claim and the notice loses that notice rather than sending it twice).
        claim = await db[COLLECTION].update_one({"id": row["id"], "notified_owner_ids": {"$ne": owner_id}},
                                                {"$addToSet": {"notified_owner_ids": owner_id}})
        if claim.modified_count != 1:
            continue
        names = ", ".join(sorted((h.get("name") or "a horse") + (f" ({minor_names[h['_for']]}'s)" if h["_for"] else "")
                                 for h in owned))
        await _notify(db, owner_id, row, f"{name} has been inactive for a year",
                      f"{name} has not used EquineSync for a year and still has access to {names}. You can end "
                      f"their own access in one step.",
                      event="provider_dormancy.owner_notice",
                      # Their horse's page, which names every horse the one step ends.
                      link=f"/owner/horses/{min(h['id'] for h in owned)}#provider-dormant",
                      horse_ids=sorted(h["id"] for h in owned))
        told += 1
    await db[COLLECTION].update_one({"id": row["id"]}, {"$set": {
        "effects_done": True, "horse_ids": sorted(h["id"] for h in horses)}})
    await audit.record(action="provider_dormancy.effects", user=SYSTEM_ACTOR, resource_type="provider_dormancy",
                       resource_id=row["id"], metadata={"provider_user_id": provider["id"],
                                                        "listing_withdrawn": withdrawn,
                                                        "openings_closed": len(opening_ids), "owners_told": told})
    return told


async def _maybe_end(db, row: Dict[str, Any], now: datetime) -> bool:
    provider = await db.users.find_one({"id": row["provider_user_id"]}, {"_id": 0, **_PROVIDER})
    if not provider or not principal_is_current(provider) or not is_provider_user(provider):
        reason = "account_not_current"   # section B governs an ended account
    elif await active_since(db, provider, _parse(row["entered_at"]) or now):
        reason = "activity"
    else:
        return False
    done = await db[COLLECTION].update_one({"id": row["id"], "status": DORMANT}, {"$set": {
        "status": ENDED, "dormant_key": None, "ended_at": now.isoformat(), "end_reason": reason}})
    if done.modified_count != 1:
        return False
    await audit.record(action="provider_dormancy.ended", user=SYSTEM_ACTOR, resource_type="provider_dormancy",
                       resource_id=row["id"], metadata={"provider_user_id": row["provider_user_id"], "reason": reason})
    if reason == "activity" and row.get("listing_withdrawn"):
        await _notify(db, provider["id"], row, "Welcome back",
                      "Your directory listing was withdrawn while your account was inactive.",
                      event="provider_dormancy.ended", link="/dashboard/service-provider", horse_ids=[], label="Open")
    return True


# --- the owner's view and one-step revoke --------------------------------------------------------------

async def _owner_scope(db, user: Dict[str, Any], now: datetime, horse_id: Optional[str] = None):
    """Horses carrying a dormant provider's own grant that this user decides for now, by provider: as their
    current adult owner, or as a verified guardian of a minor who owns them (``_deciders``, read live). With a
    horse (its page, on every view), only the providers on it, each still with all the horses this user decides."""
    uid = user.get("id")
    if not uid:
        return {}, {}
    by_id: Dict[str, Dict[str, Any]] = {}
    query: Dict[str, Any] = {"status": DORMANT}
    if horse_id is not None:   # an empty one is no horse, not every horse
        # Only the providers who hold this horse now, from the two sources _own_grants reads, not the horses
        # recorded when they went quiet: access given since counts too, and the check below stays live.
        held = await db[hlg.COLLECTION].distinct("grantee_user_id", {
            "grant_type": hlg.GRANT_TYPE, "category": hlg.CATEGORY_PROVIDER, "status": hlg.STATUS_ACTIVE,
            "horse_id": horse_id})
        held += await db.horse_provider_assignments.distinct("provider_user_id",
                                                             {"horse_id": horse_id, "status": "active"})
        query["provider_user_id"] = {"$in": sorted({p for p in held if isinstance(p, str) and p})}
    rows = await db[COLLECTION].find(query, {"_id": 0}).to_list(5000)
    scope: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        # Live: a provider who is back (or whose account ended) is not offered as dormant, even before
        # the next pass ends the row.
        provider = await db.users.find_one({"id": row["provider_user_id"]}, {"_id": 0, **_PROVIDER})
        if not provider or not principal_is_current(provider) or not is_provider_user(provider) \
                or await active_since(db, provider, _parse(row.get("entered_at")) or now):
            continue
        grants = await _own_grants(db, provider, now)
        mine: Dict[str, List[Dict[str, Any]]] = {}
        acting: Dict[str, Optional[str]] = {}
        for horse in await _owned_horses(db, list(grants)):
            deciders = await _deciders(db, horse)
            if uid in deciders and uid != provider["id"]:
                # Ending access is an access decision: a guardian needs the scope, and the owner's removal stands (C104).
                if deciders[uid] and not await hlg.decides_as_owner(db, user, horse):
                    continue
                by_id[horse["id"]] = horse
                mine[horse["id"]] = grants[horse["id"]]
                acting[horse["id"]] = deciders[uid]
        if mine and (horse_id is None or horse_id in mine):
            scope[row["provider_user_id"]] = {"row": row, "grants": mine, "for": acting}
    return scope, by_id


async def owner_view(db, user: Dict[str, Any], horse_id: Optional[str] = None) -> List[Dict[str, Any]]:
    scope, horses = await _owner_scope(db, user, _now(), horse_id)
    out = []
    for pid, item in sorted(scope.items(), key=lambda kv: kv[1]["row"].get("entered_at") or ""):
        row = item["row"]
        out.append({"provider_user_id": pid, "provider_name": row.get("provider_name"),
                    "dormant_since": row.get("entered_at"),
                    "horses": [{"horse_id": hid, "horse_name": horses[hid].get("name"), "grants": len(gs),
                                "for_user_id": item["for"][hid]}
                               for hid, gs in sorted(item["grants"].items())]})
    return out


DORMANCY_REASONS = (OWNER_REVOKE_REASON, GUARDIAN_REVOKE_REASON)


def _dormancy_coded(row: Dict[str, Any], field: str, history: bool) -> bool:
    return row.get(field) in DORMANCY_REASONS or (history and any(
        isinstance(h, dict) and h.get("reason") in DORMANCY_REASONS for h in row.get("history") or []))


async def shown_reasons(db, user: Dict[str, Any], horse: Dict[str, Any], rows: List[Dict[str, Any]], *,
                        field: str, history: bool = False) -> List[Dict[str, Any]]:
    """The reason a dormant provider's access was ended, as this reader may see it (the lead, 11 Nov 2026).

    ``guardian_revoked_dormant_provider`` says a guardian ended it for a minor owner, so it tells whoever reads it that
    the horse has a minor owner. It stays as written only for whoever ended it (``revoked_by_user_id``) and the
    guardians deciding for a minor owner of this horse now (``_deciders``). ``owner_revoked_dormant_provider`` stays as
    written for whoever ended it and the horse's owner side (everyone ``_deciders`` names). Every other reader (barn
    staff, a share holder, a co-owner for the guardian's code) reads the neutral "Removed" the granted view shows, for
    both codes alike: were only the guardian's masked, "Removed" itself would single out the horse a minor owns.
    ``field`` is the row's reason (``revoked_reason`` on an assignment, ``revoke_reason`` on a grant); ``history`` also
    masks the reason on each history step, judged by that step's own actor. If the owner side can't be read, every
    reader but whoever ended it reads "Removed": it fails closed, never failing the read. Rows are copied, never changed in place; the stored records keep what was
    written."""
    if not any(_dormancy_coded(r, field, history) for r in rows):
        return rows
    uid = user.get("id")
    try:
        deciders = await _deciders(db, horse)
    except Exception:  # noqa: BLE001 - never fail the read: shown to whoever ended it, "Removed" to everyone else
        logging.getLogger(__name__).exception("Owner side not read for %s; dormancy reasons masked", horse.get("id"))
        deciders = {}
    sees = {GUARDIAN_REVOKE_REASON: {gid for gid, minor in deciders.items() if minor},
            OWNER_REVOKE_REASON: set(deciders)}

    def shown_as(reason: Any, ended_by: Any) -> Any:
        if reason not in DORMANCY_REASONS or (uid and (uid == ended_by or uid in sees[reason])):
            return reason
        return hlg.REMOVED

    out = []
    for row in rows:
        if not _dormancy_coded(row, field, history):
            out.append(row)
            continue
        ended_by = row.get("revoked_by_user_id")
        shown = dict(row)
        if field in shown:
            shown[field] = shown_as(shown.get(field), ended_by)
        if history:
            shown["history"] = [{**h, "reason": shown_as(h.get("reason"), h.get("actor_user_id"))}
                                if isinstance(h, dict) and h.get("reason") in DORMANCY_REASONS else h
                                for h in row.get("history") or []]
        out.append(shown)
    return out


async def revoke_for_owner(db, user: Dict[str, Any], provider_user_id: str, request=None) -> Dict[str, Any]:
    """End a dormant provider's own grants on the horses this user decides for now (as their adult owner, or
    as a minor owner's verified guardian). Non-retroactive."""
    now = _now()
    scope, horses = await _owner_scope(db, user, now)
    item = scope.get(provider_user_id)
    if not item:
        raise HTTPException(404, "No dormant provider holds access to a horse you own or are guardian for.")
    ended_ledger, ended_rows, horse_ids, assignment_ids, on_behalf_of = 0, 0, [], [], {}
    for horse_id, grants in sorted(item["grants"].items()):
        for_minor = item["for"][horse_id]
        reason = GUARDIAN_REVOKE_REASON if for_minor else OWNER_REVOKE_REASON
        ended_here = False
        for g in grants:
            if g["kind"] == "ledger":
                # Re-read just before revoking: a grant that ended meanwhile stays as it is.
                fresh = await db[hlg.COLLECTION].find_one({"id": g["row"]["id"], "status": hlg.STATUS_ACTIVE},
                                                          {"_id": 0})
                # _deciders has just checked who decides here: an owner (directly or through their owner
                # record) may remove any party (FD-28); a guardian stands in for the minor owner (founder,
                # 29 Oct 2026). hlg.may_revoke reads only the horse's own fields, which can name a record.
                if fresh:
                    await hlg.revoke(db, grant_row=fresh, actor=user, reason=reason, request=request, now=now)
                    ended_ledger += 1
                    ended_here = True
            else:
                result = await db.horse_provider_assignments.update_one(
                    {"id": g["row"]["id"], "provider_user_id": provider_user_id, "status": "active"},
                    {"$set": {"status": "revoked", "revoked_at": now.isoformat(), "revoked_reason": reason,
                              "revoked_by_user_id": user["id"], "revoked_for_user_id": for_minor}})
                ended_rows += result.modified_count
                if result.modified_count:
                    assignment_ids.append(g["row"]["id"])
                    ended_here = True
        if ended_here:
            horse_ids.append(horse_id)
            if for_minor:
                on_behalf_of[horse_id] = for_minor
    if not horse_ids:
        raise HTTPException(409, "Nothing was left to end; reload.")
    return {"provider_user_id": provider_user_id, "horse_ids": horse_ids, "ledger_grants_ended": ended_ledger,
            "assignments_ended": ended_rows, "assignment_ids": assignment_ids, "on_behalf_of": on_behalf_of}
