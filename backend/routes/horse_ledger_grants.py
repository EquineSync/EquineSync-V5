"""routes/horse_ledger_grants.py — horse-ledger access grants, listing state,
and custodian removal (FD-2026-09-09-27; owner control per FD-2026-09-09-28).

The model is core/horse_ledger_grants.py. Surfaces:

* ``GET  /horses/{horse_id}/ledger-access``            grantor roles: every FD-27 grant on the horse,
                                                       the listing state, the removal requests, and
                                                       the categories and redactions available.
* ``POST /horses/{horse_id}/ledger-access``            grant: ``category``, ``user_id`` | ``email``,
                                                       ``redactions`` (identity-only allowlist),
                                                       optional ``ends_at`` and ``note``.
* ``POST /horses/{horse_id}/ledger-access/{id}/revoke`` owner (any), trainer (own), admin, manager;
                                                       non-retroactive.
* ``PUT  /horses/{horse_id}/listing``                  owner, admin, manager: ``state``.
* ``GET  /horses/{horse_id}/ledger-view``              a grantee reads the granted view; a grantor
                                                       previews it with ``?grant_id=``.
* ``GET  /me/ledger-access``                           a grantee's own active grants.
* ``POST /horses/{horse_id}/custodian-removals``       owner or another custodian: ``target_user_id``,
                                                       ``reason``, optional ``successor_user_id``.
* ``POST /horses/{horse_id}/custodian-removals/{id}/approve``  the owner: ``successor_user_id``.
* ``POST /horses/{horse_id}/custodian-removals/{id}/cancel``   the owner or the initiator.

Every write is audited and appended to the row's own history.
"""
from __future__ import annotations
from core import hlc_notices  # FF-07-R008: minor rules on grant notices
from core.access_editor_commands import notify_final_batch, acknowledge_noop
from core.access_editor_commands import CURRENT as command_identity

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import horse_ledger_grants as hlg
from core.provider_access import strip_account_ids
from core import provider_kyc as kyc
from core import transfer_grant_review as tgr


def _now() -> datetime:
    return hlg.now_utc()


class LedgerGrantIn(BaseModel):
    category: str = Field(..., min_length=1, max_length=40)
    user_id: Optional[str] = Field(None, min_length=1, max_length=128)
    email: Optional[str] = Field(None, min_length=3, max_length=254)
    redactions: List[str] = Field(default_factory=list, max_length=20)
    ends_at: Optional[str] = Field(None, max_length=64, description="ISO-8601; open-ended when omitted")
    note: Optional[str] = Field(None, max_length=500)
    # FF-07-R003: what the access is for, and the version of the review the
    # grantor saw (from POST .../ledger-access/review); both required to issue.
    purpose: Optional[str] = Field(None, max_length=hlg.PURPOSE_MAX)
    projection_version: Optional[str] = Field(None, max_length=80)


class RevokeIn(BaseModel):
    reason: str = Field(..., min_length=3, max_length=500)


class ExtendIn(BaseModel):
    ends_at: str = Field(..., min_length=10, max_length=40)
    confirmed: bool = False


class ListingIn(BaseModel):
    state: str = Field(..., min_length=1, max_length=40)


class RemovalIn(BaseModel):
    target_user_id: str = Field(..., min_length=1, max_length=128)
    reason: str = Field(..., min_length=hlg.REMOVAL_REASON_MIN, max_length=1000)
    successor_user_id: Optional[str] = Field(None, min_length=1, max_length=128)


class ApproveRemovalIn(BaseModel):
    successor_user_id: str = Field(..., min_length=1, max_length=128)
    # FF-07-R006: access the removed person gave on this horse that ends with the approval.
    end_issued_grant_ids: List[str] = Field(default_factory=list, max_length=50)


class CancelRemovalIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)


