"""Owner notices PR 2 (FF-41-R003 delivery, FF-41-R001 levels; #1700 7904421907; product decision CE-5).

The horse's owner side is told in the app every time an Urgent or Emergency incident naming their horse is reported.
Until the four levels are built, the old "severe" counts as Urgent (C60); nothing is raised to Emergency automatically.
Other incidents follow each person's settings (``wants_other_incidents``; #1700 8032439669): on unless they switched
them off. A guardian's copy of a minor's notice follows the guardian's own setting (#2302 8128561285).

Told: ``turnout_approvals.owner_side_recipients`` (owners and co-owners, a minor's verified guardians instead of the
minor, never a guardian withheld by a protected report) and the horse's current lessees. Never the reporter or anyone
the owner removed (FD-27). One notice per incident and person, with a fixed id, so a repeated report completes a
missing one and never writes a second. A failed notice is not raised: the report stands and answers as it would.

The words name the horse and say little; the notice opens the horse's Incidents part
(``notification_links``, from ``subject_horse_ids``). Nothing here leaves the app: no email, SMS or push.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

REPORTED = "incident.reported"
ESCALATED = "incident.escalated_to_owner"
WHY = {REPORTED: "reported", ESCALATED: "escalated"}
LEVELS = {"severe": "urgent", "urgent": "urgent", "emergency": "emergency"}  # "severe" is Urgent until the four levels
SAID = {"urgent": "an urgent", "emergency": "an emergency"}


def level_for(severity: Any) -> Optional[str]:
    """``urgent`` or ``emergency`` for a report that tells the owner side; None for any other."""
    return LEVELS.get(str(severity or "").strip().lower())


async def _horse(db, incident: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not incident.get("horse_id") or not incident.get("barn_id"):
        return None
    return await db.horses.find_one({"id": incident["horse_id"], "barn_id": incident["barn_id"]}, {"_id": 0})


async def recipients(db, horse: Dict[str, Any], leave_out: Iterable[Optional[str]] = ()) -> List[str]:
    from core.horse_ledger_grants import is_removed_custodian
    from core.leasee_grants import active_lessee_ids
    from core.turnout_approvals import owner_side_recipients
    people = set(await owner_side_recipients(db, horse["barn_id"], horse)) | set(await active_lessee_ids(db, horse))
    skip = {uid for uid in leave_out if uid}
    return sorted(uid for uid in people if uid not in skip and not is_removed_custodian({"id": uid}, horse))


async def _write(db, user_ids: List[str], *, event_type: str, incident: Dict[str, Any], horse: Dict[str, Any],
                 title: str, summary: str) -> List[str]:
    from core import in_app_notices  # C47: the one in-app notice writer
    ts = datetime.now(timezone.utc).isoformat()
    written: List[str] = []
    for uid in user_ids:
        nid = f"{event_type}:{incident['id']}:{uid}"
        try:
            await in_app_notices.update_one(db, {"_id": nid}, {"$setOnInsert": {
                "id": nid, "user_id": uid, "event_id": incident["id"], "event_type": event_type,
                "category": "incident", "barn_id": horse["barn_id"], "subject_horse_ids": [horse["id"]],
                "title": title, "summary": summary, "occurred_at": ts, "read_at": None, "created_at": ts}},
                upsert=True)
            written.append(uid)
        except Exception:  # the report stands; one lost notice does not stop the others
            logger.warning("incident owner notice not written", extra={"event_type": event_type})
    return written


def keeps_switch(sent: Any, stored: Any) -> Any:
    """The rules a save writes, with the switch as stored when the save leaves it out (#1700 8033271430). An older
    settings card knows nothing of the switch, so its save never turns a person's "off" back on, or an "on" off.
    A save with no rules at all keeps the switch alone, which reads for every task event as no rules did."""
    if not isinstance(stored, dict) or REPORTED not in stored:
        return sent
    if sent is None:
        return {REPORTED: stored[REPORTED]}
    if isinstance(sent, dict) and REPORTED not in sent:
        return {**sent, REPORTED: stored[REPORTED]}
    return sent


def _rule_allows(rule: Any) -> bool:
    """``inbox_rules["incident.reported"]``, read exactly as ``notifications._rule_matches`` reads a task rule, with
    "incident" as the category, so the two agree on any value (#2302 8126256497). A value that reader can't read at
    all (a bare number) reads as off, for its owner alone: a malformed saved rule never stops anyone else being told
    (CodeRabbit on 20b5a242)."""
    from notifications import _rule_matches  # read when used: notifications imports this module's callers
    try:
        return _rule_matches({REPORTED: rule}, REPORTED, "incident")
    except TypeError:
        return False


async def wants_other_incidents(db, user_ids: List[str]) -> List[str]:
    """CE-5, second half: who among these is told about an incident below Urgent. Each person's own settings decide:
    the app's master switch (``inbox_enabled``), then their rule for ``incident.reported``, which is on when they have
    saved none (as messages are, ``notifications._dispatch_event``)."""
    rows = {r["user_id"]: r for r in await db.notification_preferences.find(
        {"user_id": {"$in": list(user_ids)}}, {"_id": 0, "user_id": 1, "inbox_enabled": 1, "inbox_rules": 1}
    ).to_list(None)}
    out = []
    for uid in user_ids:
        prefs = rows.get(uid) or {}
        if prefs.get("inbox_enabled") is False:
            continue
        rules = prefs.get("inbox_rules") or {}
        if REPORTED in rules and not _rule_allows(rules[REPORTED]):
            continue
        out.append(uid)
    return out


async def _guardians_switched_off(db, barn_id: str, people: List[str]) -> List[str]:
    """#2302 8128561285: below Urgent, a guardian's copy of a minor's notice follows the guardian's own setting, as it
    does where the minor owns the horse. These go to the writer's ``excluding_guardians``; with no guardian left, the
    writer tells the minor nothing either (C47: never unaccompanied)."""
    from core.minor_communication import resolve_minor_recipients
    guardians = sorted({str(g) for item in await resolve_minor_recipients(db, barn_id=barn_id, user_ids=people)
                        for g in item.get("guardian_user_ids") or [] if g})
    if not guardians:
        return []
    wanted = set(await wants_other_incidents(db, guardians))
    return [g for g in guardians if g not in wanted]


async def tell_reported(db, incident: Dict[str, Any]) -> List[str]:
    """Tell the owner side about a report naming their horse. Safe to repeat. Urgent and Emergency tell everyone on
    the owner side; any other level follows each person's settings and says no level."""
    horse = await _horse(db, incident)
    if not horse:
        return []
    level = level_for(incident.get("severity"))
    people = await recipients(db, horse, [incident.get("reported_by_user_id")])
    name = horse.get("name") or "Your horse"
    off: List[str] = []
    if not level:
        people = await wants_other_incidents(db, people)
        off = await _guardians_switched_off(db, horse["barn_id"], people)
    title = f"{name}: {SAID[level]} incident was reported." if level else f"{name}: an incident was reported."
    from core import in_app_notices
    with in_app_notices.excluding_guardians(off):
        return await _write(db, people, event_type=REPORTED, incident=incident, horse=horse, title=title,
                            summary="Open it to read more.")


async def tell_escalated(db, incident: Dict[str, Any], by_user_id: Optional[str]) -> List[str]:
    """Escalating to "owner" tells the same people as an urgent report (and the managers, as before)."""
    horse = await _horse(db, incident)
    if not horse:
        return []
    people = await recipients(db, horse, [incident.get("reported_by_user_id"), by_user_id])
    return await _write(db, people, event_type=ESCALATED, incident=incident, horse=horse,
                        title=f"{horse.get('name') or 'Your horse'}: an incident was escalated to you.",
                        summary="Open it to read more.")


async def quietly(call, *args) -> List[str]:
    """A notice never loses the report or changes its answer."""
    try:
        return await call(*args)
    except Exception:
        logger.warning("incident owner notices not sent", exc_info=True)
        return []


async def told(db, incident: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Who was told and when, for staff: "told", never whether they read it."""
    rows = await db.notifications.find(
        {"event_id": incident["id"], "event_type": {"$in": list(WHY)}, "barn_id": incident.get("barn_id")},
        {"_id": 0, "user_id": 1, "event_type": 1, "created_at": 1}).to_list(500)
    names = {u["id"]: u.get("full_name") for u in await db.users.find(
        {"id": {"$in": sorted({r["user_id"] for r in rows})}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(500)}
    order = list(WHY)
    rows.sort(key=lambda r: (order.index(r["event_type"]), r["user_id"]))
    return [{"user_id": r["user_id"], "name": names.get(r["user_id"]), "why": WHY[r["event_type"]],
             "told_at": r.get("created_at")} for r in rows]
