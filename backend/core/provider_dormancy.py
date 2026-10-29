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
    dormancy, and offered a one-step revoke. A minor owner is not told and has
    no revoke here (minors are classified by core/minor_communication); whether
    their guardians should be is a founder question. Unaccepted offers expire under
    their own deadlines; nothing here touches them.
* **What does not happen.** No grant is revoked by the pass: a grant stays until
  the owner acts or the account ends. Records stay readable to the owner and the
  barn; invoices stay collectible under Finance's rules.
* **The owner's revoke** (``revoke_for_owner``) ends, on the horses the owner
  owns now, the dormant provider's own ledger grants (``horse_ledger_grants.revoke``,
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
from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS, is_owner_of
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


async def _adult_owners(db, horse: Dict[str, Any]) -> List[str]:
    ids = await without_terminated_principals(db, _owner_ids(horse))
    minors = await resolve_minor_recipients(db, barn_id=horse.get("barn_id") or "", user_ids=ids) if ids else []
    young = {m.get("user_id") for m in minors}
    return [i for i in ids if i not in young]


async def _notify(db, user_id: str, row: Dict[str, Any], title: str, summary: str, *, event: str, link: str,
                  horse_ids: List[str]) -> None:
    now = _now().isoformat()
    await db.notifications.insert_one({
        "id": str(uuid.uuid4()), "user_id": user_id, "event_id": row["id"], "event_type": event,
        "category": "providers", "title": title, "summary": summary, "link": link, "link_label": "Review",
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
    for horse in horses:
        for owner_id in await _adult_owners(db, horse):
            if owner_id != provider["id"]:
                by_owner.setdefault(owner_id, []).append(horse)
    name = provider.get("full_name") or "A provider"
    told = 0
    for owner_id, owned in sorted(by_owner.items()):
        # Claim the owner first, so overlapping or retried passes tell each owner once (at most once: a
        # crash between the claim and the notice loses that notice rather than sending it twice).
        claim = await db[COLLECTION].update_one({"id": row["id"], "notified_owner_ids": {"$ne": owner_id}},
                                                {"$addToSet": {"notified_owner_ids": owner_id}})
        if claim.modified_count != 1:
            continue
        names = ", ".join(sorted(h.get("name") or "your horse" for h in owned))
        await _notify(db, owner_id, row, f"{name} has been inactive for a year",
                      f"{name} has not used EquineSync for a year and still has access to {names}. You can end "
                      f"their access in one step. Nothing changes unless you do.",
                      event="provider_dormancy.owner_notice", link="/providers/dormant",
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
                      "Your directory listing was withdrawn while your account was inactive. Submit it again "
                      "and it is listed once a reviewer approves it.",
                      event="provider_dormancy.ended", link="/service-provider/listing", horse_ids=[])
    return True


# --- the owner's view and one-step revoke --------------------------------------------------------------

async def _owner_scope(db, user: Dict[str, Any], now: datetime):
    """Horses the user owns now that carry a dormant provider's own grant, by provider."""
    uid = user.get("id")
    if not uid:
        return {}, {}
    clauses = [{f: uid} for f in OWNER_FIELDS] + [{f: uid} for f in OWNER_LIST_FIELDS]
    horses = await db.horses.find({"$or": clauses}, {"_id": 0}).to_list(2000)
    horses = [h for h in horses if is_owner_of(user, h)]
    # Adults only, as the notice: a minor is classified from their own records in any barn.
    if not horses or await resolve_minor_recipients(db, barn_id=horses[0].get("barn_id") or "", user_ids=[uid]):
        return {}, {}
    by_id = {h["id"]: h for h in horses}
    rows = await db[COLLECTION].find({"status": DORMANT}, {"_id": 0}).to_list(5000)
    scope: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        # Live: a provider who is back (or whose account ended) is not offered as dormant, even before
        # the next pass ends the row.
        provider = await db.users.find_one({"id": row["provider_user_id"]}, {"_id": 0, **_PROVIDER})
        if not provider or not principal_is_current(provider) or not is_provider_user(provider) \
                or await active_since(db, provider, _parse(row.get("entered_at")) or now):
            continue
        grants = await _own_grants(db, provider, now, horse_ids=list(by_id))
        if grants:
            scope[row["provider_user_id"]] = {"row": row, "grants": grants}
    return scope, by_id


async def owner_view(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    scope, horses = await _owner_scope(db, user, _now())
    out = []
    for pid, item in sorted(scope.items(), key=lambda kv: kv[1]["row"].get("entered_at") or ""):
        row = item["row"]
        out.append({"provider_user_id": pid, "provider_name": row.get("provider_name"),
                    "dormant_since": row.get("entered_at"),
                    "horses": [{"horse_id": hid, "horse_name": horses[hid].get("name"), "grants": len(gs)}
                               for hid, gs in sorted(item["grants"].items())]})
    return out


async def revoke_for_owner(db, user: Dict[str, Any], provider_user_id: str, request=None) -> Dict[str, Any]:
    """End a dormant provider's own grants on the horses this owner owns now. Non-retroactive."""
    now = _now()
    scope, horses = await _owner_scope(db, user, now)
    item = scope.get(provider_user_id)
    if not item:
        raise HTTPException(404, "No dormant provider holds access to a horse you own.")
    ended_ledger, ended_rows, horse_ids, assignment_ids = 0, 0, [], []
    for horse_id, grants in sorted(item["grants"].items()):
        horse = horses[horse_id]
        ended_here = False
        for g in grants:
            if g["kind"] == "ledger":
                # Re-read just before revoking: a grant that ended meanwhile stays as it is.
                fresh = await db[hlg.COLLECTION].find_one({"id": g["row"]["id"], "status": hlg.STATUS_ACTIVE},
                                                          {"_id": 0})
                if fresh and hlg.may_revoke(user, horse, fresh):
                    await hlg.revoke(db, grant_row=fresh, actor=user, reason=OWNER_REVOKE_REASON, request=request,
                                     now=now)
                    ended_ledger += 1
                    ended_here = True
            else:
                result = await db.horse_provider_assignments.update_one(
                    {"id": g["row"]["id"], "provider_user_id": provider_user_id, "status": "active"},
                    {"$set": {"status": "revoked", "revoked_at": now.isoformat(), "revoked_reason": OWNER_REVOKE_REASON,
                              "revoked_by_user_id": user["id"]}})
                ended_rows += result.modified_count
                if result.modified_count:
                    assignment_ids.append(g["row"]["id"])
                    ended_here = True
        if ended_here:
            horse_ids.append(horse_id)
    if not horse_ids:
        raise HTTPException(409, "Nothing was left to end; reload.")
    return {"provider_user_id": provider_user_id, "horse_ids": horse_ids, "ledger_grants_ended": ended_ledger,
            "assignments_ended": ended_rows, "assignment_ids": assignment_ids}
