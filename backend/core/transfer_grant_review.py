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
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core import audit, hlc_features
from core import horse_ledger_grants as hlg
from core import leasee_grants as fd08

STATUS_HELD = fd08.STATUS_HELD
HOLDABLE = (fd08.STATUS_ACTIVE, fd08.STATUS_PENDING)
END_REASON = "Ended by the horse's new owner after a transfer"


def enabled() -> bool:
    return hlc_features.enabled(hlc_features.TRANSFER_GRANT_REVIEW)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _matched(result) -> bool:
    """Whether a guarded update_one found its row (some stores return nothing)."""
    return result is None or bool(getattr(result, "matched_count", 1))


async def _notify(db, user_id: str, *, event_type: str, title: str, summary: str, resource_id: str,
                  horse_id: str, now: datetime) -> None:
    stamp = now.isoformat()
    await db.notifications.insert_one({
        "id": uuid.uuid4().hex, "user_id": user_id, "event_type": event_type, "category": "ledger_access",
        "title": title, "summary": summary, "event_id": resource_id, "task_id": None,
        "subject_horse_ids": [horse_id], "occurred_at": stamp, "created_at": stamp, "read_at": None})


async def hold_prior_owner_grants(db, *, horse: Dict[str, Any], transfer_id: str, new_owner_id: str,
                                  now: Optional[datetime] = None) -> int:
    """Hold every active or pending grant on the horse for the new owner. Safe to
    repeat: a held grant is not held again. Returns how many were held."""
    if not enabled():
        return 0
    current = now or _now()
    stamp = current.isoformat()
    held = 0
    for row in await db[fd08.COLLECTION].find(
            {"horse_id": horse["id"], "status": {"$in": list(HOLDABLE)}}, {"_id": 0}).to_list(500):
        # As the grant modules write it: the whole history, with this entry added.
        history = list(row.get("history") or []) + [fd08._history(
            "held_for_new_owner_review", None, current, transfer_id=transfer_id, previous_status=row.get("status"))]
        result = await db[fd08.COLLECTION].update_one(
            {"id": row["id"], "status": row.get("status")},
            {"$set": {"status": STATUS_HELD, "held_at": stamp, "held_by_transfer_id": transfer_id,
                      "held_from_status": row.get("status"), "history": history, "updated_at": stamp}})
        if not _matched(result):
            continue
        held += 1
        if row.get("grantee_user_id"):
            await _notify(db, row["grantee_user_id"], event_type="horse_access.held_for_new_owner",
                          title=f"Access to {horse.get('name') or 'a horse'} is paused",
                          summary="The horse has a new owner. Your access is paused until they review it.",
                          resource_id=row["id"], horse_id=horse["id"], now=current)
    if held:
        await _notify(db, new_owner_id, event_type="horse_access.review_needed",
                      title=f"{held} access grant{'s' if held != 1 else ''} on {horse.get('name') or 'your horse'} to review",
                      summary="Access the previous owner gave to other people is paused until you keep or end it.",
                      resource_id=transfer_id, horse_id=horse["id"], now=current)
        await audit.record(action="horse_access.held_for_new_owner", actor_role="system", barn_id=horse.get("barn_id"),
                           resource_type="horse", resource_id=horse["id"],
                           metadata={"transfer_id": transfer_id, "held": held, "new_owner_id": new_owner_id})
    return held


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    base = (hlg.view(row) if row.get("grant_type") == hlg.GRANT_TYPE else fd08.view(row))
    return {**base, "grant_type": row.get("grant_type"), "category": row.get("category"),
            "held_at": row.get("held_at"), "held_by_transfer_id": row.get("held_by_transfer_id"),
            "held_from_status": row.get("held_from_status")}


async def held_grants(db, horse_id: str) -> List[Dict[str, Any]]:
    rows = await db[fd08.COLLECTION].find({"horse_id": horse_id, "status": STATUS_HELD}, {"_id": 0}).to_list(500)
    return [view(r) for r in rows]


async def confirm(db, *, row: Dict[str, Any], actor: Dict[str, Any], request=None,
                  now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """The new owner keeps a held grant: it returns to the status it was held from."""
    current = now or _now()
    restored = row.get("held_from_status") if row.get("held_from_status") in HOLDABLE else fd08.STATUS_ACTIVE
    history = list(row.get("history") or []) + [
        fd08._history("kept_by_new_owner", actor.get("id"), current, restored_status=restored)]
    result = await db[fd08.COLLECTION].update_one(
        {"id": row["id"], "status": STATUS_HELD},
        {"$set": {"status": restored, "kept_by_new_owner_at": current.isoformat(), "updated_at": current.isoformat(),
                  "held_at": None, "held_by_transfer_id": None, "held_from_status": None, "history": history}})
    if not _matched(result):
        return None
    await audit.record(action="horse_access.kept_by_new_owner", user=actor, request=request, barn_id=row.get("barn_id"),
                       resource_type="horse_access_grant", resource_id=row["id"],
                       metadata={"horse_id": row.get("horse_id"), "restored_status": restored,
                                 "grantee_user_id": row.get("grantee_user_id")})
    if row.get("grantee_user_id"):
        await _notify(db, row["grantee_user_id"], event_type="horse_access.kept_by_new_owner",
                      title="Your access continues", summary="The horse's new owner kept your access.",
                      resource_id=row["id"], horse_id=row.get("horse_id"), now=current)
    return await db[fd08.COLLECTION].find_one({"id": row["id"]}, {"_id": 0})


async def end(db, *, row: Dict[str, Any], actor: Dict[str, Any], request=None,
              now: Optional[datetime] = None) -> Dict[str, Any]:
    """The new owner ends a held grant, through the grant module's own revoke."""
    module = hlg if row.get("grant_type") == hlg.GRANT_TYPE else fd08
    ended = await module.revoke(db, grant_row=row, actor=actor, reason=END_REASON, request=request, now=now)
    if row.get("grantee_user_id"):
        await _notify(db, row["grantee_user_id"], event_type="horse_access.ended_by_new_owner",
                      title="Your access has ended", summary="The horse's new owner ended your access.",
                      resource_id=row["id"], horse_id=row.get("horse_id"), now=now or _now())
    return ended
