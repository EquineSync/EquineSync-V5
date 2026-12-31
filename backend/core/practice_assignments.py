"""Rider practice checklists, self-reports and trainer responses (FF-16-R002/R005/R006/R007/R010).

Behind ``TRAINING_FEATURES=practice``.

* **Checklist (R002).** A trainer keeps an ongoing list of work-on items for a
  rider: added, edited, reordered or archived as needed, each spanning as
  many lessons as it takes. Editing an item creates a new version; earlier
  versions stay readable. Authors: barn management, or a trainer who is the
  rider's trainer or teaches the rider's lessons.
* **Self-report (R005).** The rider, or whoever may act for them under the
  existing lesson-workspace rule (``own_lessons.visible_riders``: the rider's
  own login, a verified guardian with lesson-participation consent, or an
  adult rider's own account), reports practice against one item version with
  the actual date. For a minor, only their guardian does: a minor's own login
  is refused, and trainer text to a minor honours the guardian's contact
  restrictions. A report is labelled self-reported: it is a progress or
  intention report, never professional attainment or lesson completion.
  A separate practice_media gate admits one privately consented file.
* **Trainer response (R006).** The trainer responds to a report and chooses,
  each time, whether the family sees the response. The rider's timeline keeps
  assigned items, self-reports, trainer responses and lessons the trainer
  actually recorded as completed visibly distinct. Formal assessment (R008)
  is not part of it.
* **Current version (R010).** A report names the item version it was made
  against, so a later edit shows as changed since that report. Staff edits
  need the version they last read.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

ITEMS = "practice_items"
REPORTS = "practice_reports"
MANAGEMENT_ROLES = frozenset({"admin", "barn_manager"})
TEXT_LIMIT = 1000
AI_NOTE = "AI assisted. Trainer confirmed."  # FF-16-R003, founder C88


def _te():
    from core import training_events as te
    return te


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _rider(db, user, rider_id: Any, *, missing: str = "Rider not found") -> Dict[str, Any]:
    """A staff path's rider row. A rider whose student is withheld from this person reads as missing, with the words of
    the record the path was asked for (an item or report keeps its own not-found answer)."""
    from core import student_reach
    from core.tenancy import barn_filter
    rider = await db.riders.find_one(barn_filter(user, {"id": _te()._id(rider_id, "rider_id")}), {"_id": 0})
    return await student_reach.refuse_rider(db, user, rider, missing=missing, unread=student_reach.RIDER_UNREAD)


async def _require_author(db, user, rider: Dict[str, Any]) -> None:
    """Management, or a trainer who is this rider's trainer or teaches their lessons."""
    from core.permissions import require_permission
    from core.tenancy import barn_filter
    require_permission(user, "training:write")
    role = (user.get("role") or "").strip().lower()
    if role in MANAGEMENT_ROLES:
        return
    if role == "trainer" and await keeps_list(db, barn_filter(user)["barn_id"], user.get("id"), rider):
        return
    raise HTTPException(403, "Only barn management or this rider's trainer keep their practice list.")


def _taught_by(trainer_id: str) -> Dict[str, Any]:
    """A lesson that stands, taught by this trainer: the covering trainer if any, else the lesson's own."""
    return {"deleted_at": {"$exists": False}, "cancelled": {"$ne": True}, "status": {"$ne": "cancelled"}, "$or": [
        {"substitute_trainer_id": trainer_id},
        {"substitute_trainer_id": {"$in": [None, ""]}, "$or": [{"trainer_id": trainer_id}, {"trainer_user_id": trainer_id}]}]}


async def keeps_list(db, barn_id: str, trainer_id: Optional[str], rider: Dict[str, Any]) -> bool:
    """Whether a trainer keeps (and so reads) this rider's practice list: the rider's trainer, or the trainer who
    teaches one of the rider's lessons. Barn management keeps every list (``_require_author``)."""
    if not trainer_id:
        return False
    if rider.get("trainer_id") == trainer_id:
        return True
    return bool(await db.lessons.find_one({**_taught_by(trainer_id), "rider_id": rider["id"], "barn_id": barn_id},
                                          {"_id": 0, "id": 1}))


