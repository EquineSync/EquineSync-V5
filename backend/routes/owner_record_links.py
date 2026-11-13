"""routes/owner_record_links.py: invite an owner record's owner to EquineSync and link the record to their account
(core/owner_record_links.py; founder 14b; the lead's six conditions, 9 Nov 2026). Behind HLC_FEATURES=owner_invitations:
every route answers 404 while it is off.

Barn management sends the invitation, reads and undoes the link (the barn's active-facility gate applies). Accepting
needs only a signed-in account with the invited, verified email: no plan or subscription.
"""
from __future__ import annotations

import html
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit, barn_scope
from core import owner_record_links as links
from core.config import is_production
from core.tenancy import barn_filter


class InvitationAccept(BaseModel):
    token: str = Field(min_length=1, max_length=200)


def build_router(*, db, get_current_user, require_active_facility=None) -> APIRouter:
    def _switched_on() -> None:
        if not links.enabled():
            raise HTTPException(404, "Not found")

    # Condition 6: the router's own dependency runs before the body, the sign-in and the facility gate, so every route
    # is a plain 404 while the switch is off.
    router = APIRouter(tags=["owner-record-links"], dependencies=[Depends(_switched_on)])
    facility = require_active_facility or get_current_user

    async def _record(user: Dict[str, Any], owner_id: str) -> Dict[str, Any]:
        _switched_on()
        barn_scope.require_barn_management(user, "Only barn management manages owner records")
        record = await db.owners.find_one(barn_filter(user, {"id": owner_id}), {"_id": 0})
        if not record:
            raise HTTPException(404, "Owner record not found")
        return record

    @router.get("/owners/{owner_id}/link")
    async def read_link(owner_id: str, user=Depends(get_current_user), _active=Depends(facility)):
        """Condition 4: who the record is linked to, and any invitation still waiting."""
        record = await _record(user, owner_id)
        # Condition 4 is about the link an invitation made: one set any other way is listed with the other links.
        uid = record.get(links.LINK_FIELD) if record.get("linked_via_invitation_id") else None
        person = await db.users.find_one({"id": uid}, {"_id": 0, "full_name": 1, "email": 1}) if uid else None
        # Only one that can still be accepted: unexpired, and to the record's email as it stands now.
        waiting = await db[links.COLLECTION].find_one(
            {"owner_record_id": owner_id, "status": links.PENDING, "email": links.normalize_email(record.get("email")),
             "expires_at": {"$gt": links._now().isoformat()}},
            {"_id": 0, "id": 1, "email": 1, "created_at": 1, "expires_at": 1})
        return {"owner_record_id": owner_id, "linked_user_id": uid,
                "linked_name": (person or {}).get("full_name"), "linked_email": (person or {}).get("email"),
                "linked_at": record.get("linked_at"), "linked_via_invitation_id": record.get("linked_via_invitation_id"),
                "other_links": [u for u in links.linked_to(record) if u != uid], "invitation": waiting}

    @router.post("/owners/{owner_id}/invitations")
    async def invite_owner(owner_id: str, request: Request, user=Depends(get_current_user), _active=Depends(facility)):
        """Conditions 1, 2 and 5: a single-use, expiring invitation from this record, to its email as it stands now."""
        record = await _record(user, owner_id)
        # R1: one mail to the record's address, counted before the invitation (and the revoke of the last one) is written.
        from core import outbound_invites
        claim = await outbound_invites.spend(db, actor=user, barn_id=record.get("barn_id"),
                                             address=links.normalize_email(record.get("email")) or "", kind="owner_record_invite")
        from core.urls import _base_url
        import mailer
        try:   # everything up to the mail: a failure here sent nothing, so the send is given back
            row = await links.create(db, record=record, user=user)
            accept_url = f"{_base_url(request)}/owner-invitation?token={row['token']}"
            barn = await db.barns.find_one({"id": record.get("barn_id")}, {"_id": 0, "name": 1}) or {}
        except BaseException:
            await outbound_invites.release(db, claim)
            raise
        barn_name = barn.get("name") or "your barn"
        shown = html.escape(barn_name)   # the subject is plain text; the body is HTML
        mail = await mailer.send(
            to=row["email"], subject=f"{barn_name} invites you to EquineSync",
            preserve_ambiguity=True,   # R1: a timeout after the provider took it is "unknown", never "error"
            html=(f"<p>{shown} has your horse on EquineSync and would like you to review its details.</p>"
                  f"<p><a href=\"{accept_url}\">Accept the invitation</a>. Sign in, or create a free account, with this "
                  f"email address. The link works once and expires in {links.EXPIRES_DAYS} days.</p>"))
        if mail.get("status") in ("error", "sandbox"):   # a definite refusal (error or sandbox) is given back, as in routes/invites.py
            await outbound_invites.release(db, claim)
        await db[links.COLLECTION].update_one({"id": row["id"]}, {"$push": {"sends": {"at": row["created_at"],
                                                                                      "status": mail.get("status")}}})
        await audit.record(action="owner_record.invitation_sent", user=user, request=request, resource_type="owner_record",
                           resource_id=owner_id, metadata={"invitation_id": row["id"]}, _db=db)
        out = {"id": row["id"], "owner_record_id": owner_id, "email": row["email"], "expires_at": row["expires_at"],
               "sent": mail.get("status")}
        if mail.get("dev") and not is_production():   # never in production (lead, 9 Nov; tests/test_no_invite_link_in_production.py)
            out["dev_accept_url"] = accept_url
        return out

    @router.post("/owners/{owner_id}/unlink")
    async def unlink_owner(owner_id: str, request: Request, user=Depends(get_current_user), _active=Depends(facility)):
        """Condition 4: undo the link. The owner's decision rights go with it, since they come only from the link."""
        record = await _record(user, owner_id)
        if not (record.get(links.LINK_FIELD) and record.get("linked_via_invitation_id")):
            raise HTTPException(409, {"code": "owner_record_not_linked",
                                      "message": "This owner record isn't linked by an invitation."})
        # Condition 3, fail-closed: the audit row is the only trace of who removed the link, so the intent is recorded
        # before anything changes, or nothing changes.
        async with audit.required_action(action="owner_record.unlinked", user=user, request=request,
                                         resource_type="owner_record", resource_id=owner_id,
                                         metadata={"user_id": record.get(links.LINK_FIELD),
                                                   "invitation_id": record.get("linked_via_invitation_id")}, _db=db) as act:
            act.outcome_metadata.update({"user_id": record.get(links.LINK_FIELD),
                                         "invitation_id": record.get("linked_via_invitation_id")})
            act.effect_started()   # R-420-02: a local write can commit an effect
            removed = await links.unlink(db, record=record)
            if not removed:
                raise HTTPException(409, {"code": "owner_record_not_linked", "message": "This owner record isn't linked."})
        # The lead: undoing removes the owner's decision rights only; the barn membership stays the barn's to end.
        names = await links.who_can_act(db, record.get("barn_id"))
        person = await db.users.find_one({"id": removed["user_id"]}, {"_id": 0, "full_name": 1}) or {}
        who = ", ".join(names) if names else "The barn's owner or a manager"
        name = person.get("full_name")
        message = (f"Link removed. {name + ' no longer decides' if name else 'They no longer decide'} as this horse's "
                   f"owner, but {'stays' if name else 'stay'} a member of the barn. {who} can remove them from the "
                   "barn's members.")
        try:   # who decides waiting requests now (the profile's manager, or management) is told
            await links.renotify_waiting_requests(db, record, every_pending=True)
        except Exception:  # noqa: BLE001 - the unlink stands; a requester can still retry the notice
            import logging
            logging.getLogger(__name__).exception("owner record unlink: re-notifying waiting requests failed")
        return {"owner_record_id": owner_id, "linked_user_id": None, "message": message}

    @router.post("/owner-invitations/accept")
    async def accept_invitation(body: InvitationAccept, request: Request, user=Depends(get_current_user)):
        """Condition 1: the only way a record is linked. Needs the invited, verified email; no plan."""
        _switched_on()
        done = await links.accept(db, raw_token=body.token, user=user)
        invitation, record = done["invitation"], done["record"]
        # The lead (9 Nov 21:58Z): a second pair of eyes at the barn, recorded on the link's audit row.
        try:
            second = await links.tell_management(db, record=record, invitation=invitation, user=user,
                                                 now=links._now().isoformat())
        except Exception:  # noqa: BLE001 - the link stands; the audit row says no one was told
            import logging
            logging.getLogger(__name__).exception("owner record link: telling management failed")
            second = {"told": [], "no_second_reviewer": False, "failed": True}
        told, meant = second.get("told", []), second.get("recipients", [])
        reviewer = ("no second reviewer at the barn" if second.get("no_second_reviewer")
                    else "telling management failed" if second.get("failed") or not told
                    else "told some of the barn's other management" if len(told) < len(meant)
                    else "told the barn's other management")
        await audit.record(action="owner_record.linked", user=user, request=request, resource_type="owner_record",
                           resource_id=record["id"], barn_id=record.get("barn_id"),
                           metadata={"invitation_id": invitation["id"], "sent_by_user_id": invitation.get("sent_by_user_id"),
                                     "membership": done["membership"],   # the lead: the barn membership, same row
                                     "second_reviewer": reviewer, "told_user_ids": second.get("told", [])},
                           _db=db)
        try:
            await links.renotify_waiting_requests(db, record)
        except Exception:  # noqa: BLE001 - the link stands; a waiting request can still be retried by its requester
            import logging
            logging.getLogger(__name__).exception("owner record link: re-notifying waiting requests failed")
        barn = await db.barns.find_one({"id": record.get("barn_id")}, {"_id": 0, "name": 1}) or {}
        return {"owner_record_id": record["id"], "barn_id": record.get("barn_id"), "barn_name": barn.get("name"),
                "linked": True, "joined_barn": bool(done["membership"].get("attached")),
                "home_barn": bool(done["membership"].get("home_barn"))}

    return router
