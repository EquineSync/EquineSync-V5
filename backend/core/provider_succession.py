"""Provider succession, part C: per-horse consent (FF-46-R009), behind PROVIDER_FEATURES=succession.

Founder decision 27 Oct 2026 (B17, "Approve, 365-day dormancy"; the Providers
draft PROVIDERS_SUCCESSION_DORMANCY_RULE_DRAFT_2026-10-27.md, section C):

* the departing provider names a successor, who must hold a current provider
  account; client relationships are not transferable property;
* each horse's owner gets one request per horse ("Dr A is handing over to Dr
  B"). Nothing transfers until that owner accepts; a declined or unanswered
  request leaves the horse ungranted to the successor; a request stays open
  until the later of 30 days after the handover is started and 30 days after
  the handover date (founder P3c, 27 Oct 2026, refining B17's 30 days);
* the owner decides with in view what the successor gets (this horse, the old
  provider's records on it, labelled as theirs, with no end date until the
  owner revokes it, and the predecessor's redactions) and what they do not
  (invoices, payouts, disputes, messages) (founder P3a, P3b);
* an accepted request issues the owner's own FD-27 provider grant to the
  successor (core.horse_ledger_grants.grant), with no fewer redactions than
  the predecessor's own ledger grant on that horse had. It never moves an
  invoice, payout, dispute or message (money follows Finance's rules).

On the handover date (section C.4), a platform-run pass (``run_handovers``)
ends the predecessor's own grants: their FD-27 provider ledger grants
(core.horse_ledger_grants.revoke, non-retroactive) and the assignment rows that
name them as the provider, as account deletion does. Practice-level rows
(``provider_id``, ``provider_user_ids``) are left to section D (G8). Only grants
made before the handover date end, so a late pass never ends access an owner
gave afterwards. Each grant it ends names the handover (the ledger revoke reason
``provider_succession_handover:<id>``, the assignment's ``succession_id``), so a
request whose horse lost the predecessor's access this way stays acceptable,
read from those records, while one whose predecessor the owner or barn had
already revoked is not; each accepted request records which premise held.

The successor's labelled read (section C.3, per accepted horse, founder B17):
``predecessor_records`` shows the predecessor's own provider records on one
horse, each set labelled as the predecessor's and read-only, through the
allowlists other reads already use:
* their visits, as ``provider_visits.for_horse`` shows them: this horse's part
  only, with no group counts or other horses, and with what the predecessor
  typed on each result (notes, service performed, remaining work): the owner's
  acceptance is the owner's approval the founder's 31 Oct 13:10Z rule asks
  for (lead, 31 Oct 2026);
* their visit notes (``provider_visit_notes``, a separate record from a
  visit result's notes), with the fields ``_safe_note`` shows and never the
  free-text body;
* their document details, through ``safe_document``.
It holds only while the owner who accepted still owns the horse and the grant
that acceptance issued is active and reaches the horse in its current barn.
Never the predecessor's invoices, payouts, disputes or messages.

**Naming by the owner** (founder, 8 Nov 2026, item 6), behind PROVIDER_FEATURES=succession_naming as well:
the departing provider may name a successor, and need not. With none named, each horse's deciders are told and
any one of them may name a provider for that horse, now or later: "later" hides the question for that person
only, and the request stays open (no expiry) while the horse's owner is the one asked. Naming is accepting a
handover to the provider named, with what accepting gives (founder P3a, P3b): the owner's own grant with the
predecessor's redactions, and the predecessor's records on that horse, labelled. A provider is found by their
account's email, and only a current provider account is shown, by name, to confirm; only a provider who may start a
handover (START) and the horse's deciders when naming look, each limited per person (``find_provider``).

Not in this part: dormancy (section A) and account-end effects (section B).
"""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import horse_ledger_grants as hlg
from core import provider_features
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
from core.leasee_grants import owner_clause
from core.horse_scope import NOT_MERGED
from core.provider_access import grant_horse_filter, grant_redactions, is_provider_user, provider_grants, require_provider_horse_access

logger = logging.getLogger(__name__)

FEATURE = "succession"
NAMING_FEATURE = "succession_naming"
SUCCESSIONS = "provider_successions"
REQUESTS = "provider_succession_requests"
REQUEST_DAYS = 30
# What the owner sees before accepting (founder P3b, 27 Oct 2026).
SUCCESSOR_GETS = ("Access to this horse", "The previous provider's records on this horse, labelled as theirs")
SUCCESSOR_DOES_NOT_GET = ("The previous provider's invoices", "Their payouts", "Their disputes", "Their messages")
MAX_HANDOVER_DAYS = 366
OPEN, CANCELLED = "open", "cancelled"
HANDING_OVER, HANDED_OVER = "handing_over", "handed_over"   # the pass is ending grants / has ended them
HANDOVER_REASON = "provider_succession_handover"
SYSTEM_ACTOR = {"id": None, "full_name": "EquineSync", "role": "system"}   # as core/account_lifecycle.py
PENDING, ACCEPTED, DECLINED, WITHDRAWN, EXPIRED = "pending", "accepted", "declined", "withdrawn", "expired"
ACCEPTING = "accepting"   # claimed by an accept in flight; a claim older than CLAIM_SECONDS is abandoned
CLAIM_SECONDS = 120
NOTE_LIMIT = 2000
MINOR_REFUSAL = "A minor owner does not decide a provider handover. Ask your guardian. It expires if it is not decided."
# Not "another owner decides" (lead, 9 Nov 2026): there may be nobody else, as when they bought in after the start.
SUCCESSOR_REFUSAL = "You're the provider taking over, so you can't decide this handover yourself."
NO_PREDECESSOR = "The departing provider no longer has access to this horse; grant the new provider directly if you want them."
TAKING_EFFECT = "This handover is taking effect now. Try again in a minute."
SUCCESSOR_CANT_HOLD = "The successor's account cannot hold provider access."
SUCCESSOR_OWNS = "The successor already owns this horse."
NAME_FIRST = "No provider is named for this horse yet. Name one, or choose later."
MINOR_NAMING_REFUSAL = "A minor owner doesn't name a provider. Ask your guardian."
ALREADY_NAMED = "A provider is already named for this horse."
NOT_THE_PREDECESSOR = "Name someone other than the provider who is leaving."
NOT_YOURSELF = "You can't name yourself. Name a different provider."   # as SUCCESSOR_REFUSAL: never deciding alone
NAMING_OFF = "Naming a provider isn't available right now."
NOT_RIGHT_NOW = "Naming a provider for this horse isn't available right now."
NOTHING_TO_HAND_OVER = ("The departing provider no longer has access to this horse, so there's nothing to hand over. "
                        "You can give a provider access under Ledger access.")
NO_PROVIDER = "No provider with a current account uses that email."   # the same for no account (lead, 8 Nov)
LOOKUP_LIMIT = "30/hour"   # email lookups per person (lead, 8 Nov 2026)
LOOKUP_REFUSAL = "Too many lookups. Try again later."
# Founder 14g (9 Nov 2026, "Yes"): a provider an owner names reads the predecessor's records on that horse, labelled,
# as an accepted handover's successor does. False would keep those records from them, and only them.
NAMED_PROVIDER_READS_RECORDS = True
CLOSED_SHOWN_DAYS = 30   # a closed request stays on the horse's page this long, so the page doesn't keep old news on top
OWNED_NOTICE = "provider_succession.not_handed_to_owner"   # naming off: a horse the successor owns, told, not asked


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def naming_enabled(env=None) -> bool:
    """Optional successors and owners naming one (founder, 8 Nov 2026): off until PROVIDER_FEATURES names it."""
    return enabled(env) and provider_features.enabled(NAMING_FEATURE, env)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: Any, limit: int, field: str) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise HTTPException(422, f"{field} is text of at most {limit} characters.")
    return value.strip()