async def kept_rider_ids(db, barn_id: str, trainer_id: str, limit: int = 200) -> List[str]:
    """The riders whose practice lists this trainer keeps (``keeps_list``), at most ``limit``."""
    own = await db.riders.find({"barn_id": barn_id, "trainer_id": trainer_id}, {"_id": 0, "id": 1}).to_list(limit)
    taught = await db.lessons.distinct("rider_id", {**_taught_by(trainer_id), "barn_id": barn_id})
    return sorted({r["id"] for r in own} | {r for r in taught if isinstance(r, str) and r})[:limit]


async def _is_minor(db, user, rider: Dict[str, Any]) -> bool:
    """Treated as a minor unless every recorded fact says adult (Identity's rule, rider_access, 27 Oct 2026).

    The rider record counts as well as the student profile: a typed age under 18 left on the
    record keeps a rider who has since come of age a minor here until the barn corrects it or
    records a date of birth, which outranks a typed age. This fails closed.
    """
    from core import rider_access
    return not await rider_access.adult_on_every_record(db, rider)


async def _family_rider(db, user, rider_id: Any) -> Dict[str, Any]:
    """The rider, if this person may act for them under the lesson-workspace rule; otherwise 404.

    A minor's own login is refused: their guardian keeps their practice, so no trainer
    text reaches a minor outside the guardian's view (FD-2026-09-09-16, FF-16-R007).
    """
    from core.own_lessons import visible_riders
    wanted = _te()._id(rider_id, "rider_id")
    rider = next((r for r in await visible_riders(db, user) if r.get("id") == wanted), None)
    if not rider:
        raise HTTPException(404, "Rider not found")
    if await minor_without_guardian(db, user, rider):
        raise HTTPException(403, "A guardian keeps the practice list and reports for a rider who is a minor, or whose rider record "
                                 "and student profile do not both record them as an adult. Ask the barn to check the rider's "
                                 "student profile and the age on their rider record.")
    return rider


async def minor_without_guardian(db, user, rider: Dict[str, Any]) -> bool:
    """True when the rider is a minor and the reader reaches them other than as their guardian.

    A current, verified guardian is never refused, even when they are also the payer.
    Otherwise it is the minor's own login (their own profile), or an account link, which
    only ever belongs to an adult payer (core/rider_account_authority.set_account) and
    never reaches a minor, even when the rider record's own label wrongly says adult. The
    rider is an adult only when every recorded fact says so (_is_minor): the record's label,
    date of birth or typed age, and any linked student profile (rider_access). A fact the rule
    needs that is missing, or one that contradicts another, counts as a minor's, so this fails closed.
    """
    from core.tenancy import barn_filter
    if not await _is_minor(db, user, rider):
        return False
    if await verified_guardian(db, user, rider):
        return False
    if user.get("id") and rider.get("account_user_id") == user.get("id"):
        return True
    own = {str(user["student_profile_id"])} if user.get("student_profile_id") else set()
    own |= {str(sp["id"]) for sp in await db.student_profiles.find(
        barn_filter(user, {"linked_user_id": user.get("id")}), {"_id": 0, "id": 1}).to_list(50)}
    return str(rider.get("student_profile_id") or "") in own


async def verified_guardian(db, user, rider: Dict[str, Any]) -> bool:
    """The reader's guardian link to this rider passes the lesson workspace's own rule (own_lessons.visible_riders): an
    adult rider's guardian goes on until the rider has taken over the billing (core.rider_billing)."""
    from core import rider_billing
    from core.minor_safety import (AUTHORITY_SCOPE_LESSON_PARTICIPATION, WORKFLOW_LESSON_READY, _link_failure_reason,
                                   load_verified_guardian_linked_students)
    from core.tenancy import resolve_barn_id
    sid, barn = rider.get("student_profile_id"), resolve_barn_id(user)
    if not sid or not user.get("id"):
        return False
    now = datetime.now(timezone.utc)
    for pair in await load_verified_guardian_linked_students(db, barn_id=barn, guardian_user_id=user["id"]):
        student, link = pair["student"], pair["guardian_link"]
        if (student.get("id") == sid and not student.get("deleted_at")
                and student.get("status") not in {"deleted", "inactive", "archived"}
                and link.get("consent_status") == "granted"
                and not _link_failure_reason(link, student=student, barn_id=barn, workflow=WORKFLOW_LESSON_READY,
                                             required_scope=AUTHORITY_SCOPE_LESSON_PARTICIPATION, as_of=now)
                and await rider_billing.guardian_keeps(db, barn, student, user["id"])):
            return True
    return False


