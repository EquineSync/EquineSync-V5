"""routes/provider_practices.py — practice-level Connected Accounts (KYC-2).

Founder decision, 8 Sep 2026 (expanded launch scope, item 3). Architecture:
docs/PROVIDER_KYC_PRACTICE_ARCHITECTURE.md §3.1, §3.2, §4.1, §5.

What a practice is: a clinic, farrier group, or multi-practitioner business
that is the legal payee for its practitioners' work (Legal-Payee Principle).
It has its own Stripe Connect Express account of ``business_type: company``,
created only after a member has attested as the practice's Authorized
Representative — the person who accepts Stripe's terms on the practice's
behalf. Practitioners join through memberships; whether an invoice is paid
to the practice instead of the practitioner is KYC-3 and is not decided
here.

Feature flag: ``PROVIDER_PRACTICE_ACCOUNTS_ENABLED`` (default off). Every
route below is 404 while it is off.

Access is decided by membership, never by barn: like the individual
Connected Account, a practice is a person-level grouping across barns. The
practice row still carries the founding provider's ``barn_id`` as the
tenancy stamp every collection carries.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_kyc as kyc
from core import provider_practices as practices
from core.provider_access import is_provider_user
from core.provider_payments import CONNECT_STATUS_NOT_STARTED
from core.stripe_client import stripe_client, stripe_key_mode, stripe_live_session_enabled

logger = logging.getLogger("equinesync.provider_practices")

_LIVE_KEY_MODES = {"restricted_live", "secret_live"}
_USER_PROJECTION = {"_id": 0, "id": 1, "full_name": 1, "email": 1, "role": 1, "barn_id": 1}
NO_PROVIDER_MATCH = "No provider account matches that invitation"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _require_provider(user: Dict[str, Any]) -> None:
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")


def _require_live_provider_payments_guard() -> bool:
    """Same founder-readiness gate as the individual Connect onboarding in
    routes/service_provider_payments.py: a practice account is the same
    money surface."""
    mode = stripe_key_mode(os.environ.get("STRIPE_API_KEY"))
    if mode not in _LIVE_KEY_MODES:
        return False
    if not stripe_live_session_enabled("provider_payments"):
        raise HTTPException(
            503, "Live provider payments require founder readiness approval before they can be enabled.")
    return True


class PracticeCreateIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=200)
    legal_name: str = Field(..., min_length=2, max_length=200,
                            description="The name Stripe verifies; what appears on the Connected Account.")
    category: str = Field(..., pattern="^(vet|farrier|service)$")


class AttestationIn(BaseModel):
    """The Authorized Representative's explicit attestation (§3.2): the
    named person, their title at the practice, and acceptance that they are
    authorized to accept Stripe's terms on the practice's behalf."""
    full_name: str = Field(..., min_length=2, max_length=200)
    title: str = Field(..., min_length=1, max_length=120)
    accept_terms: bool = Field(..., description="Must be true.")


class MemberInviteIn(BaseModel):
    user_id: Optional[str] = Field(None, min_length=1, max_length=128)
    email: Optional[str] = Field(None, min_length=3, max_length=254)
    role: str = Field(..., pattern="^(owner|practitioner|billing)$",
                      description="authorized_representative is never assigned; it is earned by attesting.")


class MemberUpdateIn(BaseModel):
    role: Optional[str] = Field(None, pattern="^(owner|practitioner|billing)$")
    status: Optional[str] = Field(None, pattern="^(active|suspended)$")
    reason: Optional[str] = Field(None, max_length=500)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-practices"])

    def _require_enabled() -> None:
        if not practices.practice_accounts_enabled():
            raise HTTPException(404, "Not found")

    async def _load_practice(practice_id: str) -> Dict[str, Any]:
        _require_enabled()
        row = await db.provider_practices.find_one({"id": practice_id}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Practice not found")
        # Views and checks see the representative as current now (FF-26-R007).
        return await practices.with_current_representative(db, row)

    async def _memberships(practice_id: str) -> List[Dict[str, Any]]:
        return await db.provider_practice_memberships.find({"practice_id": practice_id}, {"_id": 0}).to_list(500)

    async def _membership(practice_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        return await db.provider_practice_memberships.find_one(
            {"practice_id": practice_id, "user_id": user_id}, {"_id": 0})

    async def _require_member(practice_id: str, user: Dict[str, Any], *, active: bool = True) -> Dict[str, Any]:
        m = await _membership(practice_id, user.get("id"))
        if not m or m.get("status") == practices.STATUS_LEFT:
            raise HTTPException(403, "Practice membership required")
        if m.get("status") == practices.STATUS_SUSPENDED:
            raise HTTPException(403, "This practice membership is suspended")
        if active and not practices.is_active(m):
            raise HTTPException(403, "Active practice membership required")
        return m

    async def _require_manager(practice_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
        m = await _require_member(practice_id, user)
        if not practices.can_manage(m):
            raise HTTPException(403, "Practice owner or Authorized Representative required")
        return m

    async def _refresh_representative(
        practice_id: str, now: datetime,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Re-point the practice at its Authorized Representative after a
        membership change (§3.2 last-representative rule). Returns
        (before, after); a None ``after`` freezes the practice to
        ``restricted`` until someone attests again."""
        practice = await db.provider_practices.find_one({"id": practice_id}, {"_id": 0})
        before = practice.get("authorized_representative")
        chosen = practices.choose_representative(await _memberships(practice_id), before)
        after = practices.representative_record(chosen) if chosen else None
        if (before or {}).get("user_id") != (after or {}).get("user_id"):
            await db.provider_practices.update_one(
                {"id": practice_id},
                {"$set": {"authorized_representative": after, "updated_at": kyc.iso(now)}})
        return before, after

    async def _audit_representative_change(practice: Dict[str, Any], before, after, *, user, request,
                                           cause: str) -> None:
        if (before or {}).get("user_id") == (after or {}).get("user_id"):
            return
        await audit.record(
            action="practice.authorized_representative." + ("lost" if after is None else "changed"),
            user=user, request=request, resource_type="provider_practice", resource_id=practice["id"],
            metadata={"practice_id": practice["id"], "from_user_id": (before or {}).get("user_id"),
                      "to_user_id": (after or {}).get("user_id"), "cause": cause,
                      "status": practices.practice_status({**practice, "authorized_representative": after})},
        )

    async def _detail(practice: Dict[str, Any], me: Dict[str, Any]) -> Dict[str, Any]:
        memberships = await _memberships(practice["id"])
        include_email = practices.can_manage(me)
        members = []
        for m in memberships:
            if m.get("status") == practices.STATUS_LEFT and not include_email:
                continue
            u = await db.users.find_one({"id": m.get("user_id")}, _USER_PROJECTION)
            members.append(practices.membership_view(m, u, include_email=include_email))
        return {
            "practice": practices.practice_view(practice),
            "payout_eligibility": practices.eligibility_view(practice),
            "members": members,
            "my_membership": practices.membership_view(me),
            "counts": {"active": len([m for m in memberships if practices.is_active(m)]),
                       "invited": len([m for m in memberships if m.get("status") == practices.STATUS_INVITED]),
                       "attested": len(await practices.current_attested(db, memberships))},
        }

    # =========================================================================
    # Practices
    # =========================================================================

    @router.post("/service-provider/practices")
    async def create_practice(body: PracticeCreateIn, request: Request, user=Depends(get_current_user)):
        _require_enabled()
        _require_provider(user)
        now = _now()
        practice = practices.new_practice(user, name=body.name, legal_name=body.legal_name,
                                          category=body.category, now=now)
        practice.pop("payout_eligibility", None)  # written when the Express account is created
        await db.provider_practices.insert_one(dict(practice))
        owner = practices.new_membership(practice, user["id"], role=practices.ROLE_OWNER,
                                         status=practices.STATUS_ACTIVE, invited_by=user["id"], now=now)
        await db.provider_practice_memberships.insert_one(dict(owner))
        await audit.record(
            action="practice.created", user=user, request=request,
            resource_type="provider_practice", resource_id=practice["id"],
            metadata={"practice_id": practice["id"], "category": body.category,
                      "business_type": practices.BUSINESS_TYPE},
        )
        return await _detail(practice, owner)

    @router.get("/service-provider/practices")
    async def list_my_practices(user=Depends(get_current_user)):
        _require_enabled()
        _require_provider(user)
        memberships = await db.provider_practice_memberships.find(
            {"user_id": user.get("id"), "status": {"$ne": practices.STATUS_LEFT}}, {"_id": 0}).to_list(200)
        items = []
        for m in memberships:
            practice = await practices.with_current_representative(
                db, await db.provider_practices.find_one({"id": m.get("practice_id")}, {"_id": 0}))
            if not practice:
                continue
            items.append({
                "practice": practices.practice_view(practice),
                "payout_eligibility": practices.eligibility_view(practice),
                "my_membership": practices.membership_view(m),
            })
        return {"items": items, "count": len(items)}

    @router.get("/service-provider/practices/{practice_id}")
    async def get_practice(practice_id: str, user=Depends(get_current_user)):
        practice = await _load_practice(practice_id)
        me = await _require_member(practice_id, user, active=False)
        return await _detail(practice, me)

    # =========================================================================
    # Authorized Representative attestation — the step that unlocks the
    # practice's Connected Account (§3.2, §4.1).
    # =========================================================================

    @router.post("/service-provider/practices/{practice_id}/authorized-representative")
    async def attest_authorized_representative(practice_id: str, body: AttestationIn, request: Request,
                                               user=Depends(get_current_user)):
        practice = await _load_practice(practice_id)
        _require_provider(user)
        me = await _require_member(practice_id, user)
        if body.accept_terms is not True:
            raise HTTPException(422, "The Authorized Representative must accept the attestation.")
        now = _now()
        att = practices.attestation(full_name=body.full_name, title=body.title, now=now)
        new_role = practices.ROLE_OWNER if me.get("role") == practices.ROLE_OWNER \
            else practices.ROLE_AUTHORIZED_REPRESENTATIVE
        await db.provider_practice_memberships.update_one(
            {"id": me["id"]}, {"$set": {"attestation": att, "role": new_role, "updated_at": kyc.iso(now)}})
        before, after = await _refresh_representative(practice_id, now)
        await audit.record(
            action="practice.authorized_representative.attested", user=user, request=request,
            resource_type="provider_practice", resource_id=practice_id,
            metadata={"practice_id": practice_id, "membership_id": me["id"], "role": new_role,
                      "attestation_version": practices.ATTESTATION_VERSION,
                      "became_representative": (after or {}).get("user_id") == user.get("id")},
        )
        await _audit_representative_change(practice, before, after, user=user, request=request, cause="attested")
        practice = await _load_practice(practice_id)
        me = await _membership(practice_id, user["id"])
        return await _detail(practice, me)

    # =========================================================================
    # The practice's own Stripe Connect Express account (business_type company)
    # =========================================================================

    @router.post("/service-provider/practices/{practice_id}/connect/onboarding-link")
    async def create_practice_onboarding_link(practice_id: str, request: Request, user=Depends(get_current_user)):
        practice = await _load_practice(practice_id)
        _require_provider(user)
        await _require_manager(practice_id, user)
        if not await practices.current_attested(db, await _memberships(practice_id)):
            raise HTTPException(
                409, "An Authorized Representative must attest before the practice's payment account can be created.")
        is_live = _require_live_provider_payments_guard()
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        now = _now()

        account_id = practice.get("stripe_connect_account_id")
        created, unused = False, None
        if not account_id:
            account = client.v1.accounts.create(params={
                "type": "express",
                "email": user.get("email"),
                "business_type": practices.BUSINESS_TYPE,
                "company": {"name": practice.get("legal_name")},
                "business_profile": {"name": practice.get("name")},
                "metadata": {"equinesync_practice_id": practice_id,
                             "equinesync_representative_user_id": str(user.get("id") or "")},
            })
            account_obj = account if isinstance(account, dict) else account.to_dict()
            account_id = account_obj.get("id")
            holder, unused = await kyc.save_new_account(db.provider_practices, practice_id, account_id, {
                "stripe_connect_status": CONNECT_STATUS_NOT_STARTED,
                "stripe_connect_business_type": practices.BUSINESS_TYPE,
                "stripe_connect_created_at": kyc.iso(now),
                "payout_eligibility": kyc.initial_eligibility(now),
                "updated_at": kyc.iso(now),
            })
            account_id, created = holder["stripe_connect_account_id"], unused is None
            practice = await _load_practice(practice_id)

        base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")
        link = client.v1.account_links.create(params={
            "account": account_id,
            "type": kyc.onboarding_link_type(practice),
            "refresh_url": f"{base_url}/service-provider/practices/{practice_id}/connect/refresh",
            "return_url": f"{base_url}/service-provider/practices/{practice_id}/connect/complete",
        })
        link_obj = link if isinstance(link, dict) else link.to_dict()

        await audit.record(
            action="practice.connect.onboarding_link_created", user=user, request=request,
            resource_type="stripe_connect_account", resource_id=account_id,
            metadata={"practice_id": practice_id, "is_live": is_live, "account_created": created,
                      "business_type": practices.BUSINESS_TYPE,
                      **({"unused_stripe_account_id": unused} if unused else {}),
                      "authorized_representative_user_id": (
                          practice.get("authorized_representative") or {}).get("user_id")},
        )
        return {"url": link_obj.get("url"), "stripe_connect_account_id": account_id,
                "payout_eligibility": practices.eligibility_view(practice)}

    @router.get("/service-provider/practices/{practice_id}/connect/status")
    async def practice_connect_status(practice_id: str, user=Depends(get_current_user)):
        practice = await _load_practice(practice_id)
        await _require_member(practice_id, user, active=False)
        return {
            "status": practice.get("stripe_connect_status") or CONNECT_STATUS_NOT_STARTED,
            "stripe_connect_account_id": practice.get("stripe_connect_account_id"),
            "business_type": practices.BUSINESS_TYPE,
            "authorized_representative": practice.get("authorized_representative"),
            "payout_eligibility": practices.eligibility_view(practice),
        }

    # =========================================================================
    # Memberships (§3.2)
    # =========================================================================

    async def _resolve_invitee(body: MemberInviteIn) -> Dict[str, Any]:
        if not body.user_id and not body.email:
            raise HTTPException(422, "user_id or email is required")
        query: Dict[str, Any] = {"id": body.user_id} if body.user_id else {"email": body.email.strip().lower()}
        target = await db.users.find_one(query, _USER_PROJECTION)
        # One answer for no account and for an account that is not a provider (lead's ruling, 13 Nov 2026): two
        # answers told a practice manager whether any address they typed had an EquineSync account.
        if not target or not practices.is_provider_role(target.get("role")):
            raise HTTPException(404, NO_PROVIDER_MATCH)
        return target

    @router.post("/service-provider/practices/{practice_id}/members")
    async def invite_member(practice_id: str, body: MemberInviteIn, request: Request, user=Depends(get_current_user)):
        practice = await _load_practice(practice_id)
        _require_provider(user)
        await _require_manager(practice_id, user)
        target = await _resolve_invitee(body)
        now = _now()
        existing = await _membership(practice_id, target["id"])
        if existing and existing.get("status") != practices.STATUS_LEFT:
            raise HTTPException(409, f"This provider already has a membership ({existing.get('status')}).")
        if existing:
            await db.provider_practice_memberships.update_one(
                {"id": existing["id"]},
                {"$set": {"status": practices.STATUS_INVITED, "role": body.role, "invited_by": user["id"],
                          "invited_at": kyc.iso(now), "joined_at": None, "ended_at": None, "suspended_at": None,
                          "attestation": None, "updated_at": kyc.iso(now)}})
            membership = await _membership(practice_id, target["id"])
        else:
            membership = practices.new_membership(practice, target["id"], role=body.role,
                                                  status=practices.STATUS_INVITED, invited_by=user["id"], now=now)
            await db.provider_practice_memberships.insert_one(dict(membership))
        await kyc.notify_inbox(
            db, target["id"], event_type="practice.membership.invited",
            title=f"Invitation to join {practice.get('name')}",
            summary=(f"{user.get('full_name') or 'A colleague'} invited you to join {practice.get('name')} "
                     f"as {body.role}. Open Provider > Payments > Practice to accept."),
            resource_id=practice_id, now=now, category="provider_practice",
        )
        await audit.record(
            action="practice.member.invited", user=user, request=request,
            resource_type="provider_practice", resource_id=practice_id,
            metadata={"practice_id": practice_id, "membership_id": membership["id"], "user_id": target["id"],
                      "role": body.role, "re_invited": bool(existing)},
        )
        return {"ok": True, "membership": practices.membership_view(membership, target, include_email=True)}

    @router.post("/service-provider/practices/{practice_id}/members/accept")
    async def accept_invitation(practice_id: str, request: Request, user=Depends(get_current_user)):
        await _load_practice(practice_id)
        _require_provider(user)
        me = await _membership(practice_id, user.get("id"))
        if not me or me.get("status") != practices.STATUS_INVITED:
            raise HTTPException(409, "No pending invitation for this practice.")
        now = _now()
        await db.provider_practice_memberships.update_one(
            {"id": me["id"]},
            {"$set": {"status": practices.STATUS_ACTIVE, "joined_at": kyc.iso(now), "updated_at": kyc.iso(now)}})
        await audit.record(
            action="practice.member.accepted", user=user, request=request,
            resource_type="provider_practice", resource_id=practice_id,
            metadata={"practice_id": practice_id, "membership_id": me["id"], "role": me.get("role")},
        )
        me = await _membership(practice_id, user["id"])
        return {"ok": True, "membership": practices.membership_view(me)}

    def _would_orphan(memberships: List[Dict[str, Any]], user_id: str, *, new_role: Optional[str],
                      new_status: Optional[str]) -> bool:
        """True when the change would leave the practice with no active
        owner or Authorized Representative."""
        remaining = 0
        for m in memberships:
            if m.get("user_id") == user_id:
                role = new_role or m.get("role")
                status = new_status or m.get("status")
                if status == practices.STATUS_ACTIVE and role in practices.MANAGE_ROLES:
                    remaining += 1
            elif practices.can_manage(m):
                remaining += 1
        return remaining == 0

    @router.patch("/service-provider/practices/{practice_id}/members/{member_user_id}")
    async def update_member(practice_id: str, member_user_id: str, body: MemberUpdateIn, request: Request,
                            user=Depends(get_current_user)):
        practice = await _load_practice(practice_id)
        _require_provider(user)
        await _require_manager(practice_id, user)
        if body.role is None and body.status is None:
            raise HTTPException(422, "role or status is required")
        target = await _membership(practice_id, member_user_id)
        if not target or target.get("status") == practices.STATUS_LEFT:
            raise HTTPException(404, "Membership not found")
        if body.status and target.get("status") == practices.STATUS_INVITED:
            raise HTTPException(409, "An invitation is accepted by the invitee, not activated by a manager.")
        memberships = await _memberships(practice_id)
        if _would_orphan(memberships, member_user_id, new_role=body.role, new_status=body.status):
            raise HTTPException(409, "A practice must keep at least one active owner or Authorized Representative.")
        now = _now()
        changes: Dict[str, Any] = {"updated_at": kyc.iso(now)}
        if body.role and body.role != target.get("role"):
            if target.get("attestation") and body.role != practices.ROLE_OWNER:
                # An attested member keeps the authorized_representative role;
                # demoting them means their attestation no longer counts.
                changes["attestation"] = None
            changes["role"] = body.role
        if body.status and body.status != target.get("status"):
            changes["status"] = body.status
            changes["suspended_at"] = kyc.iso(now) if body.status == practices.STATUS_SUSPENDED else None
        if len(changes) == 1:
            return {"ok": True, "noop": True, "membership": practices.membership_view(target)}
        await db.provider_practice_memberships.update_one({"id": target["id"]}, {"$set": changes})
        before, after = await _refresh_representative(practice_id, now)
        await audit.record(
            action="practice.member.updated", user=user, request=request,
            resource_type="provider_practice", resource_id=practice_id,
            metadata={"practice_id": practice_id, "membership_id": target["id"], "user_id": member_user_id,
                      "from": {"role": target.get("role"), "status": target.get("status")},
                      "to": {"role": changes.get("role", target.get("role")),
                             "status": changes.get("status", target.get("status"))},
                      "reason": body.reason},
        )
        await _audit_representative_change(practice, before, after, user=user, request=request, cause="member_updated")
        updated = await _membership(practice_id, member_user_id)
        return {"ok": True, "membership": practices.membership_view(updated),
                "authorized_representative": after}

    @router.delete("/service-provider/practices/{practice_id}/members/{member_user_id}")
    async def remove_member(practice_id: str, member_user_id: str, request: Request, user=Depends(get_current_user)):
        practice = await _load_practice(practice_id)
        _require_provider(user)
        leaving = member_user_id == user.get("id")
        if leaving:
            # Anyone still on the roster (invited, active, or suspended) may leave.
            mine = await _membership(practice_id, user.get("id"))
            if not mine or mine.get("status") == practices.STATUS_LEFT:
                raise HTTPException(403, "Practice membership required")
        else:
            await _require_manager(practice_id, user)
        target = await _membership(practice_id, member_user_id)
        if not target or target.get("status") == practices.STATUS_LEFT:
            raise HTTPException(404, "Membership not found")
        memberships = await _memberships(practice_id)
        if target.get("status") == practices.STATUS_ACTIVE and _would_orphan(
                memberships, member_user_id, new_role=None, new_status=practices.STATUS_LEFT):
            raise HTTPException(409, "A practice must keep at least one active owner or Authorized Representative.")
        now = _now()
        await db.provider_practice_memberships.update_one(
            {"id": target["id"]},
            {"$set": {"status": practices.STATUS_LEFT, "ended_at": kyc.iso(now), "attestation": None,
                      "updated_at": kyc.iso(now)}})
        before, after = await _refresh_representative(practice_id, now)
        await audit.record(
            action="practice.member.left" if leaving else "practice.member.removed", user=user, request=request,
            resource_type="provider_practice", resource_id=practice_id,
            metadata={"practice_id": practice_id, "membership_id": target["id"], "user_id": member_user_id,
                      "previous_status": target.get("status"), "role": target.get("role"),
                      "was_attested": bool(target.get("attestation"))},
        )
        await _audit_representative_change(practice, before, after, user=user, request=request,
                                           cause="member_left" if leaving else "member_removed")
        return {"ok": True, "authorized_representative": after,
                "status": practices.practice_status({**practice, "authorized_representative": after})}

    return router
