"""Provider-initiated client access requests (FD-2026-09-28-38 item 3, Phase A).

Until now every horse-access grant was grantor-initiated: an owner, trainer or
barn staff gave a provider a horse. A vet or farrier had no way to add a client.
Phase A: a provider on the Provider plan enters a client's email; if the
client already has an EquineSync account they get a request in their inbox and
by email; they approve it choosing which of their horses to share, and one
FD-27 ledger grant (category ``provider``) is created per horse, or they
decline. Requests expire after 14 days. Phase B (owner not yet on EquineSync)
adds a signup link and a waiting request.

The provider's category (vet, farrier, other) follows the provider-access
rule so a veterinarian's grants are filtered the same way any other grant is.
Only the owner of a horse may approve a request for it: barn staff cannot
approve on an owner's behalf here, because the request came from outside the
barn's own relationships.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import horse_ledger_grants as hlg
from core import leasee_grants as fd08

COLLECTION = "provider_client_requests"
CAPABILITY = "client_invites"
TTL_DAYS = 14

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_DECLINED = "declined"
STATUS_CANCELLED = "cancelled"
STATUS_EXPIRED = "expired"

CATEGORY_BY_ROLE = {"veterinarian": "vet", "farrier": "farrier"}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def provider_category(provider: Dict[str, Any]) -> str:
    role = (provider.get("role") or "").strip().lower()
    if role in CATEGORY_BY_ROLE:
        return CATEGORY_BY_ROLE[role]
    ptype = (provider.get("provider_type") or "").strip().lower()
    return {"veterinarian": "vet", "farrier": "farrier"}.get(ptype, "other")


def new_request(*, provider: Dict[str, Any], owner: Dict[str, Any], message: Optional[str], now: datetime) -> Dict[str, Any]:
    """`owner` is the matched user, or for Phase B a bare {"email": ...} for a
    client not yet on EquineSync; the request then waits (`owner_user_id`
    None, `awaiting_signup` True) until `attach_pending_requests` runs for the
    account that signs up with that email."""
    ts = iso(now)
    return {
        "id": f"pcr_{uuid.uuid4().hex[:24]}",
        "provider_user_id": provider.get("id"),
        "provider_name": provider.get("full_name") or provider.get("email"),
        "provider_role": provider.get("role"),
        "provider_category": provider_category(provider),
        "provider_barn_id": provider.get("barn_id"),
        "owner_user_id": owner.get("id"),
        "owner_email": (owner.get("email") or "").strip().lower(),
        "owner_name": owner.get("full_name"),
        "awaiting_signup": not bool(owner.get("id")),
        "status": STATUS_PENDING,
        "message": (message or "").strip()[:500] or None,
        "horse_ids": [],
        "grant_ids": [],
        "created_at": ts,
        "updated_at": ts,
        "expires_at": iso(now + timedelta(days=TTL_DAYS)),
        "decided_at": None,
        "cancelled_at": None,
    }


def is_expired(row: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    exp = row.get("expires_at")
    return bool(exp) and iso(now or now_utc()) > exp


# Decision-guard internals (core/provider_client_decision_policy.py): the
# approval proof, the row fence and the effect ledger are never API fields.
INTERNAL_FIELDS = frozenset({"_id", "pcl01_approval_proof", "pcl01_decision_revision",
                             "pcl_terminal_decision", "decision_effects"})


def view(row: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    out = {k: v for k, v in row.items() if k not in INTERNAL_FIELDS}
    if out.get("status") == STATUS_PENDING and is_expired(row, now):
        out["status"] = STATUS_EXPIRED
    return out


# P2 (lead, 12 Nov 2026, option B): what the provider who sent a request may read of it. Until the owner answers a
# provider must not learn, by body, status or timing, whether the address has an account, or its name or id, and a
# declined request keeps the name hidden too: the provider typed the address and needs nothing more from someone who
# said no. The delivery record (mail, held recipients, delivery policy) never reaches the provider in any state.
# An allowlist, so a field added to the row later is not shown by default. ``updated_at`` is left out: attaching a
# request to an account that signs up moves it, and the provider's own changes have their own times.
PROVIDER_FIELDS = ("id", "owner_email", "status", "message", "provider_category", "horse_ids",
                   "created_at", "expires_at", "decided_at", "cancelled_at")


def provider_view(row: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    out = {k: row[k] for k in PROVIDER_FIELDS if k in row}
    if out.get("status") == STATUS_PENDING and is_expired(row, now):
        out["status"] = STATUS_EXPIRED
    if row.get("status") == STATUS_APPROVED:
        out["owner_name"] = row.get("owner_name")   # the owner chose to share; their grants name them anyway
    return out


def declined_summary(row: Dict[str, Any]) -> str:
    """The provider's notice of a decline: the address they typed, never the owner's name (option B)."""
    return f"Your request to {row.get('owner_email') or 'a client'} to see their horses' records was declined."


DUPLICATE_MESSAGE = "You already have a pending request with this client."
NOT_WRITTEN_MESSAGE = "This request was not saved. Send it again."
OWN_ADDRESS_MESSAGE = "That is your own address."


class RefusedBeforeWrite(HTTPException):
    """A refusal from create_request's own checks (the provider's plan, their own address, a pending duplicate), raised
    before the mail is counted and before anything is written. The same status, words and headers as the refusal it
    wraps, so the plain route answers as before; the editor reads it as nothing saved
    (core/provider_editor_commands.register_create)."""


class RequestNotWritten(Exception):
    """The request's insert met a duplicate key: its id was taken by an earlier row, so this request wrote nothing
    (routes/provider_client_requests.create_request has already given its mail count back). The editor reads it as
    nothing saved (core/provider_editor_commands.register_create); the earlier row is not this request."""


async def check_can_send(db, provider: Dict[str, Any], email: str, now: Optional[datetime] = None) -> str:
    """Refuse a request this provider may not send, the same way for every address: their own address (422), or a
    live pending request to the same address (409). Reads only this provider's own rows, never whether the address
    has an account. Returns the normalised address. The cap on mail to typed addresses is the shared outbound-invite
    limiter (core/outbound_invites), spent by the route after this check."""
    current = now or now_utc()
    email = (email or "").strip().lower()
    if email == (provider.get("email") or "").strip().lower():
        raise HTTPException(422, OWN_ADDRESS_MESSAGE)
    pending = await db[COLLECTION].find(
        {"provider_user_id": provider["id"], "owner_email": email, "status": STATUS_PENDING},
        {"_id": 0, "id": 1, "expires_at": 1}).to_list(length=50)
    if any(not is_expired(row, current) for row in pending):
        raise HTTPException(409, DUPLICATE_MESSAGE)
    return email


async def owner_horses(db, owner: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The horses this user owns, by the same fields the grant model uses."""
    uid = owner.get("id")
    if not uid:
        return []
    ors = [{f: uid} for f in fd08.OWNER_FIELDS] + [{f: uid} for f in fd08.OWNER_LIST_FIELDS]
    projection = {"_id": 0, "id": 1, "name": 1, "barn_id": 1, "status": 1, "lifecycle_state": 1}
    projection.update({f: 1 for f in fd08.OWNER_FIELDS + fd08.OWNER_LIST_FIELDS})
    rows = await db.horses.find({"$or": ors}, projection).to_list(length=500)
    return [row for row in rows if row.get("lifecycle_state") != "merged"]   # FF-06-R005: approve refuses one too