async def _guard_contact_block(db, user, rider: Dict[str, Any]) -> None:
    """FF-28-R008 (dormant, COMMS_FEATURES=contact_blocks): trainer text that would reach someone who has blocked its
    author gets the neutral refusal, and nothing is written. The readers are found as the family's own read finds
    them (own_lessons.visible_riders), widely: the account that holds the rider record, the rider's own login, the
    user the rider's student profile (in this barn) is linked to, or, when it is linked to nobody, anyone whose user
    row names it, and every guardian with an active link to it."""
    from core import contact_blocks
    if not contact_blocks.enabled():
        return
    people = {rider.get("account_user_id"), rider.get("user_id")}
    sid = rider.get("student_profile_id")
    if sid:
        student = await db.student_profiles.find_one({"id": sid, "barn_id": rider["barn_id"]},
                                                     {"_id": 0, "linked_user_id": 1})
        people.add((student or {}).get("linked_user_id"))
        if student is not None and student.get("linked_user_id") is None:   # a user row naming it reads it only then
            people.update(u.get("id") for u in await db.users.find({"student_profile_id": sid},
                                                                   {"_id": 0, "id": 1}).to_list(50))
        if student is not None:                       # guardians read through a profile in the rider's barn only
            people.update(link.get("guardian_user_id") for link in await db.guardian_links.find(
                {"student_profile_id": sid, "status": "active"}, {"_id": 0, "guardian_user_id": 1}).to_list(50))
    await contact_blocks.refuse_if_blocked(db, barn_id=rider["barn_id"], sender_id=user.get("id"),
                                           recipient_ids=[p for p in people if p])


async def _guard_minor_contact(db, user, rider: Dict[str, Any]) -> None:
    """Trainer text reaching a minor honours the guardian's contact restrictions."""
    from core import minor_contact_restrictions as mcr
    sid = rider.get("student_profile_id")
    if not sid or not await _is_minor(db, user, rider):
        return
    student = await db.student_profiles.find_one({"id": sid, "barn_id": rider["barn_id"]}, {"_id": 0, "linked_user_id": 1}) or {}
    await mcr.enforce_for_sender(db, actor_user=user, resolved=[{"student_profile_id": sid, "user_id": student.get("linked_user_id") or ""}])


def _item_view(row: Dict[str, Any], *, staff: bool) -> Dict[str, Any]:
    view = {k: row.get(k) for k in ("id", "rider_id", "version", "text_version", "text", "order", "status", "updated_at")}
    if row.get("ai_drafted"):
        view.update(ai_drafted=True, ai_note=AI_NOTE)
    if staff:
        if row.get("ai_sources"):
            view["ai_sources"] = row["ai_sources"]  # what the draft cited, kept for tracing; not sent to families
        view.update({"trainer_user_id": row.get("trainer_user_id"),
                     "earlier_versions": [{"text_version": h["text_version"], "text": h["text"], "replaced_at": h["replaced_at"]}
                                          for h in row.get("versions") or []]})
    return view


