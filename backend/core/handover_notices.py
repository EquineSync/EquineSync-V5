"""In-app notices for a training hand-over (founder item 11c, PR C2; lead ruling 9 Nov 2026).

Who is told, in fixed words that carry no reason (the screen shows the reason to those who may read it):

* **Sent.** The horse's owner side and the trainer of the program it moves to, each asked to accept or decline while
  their side hasn't agreed; the trainer it moves from, told it was proposed.
* **Handed over** (both sides agreed): the owner side, the trainer it moves from and the trainer it moves to.
* **Declined** (either side): the same three.
* **Owner needed**: when the receiving trainer's acceptance finds that the owner agreement it held no longer stands
  (the horse was sold, an account closed, a guardian link lapsed), the horse's owner side now, asked to accept.
* **Closed**: when it is closed because its start date passed before both sides agreed (lead, 9 Nov 2026, L3), whoever
  sent it, who may send it again with a new date. Owed with the close, and delivered by the retry job, since the
  request that closed it was refused.

Never the person who did it. Only someone who can act is asked to: an owner side that may agree as owner now (current
here, and acting as the horse's owner: ``training_programs._owner_agrees``) reads "review it and accept or decline";
anyone else on the owner side (a 13 to 17 owner the minor rules keep told) reads that it was proposed. Owners are an
owner record's own people (``leasee_grants.people_behind``). Trainers are told while current and working here.

**Minors.** Every reader goes through ``hlc_notices.routed`` (the HLC rule: a 13 to 17 reader keeps the notice and
each guardian whose link stands gets a copy; under 13 or unknown age, the guardians only). A guardian copy is the
generic guardian text with no link, unless that guardian may accept for the minor (``_owner_agrees``), who reads that
they can. Rows are written ``already_routed``.

**Owed with the effect.** Each operation pushes what it owes onto the new enrollment's ``notice_outbox`` in the same
write as its effect (an insert, a versioned update, or the finishing transaction), so a notice is owed exactly when
the change committed. Delivery runs after the request; each recipient's notice has a fixed id
(``handover-<enrollment>-<op>-<ref>-<user>``), so a retry never writes one twice. An entry leaves the outbox once
every recipient's notice is written. What is still owed is retried by the ``handover_notice_retry`` job. A "sent" or
"owner needed" entry still owed once the hand-over is no longer waiting is dropped: a later notice says what happened.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("equinesync.handover_notices")

ENROLLMENTS = "training_enrollments"
OUTBOX = "notice_outbox"
TRIED = "notice_tried_at"   # on a row the sweep tried that stayed owed: tried rows go to the back
SWEEP_LIMIT = 50
SENT, HANDED_OVER, DECLINED, OWNER_NEEDED, CLOSED = "sent", "handed_over", "declined", "owner_needed", "closed"
OPS = (SENT, HANDED_OVER, DECLINED, OWNER_NEEDED, CLOSED)
WAITING_OPS = (SENT, OWNER_NEEDED)   # only worth sending while the hand-over still waits

# (title, summary) for each kind of reader.
ACT_OWNER = ("Training hand-over to review for {horse}",
             "{horse}'s training would move to {program} from {date}. Review it and accept or decline.")
ACT_TRAINER = ("{horse} would join {program}",
               "{horse}'s training would move to your program {program} from {date}. Review it and accept or decline.")
PROPOSED_TEXT = ("Training hand-over proposed for {horse}",
                 "{horse}'s training would move to {program} from {date}, once the owner and the trainer of {program} "
                 "agree.")
HANDED_OVER_TEXT = ("Training handed over for {horse}",
                    "{horse}'s training moves to {program} from {date}. The training before it ends the day before.")
DECLINED_TEXT = ("Training hand-over declined for {horse}",
                 "The move of {horse}'s training to {program} was declined. The current training carries on.")
CLOSED_TEXT = ("Training hand-over closed for {horse}",
               "The move of {horse}'s training to {program} from {date} wasn't agreed by both sides before that date, so "
               "it was closed. The current training carries on. Send it again with a new date if it's still wanted.")
GUARDIAN_ACTS = ("A training change for a young rider you look after",
                 "Their horse's training would move to another program. You can review it and accept or decline it "
                 "for them.")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def entry(op: str, ref: str, by: Optional[str], acts: Tuple[str, ...] = ()) -> Dict[str, Any]:
    """What an operation owes, written with its effect. ``acts``: the sides asked to act (``owner``, ``trainer``)."""
    return {"op": op, "ref": str(ref), "by": by, "acts": list(acts), "at": _now()}


def owe(op: str, ref: str, by: Optional[str], acts: Tuple[str, ...] = ()) -> Dict[str, Any]:
    """The ``$push`` that owes one notice, for an update made with the effect."""
    return {OUTBOX: entry(op, ref, by, acts)}


def _day(value: Optional[str]) -> str:
    try:
        d = date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return str(value or "")
    return f"{d.day} {d.strftime('%B %Y')}"


async def _current(db, user_id: str) -> Optional[Dict[str, Any]]:
    """The person while current: not closed, not suspended, an active principal (barn_members.person_is_current)."""
    from core.barn_members import person_is_current  # call time: harnesses stub core modules
    person = await db.users.find_one({"id": user_id}, {"_id": 0})
    return person if person and person_is_current(person) else None


async def _works_here(db, barn_id: str, user_id: str) -> bool:
    from core.barn_members import ANY_ROLE, members
    return user_id in await members(db, barn_id, ANY_ROLE, only=[user_id])


async def _owners(db, horse: Dict[str, Any]) -> List[str]:
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS, people_behind
    ids = [horse.get(f) for f in OWNER_FIELDS]
    for field in OWNER_LIST_FIELDS:
        ids.extend(horse.get(field) or [])
    return await people_behind(db, [i for i in ids if isinstance(i, str) and i])


async def _may_agree_as_owner(db, user_id: str, horse: Dict[str, Any]) -> bool:
    from core import training_programs
    person = await db.users.find_one({"id": user_id}, {"_id": 0})
    return bool(person) and await training_programs._owner_agrees(db, person, horse)


async def _audience(db, row: Dict[str, Any], horse: Dict[str, Any], owed: Dict[str, Any]) -> List[Tuple[str, str, Optional[str]]]:
    """(person, text key, link) for each reader of this entry, after the minor rules, never the person who acted.
    One notice per person, the trainers' first: a trainer who also owns the horse reads it as its trainer."""
    from core import hlc_notices
    op, by, acts = owed.get("op"), owed.get("by"), set(owed.get("acts") or [])
    barn_id, horse_id = row["barn_id"], row.get("horse_id")
    owner_page, staff_page = f"/owner/horses/{horse_id}", f"/horses/{horse_id}"
    readers: Dict[str, Tuple[str, Optional[str]]] = {}

    def add(uid: str, key: str, link: Optional[str]) -> None:
        if uid and uid != by and uid not in readers:
            readers[uid] = (key, link)

    if op == CLOSED:
        # Only whoever sent it, who may send it again: the old trainer (staff page) or the owner side (owner page).
        sender = row.get("proposed_by_user_id")
        source = await db[ENROLLMENTS].find_one({"barn_id": barn_id, "id": row.get("handover_from_enrollment_id")},
                                                {"_id": 0, "trainer_user_id": 1})
        page = staff_page if sender and sender == (source or {}).get("trainer_user_id") else owner_page
        if sender and await _current(db, sender):
            for person, as_guardian in await hlc_notices.routed(db, barn_id=barn_id, user_ids=[sender], exclude=[by]):
                add(person, "guardian" if as_guardian else "closed", None if as_guardian else page)
        return [(uid, key, link) for uid, (key, link) in readers.items()]
    owners_asked = op == OWNER_NEEDED or (op == SENT and "owner" in acts)
    trainer_asked = op == SENT and "trainer" in acts
    plain = {SENT: "proposed", OWNER_NEEDED: "proposed", HANDED_OVER: "handed_over", DECLINED: "declined"}[op]
    # The receiving trainer, and (but for an owner-needed notice) the trainer it moves from.
    trainers = [(row.get("trainer_user_id"), trainer_asked)]
    if op != OWNER_NEEDED:
        source = await db[ENROLLMENTS].find_one({"barn_id": barn_id, "id": row.get("handover_from_enrollment_id")},
                                                {"_id": 0, "trainer_user_id": 1})
        trainers.append(((source or {}).get("trainer_user_id"), False))
    for uid, asked in trainers:
        if uid and await _current(db, uid) and await _works_here(db, barn_id, uid):
            for person, as_guardian in await hlc_notices.routed(db, barn_id=barn_id, user_ids=[uid], exclude=[by]):
                if as_guardian:
                    add(person, "guardian", None)
                else:
                    add(person, "act_trainer" if asked else plain, staff_page)
    owners = [uid for uid in await _owners(db, horse) if await _current(db, uid)]
    for person, as_guardian in await hlc_notices.routed(db, barn_id=barn_id, user_ids=owners, exclude=[by]):
        acting = owners_asked and await _may_agree_as_owner(db, person, horse)
        if as_guardian:
            add(person, "guardian_acts" if acting else "guardian", owner_page if acting else None)
        else:
            add(person, "act_owner" if acting else plain, owner_page)
    return [(uid, key, link) for uid, (key, link) in readers.items()]


