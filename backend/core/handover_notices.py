"""In-app notices for a training hand-over (founder item 11c, PR C2; lead ruling 9 Nov 2026).

Who is told, in fixed words that carry no reason (the screen shows the reason to those who may read it):

* **Sent.** The horse's owner side and the trainer of the program it moves to, each asked to accept or decline while
  their side hasn't agreed; the trainer it moves from, told it was proposed.
* **Handed over** (both sides agreed): the owner side, the trainer it moves from and the trainer it moves to.
* **Declined** (either side): the same three.
* **Owner needed**: when the receiving trainer's acceptance finds that the owner agreement it held no longer stands
  (the horse was sold, an account closed, a guardian link lapsed), the horse's owner side now, asked to accept.
* **Closed**: when it closes without either side declining, the same three, told why: its start date passed before
  both sides agreed (lead, 9 Nov 2026, L3), the training it would move from stopped running (ended, or handed over
  elsewhere), or someone ended it while it waited (withdrawn). For a passed start, whoever sent it reads that they may
  send it again while they still may: hand-overs on, the old training running, nothing else holding the horse's place
  in that program, and they still the owner side or the old training's trainer here. A request delivers what its own
  enrollment owes; a close owed by a refused request (an acceptance after the start) or on another enrollment (the
  hand-overs a proposal, a send, an /end of the old training or a finished hand-over closes) is delivered by the retry
  job. A hand-over whose start has passed closes when someone next acts on it or on the horse's place in that program
  (L3), not on a timer, so until then its earlier notices stand.

Never the person whose request did it. Only someone who can act is asked to: an owner side that may agree as owner now
(current here, and acting as the horse's owner: ``training_programs._owner_agrees``) reads "review it and accept or
decline", anyone else on the owner side (a 13 to 17 owner the minor rules keep told) that it was proposed; the
receiving trainer is asked while they hold a trainer role here, and otherwise told. Owners are an owner record's own
people (``leasee_grants.people_behind``). Everyone told is current (``barn_members.person_is_current``); trainers also
while they work here.

**Minors.** Every reader goes through ``hlc_notices.routed`` (the HLC rule: a 13 to 17 reader keeps the notice and
each guardian whose link stands gets a copy; under 13 or unknown age, the guardians only). A guardian copy is the
generic guardian text with no link, unless that guardian may accept for the minor (``_owner_agrees``), who reads that
they can. Rows are written ``already_routed``.

**Owed with the effect.** Each operation pushes what it owes onto the new enrollment's ``notice_outbox`` in the same
write as its effect (an insert, a versioned update, the finishing transaction, or a close), so a notice is owed exactly
when the change committed. Delivery runs after the request; each recipient's notice has a fixed id
(``handover-<enrollment>-<op>-<ref>-<user>``), so a retry never writes one twice. An entry leaves the outbox once
every recipient's notice is written. What is still owed is retried by the ``handover_notice_retry`` job. A "sent" or
"owner needed" entry still owed once the hand-over is no longer waiting is dropped (a later notice says what
happened), and a side that has agreed since is no longer asked.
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
# Why a hand-over closed: its start passed, its old training stopped, or someone ended it while it waited.
START, SOURCE, WITHDRAWN = "start", "source", "withdrawn"
CLOSED_KEYS = {START: "closed_start", SOURCE: "closed_source", WITHDRAWN: "closed_withdrawn"}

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
CLOSED_START_TEXT = ("Training hand-over closed for {horse}",
                     "The move of {horse}'s training to {program} from {date} was closed: that date passed before both "
                     "sides agreed. The current training carries on.")
CLOSED_RESEND_TEXT = ("Training hand-over closed for {horse}",
                      "The move of {horse}'s training to {program} from {date} was closed: that date passed before both "
                      "sides agreed. The current training carries on. Send it again with a new date if it's still "
                      "wanted.")
CLOSED_SOURCE_TEXT = ("Training hand-over closed for {horse}",   # ended as of a later date, or handed over elsewhere
                      "The move of {horse}'s training to {program} was closed: the training it would move from now has "
                      "an end date.")
CLOSED_WITHDRAWN_TEXT = ("Training hand-over withdrawn for {horse}",
                         "The move of {horse}'s training to {program} was withdrawn before both sides agreed. The "
                         "current training carries on.")
GUARDIAN_ACTS = ("A training change for a young rider you look after",
                 "Their horse's training would move to another program. You can review it and accept or decline it "
                 "for them.")
TEXTS = {"act_owner": ACT_OWNER, "act_trainer": ACT_TRAINER, "proposed": PROPOSED_TEXT, "handed_over": HANDED_OVER_TEXT,
         "declined": DECLINED_TEXT, "closed_start": CLOSED_START_TEXT, "closed_resend": CLOSED_RESEND_TEXT,
         "closed_source": CLOSED_SOURCE_TEXT, "closed_withdrawn": CLOSED_WITHDRAWN_TEXT, "guardian_acts": GUARDIAN_ACTS}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def entry(op: str, ref: str, by: Optional[str], acts: Tuple[str, ...] = ()) -> Dict[str, Any]:
    """What an operation owes, written with its effect. ``by``: whoever's request did it (never told). ``acts``: the
    sides asked to act (``owner``, ``trainer``)."""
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


async def _member(db, barn_id: str, user_id: str, roles: Any) -> bool:
    from core.barn_members import members
    return user_id in await members(db, barn_id, roles, only=[user_id])


async def _owners(db, horse: Dict[str, Any]) -> List[str]:
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS, people_behind
    ids = [horse.get(f) for f in OWNER_FIELDS]
    for field in OWNER_LIST_FIELDS:
        ids.extend(horse.get(field) or [])
    return await people_behind(db, [i for i in ids if isinstance(i, str) and i])


async def _may_agree_as_owner(db, barn_id: str, user_id: str, horse: Dict[str, Any]) -> bool:
    """May act as the horse's owner here now: acting as its owner (``_owner_agrees``) and a member of the hand-over's
    barn, home or facility (barn_members.members), since someone whose membership here ended can't make a request here."""
    from core import training_programs
    from core.barn_members import ANY_ROLE
    person = await db.users.find_one({"id": user_id}, {"_id": 0})
    return (bool(person) and bool(horse) and await _member(db, barn_id, user_id, ANY_ROLE)
            and await training_programs._owner_agrees(db, person, horse))


