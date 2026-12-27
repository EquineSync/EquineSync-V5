"""routes/horses.py — core horse-profile CRUD.

Extracted from routes/care.py (Phase 3C). Horse-profile create/read/update/list
only. Behavior is identical to the previous care.py handlers (pure lift-and-shift;
no new validation or permission logic).

Intentional exception: ``GET /api/horses/{horse_id}/timeline`` remains in
``task_engine.py`` because it is a task-event projection/aggregation, not
horse-profile CRUD.
"""
from __future__ import annotations

from core import care_editor_commands, emergency_vet_record

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, FiniteFloat, StrictBool, field_validator

from core.account_route_context import account_barn_filter
from core import limited_trial
from core.permissions import require, require_capability
from core.provider_access import grant_horse_filter, is_provider_user, provider_grants, provider_horse_view
from core.horse_scope import NOT_MERGED, account_horse_read_filter, horse_read_filter
from core import audit, barn_scope, hlc_features, horse_photo, horse_sharing
from core.horse_ledger_grants import decides_as_owner
from core.leasee_grants import is_owner_of, may_write_as_owner, refuse_a_minor, refuse_naming_a_minor, require_owner_write
from core.tenancy import barn_filter, stamp_barn


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


class HorseIn(BaseModel):
    name: str
    barn_name: Optional[str] = None
    breed: Optional[str] = None
    age: Optional[int] = None
    color: Optional[str] = None
    height_hands: Optional[FiniteFloat] = None
    discipline: Optional[str] = None
    owner_id: Optional[str] = None
    rider_id: Optional[str] = None
    trainer_id: Optional[str] = None
    stall: Optional[str] = None
    photo_url: Optional[str] = None
    allergies: Optional[List[str]] = []
    emergency_notes: Optional[str] = None
    insurance: Optional[str] = None
    wellness_score: Optional[int] = Field(default=None, ge=-(1 << 63), le=(1 << 63) - 1)
    status: Optional[str] = "active"
    training_goals: Optional[str] = None
    feed_plan: Optional[str] = None
    turnout_group: Optional[str] = None
    # C72 (founder, 3 Nov): day turnout (out after morning feed, in at evening feed) or night (out after
    # evening feed, in at morning feed). Unset for horses whose schedule is not recorded.
    turnout_schedule: Optional[str] = None
    behavior_flags: Optional[List[str]] = []
    # C73 (founder 3 Nov, lead): an owner adding their horse answers whether the barn holds standing care authority
    # over its turnout time. No answer: the barn holds it by default and the owner is told once.
    facility_care_authority: Optional[Union[bool, str]] = None

    @field_validator("turnout_schedule")
    @classmethod
    def _schedule(cls, value):
        if value in (None, ""):
            return None
        if value not in TURNOUT_SCHEDULES:
            raise ValueError("turnout_schedule is day or night")
        return value


class HorsePassportIn(BaseModel):
    passport_number: Optional[str] = None
    registry_name: Optional[str] = None
    microchip_number: Optional[str] = None
    issued_by: Optional[str] = None
    document_url: Optional[str] = None
    notes: Optional[str] = None


# The same finite identity slice is displayed by the G1 correction form and
# accepted by both the direct route and the recoverable editor command. Care,
# ownership, access, and lifecycle changes retain their own authority paths.
IDENTITY_FIELDS = ("name", "breed", "color", "age", "height_hands", "microchip_number", "tattoo_number", "registry_numbers", "date_of_birth", "sex")


class HorseCorrectionIn(BaseModel):
    reason: str
    updates: Dict[str, Any] = Field(default_factory=dict)
    evidence_url: Optional[str] = None

    @field_validator("updates")
    @classmethod
    def identity_updates_only(cls, value):
        refused = sorted(key for key in value if key not in IDENTITY_FIELDS)
        if refused:
            raise ValueError("Only identity fields can be corrected here.")
        return value


class HorseIdentityEditIn(BaseModel):
    version: int
    updates: Dict[str, Any] = Field(default_factory=dict)
    note: Optional[str] = None
    # FF-06-R010 (b): the sender's operation id. Sent again (a retry after a lost answer), it answers as the saved change
    # did and never changes the horse twice. Optional: an app copy that sends none is answered as before.
    operation_id: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class HorseIdentityRequestIn(BaseModel):
    updates: Dict[str, Any] = Field(default_factory=dict)
    reason: Optional[str] = None
    # FF-06-R007: the sender's operation id. Sent again (a retry after a lost answer), it returns the saved request.
    operation_id: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    # The horse's profile version the person read when they asked, kept with the request (none: the version now).
    base_version: Optional[int] = Field(None, ge=0)


class HorseIdentityDecisionIn(BaseModel):
    note: Optional[str] = None


class HorseMergeIn(BaseModel):
    source_horse_id: str
    reason: str
    preview_version: Optional[str] = None
    # The other profile's urgent care change has been read (horse_merge_preview.other_urgent_change): the tick.
    urgent_change_read: StrictBool = False   # only a real true: "yes", "on" or 1 is not a tick


class HorseTransferIn(BaseModel):
    to_owner_id: str
    reason: str
    effective_date: Optional[str] = None
    transfer_status: Optional[str] = "pending"


TURNOUT_SCHEDULES = ("day", "night")
_HORSE_EDIT_FIELDS = frozenset({
    "name", "barn_name", "breed", "age", "color", "height_hands", "discipline", "stall", "photo_url",
    "allergies", "emergency_notes", "insurance", "training_goals", "feed_plan", "turnout_group", "behavior_flags",
    "turnout_schedule",
})
_HORSE_MANAGER_FIELDS = frozenset({"trainer_id", "rider_id", "status", "wellness_score"})


def passport_acknowledgement(result: Dict[str, Any]) -> Dict[str, Any]:
    """The passport editor's acknowledgement: the usual fields, and, FF-06-R007, when the passport's identity value
    couldn't be asked of the owner, or was asked a moment ago and its notice isn't confirmed yet (``identity_request``: a
    state, and a reason when not asked; never the value), so the page says so."""
    from core.editor_commands import default_projection
    result = result or {}
    ack = default_projection(result)
    if result.get("identity_request"):
        ack["identity_request"] = result["identity_request"]
    return ack


