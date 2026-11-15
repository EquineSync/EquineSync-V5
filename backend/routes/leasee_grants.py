"""routes/leasee_grants.py — leasee access grants on a horse (FD-08).

Founder decision FD-2026-09-09-08: the leasee grant and revocation model is
launch scope for any leasee-access claim. Owner or trainer invites remain
allowed, owner oversight is retained, and revocation/audit history must be
built before leasee access is marketed or piloted. The model is
core/leasee_grants.py; these are the surfaces:

* ``POST /horses/{horse_id}/leasee-grants`` — the horse's owner, its
  assigned trainer, or a barn admin/manager grants a lessee (an existing
  same-barn client account by user id or email, or an email that has no
  account yet, in which case the grant waits as ``pending``).
* ``GET /horses/{horse_id}/leasee-grants`` — the same people see every
  grant on the horse with its history (owner oversight).
* ``POST /horses/{horse_id}/leasee-grants/{grant_id}/revoke`` — the owner
  may revoke any grant on their horse, a trainer only the ones they
  issued, admins and managers any.
* ``PUT /horses/{horse_id}/leasee-grants/{grant_id}/terms`` — FF-07-R002:
  record the lease the access serves (agreement reference, start, permitted
  uses from the fixed list plus a note, proposed end) on a pending or current
  grant; whoever may revoke the grant may record them. A record, not a rule:
  access is unchanged and nothing implies the lessee accepted the terms.
* ``POST /horses/{horse_id}/leasee-grants/{grant_id}/signed-copy`` (then ``…/signed-copy/{copy_id}/confirm``) —
  FF-07-R002, with ``HLC_FEATURES=lease_agreement_activation``: a lease awaits its signed agreement; barn
  management uploads a signed paper copy and confirming it marks the agreement in effect (core/lease_agreements.py).
  ``GET …/signed-copy`` gives the owner, the lessee and management a short-lived read link.
* ``GET /me/leasee-grants`` — a lessee's own active grants.
* ``POST /leasee-grants/expire-run`` — barn admin/manager: make expiry
  durable for grants past ``ends_at``.

Every write is audited and appended to the grant's own history.
"""
from __future__ import annotations
from core import hlc_notices  # FF-07-R008: minor rules on grant notices
from core.access_editor_commands import acknowledge_noop

from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import horse_ledger_grants as hlg
from core import leasee_grants as grants
from core import lease_agreements
from core import provider_kyc as kyc
from core.tenancy import barn_filter
from core.account_memberships import (MEMBERSHIP_STATUS_ENDED, PRINCIPAL_STATUS_PROJECTION,
                                      membership_status_for_user)


def _now() -> datetime:
    # One clock with the model, so lazy expiry on reads and the durable expiry
    # pass agree.
    return grants.now_utc()


class LeaseTermsIn(BaseModel):
    agreement_reference: Optional[str] = Field(None, max_length=200)
    starts_on: Optional[str] = Field(None, max_length=10, description="YYYY-MM-DD")
    permitted_uses: List[str] = Field(default_factory=list, max_length=len(grants.PERMITTED_USES))
    uses_note: Optional[str] = Field(None, max_length=500)
    proposed_end_on: Optional[str] = Field(None, max_length=10, description="YYYY-MM-DD")


class LeaseeGrantIn(BaseModel):
    user_id: Optional[str] = Field(None, min_length=1, max_length=128)
    email: Optional[str] = Field(None, min_length=3, max_length=254)
    ends_at: Optional[str] = Field(None, max_length=64, description="ISO-8601; open-ended when omitted")
    note: Optional[str] = Field(None, max_length=500)
    terms: Optional[LeaseTermsIn] = None


class RecordTermsIn(BaseModel):
    terms: Optional[LeaseTermsIn] = None
    expected_version: Optional[int] = Field(None, ge=0)