async def _may_send_again(db, row: Dict[str, Any], source: Optional[Dict[str, Any]], horse: Dict[str, Any]) -> bool:
    """Whoever sent it may send it again: hand-overs are on, the old training still runs, nothing else holds the
    horse's place in that program now (the request that closed it may have taken it), and they still may send, as
    ``_handover_sender`` decides but asked of this barn rather than their home barn: the owner side, or the old
    training's trainer while they hold a trainer role here."""
    from core import training_features, training_programs
    user_id = row.get("proposed_by_user_id")
    if not (user_id and source and source.get("state") == "accepted"   # every hand-over route needs both switches
            and training_features.enabled(training_features.PROGRAMS)
            and training_features.enabled(training_features.ENROLLMENT_HANDOVER)):
        return False
    taken = await db[ENROLLMENTS].find_one({"barn_id": row["barn_id"], "horse_id": row.get("horse_id"),
                                            "program_id": row.get("program_id"), "live_key": "live",
                                            "id": {"$ne": row["id"]}}, {"_id": 0, "id": 1})
    person = None if taken else await _current(db, user_id)
    if not person:
        return False
    if await _may_agree_as_owner(db, row["barn_id"], user_id, horse):
        return True
    return user_id == source.get("trainer_user_id") and await _member(db, row["barn_id"], user_id,
                                                                    training_programs.TRAINER_ROLES)