async def ensure_indexes(db) -> None:
    await db[SUCCESSIONS].create_index("id", unique=True, name="provider_successions_id")
    # One open handover per departing provider.
    await db[SUCCESSIONS].create_index("open_key", unique=True, name="provider_successions_one_open",
                                       partialFilterExpression={"open_key": {"$type": "string"}})
    await db[REQUESTS].create_index("id", unique=True, name="provider_succession_requests_id")
    await db[REQUESTS].create_index([("successor_user_id", 1), ("status", 1)], name="provider_succession_requests_by_successor")
    await db[REQUESTS].create_index([("succession_id", 1), ("horse_id", 1)], unique=True,
                                    name="provider_succession_requests_one_per_horse")
    await db[REQUESTS].create_index([("horse_id", 1), ("created_at", -1)], name="provider_succession_requests_by_horse")   # the horse's page
    await db[REQUESTS].create_index([("owner_user_id", 1), ("created_at", -1)],
                                    name="provider_succession_requests_by_owner")


async def _current_provider(db, user_id: Any) -> Dict[str, Any]:
    fields = {**PRINCIPAL_STATUS_PROJECTION, "role": 1, "full_name": 1, "barn_id": 1, "email": 1,
              "email_verified": 1}   # provider_grants links a catalogue email only to a proven inbox
    row = await db.users.find_one({"id": user_id}, fields) if isinstance(user_id, str) else None
    if not row or not principal_is_current(row) or not is_provider_user(row):
        raise HTTPException(404, "Successor not found: they need a current provider account.")
    return row


_lookups: Optional[Any] = None


def _lookup_allowed(user: Dict[str, Any]) -> bool:
    """Per person, in this process (as core/rate_limit's store); off with RATE_LIMIT_ENABLED, as the rest is."""
    global _lookups
    from core.config import rate_limit_enabled
    if not rate_limit_enabled():
        return True
    from limits import parse
    from limits.storage import storage_from_string
    from limits.strategies import MovingWindowRateLimiter
    if _lookups is None:
        _lookups = MovingWindowRateLimiter(storage_from_string("memory://"))
    return _lookups.hit(parse(LOOKUP_LIMIT), "succession_lookup", str(user.get("id")))


async def find_provider(db, email: Any, user: Dict[str, Any]) -> Dict[str, Any]:
    """A current provider account by its email, for a person to confirm by name before anything is sent. Never a list,
    and nothing about an account that isn't a current provider's: no account and not a provider answer alike."""
    if not _lookup_allowed(user):
        raise HTTPException(429, LOOKUP_REFUSAL)
    address = email.strip().lower() if isinstance(email, str) else ""
    if not address or len(address) > 320 or "@" not in address:
        raise HTTPException(422, "Give the provider's email address.")
    row = await db.users.find_one({"email": address}, {"_id": 0, "id": 1})
    try:
        found = await _current_provider(db, (row or {}).get("id"))
    except HTTPException:
        raise HTTPException(404, NO_PROVIDER) from None
    from core.config import inbox_proven
    if not inbox_proven(found):   # an address they haven't shown they read: the same answer as none (lead, 9 Nov)
        raise HTTPException(404, NO_PROVIDER)
    return {"user_id": found["id"], "name": found.get("full_name")}


def _abandoned(row: Dict[str, Any], now: datetime) -> bool:
    """A claim with no claimed_at (written before claims carried one) counts as abandoned at once."""
    return row.get("status") == ACCEPTING and (row.get("claimed_at") or "") < (
        now - timedelta(seconds=CLAIM_SECONDS)).isoformat()


def request_status(row: Dict[str, Any], now: Optional[datetime] = None) -> str:
    """Pending also covers an abandoned accept claim (the owner can try again); both expire."""
    current = now or _now()
    if row.get("status") == PENDING or _abandoned(row, current):
        if row.get("expires_at") and current.isoformat() > row["expires_at"]:
            return EXPIRED
        return PENDING
    return row.get("status")


def _request_view(row: Dict[str, Any], *, for_owner: bool = False) -> Dict[str, Any]:
    keys = ("id", "succession_id", "horse_id", "horse_name", "predecessor_name", "successor_name",
            "handover_on", "note", "expires_at", "decided_at", "created_at", "premise")
    return {**{k: row.get(k) for k in keys}, "status": request_status(row),
            "needs_name": not row.get("successor_user_id"),   # nobody named yet: an owner names one
            # who decided is for the owner's side: a provider may hold a redacted owner identity
            **({"decided_by_name": row.get("decided_by_name")} if for_owner else {}),
            "successor_gets": list(SUCCESSOR_GETS if NAMED_PROVIDER_READS_RECORDS
                                   or (row.get("successor_user_id") and not row.get("named_by"))
                                   else SUCCESSOR_GETS[:1]),   # a provider an owner names reads records only with it
            "successor_does_not_get": list(SUCCESSOR_DOES_NOT_GET),
            # the grant accepting would issue: no end date until the owner revokes it (P3a), these redactions
            "grant_terms": _terms(hlg.provider_hides(row.get("redactions") or []))}


def _terms(redactions: List[str]) -> Dict[str, Any]:
    return {"ends": None, "redactions": list(redactions),
            "hidden": [hlg.REDACTIONS[k]["label"] for k in redactions if k in hlg.REDACTIONS]}


async def _issued_redactions(db, row: Dict[str, Any], horse: Dict[str, Any], successor: Dict[str, Any]) -> List[str]:
    """What accepting would hide: the departing provider's redactions and whatever is hidden from the successor now. A
    provider sees through the least redacted of their grants, so this keeps accepting from opening anything up, on the
    reads that count a row from a barn the horse left (the ledger view) and on those that don't."""
    grants = await provider_grants(db, successor)
    # Under provider_identity_shown (5c) the departing provider's owner-identity hide isn't carried (a new provider grant
    # shows the owner), but what is hidden from the successor now stays hidden: existing hides stay (founder 20g).
    return sorted({*hlg.provider_hides(row.get("redactions") or []),
                   *grant_redactions(grants, horse["id"], horse.get("barn_id")),
                   *grant_redactions(grants, horse["id"])})


def request_expiry(now: datetime, handover_on: date) -> datetime:
    """The later of start + REQUEST_DAYS and the handover date + REQUEST_DAYS (founder P3c)."""
    handover = datetime.combine(handover_on, datetime.min.time(), timezone.utc)
    return max(now, handover) + timedelta(days=REQUEST_DAYS)