def _clean_terms(terms: Optional[LeaseTermsIn]) -> Optional[Dict[str, Any]]:
    try:
        return grants.clean_terms(terms.model_dump() if terms else None)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _terms_context() -> Dict[str, Any]:
    from core import lease_terms
    return {"record_only_notice": grants.RECORD_ONLY_NOTICE,
            "permitted_use_options": [{"value": u, "label": grants.PERMITTED_USE_LABELS[u]}
                                      for u in grants.PERMITTED_USES],
            # FF-07-R002 slice B2: what the lease terms editor offers, and the owner's notices and disclosure wording.
            "lease_terms_v2_options": {"riding_modes": list(lease_terms.RIDING_MODES),
                                       "other_riders": list(lease_terms.OTHER_RIDERS),
                                       "cost_categories": list(lease_terms.COST_CATEGORIES),
                                       "training_levels": list(lease_terms.TRAINING_LEVELS),
                                       "off_property": list(lease_terms.OFF_PROPERTY),
                                       "professionals": list(lease_terms.PROFESSIONALS),
                                       # C70: offered only while CARE_LESSEE_CARE_REQUESTS_ENABLED is on.
                                       **({"care_requests": True} if lease_terms.care_requests_offered() else {})},
            "disclosure_wording": lease_terms.DISCLOSURE_WORDING,
            "standing_notices": list(lease_terms.STANDING_NOTICES)}


class RevokeIn(BaseModel):
    reason: str = Field(..., min_length=3, max_length=500)


class LeaseTermsV2In(BaseModel):
    terms: Dict[str, Any]
    expected_version: Optional[int] = None
    # True records the owner's agreement, False withdraws it (before signing), None leaves it as it is.
    agree_show_disclosure: Optional[bool] = None


class ApproveTermsIn(BaseModel):
    expected_version: int
    # The owner may agree to the show-organizer disclosure as they approve a draft that grants competing.
    agree_show_disclosure: Optional[bool] = None


class SignedCopyIn(BaseModel):
    filename: str = Field(..., min_length=1, max_length=200)
    mime_type: str = Field(..., min_length=1, max_length=100)
    byte_size: int = Field(..., gt=0)


