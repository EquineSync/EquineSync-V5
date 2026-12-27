"""Recipient notices for horse sharing and transfers (FF-07-R008).

Two things every HLC grant and transfer notice now shares:

- **Minor communication rules.** The recipients pass through
  ``minor_communication.resolve_minor_recipients`` and
  ``apply_recipient_list_rules``: an adult is told directly; a 13 to 17 year
  old is told and their verified guardians are copied; an under-13 or
  unknown-age rider is not told directly, their verified guardians are told
  in their place. With no guardian left, nothing reaches the minor alone.
  A guardian counts only through their own link to the minor that still
  stands (``minor_safety.guardian_link_stands``: not suspended, disputed,
  expired, restricted or without authority), not on an active status alone.
- **One notice per stage and person.** A transfer notice is keyed on the
  transfer, the stage and the recipient, so a retry of the same stage never
  sends it twice and never adds recipients.

In-app inbox notices only; nothing here sends email or SMS.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

CATEGORY_TRANSFER = "horse_transfer"
# What a guardian reads when told in a minor's place or copied: the original
# text speaks to the minor ("granted you"), which a guardian does not hold.
GUARDIAN_TITLE = "An update for a young rider you look after"
GUARDIAN_SUMMARY = ("You are told this as the guardian of a young rider it concerns. Open the app with them to "
                    "see the details.")
GUARDIAN_TEXT = (GUARDIAN_TITLE, GUARDIAN_SUMMARY)
# Told once when someone becomes able to accept an open transfer after it began (see tell_who_can_now_accept).
CAN_NOW_ACCEPT = ("You can accept the transfer of {name} now", "Review it and accept it in Transfers.")
CAN_NOW_ACCEPT_FOR_THEM = ("A transfer to a young rider you look after", "You can accept it for them now, in Transfers.")


# An FD-27 removal ends someone's view of the horse's records, not their standing as a child's guardian. A guardian copy
# carries only the generic guardian title and summary, never the notice's own text, and every read it leads to stays
# fenced (lead, 9 Nov 2026, from Care's #1243). So this applies no horse's removal list.
async def routed(db, *, barn_id: Optional[str], user_ids: Iterable[Any],
                 exclude: Iterable[Any] = ()) -> List[tuple]:
    """(person, as_guardian) for everyone a notice reaches once the minor rules
    apply (see above), without anyone in ``exclude`` (the person acting)."""
    from core.minor_communication import (apply_recipient_list_rules, guardians_judged_by_the_caller,
                                          resolve_minor_recipients)
    ids = list(dict.fromkeys(str(u) for u in user_ids if u))
    if not ids:
        return []
    with guardians_judged_by_the_caller():   # _standing_guardians_only judges each, with no scope for a notice
        items = await resolve_minor_recipients(db, barn_id=barn_id or "", user_ids=ids)
    resolved = [await _standing_guardians_only(db, item) for item in items]
    out, policy = apply_recipient_list_rules(ids, resolved)
    guardians = set(policy.get("guardian_copies_added") or [])
    skip = {str(u) for u in exclude if u}
    return [(u, u in guardians) for u in out if u not in skip]


async def _standing_guardians_only(db, minor: Dict[str, Any]) -> Dict[str, Any]:
    """The minor's resolved guardians, keeping only those whose own link to the
    minor's student profile stands. No scope is asked for a notice; any
    restriction refuses the link (lead, 1 Nov 2026, after #899)."""
    from core.care_item_instructions import guardian_stands_for_minor
    kept = [g for g in minor.get("guardian_user_ids") or [] if await guardian_stands_for_minor(db, g, minor)]
    return {**minor, "guardian_user_ids": kept}


async def recipients(db, *, barn_id: Optional[str], user_ids: Iterable[Any],
                     exclude: Iterable[Any] = ()) -> List[str]:
    return [u for u, _g in await routed(db, barn_id=barn_id, user_ids=user_ids, exclude=exclude)]


async def tell_who_can_now_accept(db, owner_ids: Iterable[Any]) -> None:
    """An open transfer to these people waits on someone who wasn't there to be told when it reached them: a guardian
    linked since, or a person whose age was recorded since. Asks what the accept itself asks, so nobody is told who can't,
    and nobody already told they can accept hears again. A failure is logged and never undoes what prompted it."""
    ids = sorted({str(u) for u in owner_ids if u})
    if not ids:
        return
    try:
        from core import horse_transfer_continuity as continuity
        from core import leasee_grants as owners
        transfers = await db.horse_transfer_requests.find(
            {"to_owner_user_id": {"$in": ids}, "status": {"$in": list(continuity.ACCEPTABLE)}}, {"_id": 0}).to_list(50)
        for transfer in transfers:
            to, barn_id = transfer.get("to_owner_user_id"), transfer.get("source_barn_id")
            acting = [g for g in await owners.owner_guardians(db, [to], barn_id) if await owners.stands_for_owner(db, {"id": g}, to, barn_id)]
            alone = [to] if await owners.stands_for_owner(db, {"id": to}, to, barn_id) else []
            told = {n.get("user_id") for n in await db.notifications.find(
                {"user_id": {"$in": [*acting, *alone]}, "event_id": transfer.get("id"), "told_they_accept": True},
                {"_id": 0, "user_id": 1}).to_list(50)}
            acting, alone = [g for g in acting if g not in told], [p for p in alone if p not in told]
            horse = await db.horses.find_one({"id": transfer.get("horse_id")}, {"_id": 0, "name": 1}) or {}
            title, summary = CAN_NOW_ACCEPT
            if alone:
                await send_transfer_notice(db, transfer=transfer, stage="can_accept", user_ids=[], tell_directly=alone, told_they_accept=True,
                                           title=title.format(name=horse.get("name") or "this horse"), summary=summary)
            if acting:
                await send_transfer_notice(db, transfer=transfer, stage="can_accept", user_ids=[], tell_directly=acting, told_they_accept=True,
                                           title=CAN_NOW_ACCEPT_FOR_THEM[0], summary=CAN_NOW_ACCEPT_FOR_THEM[1])
    except Exception:  # noqa: BLE001 - what prompted this stands
        logger.exception("horse transfer late notice failed for %s", ids)


async def a_guardian_was_linked(db, guardian_id: str) -> None:
    try:
        from core.care_item_instructions import guardian_ward_ids
        wards = await guardian_ward_ids(db, {"id": guardian_id})
    except Exception:  # noqa: BLE001 - the link stands
        logger.exception("horse transfer late notice failed for guardian %s", guardian_id)
        return
    await tell_who_can_now_accept(db, wards)


async def an_age_was_recorded(db, *, user_ids: Iterable[Any] = (), student_profile: Optional[Dict[str, Any]] = None) -> None:
    """The people that age is about, on a profile or an account: the same fields the age rules read."""
    people = [*user_ids]
    if student_profile:
        profile_id = student_profile.get("id")
        try:
            from core.minor_communication import _RIDER_USER_FIELDS, _STUDENT_USER_FIELDS
            people += [student_profile.get(field) for field in _STUDENT_USER_FIELDS]
            people += [row["id"] for row in await db.users.find({"student_profile_id": profile_id}, {"_id": 0, "id": 1}).to_list(20)]
            for rider in await db.riders.find({"student_profile_id": profile_id}, {"_id": 0}).to_list(20):
                people += [rider.get(field) for field in _RIDER_USER_FIELDS]
        except Exception:  # noqa: BLE001 - the age stands
            logger.exception("horse transfer late notice failed for profile %s", student_profile.get("id"))
    await tell_who_can_now_accept(db, people)


async def gather(person: Any, others: Any) -> List[Any]:
    """One person and an awaited list, for ``user_ids``: the lookup runs inside send_transfer_notice's guard."""
    return [person, *(await others)]


async def barn_management_ids(db, barn_id: Optional[str], roles: Iterable[str]) -> List[str]:
    """The current accounts of a barn (home or by membership) that hold one of ``roles``:
    the caller names the roles that may see and act on what the notice is about."""
    from core.barn_members import member_ids
    return await member_ids(db, barn_id, roles)


async def send_transfer_notice(db, *, transfer: Dict[str, Any], stage: str, user_ids: Any,
                               title: Any, summary: str, actor_id: Optional[str] = None,
                               barn_id: Optional[str] = None, occurred_at: Optional[str] = None,
                               acting_guardians: Optional[Iterable[str]] = None, acting_text: Tuple[str, str] = GUARDIAN_TEXT,
                               tell_directly: Iterable[Any] = (), link: Optional[str] = None,
                               leave_out: Iterable[Any] = (), told_they_accept: bool = False) -> Optional[List[str]]:
    """One inbox notice per recipient for this transfer stage, after the minor
    rules; repeating the stage adds nothing. ``user_ids`` and ``title`` may be
    awaitables (the lookups run inside the guard). A failure, the lookups
    included, is logged and never undoes the stage it reports. Returns the
    recipients notified, or None when it could not finish. ``acting_guardians``, when given,
    are the guardians who can act on this: they read ``acting_text``, and any other guardian
    told has no link, as the page would show them nothing. ``tell_directly`` is someone who
    can act for themselves, told even where the minor rules would leave them out.
    ``link`` opens a page for a stage that doesn't normally have one. ``leave_out`` is someone this
    stage isn't for, even as a guardian of someone it is. ``told_they_accept`` marks the notice of each
    person it tells they can accept, so tell_who_can_now_accept doesn't tell them again."""
    import inspect
    try:
        if inspect.isawaitable(user_ids):
            user_ids = await user_ids
        if inspect.isawaitable(title):
            title = await title
        people = await routed(db, barn_id=barn_id or transfer.get("source_barn_id"), user_ids=user_ids,
                              exclude=[*leave_out, *([actor_id] if actor_id else [])])
        people += [(uid, False) for uid in tell_directly if uid != actor_id and uid not in {u for u, _g in people}]
        stamp = occurred_at or datetime.now(timezone.utc).isoformat()
        for uid, as_guardian in people:
            key = f"htn:{transfer.get('id')}:{stage}:{uid}"
            from core import in_app_notices  # C47: the one in-app notice writer (call time); already routed: HLC routes its own readers (routed / _standing_guardians_only)
            await in_app_notices.update_one(db, {"id": key}, {"$setOnInsert": {
                "id": key, "user_id": uid, "event_type": f"horse_transfer.{stage}", "category": CATEGORY_TRANSFER,
                "barn_id": barn_id or transfer.get("source_barn_id"),
                "title": (acting_text if uid in (acting_guardians or ()) else GUARDIAN_TEXT)[0] if as_guardian else title,
                "summary": (acting_text if uid in (acting_guardians or ()) else GUARDIAN_TEXT)[1] if as_guardian else summary,
                **({"link": link, "link_label": "Open transfers"} if link else {}),
                **({"no_link": True} if as_guardian and acting_guardians is not None and uid not in acting_guardians else {}),
                **({"told_they_accept": True} if told_they_accept and (uid in tell_directly or uid in (acting_guardians or ())) else {}),
                "event_id": transfer.get("id"), "task_id": None, "subject_horse_ids": [transfer.get("horse_id")],
                "occurred_at": stamp, "created_at": stamp, "read_at": None}}, upsert=True, already_routed=True)
        return [u for u, _g in people]
    except Exception:  # the stage stands; a notice failure is logged, never undoes it
        for pending in (user_ids, title):
            if inspect.iscoroutine(pending):
                pending.close()  # a lookup never started: no "never awaited" noise
        logger.exception("transfer %s %s notices not finished", transfer.get("id"), stage)
        return None


async def notify_grant(db, *, horse: Dict[str, Any], user_ids: Iterable[Any], result: Dict[str, Any],
                       collection: str, **notice) -> List[str]:
    """A grant, terms or removal notice through the minor rules. When the rules
    leave nobody to tell (an under-13 rider with no verified guardian), the
    command's completion is acknowledged on its own record instead, so the
    action is never held waiting for a notice that cannot be sent."""
    from core.access_editor_commands import acknowledge_noop, notify_final_batch
    people = await routed(db, barn_id=horse.get("barn_id"), user_ids=user_ids)
    if not people:
        await acknowledge_noop(db, collection, result)
        return []
    # One batch (an editor command keeps one plan), each person with the text for them.
    stamp = notice["now"].isoformat()
    batch = [{"user_id": uid, "event_type": notice["event_type"], "category": notice.get("category", "ledger_access"),
              "title": GUARDIAN_TITLE if as_guardian else notice["title"],
              "summary": GUARDIAN_SUMMARY if as_guardian else notice["summary"],
              "event_id": notice["resource_id"], "task_id": None, "subject_horse_ids": [], "occurred_at": stamp,
              "created_at": stamp, "read_at": None} for uid, as_guardian in people]
    await notify_final_batch(db, batch, result=result)
    return [u for u, _g in people]


async def route_notice_batch(db, *, horse: Dict[str, Any], notices: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The same rules for a batch of prepared notices: each one goes to the
    people its recipient's rule names (themselves, and/or their guardians)."""
    chosen: Dict[tuple, Dict[str, Any]] = {}
    for notice in notices:
        for uid, as_guardian in await routed(db, barn_id=horse.get("barn_id"), user_ids=[notice.get("user_id")]):
            key = (uid, notice.get("event_type"), notice.get("event_id"))
            entry = {**notice, "user_id": uid,
                     **({"title": GUARDIAN_TITLE, "summary": GUARDIAN_SUMMARY, "_guardian": True} if as_guardian else {})}
            # A person's own notice wins over a guardian copy of someone else's.
            if key not in chosen or (chosen[key].get("_guardian") and not as_guardian):
                chosen[key] = entry
    return [{k: v for k, v in n.items() if k != "_guardian"} for n in chosen.values()]