def _report_view(row: Dict[str, Any], items: Dict[str, Dict[str, Any]], *, staff: bool) -> Dict[str, Any]:
    item = items.get(row["item_id"]) or {}
    response = row.get("response")
    shown = response if staff or (response and response.get("shared") is True) else None
    changed = bool(item) and item.get("text_version") != row["item_version"]
    view = {"id": row["id"], "item_id": row["item_id"], "item_version": row["item_version"],
            "item_changed_since": changed,
            "practiced_on": row["practiced_on"], "note": row.get("note"), "kind": "self_report",
            "label": "Self-reported practice. Not a lesson or an assessment.", "reported_at": row["reported_at"],
            "response": {k: shown.get(k) for k in ("text", "shared", "responded_at")} if shown else None}
    # The words the report was made against, where the item was reworded since or is not active.
    # A reworded item is listed with its new words, and the family's list shows no text for an
    # archived one. (The trainer's page still lists an archived item's text, so there the row
    # repeats it.) A report's photo stays open after such a change, so its reader needs the words
    # it belongs to. Sent only on a report this reader is already given.
    reported = row.get("item_text_at_report")
    if reported and (changed or item.get("status") != "active"):
        view["item_text_at_report"] = reported
    if staff:
        view["reported_by_user_id"] = row.get("reported_by_user_id")
    return view


# ---------------------------------------------------------------- staff: the checklist

