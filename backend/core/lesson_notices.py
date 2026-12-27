"""In-app lesson notices (FF-15-R010 slice 5; founder C52, lead rulings 3 Nov).

When a lesson is booked, cancelled, completed or stopped, the rider (a minor's guardians, by the one minors policy
every message follows) and the trainer are told; a safety stop also tells barn management. Undoing a completion
sends one short correction to whoever was told it was completed and may still be told (a 13 to 17 rider only
beside a guardian), and nothing when no one was.

**Owed with the effect.** Each operation records what it owes on the lesson in the same write as its effect
(``notice_outbox``: ``{"op", "ref", "by", "at"}``, nothing about any recipient), so a notice is owed exactly when the
effect committed. Delivery runs after a clean return; each recipient's notice has a fixed id
(``lesson-<lesson>-<op>-<ref>-<user>``), so a retry (a replay of the same operation, or the background tick) never
writes one twice. Who was told is kept in ``lesson_notice_deliveries``, which no route returns: the lesson row,
which staff read, carries only the neutral outbox and a delivery count, never who was skipped or why (a reason can
reveal a protected report). An entry leaves the outbox only once every recipient was written or skipped; a failed
write, or a safeguarding read that failed, leaves it owed.

**Who.**

* The trainer teaching it (a substitute, or the one assigned), while a current principal.
* The rider, by ``minor_communication.recipient_rule_for`` on the stricter of the student profile and the rider
  record (D1): an adult rider's own login (the student profile's login, never the account that pays, D2), and each of
  their guardians who still acts for them (turning 18 changes only the rider's messages with their trainer), whose
  notice never decides the rider's; for 13 to 17, the rider's own login and their guardians, but never the rider alone
  (canon §27: no guardian told, no copy); under 13 or an unknown age, the guardians only. Guardians are the ones
  ``rider_assessments.guardian_audience`` allows (C47, HLF-115, C48): a withheld or non-standing guardian is skipped,
  never held (D4); a guardian in a protected-report case gets a safeguarding case row with counts only, any other
  skipped guardian an audit row.
* Barn management (admin, barn owner, barn manager), for a stop only; they are told of every stop raised, whether or
  not it ended a lesson, from the stop's own record.
* Never the person who did it (D3).

Notices carry no reason: a family reads "Lesson stopped", never why.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("equinesync.lesson_notices")

OPS = ("booked", "cancelled", "cancelled_late", "completed", "stopped", "updated")   # "updated": the correction after an undone completion
DELIVERIES = "lesson_notice_deliveries"


def on() -> bool:
    """``TRAINING_FEATURES`` names ``lesson_notices`` (lead, 3 Nov: lessons are live, so notices start dormant). With
    it off nothing is owed, written or sent, and every lesson write is as it was."""
    from core import training_features
    return training_features.enabled(training_features.LESSON_NOTICES)


def with_owed(update: Dict[str, Any], op: str, ref: str, by: Optional[str]) -> Dict[str, Any]:
    """An operation's own lesson update with what it owes pushed on, or the update unchanged while notices are off."""
    if not on():
        return update
    return {**update, "$push": {**update.get("$push", {}), "notice_outbox": entry(op, ref, by)}}


async def reopen_set(db, lesson: Dict[str, Any], by: Optional[str], session=None) -> Dict[str, Any]:
    """The undo's own $set fields for notices (none while notices are off)."""
    if not on():
        return {}
    return {"notice_outbox": reopen_outbox(lesson, by, await completion_told(db, lesson, session)), "completion_notice_ref": None}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _delivery_id(lesson_id: str, op: str, ref: str) -> str:
    return f"{lesson_id}:{op}:{ref}"


async def _write(db, notice: Dict[str, Any], **routing):
    """One recipient's notice, keyed on _id: a retry or a racing replay writes it once; readers drop _id, use `id`."""
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    return await in_app_notices.update_one(db, {"_id": notice["id"]}, {"$setOnInsert": notice}, upsert=True, **routing)