def build_router(*, db, get_current_user, list_collection, clean, new_id, require_active_facility=None) -> APIRouter:
    from core.quick_add_commands import QuickAddRoute  # receipts for its Quick Add create route(s)
    router = APIRouter(tags=["horses"], route_class=QuickAddRoute)
    enforce_active_facility = require_active_facility or get_current_user

    async def _managed_horse(horse_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
        require(user, "barn:manage")
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found")
        return horse

    async def _refuse_different_owners(target: Dict[str, Any], source: Dict[str, Any]) -> None:
        """Founder C91: two owners are not co-owners. The merge waits until ownership is determined."""
        from core.horse_owner_needed import owners_differ
        if await owners_differ(db, target, source):
            raise HTTPException(409, {"code": "horse_merge_owners_differ", "message": "These profiles name different owners. "
                                      "Settle who owns the horse first, then merge them."})

    async def _refuse_what_a_preview_refuses(target: Dict[str, Any], source: Dict[str, Any]) -> None:
        """Founder C81, behind the switch: authority never moves by merge, and a clash waits for a person."""
        from core import horse_merge_preview as preview
        if preview.enabled():
            refused = await preview.refusals(db, target=target, source=source)
            if refused:
                raise HTTPException(409, {"code": "horse_merge_refused", "message": refused[0]["message"], "refused": refused})

    def _identity_request_holds_the_merge() -> HTTPException:
        from core import horse_identity_authority as authority
        # With the switch off nobody can decide or withdraw it (routes/horses._identity_reader), so it never says to.
        then = ("instead, or have the request decided or withdrawn first." if authority.enabled() else
                "instead: change requests are switched off here, so it can't be decided or withdrawn until they're "
                "back on.")
        return HTTPException(409, {"code": "horse_merge_identity_request_open",
                                   "message": "This profile has a change request waiting for the owner. Keep that "
                                              f"profile {then}"})

    async def _identity_request_waiting(source: Dict[str, Any], session=None) -> bool:
        from core import horse_identity_requests as identity_requests
        return bool(await db[identity_requests.COLLECTION].find_one(
            {"horse_id": source["id"], "barn_id": source.get("barn_id"), "status": identity_requests.PENDING},
            {"_id": 1}, session=session))

    async def _refuse_an_open_identity_request(source: Dict[str, Any]) -> None:
        """FF-06-R007 (founder C81: an open process on the duplicate holds the merge): a change request waiting on the
        profile a merge would take away could never be decided or withdrawn there. Whatever the switches, and before a
        receipt is held, so the form is left free (founder C91); the merge's own transaction checks again."""
        if await _identity_request_waiting(source):
            raise _identity_request_holds_the_merge()

    async def _refuse_a_stale_preview(target: Dict[str, Any], source: Dict[str, Any], version: Optional[str],
                                      user: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """The person agreed to what the preview showed, so a change since then goes back to them. Returns the preview
        they agreed to (None with the switch off)."""
        from core import horse_merge_preview as preview
        if not preview.enabled():
            return None
        current = await preview.build(db, target=target, source=source, user=user)   # titles are the person's own read
        if version != current["version"]:
            raise HTTPException(409, {"code": "horse_merge_preview_stale", "message": "Something changed on these profiles. Check the preview again."})
        return current

    def _refuse_an_unread_urgent_change(agreed: Optional[Dict[str, Any]], body: HorseMergeIn) -> Optional[Dict[str, Any]]:
        """The other profile's plan stays and an urgent change is still in play there (Care's urgent_change_held): its
        current change is urgent, whoever has read it, or someone is still held for an earlier urgent one (carried), or
        held with none found (Care's fallback, when the current change is shown). The merge waits for the tick (the
        lead, 13 Nov 2026). Returns the change read, to record on the merge."""
        urgent = (agreed or {}).get("other_urgent_change")
        if urgent and body.urgent_change_read is not True:
            raise HTTPException(409, {"code": "urgent_change_unread",
                                      "message": "The other profile has an urgent care change. Read it and tick the box before you merge."})
        return urgent

    def _refuse_merged(horse: Dict[str, Any]) -> None:
        """FF-06-R005: a profile merged into another keeps its record as it was; nothing edits it afterwards."""
        from core import horse_profile_writes   # the same refusal require_profile_edit gives, kept in one place
        horse_profile_writes.refuse_merged_profile(horse)

    async def _refuse_unwritten(scope: Dict[str, Any], session=None) -> None:
        """A write that matched no horse: the real reason, read again (lead, 3 Nov, from #1034)."""
        now_row = await db.horses.find_one(scope, {"_id": 0, "lifecycle_state": 1}, session=session)
        if not now_row:
            raise HTTPException(404, "Horse not found")
        _refuse_merged(now_row)
        raise HTTPException(409, {"code": "horse_changed",
                                  "message": "This horse changed while saving. Reload it and try again."})

    async def _record_lifecycle_event(user: Dict[str, Any], event: Dict[str, Any], *, session=None) -> Dict[str, Any]:
        event.update({
            "id": new_id(),
            "barn_id": user.get("barn_id") or "primary",
            "actor_user_id": user.get("id"),
            "created_at": _iso(_now_utc()),
        })
        await db.horse_lifecycle_events.insert_one(event, **({"session": session} if session else {}))
        return event

    async def _horse_response(row):
        if row is None:   # A concurrent removal can leave nothing to return after a profile edit.
            return None
        return emergency_vet_record.for_horse_response(await emergency_vet_record.end_by_recorded_changes(db, row))

    async def _for_reader(user, rows):
        """FD-2026-10-02-43 item 7: staff and the horse's own people get the
        record (its emergency veterinary authorization only for that record's
        own readers); a fellow barn member gets what its owner chose to share."""
        rows = [await _horse_response(row) for row in rows]
        if not barn_scope.is_barn_staff(user):
            # Shared first: a fellow member's row (member_view) never holds the record, so the record's rule is asked
            # only about the rows that still carry it.
            own = await barn_scope.own_horse_ids(db, user, user.get("barn_id"))
            rows = horse_sharing.apply(rows, full_access=False, own_ids=own)
        return await _records_for_their_readers(user, rows)

    async def _records_for_their_readers(user, rows):
        """Every horse answer to a barn reader (GET /horses, GET /horses/{id}, the PATCH answer): a row keeps its
        emergency veterinary authorization only for a reader the record's own route admits, by that route's rule
        (core.horse_documents.emergency_record_reader). Anyone else (barn staff without health:read, a rider, a
        lessee) gets the rest of the row. A provider's rows take provider_horse_view instead."""
        held = [row for row in rows if row and row.get(emergency_vet_record.RECORD) is not None]
        if not held:                                  # none, or one that ended: nothing to withhold, so no lookup
            return rows
        from core.horse_documents import holds_guardian_link, reads_emergency_record
        linked = await holds_guardian_link(db, user)  # the same for every row, so asked once
        refused = {id(row) for row in held if not await reads_emergency_record(db, user, row, linked=linked)}
        return [{k: v for k, v in row.items() if k != emergency_vet_record.RECORD} if id(row) in refused else row
                for row in rows]

    async def _owner_horse_or_404(user, horse_id: str, *, write: bool):
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found")
        if is_owner_of(user, horse):
            if write:
                await require_owner_write(db, user, horse, "Only the horse's owner decides what is shared")
            return horse
        # A minor owner's guardian (founder C104). Sharing is an access decision, so changing it needs the scope (lead, 4 Nov).
        if await may_write_as_owner(db, user, horse) and (not write or await decides_as_owner(db, user, horse)):
            return horse
        if not write and barn_scope.is_barn_management(user):
            return horse
        if barn_scope.is_barn_staff(user):
            raise HTTPException(403, "Only the horse's owner decides what is shared")
        raise HTTPException(404, "Horse not found")

    @router.get("/horses/owner-options")
    async def horse_owner_options(user=Depends(get_current_user)):
        """Who management or a trainer may name as a new horse's owner: the
        barn's members (the caller first, since staff keep horses too) and its
        owner records that have no account yet."""
        barn_scope.require_barn_lead(user)
        people = await db.users.find(barn_filter(user, {}), {"_id": 0, "id": 1, "full_name": 1, "email": 1, "role": 1}).to_list(1000)
        linked = {p.get("id") for p in people}
        out = [{"id": user["id"], "label": "Me"}]
        for person in sorted(people, key=lambda p: str(p.get("full_name") or p.get("email") or "").lower()):
            if person.get("id") and person["id"] != user["id"] and person.get("role") not in ("veterinarian", "farrier"):
                out.append({"id": person["id"], "label": person.get("full_name") or person.get("email")})
        records = await db.owners.find(barn_filter(user, {}), {"_id": 0, "id": 1, "full_name": 1, "user_id": 1,
                                                               "linked_user_id": 1}).to_list(1000)
        for record in records:
            if record.get("id") and record.get("user_id") not in linked:
                # An invitation can link the record to an account (core/owner_record_links); then it has one, and the
                # record stays its own choice (an unlink then takes the owner's rights with it).
                note = " (owner record)" if record.get("linked_user_id") else " (no account yet)"
                out.append({"id": record["id"], "label": f"{record.get('full_name') or 'Owner record'}{note}"})
        return out

    @router.get("/horses/member-sharing")
    async def list_member_sharing(user=Depends(get_current_user)):
        """The caller's own horses and what each shares with fellow members."""
        rows = await db.horses.find(horse_read_filter(user, dict(NOT_MERGED)), {"_id": 0}).to_list(2000)
        from core import care_item_instructions as cii
        guarded = set(await cii.guardian_horse_ids(db, user, user.get("barn_id") or ""))
        return [{**horse_sharing.describe(h), "name": h.get("name")} for h in rows
                if is_owner_of(user, h) or (h.get("id") in guarded and await may_write_as_owner(db, user, h))]

    @router.get("/horses/{horse_id}/member-sharing")
    async def get_member_sharing(horse_id: str, user=Depends(get_current_user)):
        return horse_sharing.describe(await _owner_horse_or_404(user, horse_id, write=False))

    @router.put("/horses/{horse_id}/member-sharing")
    async def put_member_sharing(horse_id: str, body: Dict[str, Any], user=Depends(get_current_user)):
        horse = await _owner_horse_or_404(user, horse_id, write=True)
        try:
            changes = horse_sharing.clean_settings(body)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        merged = {**horse_sharing.settings_for(horse), **changes}
        from core.access_editor_commands import update_one as access_update
        await access_update(db, "horses", horse_read_filter(user, {"id": horse_id}), {"$set": {horse_sharing.FIELD: merged}}, final_result={"horse_id":horse_id})
        await audit.record(action="horse.member_sharing.changed", user=user, resource_type="horse", resource_id=horse_id,
                           outcome="success", status_code=200, metadata={"shared": sorted(k for k, v in merged.items() if v)}, _db=db)
        return horse_sharing.describe({**horse, horse_sharing.FIELD: merged})

    @router.get("/horses")
    async def list_horses(account_id: Optional[str] = None, include_merged: bool = False, user=Depends(get_current_user)):
        # include_merged is for naming work still recorded on a merged profile (the care plan), never for a picker.
        live = {} if include_merged else NOT_MERGED
        if is_provider_user(user):
            grants = await provider_grants(db, user)
            rows = await list_collection("horses", {**grant_horse_filter(grants), **live})
            return [provider_horse_view(await emergency_vet_record.end_by_recorded_changes(db, h), grants)
                    for h in await horse_photo.apply_list(db, user, rows)]  # FD-27 redactions, no barn access lists
        # Read scope is the request's active barn (core.account_route_context.active_read_account: a named account
        # that is not it answers 404); writes remain legacy-scoped.
        rows = await list_collection("horses", await account_horse_read_filter(db, user, account_id=account_id, extra=dict(live)))
        return await _for_reader(user, await horse_photo.apply_list(db, user, rows))

    def _identity_stays_out(existing: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
        """Founder C83, C84: with the switch on, a changed identity value goes through the owner's edit or a change
        request, never a plain edit, whoever sends it. A form that re-sends an unchanged value is left alone."""
        from core import horse_identity_authority as authority
        if not authority.enabled():
            return updates
        def stored(value):
            return "" if value in ("", None, []) else str(value)

        changed = sorted(k for k in updates if k in authority.FIELDS and stored(updates[k]) != stored(existing.get(k)))
        if changed:
            raise HTTPException(409, {"code": "identity_use_request", "fields": changed, "message": "Identity details change "
                                      "through the owner. Use the horse's identity page."})
        return {k: v for k, v in updates.items() if k not in authority.FIELDS}

    async def _new_horse_turnout(request: Request, user=Depends(get_current_user)):
        """C72/C73: refused before a Quick Add receipt is claimed, so a refusal releases the held input. A retry of a
        request that already has a receipt is left to the receipt guard (it replays or reports the original)."""
        from core import turnout_approvals
        if not turnout_approvals.enabled():
            return
        request_id = request.headers.get("X-Editor-Request-ID")
        if request_id and isinstance(user, dict) and user.get("id"):
            from core.editor_commands import identity
            from core.quick_add_commands import COLLECTION as QUICK_ADD_RECEIPTS
            try:
                seen = await db[QUICK_ADD_RECEIPTS].find_one(identity(user, "quick_add_horse", "create", request_id), {"_id": 1})
            except Exception:
                seen = None
            if seen:
                return
        try:
            raw = await request.json()
        except Exception:
            return
        if isinstance(raw, dict):
            from core.tenancy import resolve_barn_id
            await turnout_approvals.check_new_horse(db, user, resolve_barn_id(user), raw)

    @router.post("/horses")
    async def create_horse(body: HorseIn, user=Depends(get_current_user), _active=Depends(enforce_active_facility),
                           _turnout=Depends(_new_horse_turnout)):
        # FD-02 limited-trial enforcement: one horse while the window is open,
        # no owner writes after it closes until a plan is active.
        from core.quick_add_commands import refusal_writes_nothing
        # It only reads; a plan it could not read is refused before any write, so that claim is released too.
        async with refusal_writes_nothing(also=(limited_trial.PlanCheckUnavailable,)):
            await limited_trial.require_horse_capacity(db, user)
        doc = body.model_dump()
        choice = doc.pop("facility_care_authority", None)  # recorded below, never on the horse
        # FD-2026-10-02-43 item 1: barn management, a trainer or an owner adds
        # a horse. An owner's horse is their own. Management and trainers name
        # the owner as they add it: any member of the barn (themselves
        # included, since staff keep horses too) or one of its owner records.
        role = barn_scope.role_of(user)
        if role == "horse_owner":
            async with refusal_writes_nothing():  # it only reads, so the form stays free
                await refuse_a_minor(db, user, user.get("barn_id"))
            doc["owner_id"] = user["id"]
        elif barn_scope.is_barn_lead(user):
            owner_id = (doc.get("owner_id") or "").strip()
            if not owner_id:
                raise HTTPException(422, "Choose the horse's owner")
            known = await db.users.find_one(barn_filter(user, {"id": owner_id}), {"_id": 0, "id": 1}) \
                or await db.owners.find_one(barn_filter(user, {"id": owner_id}), {"_id": 0, "id": 1})
            if not known:
                raise HTTPException(422, "That owner was not found in this barn")
            async with refusal_writes_nothing():
                await refuse_naming_a_minor(db, owner_id, user.get("barn_id"))
            doc["owner_id"] = owner_id
        else:
            raise HTTPException(403, "Only barn management, a trainer or an owner adds a horse")
        # C72 (lead, 3 Nov; founder 11:33Z): a new horse's stall and turnout group are the barn's or a trainer's.
        from core import turnout_approvals
        if turnout_approvals.enabled():
            from core.tenancy import resolve_barn_id
            await turnout_approvals.check_new_horse(db, user, resolve_barn_id(user), {**doc, "facility_care_authority": choice})
        doc.update({"id": new_id(), "created_at": _iso(_now_utc())})
        # Phase 4B-1: stamp the caller's barn at write time.
        stamp_barn(user, doc)
        # C73: the owner's answer is written before the horse, keyed by its new id, so a horse is never saved
        # without the answer given with it (a Quick Add receipt reconciled from the horse never re-runs this).
        answer = turnout_approvals.authority_choice(choice) if turnout_approvals.enabled() else None
        if answer is not None:
            await turnout_approvals.record_new_horse_authority(db, doc["barn_id"], doc["id"], user, answer)
        # Founder answer 18: who made the profile decides a change its unreachable owner can't. Kept off the horse.
        from core import horse_profile_creators
        await horse_profile_creators.record(db, horse_id=doc["id"], barn_id=doc["barn_id"], user=user, now=doc["created_at"])
        from core.quick_add_commands import insert_record as insert_quick_record
        await insert_quick_record(db,"horses",doc)
        return clean(doc)

    @router.get("/horses/{horse_id}")
    async def get_horse(horse_id: str, account_id: Optional[str] = None, user=Depends(get_current_user)):
        if is_provider_user(user):
            grants = await provider_grants(db, user)
            h = await db.horses.find_one(grant_horse_filter(grants, horse_id), {"_id": 0})
            if not h:
                raise HTTPException(404, "Horse not found")
            h = await emergency_vet_record.end_by_recorded_changes(db, h)
            return provider_horse_view(await horse_photo.apply_single(db, user, h), grants)  # FD-27 redactions, no barn access lists
        # Scope is the request's active barn (core.account_route_context.active_read_account: a named account that is not it answers 404).
        h = await db.horses.find_one(await account_horse_read_filter(db, user, account_id=account_id, extra={"id": horse_id}), {"_id": 0})
        if not h:
            raise HTTPException(404, "Horse not found")
        return (await _for_reader(user, [await horse_photo.apply_single(db, user, h)]))[0]

    @router.patch("/horses/{horse_id}")
    async def update_horse(horse_id: str, body: Dict[str, Any], user=Depends(get_current_user), _active=Depends(enforce_active_facility)):
        await limited_trial.require_write_allowed(db, user)
        scope = horse_read_filter(user, {"id": horse_id})
        existing = await db.horses.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Horse not found")
        # Audit finding 1 (2 Oct 2026): this took a free-form body from any barn
        # member and wrote any field, owner_id included, so anyone could make
        # themselves a horse's owner. Now: the barn's managers, a trainer, or the
        # horse's own owner; a named set of descriptive fields; assignments for
        # managers only; ownership only through the transfer flow.
        # Who may edit, and never a merged profile: one function, so another write to the profile can ask it (FU-HLC-01).
        from core import horse_profile_writes
        await horse_profile_writes.require_profile_edit(db, user, existing)
        allowed = _HORSE_EDIT_FIELDS | (_HORSE_MANAGER_FIELDS if horse_profile_writes.edits_as_manager(user) else frozenset())
        # FF-06-R010: request_id and base travel with the edit; they are not fields of the horse.
        fields, request_id, base = horse_profile_writes.split_body(body)
        # Phase 4B-1 behaviour kept: barn_id and id are dropped silently, never written.
        updates = {k: v for k, v in fields.items() if k not in ("barn_id", "id")}
        refused = sorted(k for k in updates if k not in allowed)
        if refused:
            raise HTTPException(422, f"These fields cannot be changed here: {', '.join(refused)}")
        updates = _identity_stays_out(existing, updates)
        from core import care_rehab_limits  # FF-10-R007: a horse on stall rest keeps the order's status until it ends
        await care_rehab_limits.guard_status_change(db, existing, updates)
        # Stall and turnout group are stored as checked: trimmed, and blank means not set (turnout_plans compares them so).
        for key in ("stall", "turnout_group"):
            if isinstance(updates.get(key), str):
                updates[key] = updates[key].strip() or None
        if "turnout_schedule" in updates:
            if updates["turnout_schedule"] in ("", None):
                updates["turnout_schedule"] = None
            elif updates["turnout_schedule"] not in TURNOUT_SCHEDULES:
                raise HTTPException(422, "turnout_schedule is day or night")
        # FF-18-R004 (turnout_plans): turnout group and stall are plan fields (QR-094).
        from core import turnout_plans
        await turnout_plans.check_horse_record(db, user, existing.get("barn_id"), existing, updates)
        # A merge that lands between the read above and this write leaves the merged profile untouched.
        write_scope = {**scope, "lifecycle_state": {"$ne": "merged"}}
        if request_id is None:
            if not await horse_profile_writes.legacy_write(db, write_scope, updates):
                await _refuse_unwritten(scope)   # nothing was written: say why (merged, gone, or changed)
        else:
            # Once per request id, and only over the values the editor read (no last write wins).
            await horse_profile_writes.guarded_write(db, scope=write_scope, horse_id=horse_id, user=user,
                                                     updates=updates, request_id=request_id, base=base)
        from core import turnout_approvals  # C72: owner notices for a direct change written under standing authority
        await turnout_approvals.send_owner_notices(db)
        from core import care_ledger_turnout  # C72: a changed stall or group clears its "Care Ledger had" note
        await care_ledger_turnout.horse_record_written(db, horse_id, {**existing, **(base or {})}, updates)
        updated = await db.horses.find_one(scope, {"_id": 0})
        return (await _records_for_their_readers(user, [await _horse_response(updated)]))[0]

    async def _passport_values_to_owner(user, horse_id: str, passport: Dict[str, Any], now: str) -> Optional[Dict[str, Any]]:
        """Lead's ruling, 4 Nov: management's passport upload records the document as ever, and an identity value on it
        that differs from the horse becomes a change request to the owner. Returns what the uploader is told when that
        value couldn't be asked (the horse kept changing), else None."""
        from core import horse_identity_authority as authority, horse_identity_requests as requests
        chip = (passport.get("microchip_number") or "").strip()
        if not authority.enabled() or not chip:
            return
        try:
            # Never a merged profile: a request there could not be decided or withdrawn (routes/horses._identity_reader).
            unmerged = {"id": horse_id, "lifecycle_state": {"$ne": "merged"}}
            horse = await db.horses.find_one(horse_read_filter(user, unmerged), {"_id": 0})
            if not horse or authority.no_owner_on_file(horse) \
                    or await authority.standing(db, user, horse, horse.get("barn_id")):
                return
            for _attempt in range(3):
                try:
                    row = await requests.create(db, user=user, horse=horse, updates={"microchip_number": chip},
                                                now=now, today=_now_utc().date(), reason="From the passport document",
                                                source="passport")
                    break
                except HTTPException as exc:
                    code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
                    if code in ("identity_request_retry", "identity_request_unknown"):   # not saved, or not known to be
                        return {"state": "not_asked",
                                "reason": "not_saved" if code == "identity_request_retry" else "unknown"}
                    if code == "identity_request_open":   # this uploader's own request about the number is waiting
                        waiting = await _waiting_passport_request(user, horse)
                        if waiting:
                            return await _passport_already_asked(waiting, horse, chip, now)
                        continue   # closed since the save read it: ask again
                    if code != "horse_changed":
                        return   # the same value: the document stands either way
                    # FF-06-R007: an identity change landed after the horse was read. Read it again and ask about the value
                    # it has now, so the passport's differing value isn't lost.
                    horse = await db.horses.find_one(horse_read_filter(user, unmerged), {"_id": 0})
                    if not horse or authority.no_owner_on_file(horse):
                        return   # merged or gone meanwhile, or no owner on file now: nothing to ask
            else:
                import logging
                logging.getLogger(__name__).warning("passport upload for horse %s: its microchip number was not asked "
                                                    "of the owner, because the horse kept changing", horse_id)
                return {"state": "not_asked", "reason": "horse_changed"}   # the document stands; the uploader is told to ask
        except Exception:  # noqa: BLE001 - the document is recorded; a database error asking about its value says so
            import logging
            logging.getLogger(__name__).exception("passport upload for horse %s: its microchip number could not be asked "
                                                  "of the owner", horse_id)
            return {"state": "not_asked", "reason": "not_saved"}
        await requests.notify_decider(db, row, horse, now=now)   # founder 14b: whether they were told stays on the request

    async def _waiting_passport_request(user, horse: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        from core import horse_identity_requests as requests
        return await db[requests.COLLECTION].find_one(
            {"horse_id": horse["id"], "barn_id": horse.get("barn_id"), "status": requests.PENDING,
             "requester_user_id": user.get("id"), "fields": "microchip_number"}, {"_id": 0})

    async def _passport_already_asked(waiting: Dict[str, Any], horse: Dict[str, Any], chip: str,
                                      now: str) -> Optional[Dict[str, Any]]:
        """The uploader's own earlier request about the microchip number is still waiting. For the same number it is
        that request: if its first send never kept whether the owner was told (a lost answer, a restart), they are told
        now, as a resend is; within the grace the first send may still be telling, so nothing is sent twice and the
        uploader is told it isn't confirmed yet. For another number the owner isn't asked while the first stands, and the
        uploader is told."""
        from core import horse_identity_requests as requests
        if (waiting.get("updates") or {}).get("microchip_number") != chip:
            return {"state": "not_asked", "reason": "request_open"}
        if requests.notice_never_kept(waiting, now):
            await requests.notify_decider(db, waiting, horse, now=now)
        elif not (waiting.get("notification") or {}).get("state"):
            return {"state": "unconfirmed"}
        return None

    async def _tell_quietly(notice) -> None:
        """A failed notice leaves the decision standing."""
        try:
            await notice
        except Exception:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).exception("horse identity notice failed")

    @router.post(
        "/horses/{horse_id}/passport",
        dependencies=[Depends(require_capability("barn:manage", get_current_user))],
    )
    async def upsert_horse_passport(
        horse_id: str,
        body: HorsePassportIn,
        user=Depends(get_current_user),
        _active=Depends(enforce_active_facility),
    ):
        _refuse_merged(await _managed_horse(horse_id, user))
        now = _iso(_now_utc())
        passport = {
            **body.model_dump(),
            "horse_id": horse_id,
            "barn_id": user.get("barn_id") or "primary",
            "updated_at": now,
            "updated_by_user_id": user.get("id"),
            "lifecycle_state": "passport_recorded",
        }
        await care_editor_commands.update_one(db, "horse_passports",
            barn_filter(user, {"horse_id": horse_id}),
            {"$set": passport, "$setOnInsert": {"id": new_id(), "created_at": now}},
            upsert=True,
        )
        await _record_lifecycle_event(user, {
            "horse_id": horse_id,
            "event_type": "horse.passport_recorded",
            "payload": passport,
        })
        not_asked = await _passport_values_to_owner(user, horse_id, passport, now)
        saved = await db.horse_passports.find_one(barn_filter(user, {"horse_id": horse_id}), {"_id": 0})
        if saved:   # what this upload saved, even if another upload saved since: its word is about its own number
            saved = {**saved, **{k: v for k, v in passport.items() if k != "_id"}}
        return {**saved, "identity_request": not_asked} if not_asked and saved else saved

    @router.post(
        "/horses/{horse_id}/corrections",
        dependencies=[Depends(require_capability("barn:manage", get_current_user))],
    )
    async def create_horse_correction(
        horse_id: str,
        body: HorseCorrectionIn,
        user=Depends(get_current_user),
        _active=Depends(enforce_active_facility),
    ):
        horse = await _managed_horse(horse_id, user)
        _refuse_merged(horse)
        if not (body.reason or "").strip():
            raise HTTPException(422, "A reason is required for a correction")
        from core import horse_identity_authority as identity
        updates = dict(body.updates)
        stamped = None
        if identity.enabled():   # founder C84: with an owner on file a dispute is a request to them, not a correction
            if not identity.no_owner_on_file(horse):
                raise HTTPException(409, {"code": "identity_use_request", "message": "This horse has an owner, so identity "
                                          "changes go to them. Send a change request."})
            stamped = {"source": "identity_edit", "acting": identity.MANAGEMENT_FOR_NO_OWNER}
        return clean(await _commit_identity(user, horse_id, reason=body.reason, updates=updates, evidence_url=body.evidence_url,
                                            prepare=lambda current, _version: (updates, identity.birth_set_by_correction(current, updates)),
                                            stamped=stamped))

    def _profile_version(horse: Dict[str, Any]) -> int:
        from core.horse_profile_writes import VERSION_FIELD
        try:   # a version written by older code as something other than a number counts from zero
            return int(horse.get(VERSION_FIELD) or 0)
        except (TypeError, ValueError):
            return 0

    async def _commit_identity(user, horse_id: str, *, reason: str, updates: Dict[str, Any], evidence_url=None,
                               prepare=None, on_commit=None, stamped: Optional[Dict[str, Any]] = None):
        """One identity change, whoever makes it. ``prepare(current, version)`` may narrow the change to what differs
        from the horse as the transaction reads it, and returns ``(updates, also)``: ``also`` is written with it but is
        not named in the history. ``on_commit(session, correction, current)`` writes anything else that must commit
        with it. ``stamped`` marks the record."""
        from core.horse_profile_writes import VERSION_FIELD
        from core import horse_identity_authority as authority, horse_identity_requests as requests
        scope = horse_read_filter(user, {"id": horse_id})
        stamp = _iso(_now_utc())
        staled: List[Dict[str, Any]] = []   # founder 14b: pending requests this change made stale, told after commit
        changed_horse: Dict[str, Any] = {}

        # FF-06-R002: the correction record, the horse's new values and the lifecycle event commit together or not
        # at all. The prior values come from the horse as the transaction reads it (and as the editor reviewed it),
        # and the correction carries the profile version it produced, shared with guarded edits (FF-06-R010).
        async def apply(session):
            nonlocal updates, staled, changed_horse
            staled, changed_horse = [], {}
            current = await db.horses.find_one(scope, {"_id": 0}, session=session)
            if not current:
                raise HTTPException(404, "Horse not found")
            _refuse_merged(current)
            care_editor_commands.guarded_source("horses", current)   # unchanged since the editor read it
            before_version = _profile_version(current)
            also: Dict[str, Any] = {}
            if prepare:
                updates, also = prepare(current, before_version)
            correction = {
                "id": new_id(),
                "horse_id": horse_id,
                "barn_id": user.get("barn_id") or "primary",
                "reason": reason,
                "updates": updates,
                # G1 A13 (V5F-029, founder 20 Sep): the prior value stays in the
                # horse's history; a correction never erases what was recorded.
                "previous": {key: current.get(key) for key in {**updates, **also}},
                "created_by_name": user.get("full_name"),
                "evidence_url": evidence_url,
                **(stamped or {}),
                "status": "applied" if updates else "recorded",
                "previous_version": before_version,
                "version": before_version + 1 if updates else before_version,
                "created_at": stamp,
                "created_by_user_id": user.get("id"),
            }
            if updates:
                written = await db.horses.update_one(
                    {**scope, "lifecycle_state": {"$ne": "merged"}, VERSION_FIELD: current.get(VERSION_FIELD)},
                    {"$set": {**updates, **also, "updated_at": stamp, VERSION_FIELD: before_version + 1}}, session=session)
                if not written.matched_count:
                    await _refuse_unwritten(scope, session)
            await db.horse_corrections.insert_one(dict(correction), session=session)
            if on_commit:
                await on_commit(session, correction, current)
            if updates and authority.enabled():
                # After on_commit, so a request being accepted here is already closed and never goes stale itself.
                changed_horse = {**current, **updates, **also}
                staled = await requests.stale_on_change(db, current, [*updates, *also], by_user_id=user.get("id"),
                                                        now=stamp, after=changed_horse, session=session)
                # FF-06-R007: a request being saved at the same moment bumps this too, so one of the two is read again:
                # this change then sees that request (and stales it above), or the request sees this version and is refused.
                await requests.bump_serial(db, horse_id, session)
            await db.horse_lifecycle_events.insert_one({
                "id": new_id(), "barn_id": correction["barn_id"], "horse_id": horse_id,
                "event_type": "horse.correction_applied" if updates else "horse.correction_recorded",
                "payload": correction, "actor_user_id": user.get("id"), "created_at": stamp}, session=session)
            return correction

        from pymongo.errors import PyMongoError
        from pymongo.read_concern import ReadConcern
        from pymongo.write_concern import WriteConcern
        try:
            if authority.enabled():   # outside the transaction, so the transaction only updates it; failing, nothing was saved
                await requests.ensure_serial(db, horse_id)
            async with await db.client.start_session() as session:
                correction = await session.with_transaction(
                    apply, read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"),
                    max_commit_time_ms=10000)
        except PyMongoError as exc:
            if exc.has_error_label("UnknownTransactionCommitResult"):
                raise HTTPException(409, {"code": "horse_correction_unknown",
                                          "message": "The correction may or may not have been saved. Check the "
                                                     "horse's history before trying again."}) from None
            raise HTTPException(409, {"code": "horse_correction_retry",
                                      "message": "The correction was not saved. Check the horse, then try again."}) from None
        for row in staled:   # the change stands whether or not a notice can be sent
            await _tell_quietly(requests.tell_the_requester(db, row, changed_horse, outcome=requests.STALE, now=stamp))
        return correction

    async def _identity_reader(user, horse_id: str):
        """The horse and how this person stands to its identity, behind the switch. Anyone with no part in it gets the
        404 of any other horse."""
        from core import horse_identity_authority as authority
        if not authority.enabled():
            raise HTTPException(404, "Not found")
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
        if not horse or horse.get("lifecycle_state") == "merged":
            raise HTTPException(404, "Horse not found")
        acting = await authority.standing(db, user, horse, horse.get("barn_id"))
        if not acting and "request" not in authority.field_authority(None, user).values():
            raise HTTPException(404, "Horse not found")
        return horse, acting

    @router.get("/horses/{horse_id}/identity/authority")
    async def read_identity_authority(horse_id: str, user=Depends(get_current_user)):
        """FF-06-R001 (founder C83): the horse's identity, what this person may do with each field, and the notes kept
        with its passport."""
        from core import horse_identity_authority as authority
        horse, acting = await _identity_reader(user, horse_id)
        passport = await db.horse_passports.find_one({"horse_id": horse_id, "barn_id": horse.get("barn_id")}, {"_id": 0})
        view = authority.view(horse, acting, user, passport, version=_profile_version(horse))
        from core import horse_identity_requests as requests
        # The decider and management see every open request; a trainer sees their own.
        sees_all = acting or barn_scope.is_barn_management(user)
        # Founder answer 18: while the owner on file can't be reached, the profile's manager decides others' requests.
        # Who may decide depends on who asked (nobody decides their own), so each request says so for this reader.
        decides = not acting and await requests.decides_for_unreachable_owner(db, user, horse)
        # Answer 18 part A: whoever manages the profile also sees the requests waiting for a reachable owner, to remind
        # (pending ones only; the closed ones keep their readers).
        watches = not acting and await requests.watches_for_owner(db, user, horse)
        pending = await requests.pending_for(db, horse, user_id=None if sees_all or decides or watches else user.get("id"))
        for row in pending:
            row["can_decide"] = bool(acting) or (not acting and row.get("requester_user_id") != user.get("id")
                                                 and await requests.decides_for_unreachable_owner(db, user, horse, row))
            # Answer 18 part A: with an owner who can be reached, the profile's manager may remind them.
            row["can_remind"] = not row["can_decide"] and await requests.may_remind(db, user, horse, row)
        view["requests"] = pending
        view["decides_for_owner"] = not acting and (decides or any(r["can_decide"] for r in pending))
        # Founder 14b: Identity/Passport > Change requests keeps the decided ones too, for the same readers.
        closed = await requests.history_for(db, horse, user_id=None if sees_all or decides else user.get("id"), stored=True)
        now = _iso(_now_utc())
        view["closed_requests"] = []
        for kept in closed:
            # FF-06-R007: apart from the decision, whether the person who asked was told it, for whoever may try again.
            # Read from the row as kept: who decided it isn't in the public view.
            row = requests.public(kept)
            row["can_retry_outcome_notice"] = (requests.outcome_notice_retryable(kept, now)
                                               and await requests.may_retry_outcome_notice(db, user, horse, kept, acting))
            view["closed_requests"].append(row)
        return view

    @router.get("/me/identity-requests")
    async def my_identity_requests(user=Depends(get_current_user)):
        """Founder 14b: My Requests, the durable receipt of each identity change this person asked for. Whole while they
        can still read the horse's identity (the same test as the horse's page); limited once they can't."""
        from core import horse_identity_authority as authority, horse_identity_requests as requests
        if not authority.enabled():
            raise HTTPException(404, "Not found")

        async def readable_at(horse_id: str) -> Optional[str]:
            """The barn the horse is at, when this person can read its identity there (as _identity_reader)."""
            horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
            if not horse or horse.get("lifecycle_state") == "merged":
                return None
            acting = await authority.standing(db, user, horse, horse.get("barn_id"))
            readable = bool(acting) or "request" in authority.field_authority(None, user).values()
            return (horse.get("barn_id") or "") if readable else None

        items, more = await requests.mine(db, user, readable_at)
        return {"items": items, "truncated": more}

    @router.post("/horses/{horse_id}/identity/edit")
    async def edit_identity(horse_id: str, body: HorseIdentityEditIn, user=Depends(get_current_user),
                            _active=Depends(enforce_active_facility)):
        """FF-06-R001 (founder C83, C84): the owner changes any identity item, with no approval. A change to breed, age,
        sex or date of birth needs a note, which stays with the passport. With no owner on file, barn management acts
        as the owner and the history says so.

        FF-06-R010 (b): sent with an operation id, the same change sent again (a retry after a lost answer) answers as the
        saved change did and never changes the horse twice. A change that meets a newer profile version keeps its 409's
        code and message, and names the identity fields changed since that version, with their values now."""
        from core import horse_identity_authority as authority
        await limited_trial.require_write_allowed(db, user)
        horse, acting = await _identity_reader(user, horse_id)
        if not acting:
            raise HTTPException(403, {"code": "identity_owner_only", "message": "Only the horse's owner changes this "
                                                                                "directly."})
        asked = _edit_asked(horse_id, body) if body.operation_id else None
        if body.operation_id:
            prior = await _edit_replayed(user, horse_id, body.operation_id, asked)
            if prior:
                return clean(prior)
        today = _now_utc().date()
        wanted, birth = authority.clean_updates(body.updates, today=today)
        note = authority.clean_note(body.note)
        barn_id = horse.get("barn_id")

        def prepare(current, version):
            if version != body.version:
                raise HTTPException(409, {"code": "horse_changed", "message": "This horse changed while you were editing. "
                                                                              "Reload it and try again."})
            changes, also = authority.changed(current, wanted, birth)
            if not changes:
                raise HTTPException(422, "Nothing has changed.")
            if authority.note_is_needed(changes) and not note:
                raise HTTPException(422, {"code": "identity_note_required",
                                          "message": "Say why, in a note kept with the horse's passport."})
            return changes, also

        fallback = "Changed by the owner" if acting == authority.OWNER else "Changed by the barn, no owner on file"
        stamped = {"source": "identity_edit", "acting": acting}
        if body.operation_id:
            stamped.update(operation_id=body.operation_id, asked_sha256=asked)
        try:
            return clean(await _commit_identity(user, horse_id, reason=note or fallback, updates={},
                                                prepare=prepare, on_commit=_keeper(note, horse_id, barn_id, user, acting),
                                                stamped=stamped))
        except HTTPException as refused:
            code = refused.detail.get("code") if isinstance(refused.detail, dict) else None
            if code not in ("horse_changed", "horse_correction_unknown"):
                raise
            # The same change sent twice at once: the other send saved it and moved the version. Or the commit's result
            # was lost: read back, it is the saved change.
            prior = await _edit_replayed(user, horse_id, body.operation_id, asked) if body.operation_id else None
            if prior:
                return clean(prior)
            if code != "horse_changed":
                raise
            raise HTTPException(409, {**refused.detail, **await _identity_changed_since(user, horse_id, body.version)}) from None

    def _edit_asked(horse_id: str, body: HorseIdentityEditIn) -> str:
        """What an owner's change was sent with, so the same operation id sent again is known as the same change."""
        sent = json.dumps({"horse_id": horse_id, "version": body.version, "updates": body.updates, "note": body.note},
                          sort_keys=True, default=str)
        return hashlib.sha256(sent.encode()).hexdigest()

    async def _edit_replayed(user, horse_id: str, operation_id: str, asked: str) -> Optional[Dict[str, Any]]:
        """FF-06-R010 (b): this person's change already saved under this operation id, as it was saved; None if there is
        none. The same id sent with a different change is refused, never read as the first. Read with majority concern,
        so a save a failover could still roll back is never answered as saved."""
        from pymongo.read_concern import ReadConcern
        saved = db.horse_corrections.with_options(read_concern=ReadConcern("majority"))
        prior = await saved.find_one({"horse_id": horse_id, "created_by_user_id": user.get("id"), "source": "identity_edit",
                                      "operation_id": operation_id}, {"_id": 0})
        if prior and prior.get("asked_sha256") != asked:
            raise HTTPException(409, {"code": "operation_id_reused",
                                      "message": "This was already sent as a different change. Reload the horse and "
                                                 "try again."})
        return prior

    async def _identity_changed_since(user, horse_id: str, version: int) -> Dict[str, Any]:
        """FF-06-R010 (b): the identity fields changed after the profile version this person read, and their values now,
        from the history each identity change keeps with the version it made. A profile edit that changed no identity
        field names none. The person editing reads every identity field (they act as the owner)."""
        from core import horse_identity_authority as authority
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0}) or {}
        since = await db.horse_corrections.find(
            {"horse_id": horse_id, "status": "applied", "version": {"$gt": version}}, {"_id": 0, "updates": 1}).to_list(500)
        fields = sorted({key for row in since for key in (row.get("updates") or {}) if key in authority.FIELDS})
        current = {key: authority.stated_birth(horse) if key == "date_of_birth" else authority.as_stored(horse.get(key))
                   for key in fields}
        return {"changed_fields": fields, "current": current}

    def _keeper(note: str, horse_id: str, barn_id: str, user, acting: str, *, after=None):
        """Keeps the note with the passport, in the change's own transaction."""
        async def keep_the_note(session, correction, current):
            if after:
                await after(session)
            if not note:
                return
            entry = {"id": new_id(), "note": note, "fields": sorted(correction["updates"]), "created_at": correction["created_at"],
                     "created_by_user_id": user.get("id"), "created_by_name": user.get("full_name"), "acting": acting,
                     "previous": correction["previous"], "updates": correction["updates"]}
            await db.horse_passports.update_one({"horse_id": horse_id, "barn_id": barn_id},
                                                {"$push": {"identity_notes": entry},
                                                 "$setOnInsert": {"id": new_id(), "created_at": correction["created_at"]}},
                                                upsert=True, session=session)
        return keep_the_note

    @router.post("/horses/{horse_id}/identity/requests")
    async def request_identity_change(horse_id: str, body: HorseIdentityRequestIn, user=Depends(get_current_user),
                                      _active=Depends(enforce_active_facility)):
        """FF-06-R002 (founder C83, C84): barn management, a barn owner or a trainer asks the owner to change an identity
        item, with a reason. The owner side changes it directly instead."""
        from core import horse_identity_authority as authority, horse_identity_requests as requests
        await limited_trial.require_write_allowed(db, user)
        horse, acting = await _identity_reader(user, horse_id)
        if acting or "request" not in authority.field_authority(None, user).values():
            raise HTTPException(409, {"code": "identity_edit_directly", "message": "You can change this directly."})
        now = _iso(_now_utc())
        row = await requests.create(db, user=user, horse=horse, updates=body.updates, reason=body.reason, now=now,
                                    today=_now_utc().date(), operation_id=body.operation_id,
                                    base_version=body.base_version, current_version=_profile_version(horse))
        if row.get("replayed"):   # sent again with its operation id: the saved request, as it stands now
            if requests.notice_never_kept(row, now):
                # Its first send saved it long enough ago but never kept whether anyone was told (a restart, a lost
                # write): tell now. Within the grace the first send may still be telling, so this one doesn't.
                row["notification"] = await requests.notify_decider(db, row, horse, now=now)
            return requests.public(row)
        # Founder 14b: saving, notifying and deciding are separate. The request is saved; this says whether the owner was told.
        row["notification"] = await requests.notify_decider(db, row, horse, now=now)
        return requests.public(row)

    async def _pending_request(horse: Dict[str, Any], request_id: str) -> Dict[str, Any]:
        from core import horse_identity_requests as requests
        row = await db[requests.COLLECTION].find_one({"id": request_id, "horse_id": horse["id"], "barn_id": horse.get("barn_id")}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Request not found")
        if row.get("status") == requests.STALE:   # founder 14b: closed when its detail changed, before anyone decided
            raise HTTPException(409, {"code": "identity_request_stale", "fields": row.get("stale_fields") or [],
                                      "message": "This has changed since the request was made, so it can't be applied. "
                                                 "Ask for it again if it still matters."})
        if row.get("status") != requests.PENDING:
            raise HTTPException(409, {"code": "identity_request_closed", "message": f"This request is {row.get('status')}."})
        return row

    async def _decides_for_unreachable_owner(user, horse: Dict[str, Any], request_id: str) -> str:
        """Founder answer 18: with the owner on file unreachable, the profile's manager decides, never their own request."""
        from core import horse_identity_requests as requests
        row = await db[requests.COLLECTION].find_one({"id": request_id, "horse_id": horse["id"], "barn_id": horse.get("barn_id")},
                                                     {"_id": 0, "requester_user_id": 1})
        if row and await requests.decides_for_unreachable_owner(db, user, horse, row):
            return requests.FOR_UNREACHABLE_OWNER
        raise HTTPException(403, {"code": "identity_owner_only", "message": "Only the horse's owner decides this."})

    async def _close_request(request_id: str, status: str, user, *, note: Optional[str] = None, session=None) -> None:
        from core import horse_identity_requests as requests
        stamp = _iso(_now_utc())
        closing = {"status": status, "decided_at": stamp, "decided_by_user_id": user.get("id"), "decision_note": note}
        if status in requests.DECIDED:   # FF-06-R007: until it is told, its notice is being sent
            closing["outcome_notice"] = requests.sending_outcome(stamp)
        closed = await db[requests.COLLECTION].update_one(
            {"id": request_id, "status": requests.PENDING}, {"$set": closing}, session=session)
        if not closed.modified_count:
            raise HTTPException(409, {"code": "identity_request_closed", "message": "This request was already decided."})

    @router.post("/horses/{horse_id}/identity/requests/{request_id}/accept")
    async def accept_identity_request(horse_id: str, request_id: str, body: HorseIdentityDecisionIn, user=Depends(get_current_user),
                                      _active=Depends(enforce_active_facility)):
        """The owner side accepts: the change applies as the owner's own, in one transaction with the request's close and
        the note. A field that has changed since is never replaced unseen."""
        from core import horse_identity_authority as authority, horse_identity_requests as requests
        await limited_trial.require_write_allowed(db, user)
        horse, acting = await _identity_reader(user, horse_id)
        if not acting:
            acting = await _decides_for_unreachable_owner(user, horse, request_id)
        row = await _pending_request(horse, request_id)
        note = authority.clean_note(body.note) or row.get("reason") or ""

        def prepare(current, _version):
            stale = requests.stale_fields(row, current)
            if stale:
                raise HTTPException(409, {"code": "identity_request_stale", "fields": stale, "message": "This has changed since "
                                          "the request was made, so it can't be applied. Ask for it again if it still matters."})
            # What the owner reads on the request, as it was asked: the fields it names, and the day an age was stated.
            changes, also = authority.changed(current, row.get("updates") or {}, row.get("also") or {})
            if not changes:
                raise HTTPException(409, {"code": "identity_request_stale", "fields": [], "message": "The horse already says this."})
            return changes, also

        async def close(session):
            await _close_request(request_id, requests.ACCEPTED, user, note=authority.clean_note(body.note) or None, session=session)

        try:
            await _commit_identity(user, horse_id, reason=note, updates={}, prepare=prepare,
                                   on_commit=_keeper(note, horse_id, horse.get("barn_id"), user, acting, after=close),
                                   stamped={"source": "identity_request", "acting": acting, "request_id": request_id,
                                            "requester_user_id": row.get("requester_user_id")})
        except HTTPException as exc:
            if isinstance(exc.detail, dict) and exc.detail.get("code") == "identity_request_stale":
                await _close_request(request_id, requests.STALE, user)
                await _tell_quietly(requests.tell_the_requester(db, row, horse, outcome=requests.STALE, now=_iso(_now_utc())))
            raise
        await _tell_quietly(requests.tell_the_requester(db, row, horse, outcome="accepted", now=_iso(_now_utc())))
        return {"id": request_id, "status": requests.ACCEPTED}

    @router.post("/horses/{horse_id}/identity/requests/{request_id}/decline")
    async def decline_identity_request(horse_id: str, request_id: str, body: HorseIdentityDecisionIn, user=Depends(get_current_user),
                                       _active=Depends(enforce_active_facility)):
        from core import horse_identity_authority as authority, horse_identity_requests as requests
        await limited_trial.require_write_allowed(db, user)
        horse, acting = await _identity_reader(user, horse_id)
        if not acting:
            acting = await _decides_for_unreachable_owner(user, horse, request_id)
        row = await _pending_request(horse, request_id)
        note = authority.clean_note(body.note) or None

        await _close_with_history(row, requests.DECLINED, user, note=note, event_type="horse.identity_request_declined",
                                  noun="decline")
        await _tell_quietly(requests.tell_the_requester(db, row, horse, outcome="declined", now=_iso(_now_utc())))
        return {"id": request_id, "status": requests.DECLINED}

    async def _close_with_history(row: Dict[str, Any], status: str, user, *, note: Optional[str], event_type: str,
                                  noun: str) -> None:
        """FF-06-R007: a request's close and its entry in the horse's history land together, or neither does."""
        from pymongo.errors import PyMongoError
        from pymongo.read_concern import ReadConcern
        from pymongo.write_concern import WriteConcern

        async def close(session):
            await _close_request(row["id"], status, user, note=note, session=session)
            payload = {"source": "identity_request", "request_id": row["id"], "fields": row.get("fields")}
            if status == "declined":
                payload["reason"] = note
            await _record_lifecycle_event(user, {"horse_id": row["horse_id"], "event_type": event_type, "payload": payload},
                                          session=session)
        try:
            async with await db.client.start_session() as session:
                await session.with_transaction(close, read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"),
                                               max_commit_time_ms=10000)
        except PyMongoError as exc:
            if exc.has_error_label("UnknownTransactionCommitResult"):
                raise HTTPException(409, {"code": f"identity_{noun}_unknown", "message": f"The {noun} may or may not have been "
                                          "saved. Check the request before trying again."}) from None
            raise HTTPException(409, {"code": f"identity_{noun}_retry", "message": f"The {noun} was not saved. Try again."}) from None

    @router.post("/horses/{horse_id}/identity/requests/{request_id}/outcome-notice")
    async def retry_identity_outcome_notice(horse_id: str, request_id: str, user=Depends(get_current_user),
                                            _active=Depends(enforce_active_facility)):
        """FF-06-R007: try telling the person who asked how their request ended again, reusing the decision. Whoever
        decided it or decides for the horse now; never the person who asked; only once it is decided."""
        from core import horse_identity_requests as requests
        await limited_trial.require_write_allowed(db, user)
        horse, acting = await _identity_reader(user, horse_id)
        row = await db[requests.COLLECTION].find_one({"id": request_id, "horse_id": horse["id"], "barn_id": horse.get("barn_id")},
                                                     {"_id": 0})
        if not row:
            raise HTTPException(404, "Request not found")
        if row.get("status") not in requests.DECIDED:
            raise HTTPException(409, {"code": "identity_request_not_decided",
                                      "message": "There is no decision to tell them about yet."})
        if not await requests.may_retry_outcome_notice(db, user, horse, row, acting):
            raise HTTPException(403, {"code": "identity_outcome_notice_not_allowed",
                                      "message": "Only whoever decided this, or decides for this horse, can try this again."})
        if (row.get("outcome_notice") or {}).get("state") == requests.NOTIFIED:
            return {"id": request_id, "outcome_notice": row["outcome_notice"]}
        state = await requests.tell_the_requester(db, row, horse, outcome=row["status"], now=_iso(_now_utc()))
        return {"id": request_id, "outcome_notice": state}

    @router.post("/horses/{horse_id}/identity/requests/{request_id}/notify")
    async def notify_identity_request(horse_id: str, request_id: str, user=Depends(get_current_user),
                                      _active=Depends(enforce_active_facility)):
        """Founder 14b: try telling the owner again, reusing the saved request. Only its requester, only while it waits."""
        from core import horse_identity_requests as requests
        await limited_trial.require_write_allowed(db, user)
        horse, _ = await _identity_reader(user, horse_id)
        row = await _pending_request(horse, request_id)
        if row.get("requester_user_id") != user.get("id"):
            raise HTTPException(403, "Only the person who asked can try this again.")
        if (row.get("notification") or {}).get("state") == requests.NOTIFIED:
            return {"id": request_id, "notification": row["notification"]}
        return {"id": request_id, "notification": await requests.notify_decider(db, row, horse, now=_iso(_now_utc()))}

    @router.post("/horses/{horse_id}/identity/requests/{request_id}/remind")
    async def remind_identity_request(horse_id: str, request_id: str, request: Request, user=Depends(get_current_user),
                                      _active=Depends(enforce_active_facility)):
        """Founder answer 18, part A: the profile's manager reminds an owner who can be reached of a request waiting for
        them. They don't decide it. At most once a day per request."""
        from core import horse_identity_requests as requests
        await limited_trial.require_write_allowed(db, user)
        horse, _ = await _identity_reader(user, horse_id)
        row = await _pending_request(horse, request_id)
        if not await requests.may_remind(db, user, horse, row):
            raise HTTPException(403, {"code": "identity_request_remind_not_allowed",
                                      "message": "Only whoever manages the horse's profile reminds its owner, and only "
                                                 "while the owner can be reached."})
        try:
            done = await requests.remind_owner(db, row, horse, by=user, now=_iso(_now_utc()))
        except requests.NoLongerPending:
            raise HTTPException(409, {"code": "identity_request_not_pending",
                                      "message": "This request has already been decided or withdrawn."})
        except requests.NobodyToRemind:
            raise HTTPException(409, {"code": "identity_request_nobody_to_remind",
                                      "message": "Nobody on the owner's side could be reached with a reminder."})
        except requests.RemindedRecently as recent:
            raise HTTPException(409, {"code": "identity_request_reminded_recently",
                                      "message": f"The owner was reminded recently. You can remind them again after "
                                                 f"{recent.again_at[:16].replace('T', ' ')} UTC.",
                                      "again_at": recent.again_at})
        await audit.record(action="horse_identity.request_reminded", user=user, request=request,
                           resource_type="horse_identity_request", resource_id=request_id,
                           metadata={"horse_id": horse_id, "told": done["told"]}, _db=db)
        return {"id": request_id, "reminded_at": done["reminded_at"], "told": len(done["told"])}

    @router.post("/horses/{horse_id}/identity/requests/{request_id}/withdraw")
    async def withdraw_identity_request(horse_id: str, request_id: str, user=Depends(get_current_user),
                                        _active=Depends(enforce_active_facility)):
        from core import horse_identity_requests as requests
        horse, _ = await _identity_reader(user, horse_id)
        row = await _pending_request(horse, request_id)
        if row.get("requester_user_id") != user.get("id"):
            raise HTTPException(403, "Only the person who asked can withdraw this.")
        await _close_with_history(row, requests.WITHDRAWN, user, note=None, event_type="horse.identity_request_withdrawn",
                                  noun="withdrawal")
        await _tell_quietly(requests.tell_the_decider_it_was_withdrawn(db, row, horse, now=_iso(_now_utc())))
        return {"id": request_id, "status": requests.WITHDRAWN}

    @router.post(
        "/horses/{horse_id}/merge",
        dependencies=[Depends(require_capability("barn:manage", get_current_user))],
    )
    async def merge_horse(
        horse_id: str,
        body: HorseMergeIn,
        user=Depends(get_current_user),
        _active=Depends(enforce_active_facility),
    ):
        target = await _managed_horse(horse_id, user)
        if body.source_horse_id == horse_id:
            raise HTTPException(422, "Source and target horses must be different")
        if not (body.reason or "").strip():
            raise HTTPException(422, "A reason is required to reconcile duplicates")
        if target.get("lifecycle_state") == "merged":
            raise HTTPException(409, "This profile was itself merged into another horse")
        source = await db.horses.find_one(horse_read_filter(user, {"id": body.source_horse_id}), {"_id": 0})
        if not source:
            raise HTTPException(404, "Source horse not found")
        if source.get("lifecycle_state") == "merged":
            raise HTTPException(409, "That horse was already merged")
        await _refuse_different_owners(target, source)
        await _refuse_what_a_preview_refuses(target, source)
        agreed = await _refuse_a_stale_preview(target, source, body.preview_version, user)
        urgent = _refuse_an_unread_urgent_change(agreed, body)
        from core import horse_merge_preview, horse_merge_run
        from core.horse_owner_needed import a_minor_would_come_across, owners_to_copy
        moving = horse_merge_preview.enabled()
        now = _iso(_now_utc())
        merge = {
            "id": new_id(),
            "barn_id": user.get("barn_id") or "primary",
            "target_horse_id": target["id"],
            "source_horse_id": source["id"],
            "target_horse_name": target.get("name"),
            "source_horse_name": source.get("name"),
            "reason": body.reason,
            "created_by_name": user.get("full_name"),
            "status": "applied",
            "created_at": now,
            "created_by_user_id": user.get("id"),
        }
        if urgent:   # who ticked, when, and which change: ids only, never the typed text
            merge["urgent_change_read"] = {"by_user_id": user.get("id"), "at": now, "change_id": urgent.get("change_id"),
                                           "change_version": urgent.get("change_version")}
        event = {"id": new_id(), "barn_id": merge["barn_id"], "horse_id": target["id"],
                 "event_type": "horse.merge_applied", "payload": merge, "actor_user_id": user.get("id"),
                 "created_at": now}
        await _ensure_merge_index()
        from core import facility_admission, facility_locations, horse_identity_requests as identity_requests

        check_locations = facility_locations.enabled()

        # FF-06-R005: the merge row, the source marked merged and the event commit together or not at all, and
        # both horses are fenced: the target is the one the editor reviewed, the source still a live profile.
        async def apply(session):
            if check_locations:
                await facility_locations.lock_fence(db, merge["barn_id"], session)
            current_target = await db.horses.find_one(horse_read_filter(user, {"id": target["id"]}), {"_id": 0},
                                                      session=session)
            if not current_target or current_target.get("lifecycle_state") == "merged":
                raise HTTPException(409, "This profile was itself merged into another horse")
            care_editor_commands.guarded_source("horses", current_target)   # unchanged since the editor read it
            current_source = await db.horses.find_one(horse_read_filter(user, {"id": source["id"]}), {"_id": 0}, session=session)
            await _refuse_different_owners(current_target, current_source or source)   # as the two stand now
            if moving and await a_minor_would_come_across(db, current_target, current_source or source):
                raise HTTPException(409, {"code": "horse_merge_minor_owner", "message": "The other profile's owner is a minor, so they can't come across in a merge."})
            if moving and agreed is not None:   # the urgent change, read again at the transaction's snapshot
                stays_now = await horse_merge_preview.own_plan_stays_now(
                    db, target.get("barn_id"), source["id"], target["id"], session=session)   # the preview's own condition, read now
                now_urgent = await horse_merge_preview.other_urgent_change(
                    db, stays_now, current_source or source, session=session)
                if horse_merge_preview.urgent_change_key(now_urgent) != horse_merge_preview.urgent_change_key(urgent):
                    raise HTTPException(409, {"code": "horse_merge_preview_stale", "message": "Something changed on these profiles. Check the preview again."})
            if check_locations:
                await facility_admission.check_merge(db, merge["barn_id"], source["id"], target["id"], session)
            copied = owners_to_copy(current_target, current_source or source) if moving else {}   # founder C99; undo reads what came across
            # F5a-1: with the records moving, the kept horse takes the newer ownership stamp, so rows from before the
            # merged profile's sale stay fenced from its new owner (the lead, 17 Nov 2026).
            from core.horse_owner_needed import merge_fence_marker, stamp_to_carry
            stamp = stamp_to_carry(current_target, current_source or source) if moving else {}
            fence = merge_fence_marker(current_target, current_source or source) if moving else {}
            care = await emergency_vet_record.merge_updates_for(db, current_target, current_source or source, stamp,
                                                                owner_added=bool(copied), session=session)
            # Writing the target as well makes two crossed merges (S into T while T into S, or a chain) collide on
            # it: one commits, the other retries, reads the target merged and is refused.
            held = await db.horses.update_one(
                horse_read_filter(user, {"id": target["id"], "lifecycle_state": {"$ne": "merged"}}),
                {"$set": {"updated_at": now, **copied, **stamp, **fence, **care}}, session=session)
            if not held.matched_count:
                raise HTTPException(409, "This profile was itself merged into another horse")
            marked = await db.horses.update_one(
                horse_read_filter(user, {"id": source["id"], "lifecycle_state": {"$ne": "merged"}}),
                {"$set": {"lifecycle_state": "merged", "merged_into_horse_id": target["id"], "updated_at": now}},
                session=session)
            if not marked.matched_count:
                raise HTTPException(409, "That horse was already merged")
            # FF-06-R007: the merge and a change request saving on this profile both write its serial, so the later of
            # the two is read again. A request committed first is found here and holds the merge (founder C81: an open
            # process on the duplicate holds it); a merge committed first refuses the request. Either way, and with the
            # identity switch on or off, none is left waiting where nobody could decide or withdraw it.
            await identity_requests.bump_serial(db, source["id"], session)
            if await _identity_request_waiting(source, session=session):
                raise _identity_request_holds_the_merge()
            # FF-06-R008-B (the lead, 24 Nov 2026): a correction request waiting on the profile going away holds a
            # merge that moves records. That hold was read before this transaction, so it is read again here, under
            # the same condition. A request's save writes the serial above too (clinical_correction_requests._save),
            # so one committed first is found here, however late, and refuses the merge with the hold's own words.
            if moving:
                still = await horse_merge_preview.hold_now(db, "clinical_correction_requests", target=target,
                                                           source=source, session=session)
                # FF-08-R003: a hay instruction saved since that read too, and what it owes its owners and staff. Its save
                # writes the horse's row, as this does.
                from core import horse_merge_same_work as same_work
                held_now = [still] if still else [
                    *await same_work.care_bound_refusals(db, barn_id=source.get("barn_id"), source=source["id"],
                                                         target=target["id"], session=session),
                    *await horse_merge_preview.hay_save_owes_now(db, source.get("barn_id"), source["id"], session)]
                if held_now:
                    raise HTTPException(409, {"code": "horse_merge_refused", "message": held_now[0]["message"],
                                              "refused": held_now})
            applied = {**merge, **({"owner_copied": copied} if copied else {}), **({"ownership_stamp_carried": stamp} if stamp else {}), **fence}
            await db.horse_merges.insert_one(dict(applied), session=session)
            await db.horse_lifecycle_events.insert_one({**event, "payload": applied}, session=session)
            if moving:   # founder C81: the run starts only if the merge did
                await db[horse_merge_run.COLLECTION].insert_one(
                    horse_merge_run.new_run(merge=merge, user=user, target=target, source=source, preview_version=body.preview_version), session=session)

        from pymongo.errors import DuplicateKeyError, PyMongoError
        from pymongo.read_concern import ReadConcern
        from pymongo.write_concern import WriteConcern
        try:
            if check_locations:
                await facility_locations.ensure_fence(db, merge["barn_id"])
            await identity_requests.ensure_serial(db, source["id"])   # outside the transaction, so it only updates it
            async with await db.client.start_session() as session:
                await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                               write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
        except DuplicateKeyError:
            raise HTTPException(409, "That horse was already merged") from None
        except PyMongoError as exc:
            if exc.has_error_label("UnknownTransactionCommitResult"):
                raise HTTPException(409, {"code": "horse_merge_unknown",
                                          "message": "The merge may or may not have been saved. Check both horses "
                                                     "before trying again."}) from None
            raise HTTPException(409, {"code": "horse_merge_retry",
                                      "message": "The merge was not saved. Check the horse, then try again."}) from None
        if urgent:
            await audit.record(action="horse.merge.urgent_change_read", user=user, resource_type="horse", resource_id=target["id"],
                               metadata={"merge_id": merge["id"], "source_horse_id": source["id"], **{
                                   k: merge["urgent_change_read"][k] for k in ("change_id", "change_version")}})
        if not moving:
            return clean(merge)
        try:
            run = await horse_merge_run.advance(db, merge["id"])
        except Exception:  # noqa: BLE001 - the merge stands; the run carries on from where it stopped
            import logging
            logging.getLogger(__name__).exception("horse merge run %s stopped", merge["id"])
            run = await db[horse_merge_run.COLLECTION].find_one({"id": merge["id"]}, {"_id": 0})
        return clean({**merge, "run": horse_merge_run.public(run)})

    @router.post(
        "/horses/{horse_id}/merge-runs/{run_id}/continue",
        dependencies=[Depends(require_capability("barn:manage", get_current_user))],
    )
    async def continue_merge_run(horse_id: str, run_id: str, user=Depends(get_current_user), _active=Depends(enforce_active_facility)):
        """One bounded pass of a merge's record move; safe to repeat. The panel drives it while it's open."""
        from core import horse_merge_preview, horse_merge_run
        if not horse_merge_preview.enabled():
            raise HTTPException(404, "Not found")
        await _managed_horse(horse_id, user)
        if not await db[horse_merge_run.COLLECTION].find_one({"id": run_id, "target_horse_id": horse_id}, {"_id": 1}):
            raise HTTPException(404, "Run not found")
        return horse_merge_run.public(await horse_merge_run.advance(db, run_id))

    @router.get(
        "/horses/{horse_id}/merge-preview",
        dependencies=[Depends(require_capability("barn:manage", get_current_user))],
    )
    async def preview_merge(horse_id: str, source_horse_id: str, user=Depends(get_current_user)):
        """Founder C81: what merging this duplicate would move, leave and refuse. Reads only."""
        from core import horse_merge_preview as preview
        if not preview.enabled():
            raise HTTPException(404, "Not found")
        target = await _managed_horse(horse_id, user)
        source = await db.horses.find_one(horse_read_filter(user, {"id": source_horse_id}), {"_id": 0})
        if not source or source["id"] == target["id"]:
            raise HTTPException(404, "Horse not found")
        if "merged" in (source.get("lifecycle_state"), target.get("lifecycle_state")):
            raise HTTPException(409, "One of these profiles was already merged")
        return await preview.build(db, target=target, source=source, user=user)

    async def _ensure_merge_index() -> None:
        """One applied merge per source profile, so two merges at once cannot both land."""
        try:
            await db.horse_merges.create_index([("source_horse_id", 1)], unique=True, name="horse_merges_source_once",
                                               partialFilterExpression={"status": "applied"})
        except Exception:  # noqa: BLE001 - existing duplicate rows keep the index from building; the merge still runs
            import logging
            logging.getLogger(__name__).warning("horse_merges source index not built", exc_info=True)
        from core import horse_merge_preview, horse_merge_run
        if horse_merge_preview.enabled():
            await horse_merge_run.ensure_indexes(db)

    async def _latest_merge_run(horse_id: str) -> Optional[Dict[str, Any]]:
        from core import horse_merge_preview, horse_merge_run
        if not horse_merge_preview.enabled():
            return None
        rows = await db[horse_merge_run.COLLECTION].find({"target_horse_id": horse_id}, {"_id": 0}).sort("created_at", -1).to_list(1)
        return horse_merge_run.public(rows[0]) if rows else None

    @router.get(
        "/horses/{horse_id}/identity",
        dependencies=[Depends(require_capability("barn:manage", get_current_user))],
    )
    async def read_horse_identity(horse_id: str, user=Depends(get_current_user)):
        """G1 A13 (V5F-028/029/030): the passport, the identity fields, the
        reasoned corrections with their prior values, the merges, and the
        duplicate candidates (same name or same microchip in the barn).
        The writes existed since Gate 6; nothing read them back."""
        from core import horse_identity_authority as identity
        horse = await _managed_horse(horse_id, user)
        scope = barn_filter(user)
        passport = await db.horse_passports.find_one(barn_filter(user, {"horse_id": horse_id}), {"_id": 0})
        corrections = await db.horse_corrections.find(barn_filter(user, {"horse_id": horse_id}), {"_id": 0}).sort("created_at", -1).to_list(200)
        merged_from = await db.horse_merges.find(barn_filter(user, {"target_horse_id": horse_id}), {"_id": 0}).sort("created_at", -1).to_list(200)
        merged_into = await db.horse_merges.find_one(barn_filter(user, {"source_horse_id": horse_id}), {"_id": 0})
        candidates = []
        if horse.get("lifecycle_state") != "merged":
            name = (horse.get("name") or "").strip().lower()
            chip = (horse.get("microchip_number") or "").strip()
            others = await db.horses.find(horse_read_filter(user, {"id": {"$ne": horse_id}}), {"_id": 0, "id": 1, "name": 1, "breed": 1, "color": 1, "microchip_number": 1, "lifecycle_state": 1, "created_at": 1}).to_list(2000)
            for other in others:
                if other.get("lifecycle_state") == "merged":
                    continue
                same_name = name and (other.get("name") or "").strip().lower() == name
                same_chip = chip and (other.get("microchip_number") or "").strip() == chip
                if same_name or same_chip:
                    candidates.append({**other, "match": "microchip" if same_chip else "name"})
        return {
            "horse": {"id": horse["id"], **{k: horse.get(k) for k in IDENTITY_FIELDS}, "date_of_birth": identity.stated_birth(horse),
                      "lifecycle_state": horse.get("lifecycle_state"), "merged_into_horse_id": horse.get("merged_into_horse_id")},
            "identity_fields": list(IDENTITY_FIELDS),
            "passport": passport if identity.passport_recorded(passport) else None,
            "identity_notes": identity.notes_of(passport),
            "corrections": corrections,
            "merged_from": merged_from,
            "merge_run": await _latest_merge_run(horse_id),
            "corrections_open": not identity.enabled() or identity.no_owner_on_file(horse),
            "merged_into": merged_into,
            "duplicate_candidates": candidates,
            "barn_id": scope.get("barn_id"),
        }

    @router.get("/horses/{horse_id}/passport")
    async def read_horse_passport(horse_id: str, purpose: str = "owner_view", user=Depends(get_current_user)):
        """FF-06-R004: the horse's passport for a stated purpose (owner_view or
        grant_review), filtered by who asks; see core/horse_passport_projection.py.
        Behind HLC_FEATURES=passport_projection."""
        from core import horse_passport_projection as passport_projection
        if not passport_projection.enabled():
            raise HTTPException(404, "Not found")
        try:
            return await passport_projection.compose(db, user=user, horse_id=horse_id, purpose=purpose)
        except passport_projection.PassportRefused as exc:
            raise HTTPException(exc.status, exc.detail) from None

    async def _require_transfer_owner(owner_id: str, status: str, user: Dict[str, Any]) -> str:
        """The new owner a management transfer names. Any status: the caller,
        a member of this barn (not a vet or farrier, as the owner picker
        offers), or an owner record of this barn. A pending or approved note
        may also name a horse-owner account in another barn, as a staged
        transfer may, since it writes only ``pending_owner_id``; a completed
        one writes ``owner_id`` at once with no acceptance, so it may not. An
        owner record from another barn is always refused: the owner side reads
        records and named people by id, wherever they were written. An ended
        account is refused (suspension does not stop owner horse grants,
        founder 25 Oct 2026). Returns the id as checked, which is the id the
        transfer writes."""
        from core.account_memberships import (MEMBERSHIP_STATUS_ENDED, PRINCIPAL_STATUS_PROJECTION,
                                              membership_status_for_user)
        owner_id = (owner_id or "").strip()
        refused = HTTPException(422, "Choose a member or an owner record of this facility. A horse owner from "
                                     "another facility may be named only on a pending or approved transfer.")
        if not owner_id:
            raise refused
        if owner_id == user.get("id"):
            return owner_id
        projection = {**PRINCIPAL_STATUS_PROJECTION, "role": 1}
        member = await db.users.find_one(barn_filter(user, {"id": owner_id}), projection)
        if member and member.get("role") not in ("veterinarian", "farrier") \
                and membership_status_for_user(member) != MEMBERSHIP_STATUS_ENDED:
            return owner_id
        if await db.owners.find_one(barn_filter(user, {"id": owner_id}), {"_id": 0, "id": 1}):
            return owner_id
        if status in ("pending", "approved"):
            elsewhere = await db.users.find_one({"id": owner_id, "role": "horse_owner"}, projection)
            if elsewhere and membership_status_for_user(elsewhere) != MEMBERSHIP_STATUS_ENDED:
                return owner_id
        raise refused

    async def _write_owner_as_read(scope: Dict[str, Any], before: Dict[str, Any], horse_write: Dict[str, Any],
                                   row: Dict[str, Any]) -> None:
        """A completed management transfer's owner write and its row, in one transaction, and only while the horse's
        owner fields are still as this transfer read them (CodeRabbit on #1548, the lead 16 Nov 2026). Another transfer
        that completed since leaves this one refused, with nothing written: otherwise its row would name as the earlier
        owner (from_owner_id, from_owner_people) someone it never replaced."""
        from pymongo.errors import PyMongoError
        from pymongo.read_concern import ReadConcern
        from pymongo.write_concern import WriteConcern
        from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
        # Each owner field as read (a missing or null one matches a missing or null one: both mean no owner there), and
        # the last transfer that set them.
        as_read = {field: before.get(field) for field in (*OWNER_FIELDS, *OWNER_LIST_FIELDS, "ownership_transfer_last_id",
                                                             "ownership_transfer_last_at", emergency_vet_record.RECORD,
                                                             emergency_vet_record.CHANGE)}
        changed = HTTPException(409, {"code": "horse_ownership_changed",
                                      "message": "The horse's owner changed while this transfer was being recorded. "
                                                 "Check the horse's owner, then record the transfer again if it still applies."})

        async def apply(session):
            after = horse_write["$set"]
            care = await emergency_vet_record.transfer_updates_for(db, before, after, row["id"], row["created_at"], session=session)
            written = await db.horses.update_one({"$and": [scope, as_read]},
                                                 {**horse_write, "$set": {**after, **care}}, session=session)
            if written.matched_count != 1:
                raise changed
            await db.horse_transfers.insert_one(row, session=session)

        try:
            async with await db.client.start_session() as session:
                await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                               write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
        except PyMongoError as exc:
            retry = HTTPException(409, {"code": "horse_transfer_retry",
                                        "message": "The transfer was not recorded. Check the horse, then try again."})
            if not exc.has_error_label("UnknownTransactionCommitResult"):
                raise retry from None
            # The commit's outcome is unknown, but the row and the owner write are one transaction, so the row says
            # which: there, it landed and the caller finishes the transfer (archive, hold, history). Absent is not proof
            # it failed: a commit not yet majority-acknowledged can still land after this read (CodeRabbit on #1554).
            # So the answer stays unknown and names this transfer, and nothing tells the caller it was not recorded.
            # The as-read guard is not idempotency. It refuses a fresh attempt that read the horse before this one
            # landed. One that reads after records a second, same-owner transfer, which #1343 allows and which holds
            # nothing. A late landing also skips the steps after this (list, archive, grant hold, history). Both are
            # named limits (the lead, 17 Nov 2026), and the log line below names the transfer.
            try:
                landed = await db.horse_transfers.with_options(read_concern=ReadConcern("majority")).find_one(
                    {"id": row["id"]}, {"_id": 1})
            except PyMongoError:   # the same failover can fail this read too: still unknown, never a 500
                landed = None
            if not landed:
                import logging
                logging.getLogger(__name__).error(
                    "management transfer %s for horse %s: commit outcome unknown and the row not yet visible; if it "
                    "lands, its archive, grant hold and history event are not written", row["id"], row.get("horse_id"))
                raise HTTPException(409, {"code": "horse_transfer_outcome_unknown", "transfer_id": row["id"],
                                          "message": "We couldn't confirm whether this transfer was recorded. Check the "
                                                     "horse's owner before recording it again."}) from None

    async def _people_who_owned(horse: Dict[str, Any]) -> List[str]:
        """Each person behind the horse's owner fields, as routes/horse_transfers._people_who_own reads them for the accept
        paths: an owner record is its own people, an id with no account behind it is nobody. A failed lookup never
        stops the transfer; it records the ids as they stand."""
        from core import horse_transfer_continuity as continuity
        from core import leasee_grants
        try:
            return await leasee_grants.people_behind(db, continuity.owner_ids(horse))
        except Exception:  # noqa: BLE001 - as the accept paths
            import logging
            logging.getLogger(__name__).exception("management transfer owner lookup failed for %s", horse.get("id"))
            return continuity.owner_ids(horse)

    async def _archive_and_hold(transfer: Dict[str, Any], before: Dict[str, Any], new_owner_id: str, now: str) -> None:
        """What every accepted transfer does when the owner changes (routes/horse_transfers.py), through the same
        helpers (the lead, 10 Nov 2026): the archive row, and the earlier owner's grants held for the new owner's
        review (core/transfer_grant_review, which follows HLC_FEATURES=transfer_grant_review as the accept paths do).
        A management transfer carries no categories, so its archive is the ids alone. The review reads this transfer
        from horse_transfers; an owner record's linked account reviews, and until it is linked the grants wait held."""
        from core import transfer_grant_review
        from routes.horse_transfers import TRANSFER_ARCHIVE_COLLECTION, archive_document, build_export_snapshot
        archive_id = f"hta_{transfer['id']}"
        snapshot = await build_export_snapshot(db, {**transfer, "categories": []}, before)
        await db[TRANSFER_ARCHIVE_COLLECTION].insert_one({"_id": archive_id, **archive_document(
            archive_id=archive_id, transfer_id=transfer["id"], horse_id=transfer["horse_id"], created_at=now,
            snapshot=snapshot)})
        await db.horse_transfers.update_one({"id": transfer["id"]}, {"$set": {"archive_id": archive_id}})
        if not before or before.get("owner_id") == new_owner_id:
            return   # no change of owner: nothing of an earlier owner's to hold
        # As the accept paths pass the new owner's account: an owner record's linked account, so their own grant is
        # left alone and they are told what to review. An unlinked record keeps its id, which reaches no one.
        reviewer = (await transfer_grant_review.new_owner_for(db, transfer["id"]))["user_id"] or new_owner_id
        await transfer_grant_review.hold_prior_owner_grants(
            db, horse=before, transfer_id=transfer["id"], new_owner_id=reviewer, issued_before=now)

    @router.post(
        "/horses/{horse_id}/transfer",
        dependencies=[Depends(require_capability("barn:manage", get_current_user))],
    )
    async def create_horse_transfer(
        horse_id: str,
        body: HorseTransferIn,
        user=Depends(get_current_user),
        _active=Depends(enforce_active_facility),
    ):
        await _managed_horse(horse_id, user)
        status = (body.transfer_status or "pending").strip().lower()
        if status not in {"pending", "approved", "completed"}:
            raise HTTPException(422, "Unsupported transfer status")
        if status == "completed" and hlc_features.enabled(hlc_features.STAGED_TRANSFERS):
            # FF-07-R005: with staged transfers on, ownership changes only when
            # the new owner accepts an owner-started transfer, never by a note.
            raise HTTPException(409, {"code": "ownership_change_needs_owner_transfer",
                                      "message": "Ownership changes when the new owner accepts a transfer started by the "
                                                 "current owner. Record this as pending or approved instead."})
        to_owner_id = await _require_transfer_owner(body.to_owner_id, status, user)
        await refuse_naming_a_minor(db, to_owner_id, user.get("barn_id"))
        now = _iso(_now_utc())
        # The horse as it was, for the hold of its earlier owner's grants (a completed transfer, below).
        before = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0}) or {}
        transfer = {
            "id": new_id(),
            "horse_id": horse_id,
            "barn_id": user.get("barn_id") or "primary",
            "from_owner_id": before.get("owner_id"),   # the same snapshot as from_owner_people below (CodeRabbit on #1548)
            "to_owner_id": to_owner_id,
            "reason": body.reason,
            "effective_date": body.effective_date,
            "status": status,
            "created_at": now,
            "created_by_user_id": user.get("id"),
        }
        # Who owned it before, as the accept paths record it (from_owner_people): everyone behind the owner fields now,
        # for the before-sale fence to exempt (the lead, 16 Nov 2026, F5a). On the row only: the answer and the history
        # event below never carry it, so these account ids reach nobody new (the event's payload is this transfer, and
        # with the copy inserted it no longer picks up the row's Mongo _id either). Readers test plain membership only
        # (the lead's F5a ruling, 16 Nov 2026; as routes/horse_transfers._on_the_owners_side_of_it): the list says who
        # stood behind the owner at the sale. Never resolve it again at read time: that asks who stands behind an owner
        # record today, so a record linked to the buyer later would exempt them. Raw owner-record ids, recorded after a
        # failed lookup, are meant to match nobody (fail closed).
        row = dict(transfer)
        if status == "completed":
            row["from_owner_people"] = await _people_who_owned(before)
        horse_updates = {"transfer_state": status, "pending_owner_id": to_owner_id, "updated_at": now}
        horse_write: Dict[str, Any] = {"$set": horse_updates}
        if status == "completed":
            # All five owner fields, as the other ownership writers: the fence exempts anyone named in one (FD-27).
            # An owner record is no user, so it leaves the two user-only fields empty.
            horse_updates.update({"owner_id": to_owner_id, "primary_owner_id": to_owner_id, "secondary_owner_ids": [],
                                  "pending_owner_id": None, "ownership_transfer_last_id": transfer["id"],
                                  "ownership_transfer_last_at": now})
            if await db.users.find_one({"id": to_owner_id}, {"_id": 0, "id": 1}):
                horse_updates.update({"owner_user_id": to_owner_id, "owner_user_ids": [to_owner_id]})
            else:
                horse_write["$unset"] = {"owner_user_id": "", "owner_user_ids": ""}
        if status == "completed":
            await _write_owner_as_read(horse_read_filter(user, {"id": horse_id}), before, horse_write, row)
        else:   # a note changes no owner: written as before
            await db.horse_transfers.insert_one(row)
            await db.horses.update_one(horse_read_filter(user, {"id": horse_id}), horse_write)
        if status == "completed":
            from core.horse_scope import take_off_the_list
            await take_off_the_list(db, horse_id, to_owner_id, while_transfer=transfer["id"])   # only while it's the latest
            await _archive_and_hold(transfer, before, to_owner_id, now)
        await _record_lifecycle_event(user, {
            "horse_id": horse_id,
            "event_type": f"horse.transfer_{status}",
            "payload": transfer,
        })
        return clean(transfer)

    from core import onboarding_commands as commands

    async def horse_setup_preflight(body, user, source_version):
        if source_version != "new": raise HTTPException(409, "This create requires a new horse editor.")
        await limited_trial.require_horse_capacity(db, user)
        if barn_scope.role_of(user) == "horse_owner":
            await refuse_a_minor(db, user, user.get("barn_id"))
        if barn_scope.is_barn_lead(user):
            owner_id = (body.owner_id or "").strip()
            known = await db.users.find_one(barn_filter(user, {"id": owner_id}), {"id": 1}) or await db.owners.find_one(barn_filter(user, {"id": owner_id}), {"id": 1})
            if not owner_id or not known: raise HTTPException(422, "Choose an owner in this facility.")
            await refuse_naming_a_minor(db, owner_id, user.get("barn_id"))
        from core import turnout_approvals  # C72/C73: refused before the onboarding receipt is claimed
        if turnout_approvals.enabled():
            from core.tenancy import resolve_barn_id
            await turnout_approvals.check_new_horse(db, user, resolve_barn_id(user), body.model_dump())

    commands.register_command(router, db=db, get_current_user=get_current_user, action="horses", model=HorseIn,
                              execute=commands.legacy_execute(create_horse), preflight=horse_setup_preflight,
                              # create_horse reads the plan first, before any write; a plan it cannot read holds nothing.
                              refused_before_write=(limited_trial.PlanCheckUnavailable,),
                              data_fields={"name", "owner_id", "barn_name", "breed", "age", "color", "height_hands", "discipline", "stall", "turnout_group", "feed_plan", "facility_care_authority"},
                              dependencies=[Depends(enforce_active_facility)])
    from core import care_editor_commands as editors
    for name in ("passport", "correction", "reconcile"):
        editors.register_source(router, db, get_current_user, name)
    editors.bind(router, db, get_current_user, "passport", "save", upsert_horse_passport, model=HorsePassportIn, arguments={"horse_id": "subject_id"},
                 project_result=passport_acknowledgement, dependencies=[Depends(enforce_active_facility)])
    editors.bind(router, db, get_current_user, "correction", "save", create_horse_correction, model=HorseCorrectionIn, arguments={"horse_id": "subject_id"}, dependencies=[Depends(enforce_active_facility)])
    async def merge_preflight(parsed, user, context):
        """Founder C91, before a receipt is held: the panel's refusal must leave the form free."""
        target = await db.horses.find_one(horse_read_filter(user, {"id": context.get("subject_id")}), {"_id": 0})
        source = await db.horses.find_one(horse_read_filter(user, {"id": parsed.source_horse_id}), {"_id": 0})
        if target and source:
            await _refuse_different_owners(target, source)
            await _refuse_what_a_preview_refuses(target, source)
            await _refuse_an_open_identity_request(source)
            # The tick too, before the receipt is held, so the form is left free (founder C91's rule for this check).
            _refuse_an_unread_urgent_change(await _refuse_a_stale_preview(target, source, parsed.preview_version, user), parsed)

    editors.bind(router, db, get_current_user, "reconcile", "merge", merge_horse, model=HorseMergeIn, arguments={"horse_id": "subject_id"},
                 validator=merge_preflight, dependencies=[Depends(enforce_active_facility)])

    from core.access_editor_commands import register as register_access_editors
    register_access_editors(router, db, get_current_user, "horses", locals())

    return router


def build_ownership_completion_router(*, db, get_current_user) -> APIRouter:
    """Unmounted P0 ownership adapter; existing product router is unchanged.

    G3 must integrate both terminal paths, current source/client transport and
    action/read/writer participants together before mounting this router.
    """
    from core.horse_ownership_transfers import register_ownership_editor
    router = APIRouter(tags=["horse-ownership-completion"])
    register_ownership_editor(router, db=db, get_current_user=get_current_user, action="complete")
    return router