async def start(db, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """The departing provider names a successor; each granted horse's owner gets a request."""
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    successor: Optional[Dict[str, Any]] = None
    if not body.get("successor_user_id") and not naming_enabled():   # naming one is optional only with the switch
        raise HTTPException(422, "Name the provider taking over.")
    if body.get("successor_user_id"):
        successor = await _current_provider(db, body.get("successor_user_id"))
        if successor["id"] == user.get("id"):
            raise HTTPException(422, "Name someone other than yourself.")
    try:
        handover = date.fromisoformat(body.get("handover_on")) if isinstance(body.get("handover_on"), str) else None
    except ValueError:
        handover = None
    today = _now().date()
    if not handover or handover < today or handover > today + timedelta(days=MAX_HANDOVER_DAYS):
        raise HTTPException(422, "handover_on is a date (YYYY-MM-DD) from today to a year away.")
    note = _text(body.get("note"), NOTE_LIMIT, "note")
    grants = await provider_grants(db, user)
    by_horse: Dict[str, List[Dict[str, Any]]] = {}
    for g in grants:
        by_horse.setdefault(g["horse_id"], []).append(g)
    if not by_horse:
        raise HTTPException(409, "You hold no horse grants to hand over.")
    now = _now()
    succession = {"id": f"psu_{uuid.uuid4().hex[:24]}", "predecessor_user_id": user["id"],
                  "predecessor_name": user.get("full_name"),
                  "successor_user_id": successor["id"] if successor else None,
                  "successor_name": successor.get("full_name") if successor else None,
                  "handover_on": handover.isoformat(), "note": note,
                  "status": OPEN, "open_key": user["id"], "created_at": now.isoformat(), "version": 1}
    await ensure_indexes(db)
    try:
        await db[SUCCESSIONS].insert_one(dict(succession))
    except DuplicateKeyError:
        raise HTTPException(409, "You already have an open handover; cancel it first.") from None
    # A request naming nobody stays open while its owner owns the horse: they may name one later (founder, 8 Nov).
    expires = request_expiry(now, handover).isoformat() if successor else None
    skip = successor["id"] if successor else None
    made, requested = 0, []
    leaving = user.get("full_name") or "Your provider"
    on = f"{handover:%b} {handover.day}, {handover.year}"
    for horse_id, rows in sorted(by_horse.items()):
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        if not horse:
            continue
        horse_name = horse.get("name") or "your horse"
        # Nothing is handed to its own owner (#1256), nor to the only person who decides for it (they can't accept their
        # own handover), but the provider's access still ends on the date. So everyone who decides is told now, before
        # it does, the successor too as an owner (lead ruling, 9 Nov 2026: no owner loses a provider's access without
        # being told): with naming on they can name a provider for it; with it off, they're told plainly.
        owns = bool(successor) and await hlg.owns_in_own_right(db, successor, horse)
        answerers = await _answerers(db, horse, skip)
        everyone = await _answerers(db, horse) if successor else answerers
        alone = bool(successor) and not answerers and successor["id"] in everyone
        owned = owns or alone   # not handed to the successor
        if owned:
            answerers = everyone
        yours = "you, as you own it" if owns else "you, as you decide for it"
        if owned and not naming_enabled():
            for owner_id in answerers:
                handed = yours if owner_id == successor["id"] else "the co-owner they named"
                await _notify(db, owner_id, {"succession_id": succession["id"], "horse_id": horse_id,
                                             "barn_id": horse.get("barn_id")},
                              f"{leaving} is leaving",
                              f"{leaving} is leaving on {on} and won't hand {horse_name} to {handed}. "
                              f"You can give a provider access under Ledger access.",
                              event=OWNED_NOTICE, link=f"/owner/horses/{horse_id}", link_label="Open horse")
            continue
        owner = await hlg.horse_owner_user(db, horse)
        if not owner:   # an owner record, not an account: its first person with an account, a minor included
            people = await hlg.other_owner_ids(db, horse, None)
            accounts = set(await db.users.distinct("id", {"id": {"$in": people}})) if people else set()
            for person in people:
                if person in accounts and await hlg.owns_in_own_right(db, {"id": person}, horse):
                    owner = {"id": person}
                    break
        if owned and owner and owner["id"] == successor["id"]:
            # Ask an owner who isn't the successor where there is one, so the successor selling their share doesn't end
            # the other owners' request (a sale ends a request for the owner who was asked).
            for person in await hlg.other_owner_ids(db, horse, successor["id"]):
                if await db.users.find_one({"id": person}, {"_id": 1}) and await hlg.owns_in_own_right(db, {"id": person}, horse):
                    owner = {"id": person}
                    break
        if not owner:
            continue
        # No fewer redactions than the predecessor's own ledger grant on this horse.
        redactions = sorted({r for g in rows for r in (g.get("redactions") or [])})
        named = successor if successor and not owned else None   # an owned horse's request names nobody: they name one
        await db[REQUESTS].insert_one({
            "id": f"psr_{uuid.uuid4().hex[:24]}", "succession_id": succession["id"], "horse_id": horse_id,
            "horse_name": horse.get("name"), "barn_id": horse.get("barn_id"), "owner_user_id": owner["id"],
            "predecessor_user_id": user["id"], "predecessor_name": user.get("full_name"),
            "successor_user_id": named["id"] if named else None, "successor_name": named.get("full_name") if named else None,
            "handover_on": succession["handover_on"], "note": note, "redactions": redactions,
            "status": PENDING, "expires_at": expires if named else None, "grant_id": None, "decided_at": None,
            # whom the provider named but this horse isn't handed to, and why: so the horse's page says so
            **({"not_handed_to": successor["id"], "not_handed_as": "owner" if owns else "decider"} if owned else {}),
            "created_at": now.isoformat(), "version": 1})
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        if named:
            event, title = "provider_succession.requested", f"{leaving} is handing over"
            summary = (f"{leaving} is handing over to {successor.get('full_name') or 'another provider'}. This handover "
                       f"gives them nothing on {horse_name} unless it's accepted.")
        else:
            event, title = "provider_succession.name_requested", f"{leaving} is leaving"
            summary = (f"{leaving} is leaving on {on} and hasn't named anyone to take over. "
                       f"You can name a provider for {horse_name}, now or later.")
        for owner_id in answerers:   # any one of them decides (founder C98, C104)
            if owned:
                handed = yours if owner_id == successor["id"] else "the co-owner they named"
                summary = (f"{leaving} is leaving on {on} and won't hand {horse_name} to {handed}. "
                           f"You can name a provider for {horse_name}, now or later.")
            await in_app_notices.insert_one(db, {
                "id": str(uuid.uuid4()), "user_id": owner_id, "event_id": succession["id"], "barn_id": horse.get("barn_id"),
                "event_type": event, "category": "providers", "title": title, "summary": summary,
                "link": _owner_link(horse_id), "link_label": "Review", "task_id": None,
                "subject_horse_ids": [horse_id], "occurred_at": now.isoformat(), "read_at": None,
                "created_at": now.isoformat()})
        made += 1
        requested.append(horse_id)
    return {**{k: v for k, v in succession.items() if k != "open_key"}, "requests": made,
            "requested_horse_ids": requested}


async def mine(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """The provider's own handovers, with each request's state (no owner ids), and whether START is offered: with
    succession_naming on, while none is open or taking effect and they hold horse grants to hand over."""
    rows = await db[SUCCESSIONS].find({"predecessor_user_id": user.get("id")}, {"_id": 0, "open_key": 0}) \
        .sort("created_at", -1).to_list(50)
    out = []
    for row in rows:
        reqs = []
        for r in await db[REQUESTS].find({"succession_id": row["id"]}, {"_id": 0}).to_list(1000):
            if not r.get("successor_user_id") and request_status(r) == PENDING:   # only these can settle
                r = await settle_unnamed(db, r, await db.horses.find_one({"id": r["horse_id"]}, {"_id": 0}))
            # Whom an owner named is the owner's choice: the departing provider sees only that someone was.
            reqs.append({**_request_view(r), **({"successor_name": None} if r.get("named_by") else {})})
        out.append({**row, "requests": reqs})
    return {"items": out, "can_start": await _may_start(db, user, rows)}


async def _may_start(db, user: Dict[str, Any], rows: Optional[List[Dict[str, Any]]] = None) -> bool:
    """START is offered (and its lookup answers) with succession_naming on, to a provider with horse grants to hand
    over and no handover open or taking effect."""
    if not naming_enabled() or not is_provider_user(user):
        return False
    if rows is None:
        rows = await db[SUCCESSIONS].find({"predecessor_user_id": user.get("id")}, {"_id": 0, "status": 1}).to_list(50)
    if any(row.get("status") in (OPEN, HANDING_OVER) for row in rows):
        return False
    return bool(await provider_grants(db, user))


async def received(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """The horses an owner has handed over to this provider and they still hold, so their page offers earlier records
    only on those. An accepted request stays accepted after the owner ends the access, or the horse is merged, so what
    they hold now is read as their roster reads it. Each horse's own read still checks that the acceptance holds."""
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    rows = await db[REQUESTS].find({"successor_user_id": user.get("id"), "status": ACCEPTED,
                                    **({} if NAMED_PROVIDER_READS_RECORDS else {"named_by": {"$exists": False}})},
                                   {"_id": 0, "horse_id": 1}).sort("decided_at", -1).to_list(500)
    ids = list(dict.fromkeys(row["horse_id"] for row in rows))
    if not ids:
        return {"horses": []}
    held = await db.horses.find({"$and": [grant_horse_filter(await provider_grants(db, user)), NOT_MERGED, {"id": {"$in": ids}}]},
                                {"_id": 0, "id": 1, "name": 1}).to_list(len(ids))
    names = {horse["id"]: horse.get("name") for horse in held}
    return {"horses": [{"id": horse_id, "name": names[horse_id]} for horse_id in ids if horse_id in names]}


async def cancel(db, user: Dict[str, Any], succession_id: str) -> Dict[str, Any]:
    row = await db[SUCCESSIONS].find_one({"id": succession_id, "predecessor_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Handover not found")
    result = await db[SUCCESSIONS].update_one({"id": succession_id, "status": OPEN},
                                              {"$set": {"status": CANCELLED, "open_key": None,
                                                        "cancelled_at": _now().isoformat()}})
    if result.matched_count != 1:
        raise HTTPException(409, "This handover is not open.")
    now = _now()
    stale = (now - timedelta(seconds=CLAIM_SECONDS)).isoformat()
    result = await db[REQUESTS].update_many(
        {"succession_id": succession_id,
         "$or": [{"status": PENDING}, {"status": ACCEPTING, "claimed_at": {"$lt": stale}}]},
        {"$set": {"status": WITHDRAWN, "decided_at": now.isoformat()}, "$inc": {"version": 1}})
    return {"id": succession_id, "status": CANCELLED, "withdrawn": result.modified_count}


async def owner_requests(db, user: Dict[str, Any], horse_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """The requests on the horses this person answers for: every owner's (founder C98) and a minor owner's verified
    guardian's (C104). A sale ends a request, so the owner who was asked must still own the horse. For one horse (the
    horse's page, on every view) it reads only that horse's, in any state, and each row is checked on it below."""
    if horse_id is not None:
        return await _shown(db, user, await db[REQUESTS].find({"horse_id": horse_id}, {"_id": 0}).sort("created_at", -1).to_list(200))
    # An owner record the horse names is theirs too (FF-07-R001), and they're told about it. So are the horses of a
    # minor they hold an active guardian link to, in any barn (directly or through an owner record); each row is
    # still checked on its own horse below.
    from core import care_item_instructions as cii   # at call time: test harnesses stub core modules
    people = sorted({user.get("id"), *await cii.guardian_ward_ids(db, user)} - {None})
    records = await db.owners.find({"$or": [{field: {"$in": people}} for field in hlg.fd08.RECORD_PEOPLE_FIELDS]},
                                   {"_id": 0, "id": 1}).to_list(1000) if people else []
    clause = [c for person in [*people, *(r["id"] for r in records)] for c in owner_clause(person)["$or"]]
    owned = await db.horses.find({"$or": clause}, {"_id": 0, "id": 1}).to_list(1000) if clause else []
    query: Dict[str, Any] = {"horse_id": {"$in": sorted(h["id"] for h in owned)}}
    return await _shown(db, user, await db[REQUESTS].find(query, {"_id": 0}).sort("created_at", -1).to_list(200))


async def _raw_held(db, row: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """While the handover is still open, the departing provider's own access it would end (an unexpired ledger grant,
    or an assignment naming them) still stands where provider_grants can't see it now (a barn disabled for a while,
    their role changed for a while): nothing is final yet. Once it has taken effect, nothing is "for now"."""
    succession = await db[SUCCESSIONS].find_one({"id": row.get("succession_id")}, {"_id": 0, "status": 1}) or {}
    if succession.get("status") != OPEN:
        return False
    pid, mine = row.get("predecessor_user_id"), {"horse_id": horse["id"], "status": hlg.STATUS_ACTIVE}
    async for grant in db[hlg.COLLECTION].find({**mine, "grantee_user_id": pid, "grant_type": hlg.GRANT_TYPE,
                                                "category": hlg.CATEGORY_PROVIDER}, {"_id": 0}):
        if hlg.effective_status(grant) == hlg.STATUS_ACTIVE:
            return True
    return bool(await db.horse_provider_assignments.find_one({**mine, "provider_user_id": pid}, {"_id": 1}))


async def settle_unnamed(db, row: Dict[str, Any], horse: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """A request naming nobody is withdrawn when read, so nobody is left waiting on it, once the horse was sold (a sale
    ends a request, as a named one's) or its departing provider has lost the horse (the owner or the barn ended
    their access), as naming it would."""
    if row.get("successor_user_id") or request_status(row) != PENDING or not horse:
        return row
    sold = not await hlg.owns_in_own_right(db, {"id": row.get("owner_user_id")}, horse)
    if not sold:
        if await _no_premise(db, row, horse) != NO_PREDECESSOR or await _raw_held(db, row, horse):
            return row
        # Asked again: a handover pass that claimed or ended things since the first answer makes it nameable, not gone.
        if await _no_premise(db, row, horse) != NO_PREDECESSOR:
            return row
    await db[REQUESTS].update_one({"id": row["id"], "version": row.get("version"), "status": PENDING,
                                   "successor_user_id": None},
                                  {"$set": {"status": WITHDRAWN, "decided_at": _now().isoformat()}, "$inc": {"version": 1}})
    return await db[REQUESTS].find_one({"id": row["id"]}, {"_id": 0}) or row


async def _shown(db, user: Dict[str, Any], rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    oldest = (_now() - timedelta(days=CLOSED_SHOWN_DAYS)).isoformat()
    for row in rows:
        if request_status(row) not in (PENDING, ACCEPTING) and (row.get("decided_at") or row.get("expires_at") or "") < oldest:
            continue
        horse = await db.horses.find_one({"id": row["horse_id"]}, {"_id": 0})
        row = await settle_unnamed(db, row, horse)
        if horse and await hlg.owns_in_own_right(db, {"id": row.get("owner_user_id")}, horse) \
                and (await hlg.owns_in_own_right(db, user, horse) or await hlg.decides_as_owner(db, user, horse)):
            # The successor never reads who decided, even from the owner side.
            view = _request_view(row, for_owner=user.get("id") != row.get("successor_user_id"))
            if row.get("not_handed_to"):   # never the successor's id: only whether it's this reader, and why
                view.update({"not_handed_as": row.get("not_handed_as"), "named_you": user.get("id") == row["not_handed_to"]})
            out.append({**view, **await _choice(db, user, row, horse)})
    return out


async def answers_for(db, user: Dict[str, Any], row: Dict[str, Any], horse: Dict[str, Any]) -> Optional[str]:
    """Why this person can't answer this request, or None if they can: who ``decide`` lets answer."""
    if not await hlg.decides_as_owner(db, user, horse):
        return MINOR_REFUSAL if row.get("successor_user_id") else MINOR_NAMING_REFUSAL
    if user.get("id") == row.get("successor_user_id"):
        return SUCCESSOR_REFUSAL
    return None


async def _premise(db, row: Dict[str, Any], horse: Dict[str, Any]) -> Optional[str]:
    """Why accepting still stands: the departing provider still has this horse, or this handover ended their access."""
    predecessor = await db.users.find_one({"id": row["predecessor_user_id"]}, {"_id": 0})
    if predecessor and any(g.get("horse_id") == horse["id"] for g in await provider_grants(db, predecessor)):
        return "predecessor_access"
    if await ended_by(db, row["succession_id"], row["predecessor_user_id"], [horse["id"]]):
        return "ended_by_handover"
    return None


async def _no_premise(db, row: Dict[str, Any], horse: Dict[str, Any]) -> Optional[str]:
    """Why nothing can be handed over on this horse now (accepting or naming), in ``decide``'s words, or None."""
    if not await _premise(db, row, horse):
        succession = await db[SUCCESSIONS].find_one({"id": row["succession_id"]}, {"_id": 0, "status": 1}) or {}
        return TAKING_EFFECT if succession.get("status") == HANDING_OVER else NO_PREDECESSOR
    return None


async def _cannot_accept(db, row: Dict[str, Any], horse: Dict[str, Any]) -> Optional[str]:
    """What ``decide`` would refuse an accept for, in its words, so the page never offers one that would fail."""
    refused = await _no_premise(db, row, horse)
    if refused:
        return refused
    try:
        successor = await _current_provider(db, row["successor_user_id"])
    except HTTPException:
        return SUCCESSOR_CANT_HOLD
    if (successor.get("role") or "").strip().lower() not in hlg.GRANTEE_ROLES[hlg.CATEGORY_PROVIDER]:
        return SUCCESSOR_CANT_HOLD
    return SUCCESSOR_OWNS if await hlg.owns_in_own_right(db, successor, horse) else None


async def _access_ends_on(db, row: Dict[str, Any]) -> Optional[str]:
    """The day the handover ends the departing provider's own access to this horse, while it still has that to end:
    their ledger grant or their assignment. Access through a practice listing doesn't end here."""
    today = _now().date().isoformat()
    succession = await db[SUCCESSIONS].find_one({"id": row["succession_id"]}, {"_id": 0, "status": 1}) or {}
    if succession.get("status") != OPEN or (row.get("handover_on") or "") < today:
        return None
    mine = {"horse_id": row["horse_id"], "status": hlg.STATUS_ACTIVE}
    grants = await db[hlg.COLLECTION].find({**mine, "grantee_user_id": row["predecessor_user_id"], "grant_type": hlg.GRANT_TYPE,
                                            "category": hlg.CATEGORY_PROVIDER}, {"_id": 0}).to_list(20)
    held = any(hlg.effective_status(g) == hlg.STATUS_ACTIVE for g in grants) \
        or await db.horse_provider_assignments.find_one({**mine, "provider_user_id": row["predecessor_user_id"]}, {"_id": 1})
    return row.get("handover_on") if held else None


async def _choice(db, user: Dict[str, Any], row: Dict[str, Any], horse: Dict[str, Any]) -> Dict[str, Any]:
    """What this person may do about this request, by the checks ``decide`` applies, so the page never works it out.
    Why not is said while the request waits. A provider's own words don't reach a minor, who gets no guardian copy."""
    why = await answers_for(db, user, row, horse)
    out = {"can_decide": False, "can_accept": False, "cannot_decide_reason": None, "cannot_accept_reason": None,
           "can_name": False, "cannot_name_reason": None, "chose_later": user.get("id") in (row.get("later_by") or []),
           "access_ends_on": None, **({"note": None} if why in (MINOR_REFUSAL, MINOR_NAMING_REFUSAL) else {})}
    if request_status(row) != PENDING:
        return out
    if not row.get("successor_user_id"):   # nobody named: this person may name one (founder, 8 Nov 2026)
        if why:
            return {**out, "cannot_decide_reason": why}
        if not naming_enabled():   # switched off since: nothing to offer, and the bell doesn't ask
            return {**out, "cannot_decide_reason": NAMING_OFF}
        refused = await _no_premise(db, row, horse)
        if refused == NO_PREDECESSOR:   # for now, while their own access still stands unseen; or for good
            if await _raw_held(db, row, horse):
                refused = NOT_RIGHT_NOW
            else:   # asked again, as settle_unnamed does: a pass landing meanwhile makes it nameable
                refused = await _no_premise(db, row, horse)
                refused = NOTHING_TO_HAND_OVER if refused == NO_PREDECESSOR else refused
        return {**out, "can_decide": True, "can_name": not refused, "cannot_name_reason": refused,
                "access_ends_on": None if refused else await _access_ends_on(db, row)}
    refused = await _cannot_accept(db, row, horse)
    if not refused:   # exactly what accepting issues, for everyone reading them
        successor = await _current_provider(db, row["successor_user_id"])
        out["grant_terms"] = _terms(await _issued_redactions(db, row, horse, successor))
    if why:
        return {**out, "cannot_decide_reason": why}
    return {**out, "can_decide": True, "can_accept": not refused, "cannot_accept_reason": refused,
            "access_ends_on": await _access_ends_on(db, row)}


async def _held_on_terms(db, row: Dict[str, Any], horse: Dict[str, Any], successor_id: str, user_id: str) -> Optional[str]:
    """The id of this owner's own provider grant to the successor that already gives what accepting would, or None.
    Only this owner's own grant counts (another grantor's may end on its own), and only on the terms the owner was
    shown (P3a, P3b): no end date, and no fewer redactions; and only where it reaches the horse: one left at a barn the
    horse moved from gives no access here."""
    held = await db[hlg.COLLECTION].find_one(
        {"horse_id": horse["id"], "grant_type": hlg.GRANT_TYPE, "category": hlg.CATEGORY_PROVIDER,
         "grantee_user_id": successor_id, "granted_by_user_id": user_id, "status": hlg.STATUS_ACTIVE},
        {"_id": 0, "id": 1, "status": 1, "ends_at": 1, "redactions": 1, "barn_id": 1})
    if held and hlg.effective_status(held) == hlg.STATUS_ACTIVE and not held.get("ends_at") \
            and set(hlg.provider_hides(row.get("redactions") or [])) <= set(held.get("redactions") or []) \
            and held.get("barn_id") in (None, "", horse.get("barn_id")):
        return held["id"]
    return None


async def decide(db, user: Dict[str, Any], request_id: str, *, decision: str, request=None) -> Dict[str, Any]:
    """Any one of the horse's owners, or a minor owner's verified guardian, accepts (their own provider grant to the
    successor) or declines (founder C98, C104). The request names who decided."""
    if decision not in ("accept", "decline"):
        raise HTTPException(422, "decision is accept or decline.")
    row = await db[REQUESTS].find_one({"id": request_id}, {"_id": 0})
    horse = await db.horses.find_one({"id": row["horse_id"]}, {"_id": 0}) if row else None
    # A sale ends the request: the owner who was asked must still own the horse.
    if not row or not horse or not await hlg.owns_in_own_right(db, {"id": row.get("owner_user_id")}, horse):
        raise HTTPException(404, "Request not found")
    # FF-07-R001: deciding sets the owner's own ledger access, which a known minor owner does not do.
    why = await answers_for(db, user, row, horse)
    if why in (MINOR_REFUSAL, MINOR_NAMING_REFUSAL):
        if not await hlg.owns_in_own_right(db, user, horse):
            raise HTTPException(404, "Request not found")
        raise HTTPException(403, why)
    if why:
        raise HTTPException(409, why)
    if request_status(row) != PENDING:
        raise HTTPException(409, "This request is no longer waiting for you.")
    if not row.get("successor_user_id"):
        raise HTTPException(409, NAME_FIRST)
    succession = await db[SUCCESSIONS].find_one({"id": row["succession_id"]}, {"_id": 0, "status": 1, "id": 1})
    if (succession or {}).get("status") not in (OPEN, HANDING_OVER, HANDED_OVER):
        raise HTTPException(409, "The provider cancelled this handover.")
    premise = None
    if decision == "accept":
        premise = await _premise(db, row, horse)
        if not premise and succession.get("status") == HANDING_OVER:   # the pass is mid-way: ask again shortly
            raise HTTPException(409, TAKING_EFFECT)
        if not premise:   # the owner (or the barn) ended the predecessor's access before the handover
            await db[REQUESTS].update_one({"id": request_id, "version": row["version"]},
                                          {"$set": {"status": WITHDRAWN, "decided_at": _now().isoformat()},
                                           "$inc": {"version": 1}})
            raise HTTPException(409, NO_PREDECESSOR)
    updates: Dict[str, Any] = {"status": DECLINED if decision == "decline" else ACCEPTED,
                               "decided_at": _now().isoformat(), "decided_by": user["id"],
                               "decided_by_name": user.get("full_name"),
                               "owners_at_decision": await hlg.other_owner_ids(db, horse, None)}
    if premise:
        updates["premise"] = premise
    if decision == "accept":
        successor = await _current_provider(db, row["successor_user_id"])
        if (successor.get("role") or "").strip().lower() not in hlg.GRANTEE_ROLES[hlg.CATEGORY_PROVIDER]:
            raise HTTPException(409, SUCCESSOR_CANT_HOLD)
        if await hlg.owns_in_own_right(db, successor, horse):
            raise HTTPException(409, SUCCESSOR_OWNS)
        held = await _held_on_terms(db, row, horse, successor["id"], user["id"])
        if held:
            updates["grant_id"] = held   # they already hold the owner's grant; nothing new is issued
        else:
            # Claim the request first, so two accepts never issue two grants.
            claim = await db[REQUESTS].update_one(
                {"id": request_id, "status": row["status"], "version": row["version"]},
                {"$set": {"status": ACCEPTING, "claimed_at": _now().isoformat()}, "$inc": {"version": 1}})
            if claim.matched_count != 1:
                raise HTTPException(409, "This request changed. Reload it and try again.")
            claimed = row["version"] + 1
            try:
                redactions = await _issued_redactions(db, row, horse, successor)
                doc = await hlg.grant(db, horse=horse, grantor=user,
                                      grantor_kind=hlg.grantor_role(user, horse, owner=True),
                                      category=hlg.CATEGORY_PROVIDER, grantee=successor, grantee_email=None,
                                      redactions=redactions, ends_at=None,
                                      note=f"Handover from {row.get('predecessor_name') or 'the previous provider'}",
                                      request=request, carried=True, brought_in_via="succession")
            except Exception:   # release the claim, so the owner can try again
                await db[REQUESTS].update_one({"id": request_id, "status": ACCEPTING, "version": claimed},
                                              {"$set": {"status": PENDING}, "$inc": {"version": 1}})
                raise
            updates["grant_id"] = doc["id"]
            # Pinned to this claim, so a slow accept never overwrites a claim another retook.
            await db[REQUESTS].update_one({"id": request_id, "status": ACCEPTING, "version": claimed},
                                          {"$set": updates, "$inc": {"version": 1}})
            await _tell_successor(db, successor["id"], horse, row)
            await _tell_other_owners(db, horse, row, user, "named" if row.get("named_by") else "accepted")
            return _request_view(await db[REQUESTS].find_one({"id": request_id}, {"_id": 0}), for_owner=True)
    result = await db[REQUESTS].update_one({"id": request_id, "status": row["status"], "version": row["version"]},
                                           {"$set": updates, "$inc": {"version": 1}})
    if result.matched_count != 1:
        raise HTTPException(409, "This request changed. Reload it and try again.")
    if decision == "accept":   # they already held this owner's grant, and now the old provider's records too
        await _tell_successor(db, successor["id"], horse, row)
    outcome = ("named" if row.get("named_by") else "accepted") if decision == "accept" else "declined"
    await _tell_other_owners(db, horse, row, user, outcome)
    return _request_view(await db[REQUESTS].find_one({"id": request_id}, {"_id": 0}), for_owner=True)


async def _open_unnamed(db, user: Dict[str, Any], request_id: str):
    """The request and horse for naming or choosing later, refused as ``decide`` refuses, plus: nobody named yet."""
    if not naming_enabled():
        raise HTTPException(404, "Not found")
    row = await db[REQUESTS].find_one({"id": request_id}, {"_id": 0})
    horse = await db.horses.find_one({"id": row["horse_id"]}, {"_id": 0}) if row else None
    if not row or not horse or not await hlg.owns_in_own_right(db, {"id": row.get("owner_user_id")}, horse):
        raise HTTPException(404, "Request not found")
    why = await answers_for(db, user, row, horse)
    if why in (MINOR_REFUSAL, MINOR_NAMING_REFUSAL):
        if not await hlg.owns_in_own_right(db, user, horse):
            raise HTTPException(404, "Request not found")
        raise HTTPException(403, why)
    if why:
        raise HTTPException(409, why)
    if request_status(row) != PENDING:
        raise HTTPException(409, "This request is no longer waiting for you.")
    if row.get("successor_user_id"):
        raise HTTPException(409, ALREADY_NAMED)
    return row, horse


async def _nameable(db, user: Dict[str, Any], row: Dict[str, Any], horse: Dict[str, Any],
                    provider_id: Any) -> Dict[str, Any]:
    """The provider this person may name on this request: current, able to hold a provider grant, not the one leaving,
    not an owner of the horse (directly or on an owner record), and not the person naming (a guardian who is a
    provider: as a successor never answers their own handover). Owning is checked before self: it's the answer for anyone."""
    named = await _current_provider(db, provider_id)
    if named["id"] == row.get("predecessor_user_id"):
        raise HTTPException(422, NOT_THE_PREDECESSOR)
    if (named.get("role") or "").strip().lower() not in hlg.GRANTEE_ROLES[hlg.CATEGORY_PROVIDER]:
        raise HTTPException(409, SUCCESSOR_CANT_HOLD)
    if await hlg.owns_in_own_right(db, named, horse):   # an owner, directly or on an owner record, isn't its provider
        raise HTTPException(409, SUCCESSOR_OWNS)
    if named["id"] == user.get("id"):
        raise HTTPException(422, NOT_YOURSELF)
    return named


async def find_successor(db, user: Dict[str, Any], email: Any) -> Dict[str, Any]:
    """For a departing provider's START form: the provider an email belongs to, by name, to confirm first."""
    if not naming_enabled():
        raise HTTPException(404, "Not found")
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    if not await _may_start(db, user):   # only while they could start a handover
        raise HTTPException(409, "You can look someone up only while you can start a handover.")
    found = await find_provider(db, email, user)
    if found["user_id"] == user.get("id"):
        raise HTTPException(422, "Name someone other than yourself.")
    return found


async def find_for_request(db, user: Dict[str, Any], request_id: str, email: Any) -> Dict[str, Any]:
    """For one who may name on this request: the provider an email belongs to, by name, to confirm first, with exactly
    what naming them issues (the redactions accepting would hide, for them)."""
    row, horse = await _open_unnamed(db, user, request_id)
    found = await find_provider(db, email, user)
    named = await _nameable(db, user, row, horse, found["user_id"])
    return {"user_id": named["id"], "name": named.get("full_name"),
            "grant_terms": _terms(await _issued_redactions(db, row, horse, named))}


async def name(db, user: Dict[str, Any], request_id: str, provider_id: Any, *, request=None) -> Dict[str, Any]:
    """Any one who decides for the horse names a provider: accepting a handover to them, with what accepting gives. The
    provider is set and the request claimed in one step, so no accept, decline or second naming acts on it meanwhile,
    and a failure puts back only what this call wrote."""
    row, horse = await _open_unnamed(db, user, request_id)
    refused = await _no_premise(db, row, horse)
    if refused == NO_PREDECESSOR:   # closed for good only as reading it would close it
        settled = await settle_unnamed(db, row, horse)
        raise HTTPException(409, NOTHING_TO_HAND_OVER if settled.get("status") == WITHDRAWN else NOT_RIGHT_NOW)
    if refused:
        raise HTTPException(409, refused)
    succession = await db[SUCCESSIONS].find_one({"id": row["succession_id"]}, {"_id": 0, "status": 1}) or {}
    if succession.get("status") not in (OPEN, HANDING_OVER, HANDED_OVER):
        raise HTTPException(409, "The provider cancelled this handover.")
    named = await _nameable(db, user, row, horse, provider_id)
    at = _now().isoformat()
    claim = await db[REQUESTS].update_one(
        {"id": request_id, "version": row["version"], "status": row["status"], "successor_user_id": None},
        {"$set": {"successor_user_id": named["id"], "successor_name": named.get("full_name"), "named_by": user["id"],
                  "named_at": at, "status": ACCEPTING, "claimed_at": at}, "$inc": {"version": 1}})
    if claim.matched_count != 1:
        raise HTTPException(409, "This request changed. Reload it and try again.")
    claimed = row["version"] + 1
    row = {**row, "successor_user_id": named["id"], "successor_name": named.get("full_name"), "named_by": user["id"]}
    try:
        grant_id = await _held_on_terms(db, row, horse, named["id"], user["id"])
        if not grant_id:
            doc = await hlg.grant(db, horse=horse, grantor=user, grantor_kind=hlg.grantor_role(user, horse, owner=True),
                                  category=hlg.CATEGORY_PROVIDER, grantee=named, grantee_email=None,
                                  redactions=await _issued_redactions(db, row, horse, named), ends_at=None,
                                  note=f"Named to take over from {row.get('predecessor_name') or 'the previous provider'}",
                                  request=request, carried=True, brought_in_via="succession")
            grant_id = doc["id"]
    except Exception:
        # Not handed over: nobody is named, so this owner, or another, can name again. Only this call's claim.
        await db[REQUESTS].update_one({"id": request_id, "status": ACCEPTING, "version": claimed},
                                      {"$set": {"status": PENDING, "successor_user_id": None, "successor_name": None},
                                       "$unset": {"named_by": "", "named_at": "", "claimed_at": ""}, "$inc": {"version": 1}})
        raise
    done = await db[REQUESTS].update_one({"id": request_id, "status": ACCEPTING, "version": claimed}, {"$set": {
        "status": ACCEPTED, "decided_at": _now().isoformat(), "decided_by": user["id"],
        "decided_by_name": user.get("full_name"), "owners_at_decision": await hlg.other_owner_ids(db, horse, None),
        "premise": await _premise(db, row, horse), "grant_id": grant_id}, "$inc": {"version": 1}})
    if done.matched_count != 1:   # a stale claim was retaken meanwhile; the grant stands and is this owner's
        raise HTTPException(409, "This request changed. Reload it and try again.")
    final = await db[REQUESTS].find_one({"id": request_id}, {"_id": 0})
    await _tell_successor(db, named["id"], horse, final)
    await _tell_other_owners(db, horse, final, user, "named")
    return _request_view(final, for_owner=True)


async def later(db, user: Dict[str, Any], request_id: str) -> Dict[str, Any]:
    """This person will name one later: the question stops asking them, and the request stays open for any of them."""
    row, horse = await _open_unnamed(db, user, request_id)
    await db[REQUESTS].update_one({"id": request_id, "successor_user_id": None}, {"$addToSet": {"later_by": user["id"]}})
    row = await db[REQUESTS].find_one({"id": request_id}, {"_id": 0})
    return {**_request_view(row, for_owner=True), **await _choice(db, user, row, horse)}


def _owner_link(horse_id: str) -> str:
    return f"/owner/horses/{horse_id}#provider-handover"


async def _answerers(db, horse: Dict[str, Any], *skip: Optional[str]) -> List[str]:
    """Who's told about a request: everyone ``decide`` lets answer, by its own check, so told and can answer stay the
    same people: the horse's owners and a minor owner's verified guardians (founder C98, C104), and never a minor."""
    from core.provider_dormancy import deciders   # read when used: it needs nothing from here, and neither order may
    people = (set(await hlg.other_owner_ids(db, horse, None)) | set(await deciders(db, horse))) - set(skip)
    rows = await db.users.find({"id": {"$in": sorted(p for p in people if p)}}, {"_id": 0}).to_list(len(people) or 1)
    return sorted([row["id"] for row in rows if principal_is_current(row) and await hlg.decides_as_owner(db, row, horse)])


async def _notify(db, user_id: str, row: Dict[str, Any], title: str, summary: str, *,
                  event: str = "provider_succession.accepted", link: str = "/service-provider/horses",
                  link_label: str = "Open") -> None:
    now = _now().isoformat()
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    await in_app_notices.insert_one(db, {
        "id": str(uuid.uuid4()), "user_id": user_id, "event_id": row["succession_id"], "barn_id": row.get("barn_id"),
        "event_type": event, "category": "providers", "title": title, "summary": summary,
        "link": link, "link_label": link_label, "task_id": None,
        "subject_horse_ids": [row["horse_id"]] if row.get("horse_id") else [], "occurred_at": now, "read_at": None,
        "created_at": now})


async def _tell_successor(db, successor_id: str, horse: Dict[str, Any], row: Dict[str, Any]) -> None:
    """Never who decided: a grant may hide the owner, and a guardian isn't named to a provider. The horse is in the
    summary: it's all the bell shows, and a handover covers many."""
    name = horse.get("name") or "a horse"
    current, before = {**row, "barn_id": horse.get("barn_id") or row.get("barn_id")}, row.get("predecessor_name") or "the previous provider"
    if row.get("named_by"):   # the owner chose them: no handover had named them
        await _notify(db, successor_id, current, f"You're the new provider for {name}",
                      f"The owner named you to take over from {before} for {name}.")
        return
    await _notify(db, successor_id, current, f"Handover accepted for {name}",
                  f"The owner accepted the handover from {before} for {name}.")


async def _tell_other_owners(db, horse: Dict[str, Any], row: Dict[str, Any], user: Dict[str, Any], outcome: str) -> None:
    """One decision stands for every owner (founder C98), so the others are told who made it, in the summary: it's
    all the bell shows."""
    name = user.get("full_name") or "A co-owner"
    horse_name = horse.get("name") or "your horse"
    current = {**row, "barn_id": horse.get("barn_id") or row.get("barn_id")}   # the barn the horse's page opens in
    before, after = row.get("predecessor_name") or "the previous provider", row.get("successor_name") or "the new provider"
    for owner_id in await _answerers(db, horse, user.get("id"), row.get("successor_user_id")):
        if outcome == "named":
            title, summary = (f"{name} named a new provider for {horse_name}",
                              f"{name} named {after} to take over from {before} for {horse_name}.")
        else:
            title, summary = (f"{name} {outcome} the handover for {horse_name}",
                              f"{name} {outcome} the handover from {before} to {after} for {horse_name}.")
        await _notify(db, owner_id, current, title, summary, event=f"provider_succession.{outcome}_by_owner",
                      link=_owner_link(horse["id"]), link_label="Review")


def _handover_start(row: Dict[str, Any]) -> str:
    """The handover date's first moment (UTC); grants made from then on are not the predecessor's to end."""
    return datetime.combine(date.fromisoformat(row["handover_on"]), datetime.min.time(), timezone.utc).isoformat()


async def run_handovers(db, now: Optional[datetime] = None) -> Dict[str, int]:
    """One pass: end the predecessor's own grants on every handover whose date has come."""
    current = now or _now()
    counts = {"handed_over": 0, "grants_ended": 0, "error": 0}
    due = await db[SUCCESSIONS].find({"status": {"$in": [OPEN, HANDING_OVER]},
                                      "handover_on": {"$lte": current.date().isoformat()}},
                                     {"_id": 0}).sort("handover_on", 1).to_list(500)
    for row in due:
        try:
            counts["grants_ended"] += await _hand_over(db, row, current)
            counts["handed_over"] += 1
        except Exception:   # one handover's failure is recorded and the pass carries on (it is retried next pass)
            logger.exception("Provider succession handover %s failed", row.get("id"))
            await db[SUCCESSIONS].update_one({"id": row["id"]}, {"$set": {"last_error_at": current.isoformat()}})
            counts["error"] += 1
    return counts


def _reason(succession_id: str) -> str:
    return f"{HANDOVER_REASON}:{succession_id}"


def _assignments_of(pid: str, before: str) -> Dict[str, Any]:
    return {"provider_user_id": pid,
            "$or": [{"created_at": {"$lt": before}}, {"created_at": {"$exists": False}}, {"created_at": None}]}


def _ran_out_first(grant: Dict[str, Any]) -> bool:
    """A grant that had run out by the time the pass revoked it ended on its own (read as effective_status reads it):
    the same answer every read before the pass gave, so reading early or late never changes the outcome."""
    def when(value: Any) -> Optional[datetime]:
        return hlg.parse_iso(value.isoformat() if isinstance(value, datetime) else value)
    ends, revoked = when(grant.get("ends_at")), when(grant.get("revoked_at"))
    return bool(ends and revoked and ends <= revoked)


async def ended_by(db, succession_id: str, predecessor_id: str, horse_ids: Optional[List[str]] = None) -> List[str]:
    """The horses whose predecessor grant this handover itself ended, read from the grant records (so a
    retried or interrupted pass, or a request made while it ran, sees the same answer)."""
    only = {"horse_id": {"$in": horse_ids}} if horse_ids is not None else {}
    # A grant that had already run out when the pass revoked it ended on its own, not by this handover.
    ledger = [g["horse_id"] for g in await db[hlg.COLLECTION].find({
        "grantee_user_id": predecessor_id, "category": hlg.CATEGORY_PROVIDER, "status": hlg.STATUS_REVOKED,
        "revoke_reason": _reason(succession_id), **only}, {"_id": 0, "horse_id": 1, "ends_at": 1, "revoked_at": 1}).to_list(5000)
        if not _ran_out_first(g)]
    rows = await db.horse_provider_assignments.distinct("horse_id", {
        "provider_user_id": predecessor_id, "status": "revoked", "revoked_reason": HANDOVER_REASON,
        "succession_id": succession_id, **only})
    return sorted({h for h in ledger + rows if h})


async def _hand_over(db, row: Dict[str, Any], current: datetime) -> int:
    # Claim it first, so a cancel never races the ending of grants (cancel needs OPEN). The open key stays
    # until the handover is done, so no second handover can start while this one runs.
    claim = await db[SUCCESSIONS].update_one({"id": row["id"], "status": {"$in": [OPEN, HANDING_OVER]}},
                                             {"$set": {"status": HANDING_OVER}})
    if claim.matched_count != 1:
        return 0
    pid = row["predecessor_user_id"]
    before = _handover_start(row)
    ended = 0
    ledger = await db[hlg.COLLECTION].find(
        {"grantee_user_id": pid, "grant_type": hlg.GRANT_TYPE, "category": hlg.CATEGORY_PROVIDER,
         "status": hlg.STATUS_ACTIVE,
         "$or": [{"created_at": {"$lt": before}}, {"created_at": {"$exists": False}}, {"created_at": None}]},
        {"_id": 0, "id": 1}).to_list(2000)
    for listed in ledger:
        # Re-read each grant just before ending it: one the owner revoked meanwhile is theirs, and stays so.
        fresh = await db[hlg.COLLECTION].find_one({"id": listed["id"], "status": hlg.STATUS_ACTIVE}, {"_id": 0})
        if fresh:
            await hlg.revoke(db, grant_row=fresh, actor=SYSTEM_ACTOR, reason=_reason(row["id"]), now=current)
            ended += 1
    mine = {**_assignments_of(pid, before), "status": "active"}
    result = await db.horse_provider_assignments.update_many(mine, {"$set": {
        "status": "revoked", "revoked_at": current.isoformat(), "revoked_reason": HANDOVER_REASON,
        "succession_id": row["id"]}})
    ended += result.modified_count
    horses = await ended_by(db, row["id"], pid)
    done = await db[SUCCESSIONS].update_one({"id": row["id"], "status": HANDING_OVER}, {"$set": {
        "status": HANDED_OVER, "open_key": None, "handed_over_at": current.isoformat(), "ended_horse_ids": horses}})
    if done.modified_count != 1:   # an overlapping pass finished it first and told the predecessor
        return ended
    day = date.fromisoformat(row["handover_on"])
    on = f"{day:%b} {day.day}, {day.year}"
    waiting = await db[REQUESTS].find({"succession_id": row["id"], "horse_id": {"$in": horses},
                                       "status": {"$in": [PENDING, ACCEPTING]}},
                                      {"_id": 0, "successor_user_id": 1, "named_by": 1}).to_list(len(horses)) if horses else []
    if horses:
        summary = f"Grants naming you on {len(horses)} horse(s) ended on {on} (access through a practice listing is not changed)."
        # Promise only what an owner can still do, by each request: a horse the successor owns names nobody, and a row
        # an owner is naming someone on right now (named_by) isn't this handover's successor waiting to be accepted.
        accept = any(w.get("successor_user_id") and not w.get("named_by") for w in waiting)
        if accept:
            summary += f" Owners can still accept {row['successor_name'] or 'your successor'}."
        if naming_enabled() and any(not w.get("successor_user_id") for w in waiting):   # only while naming is on
            summary += " Where nobody is named, owners can still name a new provider." if accept else " Owners can still name a new provider."
    else:   # nothing of their own was left to end
        summary = f"Your handover date, {on}, has passed. None of your own access to a horse was left to end."
    await _notify(db, pid, {"succession_id": row["id"], "horse_id": None}, "Your handover took effect", summary,
                  event="provider_succession.handed_over", link="/dashboard/service-provider")   # their handover panel
    return ended


# --- section C.3: the successor's labelled read, per accepted horse -------------------------------

NOTE_FIELDS = ("id", "horse_id", "category", "title", "visit_date", "follow_up_due", "created_at")   # as _safe_note


async def predecessor_records(db, user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
    """The predecessor's own records on one horse whose owner accepted the handover to this provider."""
    from core import provider_documents as pdocs
    from core import provider_visits as pv
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    horse = await require_provider_horse_access(db, user, horse_id)   # as this provider may see it (redacted)
    stored = await db.horses.find_one({"id": horse_id}, {"_id": 0}) or {}   # owner and barn, never returned
    accepted = await db[REQUESTS].find({"horse_id": horse_id, "successor_user_id": user.get("id"), "status": ACCEPTED,
                                        **({} if NAMED_PROVIDER_READS_RECORDS else {"named_by": {"$exists": False}})},
                                       {"_id": 0}).sort("decided_at", -1).to_list(20)
    barn = {"barn_id": stored.get("barn_id")}
    handovers, seen, visits_here = [], set(), None
    for req in accepted:
        pid = req.get("predecessor_user_id")
        grant = (await db[hlg.COLLECTION].find_one({"id": req["grant_id"]}, {"_id": 0})
                 if req.get("grant_id") else None)
        if pid in seen or not grant or hlg.effective_status(grant) != hlg.STATUS_ACTIVE:
            continue   # the owner has since ended what they accepted
        if grant.get("horse_id") != horse_id or grant.get("barn_id") != stored.get("barn_id"):
            continue   # the accepted grant no longer reaches the horse where it is now
        agreed = req.get("owners_at_decision") or [req.get("owner_user_id")]
        if not any([await hlg.owns_in_own_right(db, {"id": uid}, stored) for uid in agreed]):
            continue   # sold since: the new owner never agreed
        seen.add(pid)
        name = req.get("predecessor_name") or "the previous provider"
        if visits_here is None:
            # This barn, this horse's part only, with what the predecessor typed on each result: the owner's
            # acceptance of the handover is their approval to share it (founder B17; lead, 31 Oct 2026).
            visits_here = await pv.for_horse(db, stored, owner=False, provider_words=True)
        # Never who made the predecessor's rows or their practice (lead, 9 Nov 2026): nobody decided the successor
        # reads it, and no screen does.
        from core.authorship import AUTHOR_FIELDS
        unshown = {"provider_user_id", "request_id", "attribution", *AUTHOR_FIELDS}
        visits = [{**{k: v for k, v in row.items() if k not in unshown},
                   "result": _strip_result(row.get("result")),
                   "result_history": [_strip_result(r) for r in row.get("result_history") or []]}
                  for row in visits_here if row.get("provider_user_id") == pid]
        # With any profile merged into this horse, whose notes stay there (C93; lead, 11 Nov 2026), where its merge
        # would have moved them; this barn's only, as before.
        from core.horse_merge_preview import merged_away
        merged = await merged_away(db, horse_id)
        noted = {"$or": [{"horse_id": horse_id}, *merged]} if merged else {"horse_id": horse_id}
        notes = await db.provider_visit_notes.find({"provider_user_id": pid, **noted, **barn},
                                                   {"_id": 0}).sort("created_at", -1).to_list(200)
        docs = await db[pdocs.COLLECTION].find(
            {"provider_user_id": pid, "horse_id": horse_id, **barn, "status": pdocs.STATUS_UPLOADED,
             "kind": {"$ne": pdocs.INVOICE_KIND},   # owners accept on the terms that invoices stay the predecessor's (P3b)
             "archived_at": {"$exists": False}}, {"_id": 0}).sort("created_at", -1).to_list(200)
        handovers.append({
            "predecessor_name": name, "handover_on": req.get("handover_on"), "accepted_at": req.get("decided_at"),
            "label": f"Recorded by {name}. Read-only: these stay theirs.",
            "visits": visits,
            "visit_notes": [{k: n.get(k) for k in NOTE_FIELDS} for n in notes],
            "documents": [{k: v for k, v in pdocs.safe_document(d).items() if k != "provider_user_id"}
                          for d in docs]})
    if not handovers:
        raise HTTPException(404, "No accepted handover gives you this horse's earlier records.")
    return {"horse_id": horse_id, "horse_name": horse.get("name"), "handovers": handovers}


def _strip_result(result: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    return {k: v for k, v in result.items() if k not in ("operation_id", "recorded_by")} if result else None