def entry(op: str, ref: str, by: Optional[str]) -> Dict[str, Any]:
    """What an operation owes, written with its effect."""
    return {"op": op, "ref": ref, "by": by, "at": _now()}


async def completion_told(db, lesson: Dict[str, Any], session=None) -> Optional[Dict[str, Any]]:
    """Who was told of the lesson's current completion (even in part), or None: the undo's correction goes to them."""
    ref = lesson.get("completion_notice_ref")
    if not ref:
        return None
    row = await db[DELIVERIES].find_one({"_id": _delivery_id(lesson["id"], "completed", str(ref))}, {"_id": 0}, session=session)
    return row if row and row.get("sent") else None


def reopen_outbox(lesson: Dict[str, Any], by: Optional[str], told: Optional[Dict[str, Any]]) -> list:
    """The undo's outbox, set in its own update: a completion notice still owed is dropped (it is never sent from
    now), and a correction is owed only when someone was told of the completion (D5). One $set, since MongoDB refuses
    a pull and a push on one field in one update."""
    kept = [owed for owed in lesson.get("notice_outbox") or [] if owed.get("op") != "completed"]
    return kept + ([entry("updated", told["ref"], by)] if told else [])


async def deliver_safely(db, lesson_id: str, barn_id: Optional[str]) -> Dict[str, int]:
    """deliver after an effect committed: a notice failure never fails the request (what is owed stays owed). Nothing
    is sent while notices are off."""
    if not on():
        return {}
    try:
        return await deliver(db, lesson_id, barn_id) if lesson_id and barn_id else {}
    except Exception:
        logger.exception("lesson %s: notices not delivered; they stay owed", lesson_id)
        return {}


async def _current(db, user_id: str) -> bool:
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    return principal_is_current(await db.users.find_one({"id": user_id}, PRINCIPAL_STATUS_PROJECTION))


async def _works_here(db, barn_id: Any, user_id: str) -> bool:
    """A lesson's trainer, in whatever role they teach: a trainer whose membership here ended can't open the lesson."""
    from core.barn_members import ANY_ROLE, members
    return user_id in await members(db, barn_id, ANY_ROLE, only=[user_id])


async def _rider_login(db, rider: Dict[str, Any]) -> Optional[str]:
    """The rider's own login: their student profile's login, or a user naming the profile while it names no one."""
    from core.own_lessons import _available
    sid = rider.get("student_profile_id")
    if not sid:
        return None
    profile = await db.student_profiles.find_one({"id": sid, "barn_id": rider.get("barn_id")}, {"_id": 0})
    if not _available(profile):
        return None
    if profile.get("linked_user_id"):
        return str(profile["linked_user_id"])
    named = await db.users.find({"student_profile_id": sid, "barn_id": rider.get("barn_id")}, {"_id": 0, "id": 1}).to_list(2)
    return named[0]["id"] if len(named) == 1 else None


STRICTNESS = ("direct", "guardian_copy", "guardian_only")


async def _rule(db, rider: Dict[str, Any]) -> str:
    """The minors rule for this rider, by the stricter of their records; any record short of adult is a minor."""
    from core import rider_access
    from core.minor_communication import RULE_DIRECT, RULE_GUARDIAN_ONLY, recipient_rule_for
    from core.minor_safety import minor_status_for_student
    if await rider_access.adult_on_every_record(db, rider):
        return RULE_DIRECT
    profile = await db.student_profiles.find_one({"id": rider.get("student_profile_id"), "barn_id": rider.get("barn_id")},
                                                 {"_id": 0}) if rider.get("student_profile_id") else None
    rules = [recipient_rule_for(minor_status_for_student(profile))] if profile else []
    if not profile or any(rider.get(key) not in (None, "") for key in ("minor_status", "birthdate", "age")):
        rules.append(recipient_rule_for(minor_status_for_student(rider)))
    rule = max(rules, key=STRICTNESS.index)
    return RULE_GUARDIAN_ONLY if rule == RULE_DIRECT else rule  # a record says adult but not every one does: fail closed


