"""Recipient notices for horse sharing and transfers (FF-07-R008).

Two things every HLC grant and transfer notice now shares:

- **Minor communication rules.** The recipients pass through
  ``minor_communication.resolve_minor_recipients`` and
  ``apply_recipient_list_rules``: an adult is told directly; a 13 to 17 year
  old is told and their verified guardians are copied; an under-13 or
  unknown-age rider is not told directly, their verified guardians are told
  in their place. With no guardian left, nothing reaches the minor alone.
- **One notice per stage and person.** A transfer notice is keyed on the
  transfer, the stage and the recipient, so a retry of the same stage never
  sends it twice and never adds recipients.

In-app inbox notices only; nothing here sends email or SMS.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

CATEGORY_TRANSFER = "horse_transfer"


async def recipients(db, *, barn_id: Optional[str], user_ids: Iterable[Any],
                     exclude: Iterable[Any] = ()) -> List[str]:
    """The people a notice reaches once the minor rules apply (see above),
    without anyone in ``exclude`` (the person acting)."""
    from core.minor_communication import apply_recipient_list_rules, resolve_minor_recipients
    ids = list(dict.fromkeys(str(u) for u in user_ids if u))
    if not ids:
        return []
    resolved = await resolve_minor_recipients(db, barn_id=barn_id or "", user_ids=ids)
    routed, _policy = apply_recipient_list_rules(ids, resolved)
    skip = {str(u) for u in exclude if u}
    return [u for u in routed if u not in skip]


async def barn_management_ids(db, barn_id: Optional[str]) -> List[str]:
    if not barn_id:
        return []
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    rows = await db.users.find({"barn_id": barn_id, "role": {"$in": sorted(BARN_MANAGEMENT_ROLES)}},
                               PRINCIPAL_STATUS_PROJECTION).to_list(200)
    return [r["id"] for r in rows if principal_is_current(r)]


async def send_transfer_notice(db, *, transfer: Dict[str, Any], stage: str, user_ids: Iterable[Any],
                               title: str, summary: str, actor_id: Optional[str] = None,
                               barn_id: Optional[str] = None) -> List[str]:
    """One inbox notice per recipient for this transfer stage, after the minor
    rules; repeating the stage adds nothing. A failure is logged and never
    undoes the stage it reports. Returns the recipients notified."""
    try:
        people = await recipients(db, barn_id=barn_id or transfer.get("source_barn_id"), user_ids=user_ids,
                                  exclude=[actor_id] if actor_id else [])
        stamp = datetime.now(timezone.utc).isoformat()
        for uid in people:
            key = f"htn:{transfer.get('id')}:{stage}:{uid}"
            await db.notifications.update_one({"id": key}, {"$setOnInsert": {
                "id": key, "user_id": uid, "event_type": f"horse_transfer.{stage}", "category": CATEGORY_TRANSFER,
                "title": title, "summary": summary, "event_id": transfer.get("id"), "task_id": None,
                "subject_horse_ids": [transfer.get("horse_id")], "occurred_at": stamp, "created_at": stamp,
                "read_at": None}}, upsert=True)
        return people
    except Exception:  # the stage stands; a notice failure is logged, never undoes it
        logger.exception("transfer %s %s notices not finished", transfer.get("id"), stage)
        return []


async def notify_grant(db, *, horse: Dict[str, Any], user_ids: Iterable[Any], result: Dict[str, Any],
                       collection: str, **notice) -> List[str]:
    """A grant, terms or removal notice through the minor rules. When the rules
    leave nobody to tell (an under-13 rider with no verified guardian), the
    command's completion is acknowledged on its own record instead, so the
    action is never held waiting for a notice that cannot be sent."""
    from core.access_editor_commands import acknowledge_noop, notify_final
    ids = await recipients(db, barn_id=horse.get("barn_id"), user_ids=user_ids)
    if ids:
        await notify_final(db, ids, result=result, **notice)
    else:
        await acknowledge_noop(db, collection, result)
    return ids


async def route_notice_batch(db, *, horse: Dict[str, Any], notices: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The same rules for a batch of prepared notices: each one goes to the
    people its recipient's rule names (themselves, and/or their guardians)."""
    out: List[Dict[str, Any]] = []
    seen = set()
    for notice in notices:
        for uid in await recipients(db, barn_id=horse.get("barn_id"), user_ids=[notice.get("user_id")]):
            key = (uid, notice.get("event_type"), notice.get("event_id"))
            if key not in seen:
                seen.add(key)
                out.append({**notice, "user_id": uid})
    return out