async def add_item(db, user, rider_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    rider = await _rider(db, user, rider_id)
    await _require_author(db, user, rider)
    await _guard_minor_contact(db, user, rider)
    request_id = te.request_id_of(body.get("request_id"))
    text = te._text(body.get("text"), "text", TEXT_LIMIT, required=True)
    body_hash = te._digest(["add_item", rider["id"], body])
    await db[ITEMS].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, name="practice_items_create_once")
    prior = await db[ITEMS].find_one({"barn_id": rider["barn_id"], "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "This request id was already used for a different item.")
        return _item_view(prior, staff=True)
    await _guard_contact_block(db, user, rider)        # after the replay: an item stored before a block replays
    # A trainer-confirmed AI draft (FF-16-R003): the server checks the draft; a client never sets the mark itself.
    drafted: Dict[str, Any] = {}
    if body.get("ai_draft") is not None:
        from core import ai_practice_checklist
        drafted = await ai_practice_checklist.draft_reference(db, user, rider["id"], body["ai_draft"])
    last = await db[ITEMS].find({"barn_id": rider["barn_id"], "rider_id": rider["id"]}, {"_id": 0, "order": 1}
                                ).sort("order", -1).limit(1).to_list(1)
    now = _now()
    row = {"id": te._new("pri"), "barn_id": rider["barn_id"], "rider_id": rider["id"], "version": 1, "text_version": 1, "text": text,
           "order": min(last[0]["order"] + 1, 10000) if last else 1, "status": "active", "versions": [],
           "trainer_user_id": user.get("id"), "created_at": now, "updated_at": now,
           "create_request_id": request_id, "create_body_hash": body_hash, "request_log": [], **drafted}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[ITEMS].insert_one(dict(row))
    except DuplicateKeyError:
        winner = await db[ITEMS].find_one({"barn_id": rider["barn_id"], "create_request_id": request_id}, {"_id": 0})
        if not winner or winner.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "This request id was already used for a different item.") from None
        return _item_view(winner, staff=True)
    return _item_view(row, staff=True)


async def _item(db, user, item_id: str) -> Dict[str, Any]:
    from core.tenancy import barn_filter
    row = await db[ITEMS].find_one(barn_filter(user, {"id": _te()._id(item_id, "item_id")}), {"_id": 0})
    if not row:
        raise HTTPException(404, "Item not found")
    return row


async def change_item(db, user, item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Edit the text (a new version), move it, or archive or restore it."""
    te = _te()
    row = await _item(db, user, item_id)
    rider = await _rider(db, user, row["rider_id"], missing="Item not found")
    await _require_author(db, user, rider)
    request_id = te.request_id_of(body.get("request_id"))
    version = te._version(body)
    body_hash = te._digest(["change_item", body])
    if te._logged(row, request_id, body_hash):
        return _item_view(row, staff=True)
    if version != row["version"]:
        raise te._changed("item_changed", "This item changed. Review it again.", _item_view(row, staff=True))
    sets: Dict[str, Any] = {}
    push: Dict[str, Any] = {}
    if "text" in body:
        text = te._text(body.get("text"), "text", TEXT_LIMIT, required=True)
        if text != row["text"]:
            sets["text"] = text
            push["versions"] = {"text_version": row["text_version"], "text": row["text"], "replaced_at": _now()}
    if "order" in body:
        order = body.get("order")
        if type(order) is not int or not 1 <= order <= 10000:
            raise HTTPException(422, "order must be a whole number from 1 to 10000.")
        sets["order"] = order
    if "status" in body:
        if body.get("status") not in ("active", "archived"):
            raise HTTPException(422, "status must be active or archived.")
        sets["status"] = body["status"]
    if not sets or all(row.get(k) == v for k, v in sets.items()):
        raise te._changed("no_change", "Nothing to change.")
    update: Dict[str, Any] = {"$set": {**sets, "updated_at": _now(), "updated_by_user_id": user.get("id")},
                              "$push": {**push, **te._push_log(te._log_entry(request_id, "change_item", user, body_hash))}}
    # Every change moves ``version`` (so a stale screen is refused); only a text edit is a new
    # ``text_version``, which is what a report is compared against.
    update["$inc"] = {"version": 1, **({"text_version": 1} if "text" in sets else {})}
    if "text" in sets:
        await _guard_minor_contact(db, user, rider)
    if sets.get("status", row.get("status")) == "active" and ("text" in sets or row.get("status") != "active"):
        # new words on a listed item, or an archived item put back (an archived item is off the family's list)
        await _guard_contact_block(db, user, rider)
    result = await db[ITEMS].update_one({"id": row["id"], "barn_id": row["barn_id"], "version": row["version"]}, update)
    if result.modified_count != 1:
        raise te._changed("item_changed", "This item changed. Review it again.")
    return _item_view(await _item(db, user, item_id), staff=True)


async def reorder(db, user, rider_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The list's order in one request: the item ids on the list, first to last, numbered from 1. Sending the same list
    again changes nothing, and any two items left on one number by an older move get their own. It doesn't move an
    item's ``version``: the order isn't what a stale edit is checked against, so a reorder never refuses someone's edit."""
    te = _te()
    rider = await _rider(db, user, rider_id)
    await _require_author(db, user, rider)
    wanted = body.get("item_ids")
    if not isinstance(wanted, list) or not all(isinstance(i, str) for i in wanted) or len(set(wanted)) != len(wanted):
        raise HTTPException(422, "item_ids must list each item on the list once.")
    rows = await db[ITEMS].find({"barn_id": rider["barn_id"], "rider_id": rider["id"], "status": "active"}, {"_id": 0, "id": 1, "order": 1}).to_list(1000)
    if {r["id"] for r in rows} != set(wanted):
        raise te._changed("item_changed", "This list changed. Review it again.")
    now = {r["id"]: r.get("order") for r in rows}
    for order, item_id in enumerate(wanted, start=1):
        if now[item_id] != order:
            await db[ITEMS].update_one({"id": item_id, "barn_id": rider["barn_id"], "rider_id": rider["id"]},
                                       {"$set": {"order": order, "updated_at": _now(), "updated_by_user_id": user.get("id")}})
    return await _timeline(db, rider, staff=True)


# ---------------------------------------------------------------- family: self-reports

async def report(db, user, item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    try:
        return await _report(db, user, item_id, body)
    except HTTPException as error:
        # After a refusal the form starts a new attempt, so this request's own unbound
        # upload has no further use. No reply or a 5xx keeps it for the retry.
        if 400 <= error.status_code < 500 and body.get("evidence") is not None:
            from core import practice_media
            await practice_media.release_unbound(db, user, item_id, body.get("request_id"), body["evidence"])
        raise


async def _report(db, user, item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    row = await _item(db, user, item_id)
    await _family_rider(db, user, row["rider_id"])
    request_id = te.request_id_of(body.get("request_id"))
    body_hash = te._digest(["report", row["id"], body])
    await db[REPORTS].create_index([("barn_id", 1), ("request_id", 1)], unique=True, name="practice_reports_once")

    async def replay():
        prior = await db[REPORTS].find_one({"barn_id": row["barn_id"], "request_id": request_id}, {"_id": 0})
        if prior and (prior.get("body_hash") != body_hash or prior.get("reported_by_user_id") != user.get("id")):
            raise te._changed("request_id_reused", "This request id was already used for a different report.")
        if prior and evidence is not None:
            await practice_media.report_consent(db, user, prior["id"])
        return _report_view(prior, {row["id"]: row}, staff=False) if prior else None

    evidence = body.get("evidence")
    private_ref = {}
    if evidence is not None:
        from core import practice_media
        private_ref["private_consent_id"] = await practice_media.for_report(db, user, row, evidence, request_id)
    stored = await replay()
    if stored:
        return stored
    if row["status"] != "active":
        raise te._changed("item_archived", "This item is no longer on the practice list.")
    if type(body.get("item_version")) is not int or body.get("item_version") != row["text_version"]:
        raise te._changed("item_changed", "This item changed since you opened it. Read it again.", _item_view(row, staff=False))
    try:
        practiced_on = date.fromisoformat(body.get("practiced_on")) if isinstance(body.get("practiced_on"), str) else None
    except ValueError:
        practiced_on = None
    if practiced_on is None:
        raise HTTPException(422, "Give the date you practised.")
    if practiced_on.isoformat() > await _barn_today(db, row["barn_id"]):
        raise HTTPException(422, "The date you practised can't be in the future.")
    if practiced_on.isoformat() < await _barn_day(db, row["barn_id"], row.get("created_at")):
        raise HTTPException(422, "The date you practised can't be before this item was added.")
    note = te._text(body.get("note"), "note", TEXT_LIMIT)
    doc = {"id": te._new("prr"), "barn_id": row["barn_id"], "rider_id": row["rider_id"], "item_id": row["id"],
           "item_version": row["text_version"], "item_text_at_report": row["text"], "practiced_on": practiced_on.isoformat(),
           "note": note, "reported_by_user_id": user.get("id"), "reported_at": _now(), "response": None,
           "request_id": request_id, "body_hash": body_hash, **private_ref}
    from pymongo.errors import DuplicateKeyError
    if evidence is not None:
        await practice_media.bind_report(db, user, row, private_ref["private_consent_id"], request_id, body_hash)
    try:
        await db[REPORTS].insert_one(dict(doc))
    except DuplicateKeyError:  # a concurrent identical retry won: return it
        stored = await replay()
        if stored:
            return stored
        raise te._changed("request_id_reused", "This request id was already used for a different report.") from None
    return _report_view(doc, {row["id"]: row}, staff=False)


async def _barn_today(db, barn_id: str) -> str:
    from core import barn_clock
    return datetime.now(timezone.utc).astimezone(await barn_clock.barn_zone(db, barn_id)).date().isoformat()


async def _barn_day(db, barn_id: str, stamp: Any) -> str:
    """The barn-local date of a stored UTC timestamp, so it compares with a barn-local practice date."""
    from core import barn_clock
    try:
        moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return ""
    moment = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(await barn_clock.barn_zone(db, barn_id)).date().isoformat()


# ---------------------------------------------------------------- staff: responses

async def respond(db, user, report_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    from core.tenancy import barn_filter
    te = _te()
    row = await db[REPORTS].find_one(barn_filter(user, {"id": te._id(report_id, "report_id")}), {"_id": 0})
    if not row:
        raise HTTPException(404, "Report not found")
    await _require_author(db, user, await _rider(db, user, row["rider_id"], missing="Report not found"))
    text = te._text(body.get("text"), "text", TEXT_LIMIT, required=True)
    shared = body.get("shared")
    if type(shared) is not bool:
        raise HTTPException(422, "shared must be true or false: say whether the family sees this response.")
    rider = await _rider(db, user, row["rider_id"], missing="Report not found")
    if shared:
        await _guard_minor_contact(db, user, rider)
    response = {"text": text, "shared": shared, "by_user_id": user.get("id"), "responded_at": _now()}
    if row.get("response"):
        same = {k: row["response"].get(k) for k in ("text", "shared")} == {"text": text, "shared": shared}
        if same and row["response"].get("by_user_id") == user.get("id"):
            return await _respond_view(db, user, row)  # an exact retry
        if body.get("replaces_responded_at") != row["response"].get("responded_at"):
            raise te._changed("response_changed", "This report already has a response. Review it before replacing it.")
    if shared:
        await _guard_contact_block(db, user, rider)    # after the exact retry, which replays
    match = {"id": row["id"], "barn_id": row["barn_id"], "response": row.get("response")}
    update: Dict[str, Any] = {"$set": {"response": response}}
    if row.get("response"):  # a replaced response stays in the history
        update["$push"] = {"response_history": row["response"]}
    result = await db[REPORTS].update_one(match, update)
    if result.modified_count != 1:
        raise te._changed("response_changed", "This report changed. Review it again.")
    return await _respond_view(db, user, await db[REPORTS].find_one({"id": row["id"], "barn_id": row["barn_id"]}, {"_id": 0}))


async def _respond_view(db, user, row):
    items = {i["id"]: i for i in await db[ITEMS].find({"barn_id": row["barn_id"], "id": row["item_id"]}, {"_id": 0}).to_list(1)}
    return _report_view(row, items, staff=True)


# ---------------------------------------------------------------- reads

async def _timeline(db, rider: Dict[str, Any], *, staff: bool) -> Dict[str, Any]:
    from core import barn_clock
    from core.own_lessons import with_offset
    every = await db[ITEMS].find({"barn_id": rider["barn_id"], "rider_id": rider["id"]}, {"_id": 0}
                                 ).sort([("order", 1), ("id", 1)]).to_list(1000)
    by_id = {i["id"]: i for i in every}  # reports compare against the item's current version, archived or not
    items = every if staff else [i for i in every if i["status"] == "active"]
    reports = await db[REPORTS].find({"barn_id": rider["barn_id"], "rider_id": rider["id"]}, {"_id": 0}
                                     ).sort([("practiced_on", -1), ("id", 1)]).to_list(500)
    lessons = await db.lessons.find({"barn_id": rider["barn_id"], "completed": True, "deleted_at": {"$exists": False},
                                     "$or": [{"rider_id": rider["id"]}, {"substitute_rider_id": rider["id"]}]}, {"_id": 0}
                                    ).sort([("start_time", -1), ("id", 1)]).to_list(100)
    # Only lessons this rider actually rode: a substitute rider takes the rider's place.
    lessons = [l for l in lessons if (l.get("substitute_rider_id") or l.get("rider_id")) == rider["id"]]
    zone = await barn_clock.barn_zone(db, rider["barn_id"])  # a start with no offset is the barn's wall clock
    from core import training_features
    media = {"private_media_enabled": True} if training_features.enabled(training_features.PRACTICE_MEDIA) else {}
    return {**media, "rider_id": rider["id"], "barn_timezone": getattr(zone, "key", None),
            "items": [_item_view(i, staff=staff) for i in items],
            "self_reports": [_report_view(r, by_id, staff=staff) for r in reports],
            # Observed evidence: lessons the trainer recorded as completed, kept apart from self-reports.
            "observed_lessons": [{"id": l.get("id"), "start_time": with_offset(l.get("start_time"), zone),
                                  "trainer_name": l.get("substitute_trainer_name") or l.get("trainer_name"),
                                  "kind": "lesson_completed_by_trainer"} for l in lessons],
            "formal_assessment": None,
            "note": "Self-reports come from the rider or their guardian. Completed lessons are the trainer's record. There is no score here."}


async def staff_view(db, user, rider_id: str) -> Dict[str, Any]:
    rider = await _rider(db, user, rider_id)
    await _require_author(db, user, rider)
    return await _timeline(db, rider, staff=True)


async def family_view(db, user, rider_id: str) -> Dict[str, Any]:
    rider = await _family_rider(db, user, rider_id)
    return await _timeline(db, rider, staff=False)