async def _rider_audience(db, lesson: Dict[str, Any]) -> Tuple[Dict[str, Tuple[str, Optional[str]]], Dict[str, str], bool, str]:
    """({user: (role, reason or None)}, cases, uncertain, rider name) for the rider's side of a lesson notice."""
    from core.minor_communication import RULE_DIRECT, RULE_GUARDIAN_COPY
    rider = await db.riders.find_one({"id": lesson.get("rider_id"), "barn_id": lesson.get("barn_id")}, {"_id": 0})
    if not rider:
        return {}, {}, False, "your rider"
    name = (rider.get("full_name") or "your rider").strip()
    rule = await _rule(db, rider)
    from core.rider_assessments import guardian_audience
    audience = await guardian_audience(db, rider)
    out: Dict[str, Tuple[str, Optional[str]]] = {
        guardian: ("guardian", reason) for guardian, reason in audience["reasons"].items()}
    # An adult rider needs no guardian: a read that fails keeps a notice owed only when one may be waiting for it.
    cases, uncertain = audience["cases"], audience["uncertain"] and (rule != RULE_DIRECT or bool(out))
    if rule in (RULE_DIRECT, RULE_GUARDIAN_COPY):
        login = await _rider_login(db, rider)
        if login and (rule == RULE_DIRECT or login not in out):
            reason = None if await _current(db, login) else "account_unavailable"
            if reason is None and rule == RULE_GUARDIAN_COPY and not any(r is None for _, r in out.values()):
                reason = "no_guardian_copy"  # canon §27: nothing goes to a minor alone
            out[login] = ("rider", reason)
    return out, cases, uncertain, name