async def _audience(db, row: Dict[str, Any], horse: Dict[str, Any], owed: Dict[str, Any]) -> List[Tuple[str, str, Optional[str]]]:
    """(person, text key, link) for each reader of this entry, after the minor rules, never the person whose request
    did it. One notice per person, in the order added: a sender asked to send again, then the trainers, then owners
    (a trainer who also owns the horse reads it as its trainer)."""
    from core import hlc_notices
    from core.barn_members import ANY_ROLE
    from core.training_programs import TRAINER_ROLES
    op, ref, by = owed.get("op"), owed.get("ref"), owed.get("by")
    # A side that has agreed since the entry was written isn't asked again.
    acts = {side for side in owed.get("acts") or [] if not row.get(f"{side}_accepted_at")}
    barn_id, horse_id = row["barn_id"], row.get("horse_id")
    owner_page, staff_page = f"/owner/horses/{horse_id}", f"/horses/{horse_id}"
    readers: Dict[str, Tuple[str, Optional[str]]] = {}

    async def add_routed(user_ids: List[str], key_for, guardian_key_for=None) -> None:
        for person, as_guardian in await hlc_notices.routed(db, barn_id=barn_id, user_ids=user_ids, exclude=[by]):
            if not person or person in readers or not await _current(db, person):
                continue
            if as_guardian:
                readers[person] = guardian_key_for(person) if guardian_key_for else ("guardian", None)
            else:
                readers[person] = key_for(person)

    source = await db[ENROLLMENTS].find_one({"barn_id": barn_id, "id": row.get("handover_from_enrollment_id")}, {"_id": 0})
    old_trainer = (source or {}).get("trainer_user_id")
    plain = {SENT: "proposed", OWNER_NEEDED: "proposed", HANDED_OVER: "handed_over", DECLINED: "declined",
             CLOSED: CLOSED_KEYS.get(ref, "closed_start")}[op]
    if op == CLOSED and ref == START and await _may_send_again(db, row, source, horse):
        sender = row["proposed_by_user_id"]
        page = staff_page if sender == old_trainer else owner_page
        await add_routed([sender], lambda _p: ("closed_resend", page))
    owners_asked = op == OWNER_NEEDED or (op == SENT and "owner" in acts)
    trainers = [(row.get("trainer_user_id"), op == SENT and "trainer" in acts)]
    if op != OWNER_NEEDED:
        trainers.append((old_trainer, False))
    for uid, asked in trainers:
        if uid and await _member(db, barn_id, uid, ANY_ROLE):   # current: asked of every reader below
            asking = asked and await _member(db, barn_id, uid, TRAINER_ROLES)   # only a trainer here can accept
            await add_routed([uid], lambda _p, asking=asking: ("act_trainer" if asking else plain, staff_page))
    # Every reader, guardian copies included, must be current (asked below), so a closed or suspended owner isn't told.
    # A minor owner's standing guardians are judged on their own account, even when the minor's account is closed: a
    # guardian acts as owner for them whatever the minor's own account (leasee_grants.acts_as_owner), so the one who
    # can act on the hand-over is told, and asked where they may.
    owners = await _owners(db, horse)

    async def guardian(person: str) -> Tuple[str, Optional[str]]:
        acting = owners_asked and await _may_agree_as_owner(db, barn_id, person, horse)
        return ("guardian_acts", owner_page) if acting else ("guardian", None)

    for person, as_guardian in await hlc_notices.routed(db, barn_id=barn_id, user_ids=owners, exclude=[by]):
        if not person or person in readers or not await _current(db, person):
            continue
        if as_guardian:
            readers[person] = await guardian(person)
        else:
            acting = owners_asked and await _may_agree_as_owner(db, barn_id, person, horse)
            readers[person] = ("act_owner" if acting else plain, owner_page)
    return [(uid, key, link) for uid, (key, link) in readers.items()]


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
    # Nothing left owed: a row the sweep had tried starts untried, so a later one-off failure isn't "stuck".
    await db[ENROLLMENTS].update_one({"id": row["id"], "barn_id": row["barn_id"], "notice_outbox.0": {"$exists": False},
                                      TRIED: {"$exists": True}}, {"$unset": {TRIED: ""}})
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
        except Exception:
            logger.exception("hand-over notice sweep: a retry stamp was not written")
            counts["failed"] += 1
    return counts