async def approve(db, *, row: Dict[str, Any], owner: Dict[str, Any], horse_ids: List[str], request=None,
                  now: Optional[datetime] = None) -> Dict[str, Any]:
    """Create one active provider grant per chosen horse the owner owns, and
    close the request. Raises ValueError for a horse the owner does not own."""
    current = now or now_utc()
    provider = await db.users.find_one({"id": row["provider_user_id"]}, {"_id": 0, "id": 1, "email": 1, "role": 1, "full_name": 1})
    if not provider:
        raise ValueError("The provider's account no longer exists.")
    # Validate every horse first so a mixed list writes nothing at all.
    horses: List[Dict[str, Any]] = []
    for horse_id in horse_ids:
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        if not horse or not fd08.is_owner_of(owner, horse):
            raise ValueError(f"You do not own horse {horse_id}.")
        if horse.get("lifecycle_state") == "merged":   # a card opened before the merge
            raise ValueError(f"{horse.get('name') or 'That horse'} was merged into another profile. Choose that one.")
        horses.append(horse)
    grant_ids: List[str] = []
    for horse in horses:
        horse_id = horse["id"]
        existing = await db[hlg.COLLECTION].find_one({
            "horse_id": horse_id, "grantee_user_id": provider["id"], "grant_type": hlg.GRANT_TYPE,
            "status": hlg.STATUS_ACTIVE,
        }, {"_id": 0, "id": 1})
        if existing:
            grant_ids.append(existing["id"])
            continue
        doc = await hlg.grant(db, horse=horse, grantor=owner, grantor_kind="owner", category="provider",
                              grantee=provider, grantee_email=provider.get("email"), redactions=[],
                              ends_at=None, note=f"Approved client request {row['id']}", request=request, now=current,
                              brought_in_via="client_request")
        grant_ids.append(doc["id"])
    ts = iso(current)
    await db[COLLECTION].update_one({"id": row["id"]}, {"$set": {
        "status": STATUS_APPROVED, "horse_ids": list(horse_ids), "grant_ids": grant_ids,
        "decided_at": ts, "updated_at": ts,
    }})
    return {**row, "status": STATUS_APPROVED, "horse_ids": list(horse_ids), "grant_ids": grant_ids, "decided_at": ts}


async def attach_pending_requests(db, user: Dict[str, Any], *, now: Optional[datetime] = None,
                                  via_invite: bool = False) -> int:
    """Phase B: a client who signs up with the email a provider requested by
    finds the request waiting. Called when the account verifies its email
    (never at signup: an unverified account gets nothing yet, ``config.inbox_proven``)
    and from invite acceptance, whose emailed link proves the inbox. Expired
    requests are left alone. Returns the number attached."""
    from core.config import inbox_proven
    email = (user.get("email") or "").strip().lower()
    uid = user.get("id")
    if not email or not uid:
        return 0
    if not via_invite and not inbox_proven(user):
        return 0
    current = now or now_utc()
    try:
        rows = await db[COLLECTION].find(
            {"owner_email": email, "owner_user_id": None, "status": STATUS_PENDING}, {"_id": 0},
        ).to_list(length=50)
    except Exception:
        return 0
    attached = 0
    for row in rows:
        if is_expired(row, current):
            continue
        ts = iso(current)
        await db[COLLECTION].update_one({"id": row["id"]}, {"$set": {
            "owner_user_id": uid, "owner_name": user.get("full_name"), "awaiting_signup": False,
            "attached_at": ts, "updated_at": ts,
        }})
        attached += 1
    return attached