def _when(lesson: Dict[str, Any], zone) -> str:
    try:
        start = datetime.fromisoformat(str(lesson.get("start_time")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return "the scheduled time"
    start = start.astimezone(zone) if start.tzinfo else start
    return start.strftime("%a %d %b, %H:%M")


TITLES = {"booked": "Lesson booked", "cancelled": "Lesson cancelled", "cancelled_late": "Lesson cancelled late", "completed": "Lesson completed",
          "stopped": "Lesson stopped", "updated": "Lesson record updated"}


def _wording(op: str, role: str, name: str, when: str) -> Tuple[str, str]:
    subject = "Your lesson" if role == "rider" else f"{name}'s lesson" if role == "guardian" else f"The lesson with {name}"
    if op == "updated":
        return TITLES[op], f"{subject} on {when} is no longer recorded as completed."
    if op == "cancelled_late":
        return TITLES[op], f"{subject} on {when} was cancelled less than 24 hours before it."
    return TITLES[op], f"{subject} on {when}."


def _recipient_notice(lesson, owed, user, role, name, when):
    lesson_id, op, ref = lesson["id"], owed["op"], owed["ref"]
    title, summary = _wording(op, role, name, when)
    return {"id": f"lesson-{lesson_id}-{op}-{ref}-{user}", "user_id": user, "barn_id": lesson.get("barn_id"),
            "event_id": lesson_id, "event_type": f"lesson.{op}", "category": "training", "title": title,
            "summary": summary, "link": "/lessons" if role == "trainer" else "/my-lessons",
            "link_label": "View", "task_id": None, "subject_horse_ids": [], "occurred_at": owed.get("at") or _now(),
            "read_at": None, "created_at": _now()}


async def _adult_rider(db, lesson: Dict[str, Any]) -> bool:
    """Whether the rider's own notice stands by itself. An adult's does, whoever else is told; a minor's never does."""
    from core.minor_communication import RULE_DIRECT
    rider = await db.riders.find_one({"id": lesson.get("rider_id"), "barn_id": lesson.get("barn_id")}, {"_id": 0})
    return bool(rider) and await _rule(db, rider) == RULE_DIRECT


async def _waitlist_family_audience(db, lesson, *, in_transaction=False):
    """Apply the inbox's current account access rules to the ordinary lesson family audience."""
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    from core.config import user_verification_ok
    from core.guardian_managed_login import guardian_managed
    from core.minor_safety import AGE_BASIS_FIELD

    audience, cases, uncertain, name = await _rider_audience(db, lesson)
    projection = {**PRINCIPAL_STATUS_PROJECTION, **dict.fromkeys(
        ("role", "email_verified", "student_profile_id", "birthdate", "minor_status", "age", AGE_BASIS_FIELD), 1)}
    for uid, (role, reason) in audience.items():
        if reason is None:
            account = await db.users.find_one({"id": uid}, projection)
            if (not principal_is_current(account) or not user_verification_ok(account)
                    or await guardian_managed(db, account, in_transaction=in_transaction)):
                audience[uid] = (role, "account_unavailable")
    return audience, cases, uncertain, name


class AudienceUnconfirmed(Exception):
    """The current safeguarding audience could not be determined. Retry the same admission."""


async def notify_waitlisted_family(store, lesson, owed):
    """Write a permitted family inbox row in the booking transaction, using the normal replay key.

    A minor can never qualify by their own copy. Current guardians are tried in that case. An adult rider qualifies by
    their own, whatever is known of their guardians; when they can't be told (no login of their own, for example), a
    guardian who still acts for them qualifies, as before 18.
    The caller aborts the transaction when every candidate is definitively absent or held.
    """
    from core import in_app_notices
    from core.barn_clock import barn_zone

    family, _, uncertain, name = await _waitlist_family_audience(store, lesson, in_transaction=True)
    permitted = {uid for uid, (_, reason) in family.items() if reason is None}
    guardians = {uid for uid, (role, _) in family.items() if role == "guardian"}
    own = permitted - guardians if await _adult_rider(store, lesson) else set()
    if uncertain and not own:
        raise AudienceUnconfirmed()
    candidates = own or (permitted & guardians if guardians else permitted)
    if not candidates:
        return None
    when = _when(lesson, await barn_zone(store, lesson.get("barn_id")))
    for uid in sorted(candidates):
        notice = _recipient_notice(lesson, owed, uid, family[uid][0], name, when)
        result = await _write(store, notice, notified_guardians=set())
        if in_app_notices.outcome(result) is not None:
            continue
        # A routing decision or acknowledged API call alone is not an inbox row.
        if not await store.notifications.find_one(
            {"_id": notice["id"], "user_id": uid, "event_id": lesson["id"],
             "event_type": "lesson.booked", "barn_id": lesson.get("barn_id")}, {"_id": 1}
        ):
            raise AudienceUnconfirmed()
        return uid
    return None


async def _audience(db, lesson: Dict[str, Any], op: str, ref: str, by: Optional[str]):
    """({user: (role, reason or None)}, cases, uncertain, name) for one owed notice, as things stand now."""
    if op == "booked" and lesson.get("group_waitlist_entry_id"):
        rider_side, cases, uncertain, name = await _waitlist_family_audience(db, lesson)
    else:
        rider_side, cases, uncertain, name = await _rider_audience(db, lesson)
    audience: Dict[str, Tuple[str, Optional[str]]] = dict(rider_side)
    trainer = lesson.get("substitute_trainer_id") or lesson.get("trainer_id") or lesson.get("trainer_user_id")
    if trainer and str(trainer) not in audience:  # a trainer who is also a withheld guardian stays withheld
        audience[str(trainer)] = ("trainer", None if await _works_here(db, lesson.get("barn_id"), str(trainer)) else "account_unavailable")
    if op == "updated":
        # The correction goes only to those told of the completion who may still be told now (D5, D4).
        told = await db[DELIVERIES].find_one({"_id": _delivery_id(lesson["id"], "completed", ref)}, {"_id": 0}) or {}
        audience = {user: audience.get(user, (role, "no_longer_a_recipient"))
                    for user, role in (told.get("sent") or {}).items()}
    if by in audience:
        audience[by] = (audience[by][0], "actor")  # never told of their own action (D3)
    return audience, cases, uncertain, name


async def booked_audience(db, lesson: Dict[str, Any], by: Optional[str]):
    """Who a "booked" notice for ``lesson`` would go to as things stand now, by the rule ``deliver`` uses (_audience):
    ({user: (role, reason or None)}, {guardian: case id}, uncertain, rider name). A calendar import tells each person
    once per run instead (founder FQ-C2 C2-1, core/calendar_import.py). ``uncertain``: who is withheld could not be
    read, so every guardian is withheld for now; ``deliver`` keeps such a notice owed, and so must its caller."""
    return await _audience(db, lesson, "booked", str(lesson.get("id") or ""), by)


async def deliver(db, lesson_id: str, barn_id: str) -> Dict[str, int]:
    """Send what a lesson owes. Returns counts: sent, skipped (withheld, or held by the inbox), failed, owed (entries
    left)."""
    from core import audit, in_app_notices
    from core.barn_clock import barn_zone
    from core.safeguarding import record_case_row
    counts = {"sent": 0, "skipped": 0, "failed": 0, "owed": 0}
    lesson = await db.lessons.find_one({"id": lesson_id, "barn_id": barn_id}, {"_id": 0})
    if not lesson or not lesson.get("notice_outbox"):
        return counts
    zone = await barn_zone(db, barn_id)
    for owed in list(lesson["notice_outbox"]):
        op, ref = owed.get("op"), str(owed.get("ref") or "")
        if op not in OPS or not ref:  # not an entry this module writes: drop it rather than keep it owed for ever
            logger.warning("lesson %s: an unreadable notice entry was dropped", lesson_id)
            await db.lessons.update_one({"id": lesson_id, "barn_id": barn_id}, {"$pull": {"notice_outbox": owed}})
            continue
        audience, cases, uncertain, name = await _audience(db, lesson, op, ref, owed.get("by"))
        when = _when(lesson, zone)
        sent: Dict[str, str] = {}
        skipped: Dict[str, Tuple[str, str]] = {}
        failed = False
        guardians = {uid for uid, (its_role, _) in audience.items() if its_role == "guardian"}
        knows = {owed.get("by")}  # a guardian who made the change knows of it
        if op == "updated":
            # A correction's audience comes from its record. It names no guardian who wasn't told of the completion, and
            # can name one who isn't the rider's guardian any more: as the person undoing it, they don't count as one.
            family, _, unread, _ = await _rider_audience(db, lesson)
            uncertain = uncertain or unread
            guardians |= {uid for uid, (its_role, _) in family.items() if its_role == "guardian"}
            knows &= {uid for uid, (_, why) in family.items() if why is None}
        # The rider last: their notice needs to know which guardians this delivery told, and a correction's audience
        # comes in its stored record's order, which can put the rider first.
        for user, (role, reason) in sorted(audience.items(), key=lambda person: person[1][0] == "rider"):
            if reason is not None:
                skipped[user] = (role, reason)
                continue
            notice = _recipient_notice(lesson, owed, user, role, name, when)
            try:
                if role == "rider":
                    told = set(sent) | knows
                    # A minor is never told alone (canon §27). _rider_audience answers for the other notices, but a
                    # correction's readers come from the stored record, and a place's guardian can lose the app since.
                    if ((op == "updated" or (op == "booked" and lesson.get("group_waitlist_entry_id")))
                            and not guardians & told and not await _adult_rider(db, lesson)):
                        skipped[user] = (role, "no_guardian_copy")
                        continue
                    # The inbox's minors' policy follows the lesson rule: a guardian told above gets no copy of the
                    # rider's notice as well, and one the rule left out gets none at all. With no guardian to tell, it is
                    # held. The usual copy still goes to a guardian this delivery wrote to whose own notice the inbox
                    # didn't give them, and to one the rule has no answer for (only another barn's record names them, say).
                    # Whoever made the change gets no copy of it, and isn't in ``sent``: a correction isn't owed to them.
                    held = {uid for uid, (_, why) in skipped.items() if why == "recipient_routed_or_held"}
                    aware, left_out = told | {owed.get("by")}, guardians - told - held
                    with in_app_notices.told_already(aware), in_app_notices.excluding_guardians(left_out):
                        result = await _write(db, notice)
                else:
                    result = await _write(db, notice)
                if in_app_notices.outcome(result) is not None:
                    skipped[user] = (role, "recipient_routed_or_held")
                    continue
                sent[user] = role
            except Exception:
                logger.exception("lesson %s: %s notice to a recipient not written; it stays owed", lesson_id, op)
                failed = True
        # Who was told, even in part (an undo corrects them), kept apart from the lesson row staff read.
        record_id = _delivery_id(lesson_id, op, ref)
        await db[DELIVERIES].update_one(
            {"_id": record_id},
            {"$setOnInsert": {"lesson_id": lesson_id, "barn_id": barn_id, "op": op, "ref": ref, "created_at": _now()},
             "$set": {**{f"sent.{user}": role for user, role in sent.items()}, "skipped": len(skipped), "updated_at": _now()}},
            upsert=True)
        if failed or uncertain:  # a write failed, or who is withheld could not be read: still owed (a correction too)
            counts["failed"] += 1 if failed else 0
            counts["owed"] += 1
            continue
        done = await db.lessons.update_one({"id": lesson_id, "barn_id": barn_id, "notice_outbox": owed},
                                           {"$pull": {"notice_outbox": owed}, "$inc": {"notice_deliveries": 1}})
        if done.modified_count != 1:
            continue  # a racing delivery moved it: it records the skips
        await db[DELIVERIES].update_one({"_id": record_id}, {"$set": {"done": True}})
        counts["sent"] += len(sent)
        counts["skipped"] += len(skipped)
        for user, (role, reason) in skipped.items():
            if role != "guardian":
                continue
            if user in cases:  # C48: a case guardian's row is a case row, counts only
                await record_case_row(db, "safeguarding.guardian_notice_held", cases[user], barn_id, {"held": 1})
            else:
                await audit.record(action="lesson.guardian_notice_skipped", user=None, request=None, barn_id=barn_id,
                                   resource_type="lesson", resource_id=lesson_id, outcome="success",
                                   metadata={"guardian_user_id": user, "reason": reason, "op": op}, _db=db)
    return counts


STOP_OWED = "management_notice_owed"  # set on the stop when it is raised, in its transaction; cleared once told


async def deliver_stop(db, stop_id: str, barn_id: str) -> Dict[str, int]:
    """Tell barn management a safety stop was raised (every stop, whether or not it ended a lesson), once: the stop
    records it is owed when raised, and the flag clears only when every manager's notice was written."""
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    from core.hlc_notices import barn_management_ids
    counts = {"sent": 0, "failed": 0}
    if not on():
        return counts
    stop = await db.safety_stops.find_one({"id": stop_id, "barn_id": barn_id, STOP_OWED: True}, {"_id": 0})
    if not stop:
        return counts
    by = stop.get("raised_by_user_id")
    for user in await barn_management_ids(db, barn_id, BARN_MANAGEMENT_ROLES):
        if user == by:
            continue
        notice = {"id": f"lesson-stop-{stop['id']}-{user}", "user_id": user, "barn_id": barn_id, "event_id": stop["id"],
                  "event_type": "lesson.safety_stop", "category": "training", "title": "Safety stop raised",
                  "summary": "A lesson subject was stopped. Review it in EquineSync.", "link": "/lessons",
                  "link_label": "Review", "task_id": None, "subject_horse_ids": [], "occurred_at": stop.get("raised_at") or _now(),
                  "read_at": None, "created_at": _now()}
        try:
            await _write(db, notice)
            counts["sent"] += 1
        except Exception:
            logger.exception("safety stop %s: a management notice was not written; it stays owed", stop_id)
            counts["failed"] += 1
    if not counts["failed"]:
        await db.safety_stops.update_one({"id": stop_id, "barn_id": barn_id}, {"$unset": {STOP_OWED: ""}})
    return counts


SWEEP_LIMIT = 50
TRIED = "notice_tried_at"            # on a lesson the sweep tried that stayed owed: tried rows go to the back
STOP_TRIED = "management_notice_tried_at"


async def sweep(db, limit: int = SWEEP_LIMIT) -> Dict[str, int]:
    """The background retry (FF-15-R010 slice 5b, lead D6): what lessons and safety stops still owe, a bounded batch
    each, with the same fixed ids, so nothing a replay or an earlier tick wrote is written again. Nothing while
    notices are off.

    Never tried first, then the longest since tried, then the oldest owed: a row that stays owed is stamped when
    tried, so rows that cannot be delivered for now (a safeguarding read that keeps failing) rotate behind newer
    ones instead of filling every batch. ``failed`` counts a row whose delivery raised or whose write failed;
    ``owed`` counts entries left owed; ``stuck`` counts rows still owed after an earlier tick tried them, which the
    job reports as a failure so a notice that never goes out shows in readiness."""
    counts = {"lessons": 0, "stops": 0, "sent": 0, "failed": 0, "owed": 0, "stuck": 0}
    if not on():
        return counts
    lessons = await db.lessons.find({"notice_outbox.0": {"$exists": True}}, {"_id": 0, "id": 1, "barn_id": 1, TRIED: 1}
                                    ).sort([(TRIED, 1), ("notice_outbox.0.at", 1)]).limit(limit).to_list(limit)
    for row in lessons:
        try:
            got = await deliver(db, row["id"], row.get("barn_id"))
        except Exception:
            logger.exception("lesson notice sweep: a lesson's notices raised; it stays owed")
            got = {"failed": 1, "owed": 1}
        counts["lessons"] += 1
        counts["sent"] += got.get("sent", 0)
        counts["owed"] += got.get("owed", 0)
        counts["failed"] += 1 if got.get("failed") else 0
        try:
            if got.get("owed") or got.get("failed"):
                counts["stuck"] += 1 if row.get(TRIED) else 0
                await db.lessons.update_one({"id": row["id"], "barn_id": row.get("barn_id")}, {"$set": {TRIED: _now()}})
            elif row.get(TRIED):  # delivered: a later notice starts untried, so a one-off failure is not "stuck"
                await db.lessons.update_one({"id": row["id"], "barn_id": row.get("barn_id")}, {"$unset": {TRIED: ""}})
        except Exception:
            logger.exception("lesson notice sweep: a lesson's retry stamp was not written")
            counts["failed"] += 1
    stops = await db.safety_stops.find({STOP_OWED: True}, {"_id": 0, "id": 1, "barn_id": 1, STOP_TRIED: 1}
                                       ).sort([(STOP_TRIED, 1), ("raised_at", 1)]).limit(limit).to_list(limit)
    for stop in stops:
        try:
            got = await deliver_stop(db, stop["id"], stop.get("barn_id"))
        except Exception:
            logger.exception("lesson notice sweep: a stop's management notices raised; they stay owed")
            got = {"failed": 1}
        counts["stops"] += 1
        counts["sent"] += got.get("sent", 0)
        counts["failed"] += 1 if got.get("failed") else 0
        if got.get("failed"):
            counts["stuck"] += 1 if stop.get(STOP_TRIED) else 0
            try:
                await db.safety_stops.update_one({"id": stop["id"], "barn_id": stop.get("barn_id")},
                                                 {"$set": {STOP_TRIED: _now()}})
            except Exception:
                logger.exception("lesson notice sweep: a stop's retry stamp was not written")
    return counts
