"""Grants issued under a horse's previous owner wait for the new owner (FF-07-R004, gap 3).

A transfer changes who owns the horse, but the access its previous owner (or the
trainer or barn acting under them) gave to other people (leases, ledger viewers
such as a prospective buyer or a provider) stayed live on the new owner's horse.
With ``HLC_FEATURES=transfer_grant_review`` on, accepting a transfer, by either
the single-step or the staged path, holds every active or pending grant on the
horse as ``held_for_new_owner_review``:

- a held grant gives nothing: every reader honours ``active`` only;
- the horse's grantee lists are left as they are, so confirming restores the
  grant exactly as it was (its own ``ends_at`` still applies);
- the new owner is told how many grants wait, and each grantee that access is
  paused while the new owner reviews it;
- the new owner confirms a held grant (it returns to the status it was held
  from) or ends it (the grant module's own revoke, reason recorded).

Nothing is deleted; each grant's history records the hold and the decision.

Every notice here follows the minor rules (FF-07-R008, through
``hlc_notices.routed``): an under-13 or unknown-age grantee or new owner is
never told directly; a guardian whose own link stands is told in their place
(or copied, for a 13 to 17 year old) with the guardian wording; with nobody
left, nothing reaches the minor alone.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core import audit, hlc_features
from core import horse_ledger_grants as hlg
from core import leasee_grants as fd08

logger = logging.getLogger(__name__)

STATUS_HELD = fd08.STATUS_HELD
HOLDABLE = (fd08.STATUS_ACTIVE, fd08.STATUS_PENDING)
END_REASON = "Ended by the horse's new owner after a transfer"


def enabled() -> bool:
    return hlc_features.enabled(hlc_features.TRANSFER_GRANT_REVIEW)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _decided_under(row: Dict[str, Any], transfer_id: str) -> bool:
    """Whether this grant was already held for this transfer (and may since have been kept)."""
    return any(h.get("event") == "held_for_new_owner_review" and h.get("transfer_id") == transfer_id
               for h in (row.get("history") or []))


def _matched(result) -> bool:
    """Whether a guarded update_one found its row (some stores return nothing)."""
    return result is None or bool(getattr(result, "matched_count", 1))


async def _notify(db, user_id: str, *, event_type: str, title: str, summary: str, resource_id: str,
                  horse_id: str, barn_id: Optional[str], now: datetime, actor_id: Optional[str] = None) -> None:
    """One notice about this person's access, through the minor rules (see above), never to the person
    whose decision it reports (a new owner who is also the minor grantee's guardian)."""
    from core import hlc_notices
    stamp = now.isoformat()
    for uid, as_guardian in await hlc_notices.routed(db, barn_id=barn_id, user_ids=[user_id],
                                                      exclude=[actor_id] if actor_id else []):
        from core import in_app_notices  # C47: the one in-app notice writer (call time); already routed: routed by hlc_notices
        await in_app_notices.insert_one(db, {
            "id": uuid.uuid4().hex, "user_id": uid, "event_type": event_type, "category": "ledger_access",
            "title": hlc_notices.GUARDIAN_TITLE if as_guardian else title,
            "summary": hlc_notices.GUARDIAN_SUMMARY if as_guardian else summary,
            "event_id": resource_id, "task_id": None,
            "subject_horse_ids": [horse_id], "occurred_at": stamp, "created_at": stamp, "read_at": None}, already_routed=True)


async def _notify_after(db, user_id: str, **notice) -> None:
    """A notice after a decision has been written: a failure is logged and
    never turns the recorded decision into an error."""
    try:
        await _notify(db, user_id, **notice)
    except Exception:
        logger.exception("%s notice for grant %s not sent", notice.get("event_type"), notice.get("resource_id"))


async def hold_prior_owner_grants(db, *, horse: Dict[str, Any], transfer_id: str, new_owner_id: str,
                                  issued_before: Optional[str] = None, now: Optional[datetime] = None) -> int:
    """Hold every active or pending grant on the horse issued before the
    acceptance (``issued_before``, the transfer's accepted_at), so a grant the
    new owner gives afterwards is never caught by a retry. A grant to the new
    owner themselves is left alone. Safe to repeat. The grant writes come first;
    the notices and the audit row after, and a failure there never stops a hold.
    Returns how many now wait for this transfer's new owner (newly held, plus any
    still held from an earlier transfer, which pass to them)."""
    if not enabled():
        return 0
    current = now or _now()
    stamp = current.isoformat()
    query: Dict[str, Any] = {"horse_id": horse["id"], "status": {"$in": list(HOLDABLE)},
                             "grantee_user_id": {"$ne": new_owner_id}}
    if issued_before:
        query["created_at"] = {"$lte": issued_before}
    # Every grant still held from an earlier transfer passes to this new owner,
    # a grant to them included (they review it like the rest).
    still_held = await db[fd08.COLLECTION].find({"horse_id": horse["id"], "status": STATUS_HELD}, {"_id": 0}).to_list(500)
    held_rows: List[Dict[str, Any]] = []
    passed_on: List[str] = []
    for row in await db[fd08.COLLECTION].find(query, {"_id": 0}).to_list(500) + still_held:
        if _decided_under(row, transfer_id):
            continue  # already held (and perhaps kept) for this transfer: a replay never undoes a decision
        if row.get("status") == STATUS_HELD:
            # Still held from an earlier transfer the horse has moved on from:
            # it passes to this transfer's new owner to review.
            await db[fd08.COLLECTION].update_one(
                {"id": row["id"], "status": STATUS_HELD},
                {"$set": {"held_by_transfer_id": transfer_id, "updated_at": stamp,
                          "history": list(row.get("history") or []) + [fd08._history(
                              "held_for_new_owner_review", None, current, transfer_id=transfer_id,
                              previous_status=STATUS_HELD)]}})
            passed_on.append(row["id"])
            continue
        # As the grant modules write it: the whole history, with this entry added.
        history = list(row.get("history") or []) + [fd08._history(
            "held_for_new_owner_review", None, current, transfer_id=transfer_id, previous_status=row.get("status"))]
        result = await db[fd08.COLLECTION].update_one(
            {"id": row["id"], "status": row.get("status")},
            {"$set": {"status": STATUS_HELD, "held_at": stamp, "held_by_transfer_id": transfer_id,
                      "held_from_status": row.get("status"), "history": history, "updated_at": stamp}})
        if _matched(result):
            held_rows.append(row)
    if held_rows or passed_on:
        # The holds stand; each notice and the audit row fail on their own and are logged, never undoing them.
        held = len(held_rows) + len(passed_on)
        await _notify_after(db, new_owner_id, event_type="horse_access.review_needed",
                            title=f"{held} access grant{'s' if held != 1 else ''} on {horse.get('name') or 'your horse'} to review",
                            summary="Access the previous owner gave to other people is paused until you keep or end it.",
                            resource_id=transfer_id, horse_id=horse["id"], barn_id=horse.get("barn_id"), now=current)
        for row in held_rows:
            if row.get("grantee_user_id"):
                await _notify_after(db, row["grantee_user_id"], event_type="horse_access.held_for_new_owner",
                                    title=f"Access to {horse.get('name') or 'a horse'} is paused",
                                    summary="The horse has a new owner. Your access is paused until they review it.",
                                    resource_id=row["id"], horse_id=horse["id"], barn_id=horse.get("barn_id"),
                                    now=current)
        try:
            await audit.record(action="horse_access.held_for_new_owner", actor_role="system", barn_id=horse.get("barn_id"),
                               resource_type="horse", resource_id=horse["id"],
                               metadata={"transfer_id": transfer_id, "held": held, "new_owner_id": new_owner_id,
                                         "grant_ids": [r["id"] for r in held_rows], "passed_on_grant_ids": passed_on})
        except Exception:
            logger.exception("held %s grants on horse %s; audit not recorded", len(held_rows), horse["id"])
    return len(held_rows) + len(passed_on)


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    base = (hlg.view(row) if row.get("grant_type") == hlg.GRANT_TYPE else fd08.view(row))
    return {**base, "grant_type": row.get("grant_type"), "category": row.get("category"),
            "held_at": row.get("held_at"), "held_by_transfer_id": row.get("held_by_transfer_id"),
            "held_from_status": row.get("held_from_status")}


WAITING_TO_JOIN = "waiting for the new owner to join"
WAITING_FOR_REVIEW = "waiting for the new owner's review"


async def new_owner_for(db, transfer_id: Optional[str]) -> Dict[str, Any]:
    """Who reviews the grants a transfer held (the lead, 10 Nov 2026). A staged or single-step transfer names its new
    owner on horse_transfer_requests (to_owner_user_id); a management "completed" transfer (routes/horses.py) on
    horse_transfers (to_owner_id). That owner can be an owner record: its linked account reviews (an owner-record
    invitation, core/owner_record_links), and until it is linked the grants stay held, waiting for the owner to join.
    Returns the reviewing account (or None) and why the grants wait."""
    found = await db.horse_transfer_requests.find_one({"id": transfer_id}, {"_id": 0, "to_owner_user_id": 1}) \
        if transfer_id else None
    named = (found or {}).get("to_owner_user_id")
    if not found and transfer_id:
        management = await db.horse_transfers.find_one({"id": transfer_id}, {"_id": 0, "to_owner_id": 1})
        named = (management or {}).get("to_owner_id")
    if not named:
        return {"user_id": None, "waiting": WAITING_TO_JOIN}
    record = await db.owners.find_one({"id": named}, {"_id": 0, "id": 1, "linked_user_id": 1})
    if record:
        linked = record.get("linked_user_id")
        return {"user_id": linked or None, "owner_record_id": named,
                "waiting": WAITING_FOR_REVIEW if linked else WAITING_TO_JOIN}
    return {"user_id": named, "waiting": WAITING_FOR_REVIEW}


async def held_note(db, row: Dict[str, Any]) -> str:
    """For the person a held grant was given to: it is on hold, and who can act. The new owner is named by role only:
    who bought the horse is theirs to tell, not this grant's. The barn's owner and managers are named."""
    from core import barn_members, barn_scope
    barn_id = row.get("barn_id")
    if not barn_id:
        horse = await db.horses.find_one({"id": row.get("horse_id")}, {"_id": 0, "barn_id": 1}) or {}
        barn_id = horse.get("barn_id")
    ids = await barn_members.member_ids(db, barn_id, barn_scope.BARN_MANAGEMENT_ROLES) if barn_id else []
    names = sorted(u.get("full_name") for u in await db.users.find({"id": {"$in": ids}}, {"_id": 0, "full_name": 1})
                   .to_list(None) if u.get("full_name")) if ids else []
    owner = await new_owner_for(db, row.get("held_by_transfer_id"))
    first = ("On hold since the horse changed owners. The horse's new owner decides whether it continues"
             + (", once they join EquineSync." if not owner.get("user_id") else "."))
    barn = f" {', '.join(names)} at the barn can help." if names else " The barn's owner or a manager can help."
    return first + barn


async def held_grants(db, horse_id: str) -> List[Dict[str, Any]]:
    rows = await db[fd08.COLLECTION].find({"horse_id": horse_id, "status": STATUS_HELD}, {"_id": 0}).to_list(500)
    return [view(r) for r in rows]


class ReviewRefused(ValueError):
    """The held grant cannot be kept as it stands (its account ended)."""


async def confirm(db, *, row: Dict[str, Any], actor: Dict[str, Any], request=None,
                  now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """The new owner keeps a held grant: it returns to the status it was held
    from, the horse's grantee list is put back if anything removed it meanwhile,
    a pending one activates if its grantee has signed up since, and one whose
    ``ends_at`` passed during the hold is recorded expired, not kept live. A
    grant whose grantee or grantor account has ended cannot be kept."""
    from core.account_memberships import MEMBERSHIP_STATUS_ENDED, PRINCIPAL_STATUS_PROJECTION, membership_status_for_user
    current = now or _now()
    for uid in (row.get("grantee_user_id"), row.get("granted_by_user_id")):
        if uid:
            who = await db.users.find_one({"id": uid}, PRINCIPAL_STATUS_PROJECTION)
            if who and membership_status_for_user(who) == MEMBERSHIP_STATUS_ENDED:
                raise ReviewRefused("This grant's account has ended. End the grant instead.")
    restored = row.get("held_from_status") if row.get("held_from_status") in HOLDABLE else fd08.STATUS_ACTIVE
    if restored == fd08.STATUS_ACTIVE and fd08.effective_status({**row, "status": restored}, current) == fd08.STATUS_EXPIRED:
        restored = fd08.STATUS_EXPIRED
    uid = row.get("grantee_user_id")
    ledger = row.get("grant_type") == hlg.GRANT_TYPE
    if restored == fd08.STATUS_ACTIVE and uid:
        # First, so the grant is never active without its list entry; harmless if
        # the keep then fails (no active row backs it). The list may have lost the
        # id meanwhile (reconcile, or ending another held row).
        await (hlg._add_viewer(db, row["horse_id"], uid) if ledger else fd08._add_to_horse(db, row["horse_id"], uid))
    history = list(row.get("history") or []) + [
        fd08._history("kept_by_new_owner", actor.get("id"), current, restored_status=restored)]
    result = await db[fd08.COLLECTION].update_one(
        {"id": row["id"], "status": STATUS_HELD},
        {"$set": {"status": restored, "kept_by_new_owner_at": current.isoformat(), "updated_at": current.isoformat(),
                  "held_at": None, "held_by_transfer_id": None, "held_from_status": None, "history": history}})
    if not _matched(result):
        if restored == fd08.STATUS_ACTIVE and uid:
            # The row changed meanwhile (ended by someone else): take back the
            # entry added above unless another active grant still supports it.
            await (hlg._remove_viewer(db, row["horse_id"], uid) if ledger else fd08._remove_from_horse(db, row["horse_id"], uid))
        return None
    if restored == fd08.STATUS_EXPIRED and uid:
        # Lapsed during the hold: off the list, as the expiry pass would have done.
        await (hlg._remove_viewer(db, row["horse_id"], uid) if ledger else fd08._remove_from_horse(db, row["horse_id"], uid))
    if restored == fd08.STATUS_PENDING and row.get("grantee_email"):
        signed_up = await db.users.find_one({"email": row["grantee_email"]}, {"_id": 0})
        if signed_up:
            await (hlg if ledger else fd08).activate_pending_grants(db, signed_up, now=current)
    await audit.record(action="horse_access.kept_by_new_owner", user=actor, request=request, barn_id=row.get("barn_id"),
                       resource_type="horse_access_grant", resource_id=row["id"],
                       metadata={"horse_id": row.get("horse_id"), "restored_status": restored,
                                 "grantee_user_id": uid})
    if uid and restored == fd08.STATUS_ACTIVE:
        await _notify_after(db, uid, event_type="horse_access.kept_by_new_owner",
                            title="Your access continues", summary="The horse's new owner kept your access.",
                            resource_id=row["id"], horse_id=row.get("horse_id"), barn_id=row.get("barn_id"),
                            now=current, actor_id=actor.get("id"))
    return await db[fd08.COLLECTION].find_one({"id": row["id"]}, {"_id": 0})


async def end(db, *, row: Dict[str, Any], actor: Dict[str, Any], request=None,
              now: Optional[datetime] = None) -> Dict[str, Any]:
    """The new owner ends a held grant, through the grant module's own revoke."""
    module = hlg if row.get("grant_type") == hlg.GRANT_TYPE else fd08
    ended = await module.revoke(db, grant_row=row, actor=actor, reason=END_REASON, request=request, now=now)
    if row.get("grantee_user_id"):
        await _notify_after(db, row["grantee_user_id"], event_type="horse_access.ended_by_new_owner",
                            title="Your access has ended", summary="The horse's new owner ended your access.",
                            resource_id=row["id"], horse_id=row.get("horse_id"), barn_id=row.get("barn_id"),
                            now=now or _now(), actor_id=actor.get("id"))
    return ended