USER_PROJECTION = {"_id": 0, "id": 1, "email": 1, "role": 1, "barn_id": 1, "full_name": 1}


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["horse-ledger-access"])

    # What a reader who does not act sees of each grant and removal (FF-07-R001, C27).
    LIMITED_GRANT_KEYS = ("id", "horse_id", "grant_type", "category", "category_label", "status", "in_effect",
                          "starts_at", "ends_at", "created_at", "redacted_fields")
    LIMITED_REMOVAL_KEYS = ("id", "horse_id", "status", "target_role", "created_at", "effective_at")

    async def _load_horse(horse_id: str) -> Dict[str, Any]:
        # No barn filter: a prospective trainer, facility, buyer, or lessee is
        # usually outside the barn. Authority comes from the grant rows and
        # the grantor roles below; every miss is a 404.
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found")
        return horse

    async def _load_horse_for_grantor(horse_id: str, user: Dict[str, Any], *,
                                      reading: bool = False) -> Tuple[Dict[str, Any], bool, bool]:
        """The horse, whether this person acts as its owner, and whether they
        read its access as the owner side (FF-07-R001: owner records count; a
        minor owner and an unscoped guardian read but do not act). Outside the
        horse's barn only someone who acts as its owner gets past, or, for a
        read (``reading``), someone on its owner side; a role elsewhere never
        carries authority here. A guardian isn't an owner, so someone the owner removed neither acts nor reads
        through this (FD-27)."""
        horse = await _load_horse(horse_id)
        owner, reads = await hlg.owner_standing(db, user, horse)
        if await hlg.removed_from_horse(db, user, horse):
            owner, reads = False, False
        if horse.get("barn_id") != user.get("barn_id") and not owner and not (reading and reads):
            raise HTTPException(404, "Horse not found")
        return horse, owner, reads

    async def _grants_for_horse(horse_id: str) -> List[Dict[str, Any]]:
        return await db[hlg.COLLECTION].find(
            {"horse_id": horse_id, "grant_type": hlg.GRANT_TYPE}, {"_id": 0}).sort("created_at", -1).to_list(500)

    async def _removals_for_horse(horse_id: str) -> List[Dict[str, Any]]:
        return await db[hlg.REMOVAL_COLLECTION].find(
            {"horse_id": horse_id}, {"_id": 0}).sort("created_at", -1).to_list(200)

    def _shown(view: Dict[str, Any]) -> Dict[str, Any]:
        """A ledger grant as it goes back to whoever acts on it: no account id at any depth (the lead, 11 Nov 2026,
        under Providers 4b: a decider never reads a provider's account id). A lease grant is left as it is."""
        return strip_account_ids(view) if view.get("grant_type") == hlg.GRANT_TYPE else view

    async def _named(user_id: Optional[str], role: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """A person's name, with the role the row itself records for them here, or none. Never their home role or
        home barn, which would tell this barn where an outside trainer, or a manager here by membership, belongs and
        as what (the lead, 15 Nov 2026; custodian_candidates' entry leaves both out the same way)."""
        if not user_id:
            return None
        who = await db.users.find_one({"id": user_id}, {"_id": 0, "full_name": 1})
        if not who:
            return None
        return {"full_name": who.get("full_name"), **({"role": role} if role else {})}

    # ---- read for grantors -------------------------------------------------------------------

    @router.get("/horses/{horse_id}/ledger-access")
    async def list_ledger_access(horse_id: str, user=Depends(get_current_user)):
        horse, owner, reads = await _load_horse_for_grantor(horse_id, user, reading=True)
        if horse.get("barn_id") != user.get("barn_id") and not owner:
            # On the owner side from outside the barn: an owner-side reader, never a role elsewhere.
            viewer_role = "owner" if reads else None
        else:
            # A minor owner, or a guardian whose link doesn't give them the say, reads the list without the owner's controls.
            viewer_role = hlg.grantor_role(user, horse, owner=owner or reads)
        if not viewer_role:
            raise HTTPException(403, "Only the horse's owner, its assigned trainer, or a barn owner or manager "
                                     "may view ledger access.")
        now = _now()
        # FF-07-R001 (C27, lead 2 Nov 2026): the people behind each grant and removal are for whoever acts as
        # the owner and the grantor roles here. Any other owner-side reader (a paying-account link, a guardian,
        # a minor owner) sees what access exists and its state, without who holds it.
        here = horse.get("barn_id") == user.get("barn_id")
        full = owner or bool(here and hlg.grantor_role(user, horse, owner=False))
        items = []
        # The lead, 11 Nov 2026: a dormancy reason (the guardian's or the adult owner's), on the grant and in its history,
        # as this reader may see it (core/provider_dormancy.shown_reasons), before the account ids are stripped.
        from core import provider_dormancy
        for row in await provider_dormancy.shown_reasons(db, user, horse, await _grants_for_horse(horse_id),
                                                         field="revoke_reason", history=True):
            item = hlg.view(row, now)
            # FF-07-R004: an active prospective grant the listing no longer admits gives nothing.
            item["in_effect"] = hlg.in_effect(row, horse, now)
            # Providers 5a: the owner side may move a provider's end date later, in place.
            item["can_extend"] = bool(owner and hlg.extend_enabled() and hlg.may_extend(row, now))
            if full and not owner and hlg.written_elsewhere(row, horse):
                # The lead, 15 Nov 2026 (the move gap): a grant another barn wrote reaches a reader here who does not
                # act as the owner as a stub; one still in effect keeps its id (to end it) and the grantee's name.
                item["granted_by_me"] = bool(user.get("id")) and row.get("granted_by_user_id") == user.get("id")
                items.append(hlg.grant_stub(item, ((await _named(row.get("grantee_user_id"))) or {}).get("full_name")))
                continue
            if full:
                item["grantee"] = await _named(row.get("grantee_user_id"))
                # The lead, 11 Nov 2026, under Providers 4b's ruling that a decider never reads a provider's account
                # id: the list names people and keys its actions on the grant id, so no account id goes out in it
                # (not the grantee's, nor who granted, revoked, activated or extended it). Whether this reader gave
                # the grant is said instead (the panel's End for a trainer's own grants); revoking still checks.
                item["granted_by_me"] = bool(user.get("id")) and row.get("granted_by_user_id") == user.get("id")
                item = strip_account_ids(item)
            else:
                item = {k: item.get(k) for k in LIMITED_GRANT_KEYS}
                item["grantee_withheld"] = True
            if row.get("status") == tgr.STATUS_HELD:   # the lead, 10 Nov: why it waits
                item["held_waiting"] = (await tgr.new_owner_for(db, row.get("held_by_transfer_id")))["waiting"]
            items.append(item)
        removals = []
        removal_rows = await _removals_for_horse(horse_id)
        for row in removal_rows:
            if full and not owner and hlg.written_elsewhere(row, horse):
                removals.append(hlg.removal_stub(row))   # the move gap: what it was and when, never who or why
                continue
            item = hlg.removal_view(row)
            if full:
                # Each with the role the request records for them at this barn, or none.
                item["target"] = await _named(row.get("target_user_id"), row.get("target_role"))
                item["successor"] = await _named(row.get("successor_user_id"), row.get("successor_role"))
            else:
                item = {k: item.get(k) for k in LIMITED_REMOVAL_KEYS}
            removals.append(item)
        # The fence: whole for the owner; for anyone else here, who a removal written here fenced, and of the rest
        # only how many and when (the move gap). Those people are refused the horse either way (with_fence).
        if owner:
            fenced, fenced_elsewhere = list(horse.get(hlg.REMOVED_FIELD) or []), None
        elif full:
            fenced, fenced_elsewhere = hlg.fence_as_read(horse, removal_rows)
        else:
            fenced, fenced_elsewhere = [], None
        state = hlg.listing_state(horse)
        return {
            "horse_id": horse_id,
            "decision": hlg.DECISION,
            "viewer_role": viewer_role,
            "listing": {"state": state, **{k: v for k, v in (horse.get(hlg.LISTING_FIELD) or {}).items()
                                            if k != "state" and (full or k == "set_at")}},
            "listing_states": list(hlg.LISTING_STATES),
            "categories": [
                {"key": c, "label": hlg.CATEGORY_LABELS[c], "requires": hlg.listing_requirement(c),
                 "allowed_now": hlg.listing_allows(c, state), "grantee_roles": sorted(hlg.GRANTEE_ROLES[c])}
                for c in hlg.CATEGORIES],
            "redactions": [{"key": k, "label": v["label"], "fields": list(v["fields"]),
                            "hideable_from_providers": k in hlg.hideable(hlg.CATEGORY_PROVIDER)}
                           for k, v in hlg.REDACTIONS.items()],
            "provider_identity_rule": None if hlg.hideable(hlg.CATEGORY_PROVIDER) == hlg.REDACTION_KEYS
            else hlg.PROVIDER_IDENTITY_RULE,
            "material_records": list(hlg.MATERIAL_RECORDS),
            "no_hide_rule": hlg.NO_HIDE_RULE,
            "items": items,
            "count": len(items),
            "removed_custodian_user_ids": fenced,
            **({"removed_elsewhere": fenced_elsewhere} if fenced_elsewhere is not None else {}),
            "people_shown": full,
            "custodian_removals": removals,
            "owner_controls": owner,
            # Founder, 8 Nov (item 2): an owner may undo an approved removal, behind HLC_FEATURES=removal_undo.
            "removal_undo": bool(owner and full and hlg.removal_undo_on()),
            # FF-07-R006: who may be named, so nobody types a raw user id.
            "custodian_candidates": (await hlg.custodian_candidates(db, horse)
                                     if full and (owner or hlg.custodian_role_of(user, horse))
                                     and not hlg.is_removed_custodian(user, horse) else None),
        }

    @router.get("/horses/{horse_id}/relationships")
    async def horse_relationships(horse_id: str, user=Depends(get_current_user)):
        """FF-07-R001: everyone the horse is related to, current, pending and past, in one read, for its owner
        side (a minor owner and a standing guardian included) and the grantor roles of its own barn. Seeing a
        relationship gives no authority; every action is checked when it is taken."""
        from core import horse_relationships as rel
        horse, owner, reads = await _load_horse_for_grantor(horse_id, user, reading=True)
        here = user.get("barn_id") == horse.get("barn_id")
        if not (owner or reads or (here and hlg.may_view(user, horse, owner=False))):
            raise HTTPException(403, "Only the horse's owner side, its assigned trainer, or a barn owner or "
                                     "manager may see its relationships.")
        now = _now()
        # The whole roster for whoever acts as the owner and the grantor roles here; other owner-side readers
        # (a paying-account link, a guardian, a minor owner) see owners and custodians only (lead, under C27).
        full = owner or (here and hlg.may_view(user, horse, owner=False))
        items = await rel.relationships(db, horse, now=now, full=full, viewer_id=user.get("id"), acts_as_owner=owner)
        return {"horse_id": horse_id, "generated_at": now.isoformat(), "items": items, "count": len(items),
                "notice": "Seeing a relationship gives no authority; every action is checked when it is taken."}

    # ---- grant -----------------------------------------------------------------------------

    @router.post("/horses/{horse_id}/ledger-access/review")
    async def review_ledger_grant(horse_id: str, body: LedgerGrantIn, request: Request,
                                  user=Depends(get_current_user)):
        """FF-07-R003: what granting this access would issue, before it is
        issued. Issues nothing; the review itself is audited. Issue it by
        sending the same terms with this projection_version to POST
        .../ledger-access."""
        try:
            checked = await hlg.check_share(db, horse_id=horse_id, user=user, body=body.model_dump(),
                                            user_projection=USER_PROJECTION, now=_now())
        except hlg.ShareRefused as exc:
            raise HTTPException(exc.status, exc.detail) from None
        review = await hlg.review_share(db, checked)
        await hlg.record_review(user=user, checked=checked, review=review, request=request)
        return review

    @router.post("/horses/{horse_id}/ledger-access")
    async def create_ledger_grant(horse_id: str, body: LedgerGrantIn, request: Request,
                                  user=Depends(get_current_user)):
        try:
            checked = await hlg.check_share(db, horse_id=horse_id, user=user, body=body.model_dump(),
                                            user_projection=USER_PROJECTION, now=_now())
            if command_identity.get() is None:
                review = await hlg.require_reviewed(db, checked, body.projection_version)
            else:
                # The editor command's before-claim check already composed the
                # view and matched this version in this request; composing again
                # after the claim could only turn a record landing in between
                # into a held attempt.
                review = {"purpose": checked["purpose"], "projection_version": body.projection_version,
                          "generated_at": hlg.iso(_now())}
        except hlg.ShareRefused as exc:
            raise HTTPException(exc.status, exc.detail) from None
        horse, kind, grantee = checked["horse"], checked["kind"], checked["grantee"]
        doc = await hlg.grant(db, horse=horse, grantor=user, grantor_kind=kind, category=body.category,
                              grantee=grantee, grantee_email=checked["email"], redactions=checked["redactions"],
                              ends_at=checked["ends_at"], note=body.note, request=request, review=review)
        if grantee:
            await hlc_notices.notify_grant(
                db, horse=horse, collection=hlg.COLLECTION, user_ids=[grantee["id"]], result=doc, event_type="ledger_grant.granted", category="ledger_access",
                title=f"Ledger access to {horse.get('name') or 'a horse'}",
                summary=(f"{user.get('full_name') or 'The horse owner'} granted you "
                         f"{hlg.CATEGORY_LABELS[body.category].lower()} access to the ledger of "
                         f"{horse.get('name') or 'a horse'}."),
                resource_id=doc["id"], now=_now(),
            )
        return {"ok": True, "grant": _shown(hlg.view(doc))}

    @router.post("/horses/{horse_id}/ledger-access/{grant_id}/revoke")
    async def revoke_ledger_grant(horse_id: str, grant_id: str, body: RevokeIn, request: Request,
                                  user=Depends(get_current_user)):
        horse, owner, _reads = await _load_horse_for_grantor(horse_id, user)
        row = await db[hlg.COLLECTION].find_one(
            {"id": grant_id, "horse_id": horse_id, "grant_type": hlg.GRANT_TYPE}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Grant not found")
        if not hlg.may_revoke(user, horse, row, owner=owner):
            raise HTTPException(403, "Only the horse's owner, the trainer who issued this grant, or a barn owner "
                                     "or manager may revoke it.")
        if row.get("status") in (hlg.STATUS_REVOKED, hlg.STATUS_EXPIRED):
            uid=row.get("grantee_user_id")
            other=await db[hlg.COLLECTION].find_one({"horse_id":horse_id,"grant_type":hlg.GRANT_TYPE,"grantee_user_id":uid,"status":hlg.STATUS_ACTIVE}) if uid else None
            if uid and uid in (horse.get(hlg.HORSE_FIELD) or []) and not other:
                raise HTTPException(409,"A previous revocation has an incomplete horse-access projection; keep the action held for review.")
            await acknowledge_noop(db, hlg.COLLECTION, row)
            from core import provider_dormancy
            [shown] = await provider_dormancy.shown_reasons(db, user, horse, [row], field="revoke_reason", history=True)
            # The move gap (the lead, 15 Nov 2026): a grant another barn wrote answers a reader who does not act as
            # the owner as a stub, as the listing gives it.
            if not owner and hlg.written_elsewhere(row, horse):
                return {"ok": True, "noop": True, "grant": hlg.grant_stub(hlg.view(shown))}
            return {"ok": True, "noop": True, "grant": _shown(hlg.view(shown))}
        updated = await hlg.revoke(db, grant_row=row, actor=user, reason=body.reason, request=request,
                                   audit_barn_id=horse.get("barn_id"))
        if row.get("grantee_user_id"):
            await hlc_notices.notify_grant(
                db, horse=horse, collection=hlg.COLLECTION, user_ids=[row["grantee_user_id"]], result=updated, event_type="ledger_grant.revoked", category="ledger_access",
                title=f"Ledger access to {horse.get('name') or 'a horse'} ended",
                summary="Your access to this horse's ledger has ended. Records you authored and any invoices or "
                        "payments made or due stay with you.",
                resource_id=grant_id, now=_now(),
            )
        if not owner and hlg.written_elsewhere(row, horse):
            return {"ok": True, "grant": hlg.grant_stub(hlg.view(updated))}
        return {"ok": True, "grant": _shown(hlg.view(updated))}

    async def _extendable(horse_id: str, grant_id: str, user):
        if not hlg.extend_enabled():
            raise HTTPException(404, "Not found")
        horse, owner, _reads = await _load_horse_for_grantor(horse_id, user)
        if not owner:   # acts_as_owner: an owner, or a minor owner's guardian with the say; never a minor
            raise HTTPException(403, "Only the horse's owner may extend this access.")
        row = await db[hlg.COLLECTION].find_one(
            {"id": grant_id, "horse_id": horse_id, "grant_type": hlg.GRANT_TYPE}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Grant not found")
        return horse, row

    @router.get("/horses/{horse_id}/ledger-access/{grant_id}/extension")
    async def preview_ledger_extension(horse_id: str, grant_id: str, ends_at: str, user=Depends(get_current_user)):
        """What the person extending confirms before extending: what the review showed for this grant, with the new end.
        Reads only; refused as the extension itself would be."""
        _horse, row = await _extendable(horse_id, grant_id, user)
        try:
            new_end = hlg.check_extend(row, ends_at, _now())
            await hlg.check_grantee_standing(db, row)
        except hlg.ShareRefused as exc:
            raise HTTPException(exc.status, exc.detail) from None
        return hlg.extension_terms(row, new_end)

    @router.post("/horses/{horse_id}/ledger-access/{grant_id}/extend")
    async def extend_ledger_grant(horse_id: str, grant_id: str, body: ExtendIn, request: Request,
                                  user=Depends(get_current_user)):
        """Providers 5a (lead, 11 Nov 2026): the owner side moves a provider's access end date later, in place."""
        horse, row = await _extendable(horse_id, grant_id, user)
        try:
            updated = await hlg.extend(db, grant_row=row, actor=user, ends_at=body.ends_at, request=request, now=_now(),
                                       confirmed=body.confirmed)
        except hlg.ShareRefused as exc:
            raise HTTPException(exc.status, exc.detail) from None
        if row.get("grantee_user_id"):
            until = (hlg.parse_iso(updated["ends_at"]) or _now()).strftime("%d %b %Y").lstrip("0")
            await hlc_notices.notify_grant(
                db, horse=horse, collection=hlg.COLLECTION, user_ids=[row["grantee_user_id"]], result=updated,
                event_type="ledger_grant.extended", category="ledger_access",
                title=f"Ledger access to {horse.get('name') or 'a horse'} was extended",
                summary=f"Your access to this horse's ledger was extended. It was set to end on {until} UTC.",
                resource_id=grant_id, now=_now(),
            )
        return {"ok": True, "grant": _shown(hlg.view(updated))}

    # ---- listing -------------------------------------------------------------------------------

    @router.put("/horses/{horse_id}/listing")
    async def put_listing(horse_id: str, body: ListingIn, request: Request, user=Depends(get_current_user)):
        horse, owner, _reads = await _load_horse_for_grantor(horse_id, user)
        if not (owner or (hlg.has_oversight(user) and not hlg.is_removed_custodian(user, horse))):
            raise HTTPException(403, "Only the horse's owner or a barn owner or manager may set the listing.")
        if body.state not in hlg.LISTING_STATES:
            raise HTTPException(422, f"state must be one of {', '.join(hlg.LISTING_STATES)}")
        listing = await hlg.set_listing(db, horse=horse, actor=user, state=body.state, request=request, owner=owner)
        return {"ok": True, "horse_id": horse_id, "listing": listing}

    # ---- the granted read ------------------------------------------------------------------------

    @router.get("/horses/{horse_id}/ledger-view")
    async def granted_view(horse_id: str, grant_id: Optional[str] = None, user=Depends(get_current_user)):
        horse = await _load_horse(horse_id)
        if grant_id:
            row = await db[hlg.COLLECTION].find_one(
                {"id": grant_id, "horse_id": horse_id, "grant_type": hlg.GRANT_TYPE}, {"_id": 0})
            if not row:
                raise HTTPException(404, "Horse not found")
            is_grantee = row.get("grantee_user_id") == user.get("id")
            owner = False
            if not is_grantee:
                # A preview shows a grantor what the grantee sees: for whoever acts as the owner, or a
                # grantor role in the horse's own barn. Never a reader only (a payer, a guardian, a minor
                # owner), nor a role held elsewhere (FF-07-R001; lead, 2 Nov 2026, under C27).
                owner = await hlg.decides_as_owner(db, user, horse)
                here = user.get("barn_id") == horse.get("barn_id")
                if not (owner or (here and hlg.may_view(user, horse, owner=False))):
                    raise HTTPException(404, "Horse not found")
            if is_grantee and not hlg.in_effect(row, horse, _now()):  # FF-07-R004: the listing too
                raise HTTPException(404, "Horse not found")
            # A grantor's preview says why the recipient doesn't see it now (FF-07-R009): the share ended, hasn't
            # started, or waits on a listing. Outside the projection, as "preview" is, so its version is unchanged.
            state = None
            if not is_grantee and not hlg.in_effect(row, horse, _now()):
                status = hlg.effective_status(row, _now())
                state = status if status != hlg.STATUS_ACTIVE else "not_listed"
            # A preview carries provider notes only for the owner side, and only when the share itself does: a
            # trainer or manager in the barn previewing an owner-issued share reads none (the lead, 15 Nov 2026).
            # Their preview then says the recipient also sees notes, so it never claims to be the whole view.
            share_has = await hlg.share_carries_provider_notes(db, horse, row)
            carries = share_has if (is_grantee or owner) else False
            withheld = (not is_grantee) and share_has and not carries
            return {**(await hlg.compose_granted_view(db, horse, row, carries_notes=carries)), "preview": not is_grantee,
                    **({"share_state": state} if state else {}),
                    **({"preview_notes_withheld": True} if withheld else {})}
        rows = [r for r in await hlg.active_grants_for_user(db, user, _now(), horse_id=horse_id)
                if hlg.in_effect(r, horse, _now())]  # FF-07-R004: a withdrawn listing ends prospective access
        if not rows:
            raise HTTPException(404, "Horse not found")
        # Several active grants on one horse: the least-redacted view wins, and it carries the provider notes when any
        # of the recipient's shares does (an owner-issued share's notes are not lost to a less-redacted barn-issued one).
        row = min(rows, key=lambda r: len(r.get("redactions") or []))
        carries = False
        for candidate in rows:
            if await hlg.share_carries_provider_notes(db, horse, candidate):
                carries = True
                break
        return {**(await hlg.compose_granted_view(db, horse, row, carries_notes=carries)), "preview": False}

    @router.get("/me/ledger-access")
    async def my_ledger_access(user=Depends(get_current_user)):
        items = []
        for row in await hlg.active_grants_for_user(db, user, _now()):
            horse = await db.horses.find_one({"id": row["horse_id"]},
                                             {"_id": 0, "id": 1, "name": 1, "barn_id": 1, hlg.LISTING_FIELD: 1})
            if not horse or not hlg.in_effect(row, horse, _now()):  # FF-07-R004
                continue
            horse.pop(hlg.LISTING_FIELD, None)
            items.append({**hlg.view(row), "horse": horse})
        # The lead, 10 Nov: a grant held after the horse changed owners is shown to its grantee, with who can act.
        for row in await db[hlg.COLLECTION].find({"grantee_user_id": user.get("id"), "grant_type": hlg.GRANT_TYPE,
                                                  "status": tgr.STATUS_HELD}, {"_id": 0}).to_list(200):
            horse = await db.horses.find_one({"id": row["horse_id"]}, {"_id": 0, "id": 1, "name": 1, "barn_id": 1})
            items.append({**hlg.view(row), "horse": horse, "held_note": await tgr.held_note(db, row)})
        return {"items": items, "count": len(items)}

    # ---- grants held after a transfer (FF-07-R004 gap 3) ---------------------------------------

    async def _held_for_owner(horse_id: str, grant_id: Optional[str], user: Dict[str, Any]):
        from core import transfer_grant_review as tgr
        horse, owner, _reads = await _load_horse_for_grantor(horse_id, user)
        if not owner:
            raise HTTPException(403, "Only the horse's owner reviews access held after a transfer.")
        # The transfer's own new owner only: a previous owner still named in a
        # legacy owner field is not the one who reviews.
        rows = await db[hlg.COLLECTION].find({"horse_id": horse_id, "status": tgr.STATUS_HELD}, {"_id": 0}).to_list(500)
        transfers = {}
        mine = []
        for row in rows:
            tid = row.get("held_by_transfer_id")
            if tid not in transfers:
                # A staged transfer's request, or a management transfer; an owner record's linked account (the lead).
                transfers[tid] = (await tgr.new_owner_for(db, tid))["user_id"]
            if transfers[tid] == user.get("id"):
                mine.append(row)
        if grant_id is None:
            return tgr, horse, mine
        row = next((r for r in mine if r.get("id") == grant_id), None)
        if not row:
            raise HTTPException(404, "Held grant not found")
        return tgr, horse, row

    @router.get("/horses/{horse_id}/held-grants")
    async def list_held_grants(horse_id: str, user=Depends(get_current_user)):
        tgr, _horse, rows = await _held_for_owner(horse_id, None, user)
        items = []
        for r in rows:
            item = tgr.view(r)
            item["grantee"] = await _named(item.get("grantee_user_id"))
            items.append(_shown(item))
        return {"horse_id": horse_id, "items": items, "count": len(items)}

    @router.post("/horses/{horse_id}/held-grants/{grant_id}/keep")
    async def keep_held_grant(horse_id: str, grant_id: str, request: Request, user=Depends(get_current_user)):
        tgr, _horse, row = await _held_for_owner(horse_id, grant_id, user)
        try:
            kept = await tgr.confirm(db, row=row, actor=user, request=request)
        except tgr.ReviewRefused as exc:
            raise HTTPException(409, str(exc))
        if not kept:
            raise HTTPException(409, "This grant changed while you were reviewing it. Review it again.")
        return {"ok": True, "grant": _shown(tgr.view(kept))}

    @router.post("/horses/{horse_id}/held-grants/{grant_id}/end")
    async def end_held_grant(horse_id: str, grant_id: str, request: Request, user=Depends(get_current_user)):
        tgr, _horse, row = await _held_for_owner(horse_id, grant_id, user)
        ended = await tgr.end(db, row=row, actor=user, request=request)
        return {"ok": True, "grant": _shown(tgr.view(ended))}

    # ---- custodian removal -----------------------------------------------------------------------

    async def _load_removal(horse_id: str, removal_id: str) -> Dict[str, Any]:
        row = await db[hlg.REMOVAL_COLLECTION].find_one({"id": removal_id, "horse_id": horse_id}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Removal request not found")
        return row

    async def _custodian_user(horse: Dict[str, Any], user_id: str, what: str) -> Dict[str, Any]:
        who = await db.users.find_one({"id": user_id}, USER_PROJECTION)
        if not who:
            raise HTTPException(404, f"No account matches the {what} user id")
        return who

    async def _require_eligible_successor(horse: Dict[str, Any], successor: Dict[str, Any], target_id: str) -> Dict[str, Any]:
        """FF-07-R006: care passes only to a current trainer, barn owner or
        manager account of this horse's barn, never one removed from it. Founder
        C89: or a manager here by an active membership, recorded by the role
        held here. Returns the successor as this barn knows them."""
        from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
        status = await db.users.find_one({"id": successor["id"]}, PRINCIPAL_STATUS_PROJECTION)
        here = horse.get("barn_id")
        home = (successor.get("role") or "").strip().lower() in hlg.CUSTODIAN_ROLES and successor.get("barn_id") == here
        guest = not home and successor.get("barn_id") != here and successor["id"] in await hlg.managers_by_membership(db, here)
        if not (home or guest) or successor["id"] == target_id or hlg.is_removed_custodian(successor, horse) \
                or not principal_is_current(status):
            raise HTTPException(422, "The new authorized party must be a current trainer, barn owner, or manager "
                                     "account of this horse's barn, other than the custodian being removed.")
        return {**successor, "role": "barn_manager"} if guest else successor

    @router.post("/horses/{horse_id}/custodian-removals")
    async def request_custodian_removal(horse_id: str, body: RemovalIn, request: Request,
                                        user=Depends(get_current_user)):
        horse, owner, _reads = await _load_horse_for_grantor(horse_id, user)
        if owner:
            initiator_role = "owner"
        else:
            initiator_role = hlg.custodian_role_of(user, horse)
            if not initiator_role or hlg.is_removed_custodian(user, horse):
                raise HTTPException(403, "Only the horse's owner, or another barn owner, barn manager, or trainer "
                                         "of this horse, may request a custodian's removal.")
        if body.target_user_id == user.get("id"):
            raise HTTPException(422, "A custodian cannot request their own removal here; ask the owner.")
        target = await _custodian_user(horse, body.target_user_id, "target")
        if await hlg.owns_in_own_right(db, target, horse):
            raise HTTPException(409, "That account owns this horse, so it cannot be removed from it.")
        target_role = await hlg.custody_here(db, target, horse)
        if not target_role:
            raise HTTPException(409, "That account is not a barn owner, barn manager, or assigned trainer of "
                                     "this horse.")
        if not body.reason.strip() or len(body.reason.strip()) < hlg.REMOVAL_REASON_MIN:
            raise HTTPException(422, "State why this custodian is being removed.")
        open_row = await db[hlg.REMOVAL_COLLECTION].find_one(
            {"horse_id": horse_id, "target_user_id": target["id"],
             "status": {"$in": [*hlg.REMOVAL_OPEN, hlg.REMOVAL_APPROVING]}}, {"_id": 0, "id": 1})
        if open_row:
            raise HTTPException(409, "A removal request for that custodian is already open on this horse.")
        successor = None
        if body.successor_user_id:
            successor = await _custodian_user(horse, body.successor_user_id, "successor")
            successor = await _require_eligible_successor(horse, successor, target["id"])
        doc = await hlg.request_removal(db, horse=horse, initiator=user, initiator_role=initiator_role,
                                        target=target, target_role=target_role, reason=body.reason,
                                        successor=successor, request=request)
        owner_ids = await hlg.other_owner_ids(db, horse, user.get("id"))
        if owner_ids:
            await hlc_notices.notify_grant(
                db, horse=horse, collection=hlg.REMOVAL_COLLECTION, user_ids=owner_ids, result=doc, event_type="custodian_removal.requested", category="ledger_access",
                title=f"Transfer of care requested for {horse.get('name') or 'your horse'}",
                summary=(f"{user.get('full_name') or 'A custodian'} asked to remove a "
                         f"{target_role.replace('_', ' ')} from this horse. Nothing changes until you approve "
                         f"the transfer of care to the new authorized party."),
                resource_id=doc["id"], now=_now(),
            )
        return {"ok": True, "removal": hlg.removal_view(doc)}

    @router.post("/horses/{horse_id}/custodian-removals/{removal_id}/approve")
    async def approve_custodian_removal(horse_id: str, removal_id: str, body: ApproveRemovalIn, request: Request,
                                        user=Depends(get_current_user)):
        horse, owner, _reads = await _load_horse_for_grantor(horse_id, user)
        if not owner:
            raise HTTPException(403, "Only the horse's owner may approve the transfer of care.")
        row = await _load_removal(horse_id, removal_id)
        # A guardian who is also the custodian leaving, or the one taking over, leaves the decision to someone else.
        if await hlg.recused_from_removal(db, user, horse, row, body.successor_user_id):
            raise HTTPException(403, hlg.REMOVAL_RECUSAL)
        if row.get("status") == hlg.REMOVAL_APPROVING:
            # A part-done approval is finished as it was approved (FF-07-R006).
            successor = await _custodian_user(horse, row.get("successor_user_id"), "successor")
        elif row.get("status") not in hlg.REMOVAL_OPEN:
            raise HTTPException(409, f"This request is {row.get('status')}.")
        else:
            successor = await _custodian_user(horse, body.successor_user_id, "successor")
            successor = await _require_eligible_successor(horse, successor, row.get("target_user_id"))
        try:
            updated = await hlg.approve_removal(db, row=row, owner=user, horse=horse, successor=successor,
                                                end_grant_ids=body.end_issued_grant_ids, request=request)
        except PermissionError as exc:
            raise HTTPException(409, str(exc)) from None
        except hlg.RemovalStale as exc:
            raise HTTPException(409, {"code": hlg.STALE_CODE, "message": str(exc)}) from None
        except hlg.RemovalConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        notices=[]
        others = await hlg.other_owner_ids(db, horse, user.get("id"))
        for uid, title, summary in (
            (row.get("target_user_id"), f"Care of {horse.get('name') or 'a horse'} has been transferred",
             "The horse's owner approved a transfer of care. Records you authored and any invoices or payments "
             "made or due stay with you; forward access to this horse's ledger has ended."),
            (successor["id"], f"You are now the authorized party for {horse.get('name') or 'a horse'}",
             "The horse's owner approved the transfer of care to you."),
            *((uid, f"Care of {horse.get('name') or 'your horse'} has been transferred",
               f"{user.get('full_name') or 'A co-owner'} approved the transfer of care.")
              for uid in others
              if uid not in (row.get("target_user_id"), successor["id"])),
        ):
            if uid:
                stamp=_now().isoformat()
                notices.append({"user_id":uid,"event_id":removal_id,"event_type":"custodian_removal.approved","category":"ledger_access",
                                "title":title,"summary":summary,"task_id":None,"subject_horse_ids":[horse_id],"occurred_at":stamp,"created_at":stamp,"read_at":None})
        # The people whose access the removed custodian gave, and the owner just ended, are told too.
        ended = await db[hlg.COLLECTION].find({"id": {"$in": list(updated.get("ended_grant_ids") or [])}},
                                              {"_id": 0, "id": 1, "grantee_user_id": 1, "grant_type": 1}).to_list(50)
        for g in ended:
            if g.get("grantee_user_id"):
                stamp = _now().isoformat()
                lease = g.get("grant_type") != hlg.GRANT_TYPE
                notices.append({"user_id": g["grantee_user_id"], "event_id": g["id"],
                                "event_type": "leasee_grant.revoked" if lease else "ledger_grant.revoked",
                                "category": "leasee_access" if lease else "ledger_access",
                                "title": f"{'Leasee access' if lease else 'Access'} to {horse.get('name') or 'a horse'} ended",
                                "summary": "The horse's owner ended this access when care passed to someone else.",
                                "task_id": None, "subject_horse_ids": [horse_id], "occurred_at": stamp,
                                "created_at": stamp, "read_at": None})
        notices = await hlc_notices.route_notice_batch(db, horse=horse, notices=notices)
        if notices:
            await notify_final_batch(db, notices, result=updated)
        else:
            await acknowledge_noop(db, hlg.REMOVAL_COLLECTION, updated)
        return {"ok": True, "removal": hlg.removal_view(updated)}

    @router.get("/horses/{horse_id}/custodian-removals/{removal_id}/impact")
    async def custodian_removal_impact(horse_id: str, removal_id: str, user=Depends(get_current_user)):
        """FF-07-R006: what approving this request would do, before anyone approves it."""
        horse, owner, _reads = await _load_horse_for_grantor(horse_id, user)
        row = await _load_removal(horse_id, removal_id)
        initiator = row.get("initiated_by_user_id") == user.get("id") and hlg.may_view(user, horse, owner=owner) \
            and not hlg.is_removed_custodian(user, horse)
        if not (owner or initiator):
            raise HTTPException(403, "Only the horse's owner or the person who opened this request may see its impact.")
        impact = await hlg.removal_impact(db, row=row, horse=horse)
        shown = []
        for g in impact["issued_grants"]:
            # Named, and never by account id (the lead, 11 Nov 2026): ending one keys on the grant id.
            g["grantee"] = await _named(g.pop("grantee_user_id", None))
            elsewhere = hlg.written_elsewhere(g, horse)
            g.pop("barn_id", None)
            if not owner:
                # The lead, 15 Nov 2026 (the #1483 follow-up): no invitee address for anyone but the owner, and a
                # grant another barn gave, by name alone, as the listing's stub.
                g.pop("grantee_email", None)
                if elsewhere:
                    g = {"id": g.get("id"), "grant_type": g.get("grant_type"), "category": g.get("category"),
                         "status": g.get("status"), "ends_at": g.get("ends_at"),
                         "grantee": {"full_name": (g.get("grantee") or {}).get("full_name")}
                         if (g.get("grantee") or {}).get("full_name") else None, "written_elsewhere": True}
            shown.append(g)
        impact["issued_grants"] = shown
        return impact

    @router.post("/horses/{horse_id}/custodian-removals/{removal_id}/cancel")
    async def cancel_custodian_removal(horse_id: str, removal_id: str, body: CancelRemovalIn, request: Request,
                                       user=Depends(get_current_user)):
        horse, owner, _reads = await _load_horse_for_grantor(horse_id, user)
        row = await _load_removal(horse_id, removal_id)
        # The person who opened it may take it back while they still stand here, as the impact read checks.
        opener = row.get("initiated_by_user_id") == user.get("id") and hlg.may_view(user, horse, owner=owner) \
            and not await hlg.removed_from_horse(db, user, horse)
        if not (owner or opener):
            raise HTTPException(403, "Only the horse's owner or the person who opened this request may cancel it.")
        if owner and row.get("initiated_by_user_id") != user.get("id") \
                and await hlg.recused_from_removal(db, user, horse, row, row.get("successor_user_id")):
            raise HTTPException(403, hlg.REMOVAL_RECUSAL)
        if row.get("status") not in hlg.REMOVAL_OPEN:
            raise HTTPException(409, f"This request is {row.get('status')}.")
        try:
            updated = await hlg.cancel_removal(db, row=row, actor=user, reason=body.reason, horse=horse, request=request)
        except hlg.RemovalConflict as exc:
            raise HTTPException(409, str(exc)) from None
        # Founder C98: every owner was told nothing changes until they approve, so they're told it's off too.
        owner_ids = await hlg.other_owner_ids(db, horse, user.get("id"))
        if owner_ids:
            await hlc_notices.notify_grant(
                db, horse=horse, collection=hlg.REMOVAL_COLLECTION, user_ids=owner_ids, result=updated, event_type="custodian_removal.cancelled", category="ledger_access",
                title=f"Transfer of care cancelled for {horse.get('name') or 'your horse'}",
                summary=f"{user.get('full_name') or 'Someone'} cancelled the request. Nothing changes.",
                resource_id=removal_id, now=_now(),
            )
        if not owner and hlg.written_elsewhere(updated, horse):   # the move gap: as the revoke answers do
            return {"ok": True, "removal": hlg.removal_stub(updated)}
        return {"ok": True, "removal": hlg.removal_view(updated)}

    @router.post("/horses/{horse_id}/custodian-removals/{removal_id}/undo")
    async def undo_custodian_removal(horse_id: str, removal_id: str, request: Request, user=Depends(get_current_user)):
        """Founder, 8 Nov 2026 (item 2): an owner undoes a removal. Only the fence lifts; the transfer of care stands."""
        if not hlg.removal_undo_on():
            raise HTTPException(404, "Not found")
        horse, owner, _reads = await _load_horse_for_grantor(horse_id, user)
        if not owner or not await hlg.decides_as_owner(db, user, horse):
            raise HTTPException(403, "Only the horse's owner may undo a removal.")
        row = await _load_removal(horse_id, removal_id)
        # A guardian who was the custodian removed, or took over, leaves it to someone else, as with approving.
        if await hlg.recused_from_removal(db, user, horse, row, row.get("successor_user_id")):
            raise HTTPException(403, hlg.REMOVAL_RECUSAL)
        try:
            updated = await hlg.undo_removal(db, row=row, owner=user, horse=horse, request=request)
        except hlg.RemovalConflict as exc:
            raise HTTPException(409, str(exc)) from None
        # Finishing an undo cut short tells nobody twice, but only where the first pass got as far as telling them: it
        # can stop after its claim and before any notice.
        finishing = bool(await db.notifications.find_one({"event_id": removal_id, "event_type": "custodian_removal.undone"},
                                                         {"_id": 0, "id": 1}))
        name = horse.get("name") or "a horse"
        target = row.get("target_user_id")
        after = await db.horses.find_one({"id": horse_id}, {"_id": 0, **hlg.FENCE_FIELDS}) or {}
        # Another removal of theirs keeps them off: they aren't told they see again, and the owners are told why.
        still_off = hlg.is_removed_custodian({"id": target}, after) if target else False
        notices = []
        stamp = _now().isoformat()
        for uid, title, summary in () if finishing else (
            *(() if still_off else ((target, f"Your removal from {name} was undone",
             "The horse's owner undid your removal. You see what your role at the barn gives you again. "
             "Access that ended with the transfer of care stays ended."),)),
            *((uid, f"A removal was undone for {horse.get('name') or 'your horse'}",
               f"{user.get('full_name') or 'A co-owner'} undid a removal. The transfer of care stays as it was."
               + (" Another removal of the same person still keeps them off." if still_off else ""))
              for uid in await hlg.other_owner_ids(db, horse, user.get("id")) if uid != target),
        ):
            if uid:
                notices.append({"user_id": uid, "event_id": removal_id, "event_type": "custodian_removal.undone",
                                "category": "ledger_access", "title": title, "summary": summary, "task_id": None,
                                "subject_horse_ids": [horse_id], "occurred_at": stamp, "created_at": stamp,
                                "read_at": None})
        notices = await hlc_notices.route_notice_batch(db, horse=horse, notices=notices)
        if notices:
            await notify_final_batch(db, notices, result=updated)
        else:
            await acknowledge_noop(db, hlg.REMOVAL_COLLECTION, updated)
        return {"ok": True, "removal": hlg.removal_view(updated)}

    from core.access_editor_commands import register as register_access_editors
    register_access_editors(router, db, get_current_user, "horse_ledger_grants", locals())

    return router