class SignedCopyConfirmIn(BaseModel):
    byte_size: Optional[int] = Field(default=None, gt=0)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["leasee-grants"])

    # What a reader who does not act sees of each lease (FF-07-R001, C27).
    LIMITED_LEASE_KEYS = ("id", "horse_id", "grant_type", "status", "starts_at", "ends_at", "created_at")

    async def _load_horse(horse_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
        horse = await db.horses.find_one(barn_filter(user, {"id": horse_id}), {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found")
        return horse

    async def _load_horse_to_change(horse_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
        """FD-27: someone the owner removed changes nothing here, a guardian with a standing link included."""
        horse = await _load_horse(horse_id, user)
        if await hlg.removed_from_horse(db, user, horse):
            raise HTTPException(403, "You were removed from this horse.")
        return horse

    async def _grants_for_horse(horse_id: str) -> List[Dict[str, Any]]:
        return await db[grants.COLLECTION].find(
            {"horse_id": horse_id, "grant_type": grants.GRANT_TYPE}, {"_id": 0}).sort("created_at", -1).to_list(200)

    def _parse_ends_at(value: Optional[str]) -> Optional[str]:
        if not value:
            return None
        parsed = grants.parse_iso(value)
        if not parsed:
            raise HTTPException(422, "ends_at must be an ISO-8601 timestamp")
        if parsed <= _now():
            raise HTTPException(422, "ends_at must be in the future")
        return grants.iso(parsed)

    @router.post("/horses/{horse_id}/leasee-grants")
    async def create_leasee_grant(horse_id: str, body: LeaseeGrantIn, request: Request,
                                  user=Depends(get_current_user)):
        horse = await _load_horse_to_change(horse_id, user)
        kind = grants.grantor_role(user, horse, owner=await grants.acts_as_owner(db, user, horse))  # FF-07-R001
        if not kind:
            raise HTTPException(403, "Only the horse's owner, its assigned trainer, or a barn admin or manager "
                                     "may grant leasee access.")
        if not body.user_id and not body.email:
            raise HTTPException(422, "user_id or email is required")
        ends_at = _parse_ends_at(body.ends_at)
        terms = _clean_terms(body.terms)
        query: Dict[str, Any] = {"id": body.user_id} if body.user_id else {"email": body.email.strip().lower()}
        projection = {**PRINCIPAL_STATUS_PROJECTION, "email": 1, "role": 1, "barn_id": 1, "full_name": 1,
                      "email_verified": 1}
        grantee = await db.users.find_one(query, projection)
        if body.user_id and not grantee:
            raise HTTPException(404, "No account matches that user id")
        from core.config import inbox_proven
        if grantee and not body.user_id and not inbox_proven(grantee):
            # Leased by email to an account that hasn't verified it: it waits for that email, as for no account.
            grantee = None
        if grantee:
            # FF-04-R014: read at commit, so a stale editor cannot grant to an
            # account that ended after it opened. Suspension does not stop
            # owner horse grants (founder decision, 25 Oct 2026).
            if membership_status_for_user(grantee) == MEMBERSHIP_STATUS_ENDED:
                raise HTTPException(409, "That account is not active")
            if not grants.is_lessee_role(grantee):
                raise HTTPException(409, "Leasee access is for owner, guardian, or rider accounts.")
            if grantee.get("barn_id") != horse.get("barn_id"):
                raise HTTPException(409, "The lessee must be a member of this horse's barn; invite them first.")
            if grants.is_owner_of(grantee, horse):
                raise HTTPException(409, "That account already owns this horse.")
            dup = await db[grants.COLLECTION].find_one(
                {"horse_id": horse_id, "grant_type": grants.GRANT_TYPE, "grantee_user_id": grantee["id"],
                 "status": grants.STATUS_ACTIVE},
                {"_id": 0, "id": 1, "status": 1, "ends_at": 1})
            if dup and grants.effective_status(dup) == grants.STATUS_ACTIVE:
                raise HTTPException(409, "That account already holds an active leasee grant on this horse.")
            if await db[grants.COLLECTION].find_one(  # FF-07-R002: one awaiting its agreement
                    {"horse_id": horse_id, "grant_type": grants.GRANT_TYPE, "grantee_user_id": grantee["id"],
                     "status": grants.STATUS_PENDING}, {"_id": 0, "id": 1}):
                raise HTTPException(409, "A lease for that account is already awaiting its signed agreement.")
        else:
            dup = await db[grants.COLLECTION].find_one(
                {"horse_id": horse_id, "grant_type": grants.GRANT_TYPE, "grantee_email": body.email.strip().lower(),
                 "status": grants.STATUS_PENDING},
                {"_id": 0, "id": 1})
            if dup:
                raise HTTPException(409, "A pending leasee grant already exists for that email.")
        doc = await grants.grant(db, horse=horse, grantor=user, grantor_kind=kind, grantee=grantee,
                                 grantee_email=body.email, ends_at=ends_at, note=body.note, request=request,
                                 terms=terms)
        if grantee:
            await hlc_notices.notify_grant(
                db, horse=horse, collection=grants.COLLECTION, user_ids=[grantee["id"]], result=doc, event_type="leasee_grant.granted", category="leasee_access",
                title=f"Leasee access to {horse.get('name') or 'a horse'}",
                summary=(f"{user.get('full_name') or 'The owner'} set up a lease of {horse.get('name') or 'a horse'} "
                         "for you. It starts when the lease agreement is signed."
                         if doc.get("awaiting_agreement") else
                         f"{user.get('full_name') or 'The owner'} granted you leasee access to "
                         f"{horse.get('name') or 'a horse'}. Open your owner portal to see it."),
                resource_id=doc["id"], now=_now(),
            )
        return {"ok": True, "grant": grants.view(doc)}

    @router.get("/horses/{horse_id}/leasee-grants")
    async def list_leasee_grants(horse_id: str, user=Depends(get_current_user)):
        horse = await _load_horse_to_change(horse_id, user)
        reads = (await grants.owner_standing(db, user, horse))[1]
        if not grants.may_view(user, horse, owner=reads):
            raise HTTPException(403, "Only the horse's owner, its assigned trainer, or a barn admin or manager "
                                     "may view leasee grants.")
        rows = await _grants_for_horse(horse_id)
        now = _now()
        # FF-07-R001 (C27): who holds a lease is for whoever acts as the owner and the grantor roles here; another
        # owner-side reader (a paying-account link, a guardian, a minor owner) sees each lease's state and dates.
        acts_owner = await grants.acts_as_owner(db, user, horse)
        full = bool(grants.grantor_role(user, horse, owner=acts_owner))
        items = []
        from core import transfer_grant_review as tgr
        for row in rows:
            item = grants.view(row, now)
            if row.get("status") == tgr.STATUS_HELD:   # the lead, 10 Nov: why it waits
                item["held_waiting"] = (await tgr.new_owner_for(db, row.get("held_by_transfer_id")))["waiting"]
            if not full:
                items.append({**{k: item.get(k) for k in LIMITED_LEASE_KEYS}, "grantee_withheld": True,
                              **({"held_waiting": item["held_waiting"]} if "held_waiting" in item else {})})
                continue
            if row.get("grantee_user_id"):
                # The name only: a lease row records no role for its lessee, and the role their account holds (or its
                # barn) is never this barn's to read (the lead, 15 Nov 2026, as horse_ledger_grants' _named).
                who = await db.users.find_one({"id": row["grantee_user_id"]}, {"_id": 0, "full_name": 1})
                item["grantee"] = {"full_name": (who or {}).get("full_name")}
            items.append(item)
        return {"horse_id": horse_id, "items": items, "count": len(items),
                # FF-07-R004: the lease decides, so a lapsed lessee is not shown as current.
                "active_lessee_user_ids": await grants.active_lessee_ids(db, horse, now) if full else [],
                "people_shown": full,
                "viewer_role": grants.grantor_role(user, horse, owner=reads),
                # FF-07-R002 slice B: who may approve a lease's terms and agree to the show disclosure (the same test
                # the terms and approve routes use; a reader who only reads as owner cannot).
                "viewer_acts_as_owner": acts_owner,
                # FF-07-R002: barn management marks a signed paper lease in effect, whatever else they are.
                "can_mark_agreement": lease_agreements.may_mark(user, horse),
                **_terms_context()}

    @router.put("/horses/{horse_id}/leasee-grants/{grant_id}/terms")
    async def record_leasee_terms(horse_id: str, grant_id: str, body: RecordTermsIn, request: Request,
                                  user=Depends(get_current_user)):
        horse = await _load_horse_to_change(horse_id, user)
        row = await db[grants.COLLECTION].find_one(
            {"id": grant_id, "horse_id": horse_id, "grant_type": grants.GRANT_TYPE}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Grant not found")
        if not grants.may_revoke(user, horse, row, owner=await grants.acts_as_owner(db, user, horse)):
            raise HTTPException(403, "Only the horse's owner, the trainer who issued this grant, or a barn admin "
                                     "or manager may record its lease terms.")
        terms = _clean_terms(body.terms)
        try:
            updated = await grants.record_terms(db, grant_row=row, actor=user, terms=terms,
                                                expected_version=body.expected_version, request=request, now=_now())
        except grants.TermsConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        if row.get("grantee_user_id"):
            await hlc_notices.notify_grant(
                db, horse=horse, collection=grants.COLLECTION, user_ids=[row["grantee_user_id"]], result=updated, event_type="leasee_grant.terms_recorded",
                category="leasee_access",
                title=f"Lease terms for {horse.get('name') or 'a horse'} recorded",
                summary="The lease terms recorded with your leasee access were updated. Open your owner portal to see them.",
                resource_id=grant_id, now=_now(),
            )
        return {"ok": True, "grant": grants.view(updated), **_terms_context()}

    @router.post("/horses/{horse_id}/leasee-grants/{grant_id}/revoke")
    async def revoke_leasee_grant(horse_id: str, grant_id: str, body: RevokeIn, request: Request,
                                  user=Depends(get_current_user)):
        horse = await _load_horse_to_change(horse_id, user)
        row = await db[grants.COLLECTION].find_one(
            {"id": grant_id, "horse_id": horse_id, "grant_type": grants.GRANT_TYPE}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Grant not found")
        if not grants.may_revoke(user, horse, row, owner=await grants.acts_as_owner(db, user, horse)):
            raise HTTPException(403, "Only the horse's owner, the trainer who issued this grant, or a barn admin "
                                     "or manager may revoke it.")
        if row.get("status") in (grants.STATUS_REVOKED, grants.STATUS_EXPIRED):
            uid=row.get("grantee_user_id")
            other=await db[grants.COLLECTION].find_one({"horse_id":horse_id,"grant_type":grants.GRANT_TYPE,"grantee_user_id":uid,"status":grants.STATUS_ACTIVE}) if uid else None
            if uid and uid in (horse.get(grants.HORSE_FIELD) or []) and not other:
                raise HTTPException(409,"A previous revocation has an incomplete horse-access projection; keep the action held for review.")
            await acknowledge_noop(db, grants.COLLECTION, row)
            return {"ok": True, "noop": True, "grant": grants.view(row)}
        updated = await grants.revoke(db, grant_row=row, actor=user, reason=body.reason, request=request)
        if row.get("grantee_user_id"):
            await hlc_notices.notify_grant(
                db, horse=horse, collection=grants.COLLECTION, user_ids=[row["grantee_user_id"]], result=updated, event_type="leasee_grant.revoked", category="leasee_access",
                title=f"Leasee access to {horse.get('name') or 'a horse'} ended",
                summary=("The lease set up for you on this horse was cancelled before its agreement was signed."
                         if row.get("awaiting_agreement") else "Your leasee access to this horse has been revoked."),
                resource_id=grant_id, now=_now(),
            )
        return {"ok": True, "grant": grants.view(updated)}

    async def _lease_row(horse_id: str, grant_id: str) -> Dict[str, Any]:
        row = await db[grants.COLLECTION].find_one(
            {"id": grant_id, "horse_id": horse_id, "grant_type": grants.GRANT_TYPE}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Grant not found")
        return row

    @router.put("/horses/{horse_id}/leasee-grants/{grant_id}/lease-terms")
    async def record_lease_terms_v2(horse_id: str, grant_id: str, body: LeaseTermsV2In, request: Request,
                                    user=Depends(get_current_user)):
        """FF-07-R002 slice B: the owner (or whoever may revoke the grant) sets this lease's rights and requirements
        while it awaits its agreement. Only the owner can agree that a show organizer receives their contact."""
        from core import lease_terms
        horse = await _load_horse_to_change(horse_id, user)
        row = await _lease_row(horse_id, grant_id)
        owner = await grants.acts_as_owner(db, user, horse)
        if not grants.may_revoke(user, horse, row, owner=owner):
            raise HTTPException(403, "Only the horse's owner, the trainer who issued this lease, or a barn admin or "
                                     "manager may set its terms.")
        if body.agree_show_disclosure is not None and not owner:
            raise HTTPException(403, "Only the horse's owner can agree to share their contact with show organizers.")
        try:
            terms = lease_terms.clean(body.terms)
            updated = await grants.record_terms_v2(db, grant_row=row, actor=user, terms=terms,
                                                   expected_version=body.expected_version,
                                                   agree_show_disclosure=body.agree_show_disclosure,
                                                   actor_is_owner=owner, request=request)
        except lease_terms.TermsError as exc:
            raise HTTPException(422, str(exc)) from exc
        except grants.TermsConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True, "grant": grants.view(updated), "disclosure_wording": lease_terms.DISCLOSURE_WORDING,
                "standing_notices": list(lease_terms.STANDING_NOTICES)}

    @router.post("/horses/{horse_id}/leasee-grants/{grant_id}/lease-terms/approve")
    async def approve_lease_terms_v2(horse_id: str, grant_id: str, body: ApproveTermsIn, request: Request,
                                     user=Depends(get_current_user)):
        """Founder (3 Nov): a trainer brokering a lease (or management) suggests the terms; the owner approves them."""
        horse = await _load_horse_to_change(horse_id, user)
        row = await _lease_row(horse_id, grant_id)
        if not await grants.acts_as_owner(db, user, horse):
            raise HTTPException(403, "Only the horse's owner approves the lease terms.")
        try:
            updated = await grants.approve_terms_v2(db, grant_row=row, actor=user,
                                                    expected_version=body.expected_version,
                                                    agree_show_disclosure=body.agree_show_disclosure, request=request)
        except grants.TermsConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True, "grant": grants.view(updated)}

    @router.post("/horses/{horse_id}/leasee-grants/{grant_id}/signed-copy")
    async def signed_copy_intent(horse_id: str, grant_id: str, body: SignedCopyIn, user=Depends(get_current_user)):
        horse = await _load_horse_to_change(horse_id, user)
        row = await _lease_row(horse_id, grant_id)
        return await lease_agreements.create_upload_intent(db, user, horse, row, filename=body.filename,
                                                           mime_type=body.mime_type, byte_size=body.byte_size)

    @router.post("/horses/{horse_id}/leasee-grants/{grant_id}/signed-copy/{copy_id}/confirm")
    async def signed_copy_confirm(horse_id: str, grant_id: str, copy_id: str, body: SignedCopyConfirmIn,
                                  request: Request, user=Depends(get_current_user)):
        horse = await _load_horse_to_change(horse_id, user)
        row = await _lease_row(horse_id, grant_id)
        result = await lease_agreements.confirm(db, user, horse, row, copy_id, byte_size=body.byte_size,
                                                request=request)
        started = result["grant"]
        # Only the confirm that started the lease tells the lessee; one that lost a race to it says nothing.
        if result.get("started_now") and started.get("status") == grants.STATUS_ACTIVE and started.get("grantee_user_id"):
            await hlc_notices.notify_grant(
                db, horse=horse, collection=grants.COLLECTION, user_ids=[started["grantee_user_id"]], result=started,
                event_type="leasee_grant.agreement_in_effect", category="leasee_access",
                title=f"Your lease of {horse.get('name') or 'a horse'} has started",
                summary="The signed lease agreement is in effect. Open your owner portal to see the horse.",
                resource_id=grant_id, now=_now(),
            )
        return {"ok": True, **result}

    @router.get("/horses/{horse_id}/leasee-grants/{grant_id}/signed-copy")
    async def signed_copy_read(horse_id: str, grant_id: str, user=Depends(get_current_user)):
        horse = await _load_horse(horse_id, user)
        row = await _lease_row(horse_id, grant_id)
        # The lessee keeps their own signed lease, whatever else this person was removed from.
        if row.get("grantee_user_id") != user.get("id") and await hlg.removed_from_horse(db, user, horse):
            raise HTTPException(403, "You were removed from this horse.")
        copy = await lease_agreements.linked_copy(db, row)
        if not lease_agreements.may_read(user, horse, row, copy, owner=await grants.acts_as_owner(db, user, horse)):
            raise HTTPException(403, "Only the horse's owner, the lessee, or management of the barn that filed it "
                                     "reads the signed lease.")
        return await lease_agreements.read_url(db, row, copy)

    @router.get("/me/leasee-grants")
    async def my_leasee_grants(user=Depends(get_current_user)):
        rows = await grants.active_grants_for_user(db, user) + await grants.awaiting_grants_for_user(db, user)
        items = []
        for row in rows:
            horse = await db.horses.find_one({"id": row["horse_id"]}, {"_id": 0, "id": 1, "name": 1, "barn_id": 1})
            items.append({**grants.lessee_view(row), "horse": horse})
        # The lead, 10 Nov: a lease held after the horse changed owners is shown to its lessee, with who can act.
        from core import transfer_grant_review as tgr
        for row in await db[grants.COLLECTION].find({"grant_type": grants.GRANT_TYPE, "grantee_user_id": user.get("id"),
                                                     "status": tgr.STATUS_HELD}, {"_id": 0}).to_list(200):
            horse = await db.horses.find_one({"id": row["horse_id"]}, {"_id": 0, "id": 1, "name": 1, "barn_id": 1})
            items.append({**grants.lessee_view(row), "horse": horse, "held_note": await tgr.held_note(db, row)})
        return {"items": items, "count": len(items), **_terms_context()}

    @router.post("/leasee-grants/expire-run")
    async def expire_leasee_grants(request: Request, user=Depends(get_current_user)):
        if not grants.has_oversight(user):
            raise HTTPException(403, "Barn admin or manager required")
        result = await grants.run_expiry_pass(db, barn_id=user.get("barn_id"))
        return {"ok": True, **result}

    from core.access_editor_commands import register as register_access_editors
    register_access_editors(router, db, get_current_user, "leasee_grants", locals())

    return router
