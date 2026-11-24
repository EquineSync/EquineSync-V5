"""routes/provider_credentials.py — professional credential claims and their
manual verification (FF-27-R002). See core/provider_credentials.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``credentials``.

Provider side (provider roles only):
  POST /service-provider/credentials                    claim a credential
  GET  /service-provider/credentials                    own claims and their status
  POST /service-provider/credentials/{id}/withdraw

Reviewer side (super_admin, platform_admin, support_admin on a privileged
session; every decision also needs a fresh step-up):
  GET  /admin/provider-credentials?status=pending_review
  GET  /admin/provider-credentials/{id}
  POST /admin/provider-credentials/{id}/decision        verify | reject | suspend
                                                        | revoke | reinstate | restrict
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import privileged_session
from core import provider_credentials as pc
from core.permissions import has_platform_role, require_platform_role
from core.provider_access import is_provider_user


class CredentialIn(BaseModel):
    kind: Literal["veterinary_license", "farrier_certification", "professional_license", "certification"]
    credential_label: str = Field(..., min_length=1, max_length=120)
    issuer: str = Field(..., min_length=1, max_length=200)
    jurisdiction: str = Field(..., min_length=2, max_length=40)
    license_number: str = Field(..., min_length=1, max_length=80)
    claimed_expires_at: Optional[str] = Field(None, max_length=40)


class WithdrawIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)


class DecisionIn(BaseModel):
    action: Literal["verify", "reject", "suspend", "revoke", "reinstate", "restrict"]
    expected_revision: int = Field(..., ge=0)
    reason: Optional[str] = Field(None, max_length=1000)
    source: Optional[str] = Field(None, max_length=500)
    identity_match: Optional[bool] = None
    authority_status_seen: Optional[str] = Field(None, max_length=200)
    expires_at: Optional[str] = Field(None, max_length=40)
    restrictions: Optional[List[str]] = Field(None, max_length=20)
    evidence_note: Optional[str] = Field(None, max_length=2000)
    no_expiry_confirmed: bool = False


def _clean(value: Optional[str]) -> Optional[str]:
    value = (value or "").strip()
    return value or None


def _instant(value: Optional[str], field: str) -> Optional[str]:
    try:
        parsed = pc.parse_instant(_clean(value))
    except ValueError as error:
        raise HTTPException(422, f"{field} {error}") from None
    return pc.iso(parsed) if parsed else None


# The string shapes the queue's database order reads, all of which pc.parse_instant reads the same way: a date alone, or
# a time with its offset (Z or +hh:mm), as pc.iso writes, each field in its range (a day past its month's end is left to
# $dateFromString, which refuses it, and the check below). A string in any other shape, padded included, is merged in
# by Python.
_DATE = r"[1-9][0-9]{3}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])"
_DATE_ONLY = rf"^{_DATE}$"
_TIME_WITH_OFFSET = (rf"^{_DATE}T([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9]([.][0-9]{{1,6}})?)?"
                     r"(Z|[+-]([01][0-9]|2[0-3]):[0-5][0-9])$")


# The time each waiting claim waits from, as the database can read it exactly as pc.parse_instant does, or null:
# waiting_since when it holds a value, else created_at (pc.waiting_instant's ``or``: a missing, null, empty, zero or
# false waiting_since falls back); then a stored date as it is, or a string in a pc.iso shape the database parses, a
# date alone being good through the end of that day, UTC.
_WAITING_AT = [
    {"$addFields": {"_waiting_from": {"$cond": [
        {"$in": [{"$ifNull": ["$waiting_since", None]}, [None, "", 0, False]]}, "$created_at", "$waiting_since"]}}},
    {"$addFields": {"_waiting_text": {"$cond": [{"$eq": [{"$type": "$_waiting_from"}, "string"]},
                                                "$_waiting_from", ""]}}},
    {"$addFields": {"_waiting_at": {"$switch": {"branches": [
        {"case": {"$eq": [{"$type": "$_waiting_from"}, "date"]}, "then": "$_waiting_from"},
        {"case": {"$regexMatch": {"input": "$_waiting_text", "regex": _DATE_ONLY}},
         "then": {"$add": [{"$dateFromString": {"dateString": "$_waiting_text", "timezone": "UTC", "onError": None}},
                           86_399_999]}},
        {"case": {"$regexMatch": {"input": "$_waiting_text", "regex": _TIME_WITH_OFFSET}},
         "then": {"$dateFromString": {"dateString": "$_waiting_text", "onError": None}}},
    ], "default": None}}}},
    # As milliseconds since the epoch: the reads sort, match and return this, never the date itself, so a time past
    # what Python's datetime holds (year 10000 once its offset is applied) can't break the read.
    {"$addFields": {"_waiting_ms": {"$toLong": "$_waiting_at"}}},
]
# Keeps the database's own _id (to merge the reads, whatever the rows' ids) and _waiting_ms (to check it).
_WAITING_PROJECT = {"$project": {"_waiting_from": 0, "_waiting_text": 0, "_waiting_at": 0}}
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MS = timedelta(milliseconds=1)


def _agrees(row: Dict[str, Any]) -> bool:
    """Whether the database read this claim's waiting time as pc.waiting_instant does, to the millisecond (the
    database's dates hold milliseconds and $dateFromString truncates)."""
    at, stored = pc.waiting_instant(row), row.get("_waiting_ms")
    if at is None or not isinstance(stored, int) or isinstance(stored, bool):
        return False
    return (at - _EPOCH) // _MS == stored


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-credentials"])

    def _require_enabled() -> None:
        if not pc.enabled():
            raise HTTPException(404, "Not found")

    def _require_provider(user) -> None:
        _require_enabled()
        if not is_provider_user(user):
            raise HTTPException(403, "Service provider account required")

    def _require_reviewer(user, *, decides: bool = False) -> None:
        _require_enabled()
        # Q24-1: support admins read the queue and the detail; only platform and super admins decide.
        require_platform_role(user, *(pc.DECIDER_ROLES if decides else pc.QUEUE_ROLES))

    # ------------------------------ provider ------------------------------

    @router.post("/service-provider/credentials")
    async def claim(body: CredentialIn, request: Request, user=Depends(get_current_user)):
        _require_provider(user)
        number = body.license_number.strip()
        jurisdiction = body.jurisdiction.strip().upper()
        if (not number or not body.credential_label.strip() or not body.issuer.strip()
                or len(jurisdiction) < 2):
            raise HTTPException(422, "Label, issuer, jurisdiction and number must not be blank.")
        key = pc.license_key(number)
        if not key:
            raise HTTPException(422, "The licence number must contain letters or digits.")
        now = pc.now_utc()
        same = await db[pc.COLLECTION].find(
            {"provider_user_id": user["id"], "jurisdiction": jurisdiction, "license_key": key},
            {"_id": 0}).to_list(None)
        states = {pc.effective_status(r, now) for r in same}
        if states & set(pc.ADVERSE_BLOCKING):
            raise HTTPException(409, "This credential is suspended or revoked on record; it cannot be claimed again. "
                                     "A platform reviewer can reinstate it after a recheck.")
        if states & set(pc.DUPLICATE_BLOCKING):
            raise HTTPException(409, "You already have this credential on record.")
        pending = await db[pc.COLLECTION].count_documents(
            {"provider_user_id": user["id"], "status": pc.PENDING_REVIEW})
        if pending >= pc.MAX_PENDING_CLAIMS:
            raise HTTPException(409, "Too many credentials are awaiting review; wait for a decision first.")
        row = pc.new_credential(
            provider=user, kind=body.kind, credential_label=body.credential_label.strip(),
            issuer=body.issuer.strip(), jurisdiction=jurisdiction, license_number=number,
            claimed_expires_at=_instant(body.claimed_expires_at, "claimed_expires_at"), now=now)
        expired = [r for r in same if pc.effective_status(r, now) == "expired"]
        if expired:
            # A renewal: the reviewer sees what it renews, and the earlier
            # restrictions carry forward unless they explicitly clear them.
            row["renewal_of"] = sorted(r["id"] for r in expired)
            row["prior_restrictions"] = sorted({x for r in expired for x in (r.get("restrictions") or [])})
        await db[pc.COLLECTION].insert_one(dict(row))
        await audit.record(action="provider_credential.claimed", user=user, request=request,
                           resource_type="provider_credential", resource_id=row["id"],
                           metadata={"kind": row["kind"], "jurisdiction": jurisdiction})
        return pc.owner_view(row)

    @router.get("/service-provider/credentials")
    async def list_own(user=Depends(get_current_user)):
        _require_provider(user)
        rows = await db[pc.COLLECTION].find({"provider_user_id": user["id"]}, {"_id": 0}) \
            .sort("created_at", -1).to_list(100)
        now = pc.now_utc()
        return {"items": [pc.owner_view(r, now) for r in rows], "summary": pc.summary(rows, now)}

    @router.post("/service-provider/credentials/{credential_id}/withdraw")
    async def withdraw(credential_id: str, request: Request, body: Optional[WithdrawIn] = None,
                       user=Depends(get_current_user)):
        _require_provider(user)
        row = await db[pc.COLLECTION].find_one({"id": credential_id, "provider_user_id": user["id"]}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Credential not found")
        now = pc.now_utc()
        if row.get("status") not in pc.WITHDRAWABLE:
            raise HTTPException(409, f"This credential is {pc.effective_status(row, now)}; it stays on record "
                                     "and only a platform reviewer can change it.")
        entry = pc.history_entry("withdrawn", user["id"], now, before=row["status"], after=pc.WITHDRAWN,
                                 reason=_clean((body or WithdrawIn()).reason))
        result = await db[pc.COLLECTION].update_one(
            {"id": credential_id, "provider_user_id": user["id"], "status": row["status"],
             "revision": row.get("revision", 0)},
            {"$set": {"status": pc.WITHDRAWN, "updated_at": pc.iso(now)}, "$inc": {"revision": 1},
             "$push": {"history": entry}})
        if result.matched_count != 1:
            raise HTTPException(409, "This credential changed. Reload it and try again.")
        await audit.record(action="provider_credential.withdrawn", user=user, request=request,
                           resource_type="provider_credential", resource_id=credential_id)
        return pc.owner_view(await db[pc.COLLECTION].find_one({"id": credential_id}, {"_id": 0}), now)

    # ------------------------------ reviewer ------------------------------

    @router.get("/admin/provider-credentials")
    async def queue(status: str = pc.PENDING_REVIEW, user=Depends(get_current_user)):
        _require_reviewer(user)
        if status not in pc.STORED_STATUSES:
            raise HTTPException(422, f"status must be one of: {', '.join(pc.STORED_STATUSES)}")
        if status == pc.PENDING_REVIEW:
            # Q24-2: oldest waiting first, by when each went (back) to waiting, as pc.waiting_instant reads it, and the
            # 500 shown are the 500 longest waits however many wait. The database can order only the times it reads
            # exactly as parse_instant does (``_waiting_at``: a stored date, or a pc.iso-shaped string it parses), so
            # it gives the 500 earliest of those; every other waiting claim (normally none: no writer stores another
            # shape) is fetched too, and the two are merged on the parsed instant, where a time parse_instant reads in
            # any other shape takes its place and an unreadable one sorts last. CodeRabbit and review on #1530.
            # The database's dates hold milliseconds and $dateFromString truncates, so where it reads a time as
            # parse_instant does its order agrees with the parsed instant, except that times within one millisecond
            # tie. Its order is taken a page at a time until 500 claims it read as Python does are in hand (a value it
            # reads early that Python can't read, or reads later, takes no readable claim's place), and every claim
            # tying with the 500th of those is fetched too, so such a tie is settled on the parsed instant as well. A
            # value the database reads later than that 500th but Python reads earlier would be missed; no shape the
            # two patterns accept does that (whole-minute offsets, at most six fraction digits, truncation).
            fields = [{"$match": {"status": status}}, *_WAITING_AT]
            readable = fields + [{"$match": {"_waiting_ms": {"$ne": None}}}]
            earliest, agreeing = [], []
            while True:
                page = await db[pc.COLLECTION].aggregate(readable + [
                    {"$sort": {"_waiting_ms": 1, "created_at": 1, "_id": 1}}, {"$skip": len(earliest)},
                    {"$limit": 500}, _WAITING_PROJECT]).to_list(500)
                earliest += page
                agreeing += [r for r in page if _agrees(r)]
                if len(page) < 500 or len(agreeing) >= 500:
                    break
            ties = []
            if len(agreeing) >= 500:
                ties = await db[pc.COLLECTION].aggregate(
                    readable + [{"$match": {"_waiting_ms": agreeing[499]["_waiting_ms"]}}, _WAITING_PROJECT]
                ).to_list(None)
            others = await db[pc.COLLECTION].aggregate(
                fields + [{"$match": {"_waiting_ms": None}}, _WAITING_PROJECT]).to_list(None)
            merged = {}
            for row in earliest + ties + others:
                key = row.pop("_id", None)
                row.pop("_waiting_ms", None)
                merged.setdefault(key, row)
            far = pc.now_utc()
            rows = sorted(merged.values(),
                          key=lambda r: (lambda at: (at is None, at or far))(pc.waiting_instant(r)))[:500]
        else:
            rows = await db[pc.COLLECTION].find({"status": status}, {"_id": 0}).sort("created_at", 1).to_list(500)
        ids = sorted({r.get("provider_user_id") for r in rows if r.get("provider_user_id")})
        people = {u["id"]: u for u in await db.users.find(
            {"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1, "email": 1, "role": 1}).to_list(len(ids) or 1)}
        now = pc.now_utc()
        return {"items": [{**pc.reviewer_view(r, now), **pc.queue_age(r, now), "provider": people.get(r.get("provider_user_id"))}
                          for r in rows], "count": len(rows), "overdue_after_working_days": pc.OVERDUE_WORKING_DAYS}

    @router.get("/admin/provider-credentials/{credential_id}")
    async def detail(credential_id: str, user=Depends(get_current_user)):
        _require_reviewer(user)
        row = await db[pc.COLLECTION].find_one({"id": credential_id}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Credential not found")
        related = await db[pc.COLLECTION].find(
            {"provider_user_id": row.get("provider_user_id"), "jurisdiction": row.get("jurisdiction"),
             "license_key": row.get("license_key"), "id": {"$ne": credential_id}}, {"_id": 0}).to_list(None)
        now = pc.now_utc()
        # Q24-1: the screen offers decisions only to whoever the decision route will accept: a decider, and never
        # on their own credential.
        return {**pc.reviewer_view(row, now), "related": [pc.reviewer_view(r, now) for r in related],
                "can_decide": has_platform_role(user, *pc.DECIDER_ROLES)
                and row.get("provider_user_id") != user.get("id")}

    @router.post("/admin/provider-credentials/{credential_id}/decision")
    async def decide(credential_id: str, body: DecisionIn, request: Request, user=Depends(get_current_user)):
        _require_reviewer(user, decides=True)
        privileged_session.enforce_step_up(user)
        row = await db[pc.COLLECTION].find_one({"id": credential_id}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Credential not found")
        if row.get("provider_user_id") == user.get("id"):
            raise HTTPException(403, "A reviewer cannot decide their own credential.")
        froms, target = pc.TRANSITIONS[body.action]
        if row.get("status") not in froms:
            raise HTTPException(409, f"This credential is {row.get('status')}; that decision can't be made on it.")
        reason, source = _clean(body.reason), _clean(body.source)
        seen = _clean(body.authority_status_seen)
        given = None if body.restrictions is None else [r.strip() for r in body.restrictions if r and r.strip()]
        restrictions = given or []
        now = pc.now_utc()
        changes = {"status": target, "updated_at": pc.iso(now)}
        extra = {}
        if body.action in ("verify", "reinstate"):
            # D-V3: a manual check against the licensing authority, recorded in full.
            if not source or not seen:
                raise HTTPException(422, "Record the licensing authority source and the status it showed.")
            if body.identity_match is not True:
                raise HTTPException(422, "Verification needs a confirmed identity match; reject it instead.")
            expires = _instant(body.expires_at, "expires_at")
            if expires and pc.parse_instant(expires) <= now:
                raise HTTPException(422, "That expiry has already passed; the credential cannot be verified.")
            if body.action == "reinstate" and not expires and not body.no_expiry_confirmed:
                expires = row.get("expires_at")  # a reinstatement keeps the recorded expiry
            if not expires and not body.no_expiry_confirmed:
                raise HTTPException(422, "Record the credential's expiry, or confirm the authority shows none.")
            if given is None:
                # A reinstatement keeps the recorded restrictions; a renewal
                # carries the expired credential's. Clearing them is explicit.
                restrictions = list(row.get("restrictions") or row.get("prior_restrictions") or [])
            verification = {"reviewer_user_id": user["id"], "reviewed_at": pc.iso(now), "source": source,
                            "identity_match": True, "authority_status_seen": seen,
                            "evidence_note": _clean(body.evidence_note), "expires_at": expires,
                            "no_expiry_confirmed": bool(body.no_expiry_confirmed and not expires)}
            changes.update({"expires_at": expires, "restrictions": restrictions, "self_reported": False,
                            "verification": verification})
            extra = {"source": source, "authority_status_seen": seen, "expires_at": expires,
                     "restrictions": restrictions}
        elif body.action == "restrict":
            if not restrictions or not reason:
                raise HTTPException(422, "Record the restrictions and the reason.")
            changes["restrictions"] = restrictions
            extra = {"restrictions": restrictions}
        elif not reason:
            raise HTTPException(422, "A reason is required.")
        entry = pc.history_entry(body.action, user["id"], now, before=row["status"], after=target,
                                 reason=reason, **extra)
        result = await db[pc.COLLECTION].update_one(
            {"id": credential_id, "status": row["status"], "revision": body.expected_revision},
            {"$set": changes, "$inc": {"revision": 1},
             "$push": {"history": entry, **({"verification_history": changes["verification"]}
                                            if "verification" in changes else {})}})
        if result.matched_count != 1:
            raise HTTPException(409, "This credential changed since you loaded it. Reload and review again.")
        await audit.record(action=f"provider_credential.{body.action}", user=user, request=request,
                           resource_type="provider_credential", resource_id=credential_id,
                           metadata={"from": row["status"], "to": target,
                                     "provider_user_id": row.get("provider_user_id")})
        await pc.tell_provider(db, row, body.action)
        return pc.reviewer_view(await db[pc.COLLECTION].find_one({"id": credential_id}, {"_id": 0}), now)

    return router