TEXTS = {"act_owner": ACT_OWNER, "act_trainer": ACT_TRAINER, "proposed": PROPOSED_TEXT,
         "handed_over": HANDED_OVER_TEXT, "declined": DECLINED_TEXT, "guardian_acts": GUARDIAN_ACTS,
         "closed": CLOSED_TEXT}


def _text(key: str, words: Dict[str, str]) -> Tuple[str, str]:
    if key == "guardian":
        from core.hlc_notices import GUARDIAN_TEXT
        return GUARDIAN_TEXT
    title, summary = TEXTS[key]
    return title.format(**words)[:200], summary.format(**words)[:300]


async def deliver(db, enrollment_id: str) -> Dict[str, int]:
    """Send what a hand-over owes. Returns counts: sent, dropped, failed, owed (entries left)."""
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    counts = {"sent": 0, "dropped": 0, "failed": 0, "owed": 0}
    row = await db[ENROLLMENTS].find_one({"id": enrollment_id, "notice_outbox.0": {"$exists": True}}, {"_id": 0})
    if not row:
        return counts
    horse = await db.horses.find_one({"id": row.get("horse_id"), "barn_id": row["barn_id"]}, {"_id": 0}) or {}
    words = {"horse": horse.get("name") or "The horse",   # the program by the name on the terms it moves to
             "program": (row.get("terms") or {}).get("name") or "another program", "date": _day(row.get("effective_from"))}
    for owed in list(row[OUTBOX]):
        op, ref = owed.get("op"), str(owed.get("ref") or "")
        stale = op in WAITING_OPS and row.get("state") != "proposed"
        if op not in OPS or not ref or stale:   # unreadable, or the hand-over no longer waits: a later notice says why
            await db[ENROLLMENTS].update_one({"id": row["id"], "barn_id": row["barn_id"]}, {"$pull": {OUTBOX: owed}})
            counts["dropped"] += 1
            continue
        failed = False
        for uid, key, link in await _audience(db, row, horse, owed):
            title, summary = _text(key, words)
            nid = f"handover-{row['id']}-{op}-{ref}-{uid}"
            notice = {"id": nid, "user_id": uid, "barn_id": row["barn_id"], "event_id": row["id"],
                      "event_type": f"training_handover.{op}", "category": "training", "title": title, "summary": summary,
                      **({"link": link, "link_label": "Open horse"} if link else {}),
                      "task_id": None, "subject_horse_ids": [row.get("horse_id")], "occurred_at": owed.get("at") or _now(),
                      "read_at": None, "created_at": _now()}
            try:
                await in_app_notices.update_one(db, {"_id": nid}, {"$setOnInsert": notice}, upsert=True,
                                                already_routed=True)   # routed above (hlc_notices.routed)
                counts["sent"] += 1
            except Exception:
                logger.exception("hand-over %s: a %s notice was not written; it stays owed", row["id"], op)
                failed = True
        if failed:
            counts["failed"] += 1
            counts["owed"] += 1
            continue
        await db[ENROLLMENTS].update_one({"id": row["id"], "barn_id": row["barn_id"]}, {"$pull": {OUTBOX: owed}})
    return counts


async def deliver_safely(db, enrollment_id: Optional[str]) -> Dict[str, int]:
    """deliver after an effect committed: a notice failure never fails the request (what is owed stays owed)."""
    if not enrollment_id:
        return {}
    try:
        return await deliver(db, enrollment_id)
    except Exception:
        logger.exception("hand-over %s: notices not delivered; they stay owed", enrollment_id)
        return {}


async def sweep(db, limit: int = SWEEP_LIMIT) -> Dict[str, int]:
    """The background retry: hand-overs that still owe notices, a bounded batch, never tried first, then the longest
    since tried. ``stuck`` counts rows still owed after an earlier tick tried them, so a notice that never goes out
    shows in readiness."""
    counts = {"rows": 0, "sent": 0, "failed": 0, "owed": 0, "stuck": 0}
    rows = await db[ENROLLMENTS].find({"notice_outbox.0": {"$exists": True}}, {"_id": 0, "id": 1, "barn_id": 1, TRIED: 1}
                                      ).sort([(TRIED, 1), ("notice_outbox.0.at", 1)]).limit(limit).to_list(limit)
    for row in rows:
        try:
            got = await deliver(db, row["id"])
        except Exception:
            logger.exception("hand-over notice sweep: a hand-over's notices raised; they stay owed")
            got = {"failed": 1, "owed": 1}
        counts["rows"] += 1
        counts["sent"] += got.get("sent", 0)
        counts["owed"] += got.get("owed", 0)
        counts["failed"] += 1 if got.get("failed") else 0
        try:
            if got.get("owed") or got.get("failed"):
                counts["stuck"] += 1 if row.get(TRIED) else 0
                await db[ENROLLMENTS].update_one({"id": row["id"], "barn_id": row.get("barn_id")}, {"$set": {TRIED: _now()}})
            elif row.get(TRIED):
                await db[ENROLLMENTS].update_one({"id": row["id"], "barn_id": row.get("barn_id")}, {"$unset": {TRIED: ""}})
        except Exception:
            logger.exception("hand-over notice sweep: a retry stamp was not written")
            counts["failed"] += 1
    return counts
