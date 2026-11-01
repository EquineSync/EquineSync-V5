"""Owner transparency T5: the barn reviews its legacy notes (founder Q4, 31 Oct 2026 18:21Z; lead, 1 Nov 2026).

A legacy note is typed text written before CARE_NOTES_RELEASE_FROM (core.care_note_release): staff wrote it while
they believed owners never saw it. Until the barn reviews it, the owner side sees that it is under review; it is
released on its own 14 days after the release instant. Barn management reviews the barn's list:

- release one note, or release every listed note at once (the count the manager confirmed is checked again here,
  and a list that changed meanwhile is refused);
- move a note to a staff note (core.care_staff_notes, staff only): the owner side never reads it, and is not told
  (founder, 1 Nov 2026 05:14Z: "If staff decides to keep a private note then do not notify owner": no marker, no
  placeholder, no notification; a move writes no event and never touches dispatch). The record keeps its text for
  staff (records are not rewritten; task events are append-only). Only a task event's note or reason can be moved:
  the direct owner already reads a daily check's and an alert's notes (FD-28), so moving those would hide nothing,
  and the move is not offered.

Kinds (lead, 1 Nov 2026): a daily check's notes and free-text payload, an alert's resolution note, and the note or
reason on a task event the owner timeline shows. Any other kind found later is listed in the PR, not added here.

Every action is audited before it is applied (audit.record_required: a refusal means nothing happened). Everything
here answers 404 unless both CARE_NOTES_RELEASE_FROM and CARE_NOTES_REVIEW_ENABLED are on for the environment, and
403 unless the person is barn management (admin, barn owner, barn manager).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException

from core import care_note_release as release

REVIEWS = "care_legacy_note_reviews"  # one receipt per release-all request, so a resend replays its answer
MAX_LIST = 500
MOVABLE = {"event"}
# A move claims its record before writing staff notes; a claim still pending this long after it was made is a move
# that did not finish (a crash), listed for barn management to resume or send back to the list (lead, 1 Nov 2026).
STALE_AFTER = timedelta(minutes=10)
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:-]{6,128}$")
_COLLECTIONS = {"check": "horse_daily_check_logs", "alert": "horse_ledger_alerts", "event": "task_events"}


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """The review lane (CARE_NOTES_REVIEW_ENABLED). Its routes still answer 404 until CARE_NOTES_RELEASE_FROM is set;
    the two go on together in each environment (lead, 1 Nov 2026)."""
    value = (os.environ if env is None else env).get(release.REVIEW_ENV, "")
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _bad(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def _gate(user: Dict[str, Any]) -> str:
    from core import barn_scope
    from core.tenancy import resolve_barn_id
    if not (release.enabled() and release.review_enabled()):
        raise HTTPException(404, "Not found")
    if not barn_scope.is_barn_management(user):
        raise _bad(403, "legacy_notes_management_only", "Only barn management reviews the barn's older notes.")
    return resolve_barn_id(user)


def _request_id(body: Dict[str, Any]) -> str:
    rid = body.get("request_id") if isinstance(body, dict) else None
    if not isinstance(rid, str) or not _REQUEST_ID.match(rid):
        raise _bad(422, "legacy_note_request_invalid", "request_id must be 6 to 128 letters, digits or . _ : -")
    return rid


def _actor(user: Dict[str, Any]) -> Dict[str, Any]:
    return {"user_id": user.get("id"), "name": user.get("full_name") or user.get("name") or user.get("email")}


def _texts_and_times(kind: str, row: Dict[str, Any]):
    if kind == "check":
        return release.check_texts(row), release.check_written_at(row)
    if kind == "alert":
        return release.alert_texts(row), release.alert_written_at(row)
    return release.event_texts(row), release.event_written_at(row)


def _on_timeline(event: Dict[str, Any]) -> bool:
    """A task event the owner timeline shows with its text held: not a completion owners always read in full, and
    not one no owner sees (no horse, or another tenant's stream)."""
    import task_engine
    if (event.get("tenant_id") or task_engine.DEFAULT_TENANT_ID) != task_engine.DEFAULT_TENANT_ID:
        return False
    if not event.get("subject_horse_ids"):
        return False
    if event.get("event_type") not in task_engine.OWNER_TIMELINE_EVENT_TYPES:
        return False
    if event.get("category") not in task_engine.CATEGORIES:
        return False
    return not (event.get("event_type") == "task.completed"
                and event.get("category") in task_engine.OWNER_VISIBLE_CATEGORIES)


def _auto_released(now: Optional[datetime] = None) -> bool:
    """Past the 14 days, the owner side reads every unreviewed note on its own: nothing is left to review."""
    start = release.release_from()
    return start is not None and (now or datetime.now(timezone.utc)) >= start + timedelta(days=release.AUTO_RELEASE_DAYS)


def _is_item(kind: str, row: Dict[str, Any]) -> bool:
    if (row.get(release.REVIEW_FIELD) or {}).get("state"):
        return False
    if kind == "event" and not _on_timeline(row):
        return False
    texts, times = _texts_and_times(kind, row)
    return bool(texts) and release.is_legacy(times)


def _earliest(times) -> Optional[str]:
    parsed = [(release._parse(t), t) for t in times if t]
    parsed = [(p, t) for p, t in parsed if p]
    return min(parsed)[1] if parsed else None


def _item(kind: str, row: Dict[str, Any], names: Dict[str, str]) -> Dict[str, Any]:
    texts, times = _texts_and_times(kind, row)
    if kind == "event":
        texts = {k.capitalize(): v for k, v in texts.items()}
    horses = list(row.get("subject_horse_ids") or []) if kind == "event" else [row.get("horse_id")]
    return {"kind": kind, "id": row["id"], "horses": [{"id": h, "name": names.get(h)} for h in horses if h],
            "at": _earliest(times), "texts": texts, "movable": kind in MOVABLE,
            "category": row.get("category") if kind == "event" else row.get("check_type") or row.get("alert_type")}


async def _candidates(db, barn_id: str, horse_id: Optional[str]) -> List[tuple]:
    """Rows that may hold legacy text. The query only narrows by time and _is_item decides exactly. Stamps are ISO
    strings; a device may send one with an offset up to +14:00, so the string bound is the instant plus 14 hours,
    floored to the second (a whole-second "Z" stamp never sorts past a fractional instant)."""
    bound = release.release_from().astimezone(timezone.utc).replace(microsecond=0) + timedelta(hours=14)
    start = bound.isoformat()
    unreviewed = {release.REVIEW_FIELD: {"$exists": False}}
    checks = {"barn_id": barn_id, **unreviewed, "$or": [{"created_at": {"$lt": start}}, {"checked_at": {"$lt": start}},
              {"queued_at": {"$lt": start}}, {"ai_care_review": {"$exists": True}}]}
    alerts = {"barn_id": barn_id, **unreviewed, "resolution_note": {"$nin": [None, ""]},
              "$or": [{"first_seen_at": {"$lt": start}}, {"closed_at": {"$lt": start}}]}
    events = {"barn_id": barn_id, **unreviewed, "$or": [{"occurred_at": {"$lt": start}}] + [
              {f"payload_snapshot.{k}": {"$lt": start}} for k in release.EVENT_TYPED_AT]}
    if horse_id:
        checks["horse_id"] = alerts["horse_id"] = horse_id
        events["subject_horse_ids"] = horse_id
    out = []
    if _auto_released():
        return out
    for kind, query in (("check", checks), ("alert", alerts), ("event", events)):
        async for row in db[_COLLECTIONS[kind]].find(query, {"_id": 0}):
            if _is_item(kind, row):
                out.append((kind, row))
    return out


def _stale(marker: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    if marker.get("state") != "moved" or not marker.get("pending"):
        return False
    started = release._parse(marker.get("at"))
    return started is None or (now or datetime.now(timezone.utc)) - started >= STALE_AFTER


async def _stale_moves(db, barn_id: str, horse_id: Optional[str]) -> List[tuple]:
    """Moves that claimed their record and never finished: hidden from the owner with no staff note yet. Listed
    whatever the date (a moved note is never released by time)."""
    out = []
    for kind in sorted(MOVABLE):
        query = {"barn_id": barn_id, f"{release.REVIEW_FIELD}.state": "moved", f"{release.REVIEW_FIELD}.pending": True}
        if horse_id:
            query["subject_horse_ids" if kind == "event" else "horse_id"] = horse_id
        async for row in db[_COLLECTIONS[kind]].find(query, {"_id": 0}):
            if _stale(row.get(release.REVIEW_FIELD) or {}):
                out.append((kind, row))
    return out


async def legacy_items(db, user: Dict[str, Any], horse_id: Optional[str] = None) -> Dict[str, Any]:
    barn_id = _gate(user)
    rows = await _candidates(db, barn_id, horse_id)
    stale = await _stale_moves(db, barn_id, horse_id)
    ids = {h for kind, r in rows + stale
           for h in ((r.get("subject_horse_ids") or []) if kind == "event" else [r.get("horse_id")]) if h}
    names = {h["id"]: h.get("name") async for h in db.horses.find({"id": {"$in": sorted(ids)}, "barn_id": barn_id},
                                                                  {"_id": 0, "id": 1, "name": 1})} if ids else {}
    items = sorted((_item(k, r, names) for k, r in rows), key=lambda i: i["at"] or "")
    stale_items = [{**_item(k, r, names), "move_started": {"by": (r[release.REVIEW_FIELD].get("by") or {}).get("name"),
                                                           "at": r[release.REVIEW_FIELD].get("at")}}
                   for k, r in stale]
    auto = release.release_from() + timedelta(days=release.AUTO_RELEASE_DAYS)
    return {"items": items[:MAX_LIST], "total": len(items), "truncated": len(items) > MAX_LIST,
            "releases_automatically_on": auto.isoformat(), "stale_moves": stale_items}


async def _row(db, barn_id: str, kind: str, item_id: str) -> Dict[str, Any]:
    if kind not in _COLLECTIONS:
        raise HTTPException(404, "Not found")
    row = await db[_COLLECTIONS[kind]].find_one({"id": item_id, "barn_id": barn_id}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Not found")
    return row


def _replay_or_conflict(row: Dict[str, Any], request_id: str, action: str) -> Optional[Dict[str, Any]]:
    marker = row.get(release.REVIEW_FIELD) or {}
    if not marker.get("state"):
        return None
    if marker.get("request_id") == request_id and marker.get("state") == action:
        return {"state": marker["state"], "replayed": True}
    raise _bad(409, "legacy_note_already_reviewed", "This note was already reviewed. Refresh the list.")


async def _mark(db, barn_id: str, kind: str, item_id: str, marker: Dict[str, Any]) -> None:
    done = await db[_COLLECTIONS[kind]].update_one(
        {"id": item_id, "barn_id": barn_id, release.REVIEW_FIELD: {"$exists": False}},
        {"$set": {release.REVIEW_FIELD: marker}})
    if done.matched_count != 1:
        raise _bad(409, "legacy_note_already_reviewed", "This note was already reviewed. Refresh the list.")


def _horses(kind: str, row: Dict[str, Any]) -> List[str]:
    return list(row.get("subject_horse_ids") or []) if kind == "event" else [h for h in [row.get("horse_id")] if h]


async def release_one(db, user: Dict[str, Any], kind: str, item_id: str, body: Dict[str, Any], request=None,
                      now: Optional[datetime] = None) -> Dict[str, Any]:
    from core import audit
    barn_id = _gate(user)
    request_id = _request_id(body)
    row = await _row(db, barn_id, kind, item_id)
    replay = _replay_or_conflict(row, request_id, "released")
    if replay:
        return replay
    if not _is_item(kind, row):
        raise _bad(409, "legacy_note_nothing_to_review", "This record has no older note to review.")
    await audit.record_required(action="care.legacy_note.released", user=user, barn_id=barn_id, request=request,
                                resource_type=f"legacy_note.{kind}", resource_id=item_id,
                                metadata={"horse_ids": _horses(kind, row)}, _db=db)
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    try:
        await _mark(db, barn_id, kind, item_id, {"state": "released", "by": _actor(user), "at": stamp,
                                                 "request_id": request_id})
    except HTTPException:  # someone reviewed it in the same moment: the audit says this one did not apply
        await audit.record(action="care.legacy_note.release_not_applied", user=user, barn_id=barn_id,
                           request=request, resource_type=f"legacy_note.{kind}", resource_id=item_id, _db=db)
        raise
    return {"state": "released", "replayed": False}


def _review_key(barn_id: str, user_id: str, request_id: str) -> str:
    raw = json.dumps(["care_legacy_note_release_all", barn_id, user_id, request_id])
    return "clnr_" + hashlib.sha256(raw.encode()).hexdigest()[:32]


async def release_all(db, user: Dict[str, Any], body: Dict[str, Any], request=None,
                      now: Optional[datetime] = None) -> Dict[str, Any]:
    """Release every note on the list (or the ids given) the manager saw. The count they confirmed is checked again
    here: a list that changed since they looked is refused, so nothing is released that they did not see counted."""
    from core import audit
    barn_id = _gate(user)
    request_id = _request_id(body)
    expected = body.get("expected_count")
    if not isinstance(expected, int) or isinstance(expected, bool) or expected < 1:
        raise _bad(422, "legacy_note_count_invalid", "expected_count must be the number of notes you confirmed.")
    key = _review_key(barn_id, user.get("id"), request_id)
    prior = await db[REVIEWS].find_one({"_id": key}, {"_id": 0})
    if prior and prior.get("result"):
        return {**prior["result"], "replayed": True}
    ids = body.get("ids")
    if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)):
        raise _bad(422, "legacy_note_ids_invalid", "ids must be a list of item ids.")
    horse_id = body.get("horse_id") if isinstance(body.get("horse_id"), str) else None
    wanted = None if ids is None else set(ids)
    rows = [(k, r) for k, r in await _candidates(db, barn_id, horse_id) if wanted is None or r["id"] in wanted]
    if len(rows) != expected:
        raise _bad(409, "legacy_note_count_changed",
                   f"The list changed: {len(rows)} notes now, not {expected}. Refresh and confirm again.")
    if len(rows) > MAX_LIST:
        raise _bad(422, "legacy_note_too_many", f"Release at most {MAX_LIST} notes at once; filter by horse first.")
    from pymongo.errors import DuplicateKeyError
    try:  # the receipt is claimed first: an identical send in the same moment replays instead of applying twice
        await db[REVIEWS].insert_one({"_id": key, "barn_id": barn_id, "user_id": user.get("id"),
                                      "request_id": request_id, "state": "pending", "result": None})
    except DuplicateKeyError:
        claimed = await db[REVIEWS].find_one({"_id": key}, {"_id": 0}) or {}
        if claimed.get("result"):
            return {**claimed["result"], "replayed": True}
        raise _bad(409, "legacy_note_release_in_progress", "This release is still being applied. Refresh shortly.")
    try:
        await audit.record_required(action="care.legacy_note.released_all", user=user, barn_id=barn_id,
                                    request=request, resource_type="legacy_note", resource_id=request_id,
                                    metadata={"count": expected, "horse_id": horse_id,
                                              "items": [f"{k}:{r['id']}" for k, r in rows]}, _db=db)
    except Exception:  # not audited, so nothing applies; the same request may be sent again
        await db[REVIEWS].delete_one({"_id": key, "state": "pending"})
        raise
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    released = changed = 0
    for kind, row in rows:
        try:
            await _mark(db, barn_id, kind, row["id"], {"state": "released", "by": _actor(user), "at": stamp,
                                                       "request_id": request_id})
            released += 1
        except HTTPException:
            changed += 1  # reviewed by someone else in the same moment: counted, never double-written
    result = {"released": released, "changed_meanwhile": changed}
    await db[REVIEWS].update_one({"_id": key}, {"$set": {"state": "done", "at": stamp, "result": result}})
    return {**result, "replayed": False}


def _move_note_request_id(item_id: str, request_id: str) -> str:
    """The staff-note request id a move writes under: derived from the record and the move, so a resend replays."""
    return f"legacy-move.{item_id[:40]}.{request_id[:40]}"


def _staff_note_text(kind: str, row: Dict[str, Any], texts: Dict[str, str]) -> str:
    when = _earliest(_texts_and_times(kind, row)[1]) or "an earlier date"
    lines = [f"Moved from the {str(row.get('category') or 'care').replace('_', ' ')} record of {when[:10]} "
             "(kept from the owner)."] + [f"{label.capitalize()}: {value}" for label, value in texts.items()]
    return "\n".join(lines)


async def move_to_staff_note(db, user: Dict[str, Any], kind: str, item_id: str, body: Dict[str, Any],
                             request=None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Copy a legacy note into a staff note on each horse it names, so the owner side never reads it, and tell the
    owner nothing (founder, 1 Nov 2026 05:14Z). The record keeps its text for staff.

    All or nothing: every horse is checked before anything is written (a horse archived or out of the barn refuses
    the move; the note can still be released). The record is then claimed with a pending "moved" marker, so a
    concurrent release or move wins or loses before any staff note exists; the notes are written and the marker
    finished. A resend of the same request finishes a pending claim and otherwise replays."""
    from core import audit, care_staff_notes
    barn_id = _gate(user)
    request_id = _request_id(body)
    if kind not in MOVABLE:
        raise _bad(409, "legacy_note_move_not_offered",
                   "The horse's owner already reads this note, so it cannot be moved; it can be released.")
    if not care_staff_notes.enabled():
        raise _bad(409, "legacy_note_staff_notes_off", "Staff notes are off for this barn, so a note cannot be moved.")
    row = await _row(db, barn_id, kind, item_id)
    marker = row.get(release.REVIEW_FIELD) or {}
    resuming = marker.get("state") == "moved" and marker.get("request_id") == request_id and marker.get("pending")
    if not resuming:
        replay = _replay_or_conflict(row, request_id, "moved")
        if replay:
            return {**replay, "staff_note_ids": marker.get("staff_note_ids") or []}
        if not _is_item(kind, row):
            raise _bad(409, "legacy_note_nothing_to_review", "This record has no older note to review.")
    horses = _horses(kind, row)
    if not horses:
        raise _bad(409, "legacy_note_no_horse", "This record names no horse to keep a staff note on.")
    for horse_id in horses:  # every horse first: never a partial move
        try:
            await care_staff_notes._horse(db, user, barn_id, horse_id)
        except HTTPException:
            raise _bad(409, "legacy_note_horse_unavailable",
                       "A horse this note names is no longer in the barn, so it cannot be moved; it can be released.")
    text = _staff_note_text(kind, row, _texts_and_times(kind, row)[0])
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    if not resuming:
        await audit.record_required(action="care.legacy_note.moved", user=user, barn_id=barn_id, request=request,
                                    resource_type=f"legacy_note.{kind}", resource_id=item_id,
                                    metadata={"horse_ids": horses}, _db=db)
        try:
            await _mark(db, barn_id, kind, item_id, {"state": "moved", "pending": True, "staff_note_ids": [],
                                                     "by": _actor(user), "at": stamp, "request_id": request_id})
        except HTTPException:
            await audit.record(action="care.legacy_note.move_not_applied", user=user, barn_id=barn_id,
                               request=request, resource_type=f"legacy_note.{kind}", resource_id=item_id, _db=db)
            raise
    collection = db[_COLLECTIONS[kind]]
    try:
        note_ids = []
        for horse_id in horses:  # request ids derived from this move, so a resend replays the same notes
            written = await care_staff_notes.write(db, user=user, barn_id=barn_id, horse_id=horse_id,
                                                   body={"request_id": _move_note_request_id(item_id, request_id),
                                                         "text": text})
            note_ids.append(written["note"]["id"])
    except Exception:  # undo the claim: the note stays under review and may be moved or released again
        await collection.update_one({"id": item_id, "barn_id": barn_id, f"{release.REVIEW_FIELD}.request_id": request_id,
                                     f"{release.REVIEW_FIELD}.pending": True}, {"$unset": {release.REVIEW_FIELD: ""}})
        raise
    await collection.update_one({"id": item_id, "barn_id": barn_id, f"{release.REVIEW_FIELD}.request_id": request_id},
                                {"$set": {f"{release.REVIEW_FIELD}.staff_note_ids": note_ids},
                                 "$unset": {f"{release.REVIEW_FIELD}.pending": ""}})
    return {"state": "moved", "staff_note_ids": note_ids, "replayed": resuming}


async def _unfinished(db, barn_id: str, kind: str, item_id: str, body: Dict[str, Any]):
    request_id = _request_id(body)
    if kind not in MOVABLE:
        raise HTTPException(404, "Not found")
    row = await _row(db, barn_id, kind, item_id)
    marker = row.get(release.REVIEW_FIELD) or {}
    if not _stale(marker):
        raise _bad(409, "legacy_note_move_not_stale",
                   "This note has no unfinished move, or its move may still be finishing. Refresh in a few minutes.")
    return request_id, row, marker


async def _notes_already_written(db, barn_id: str, kind: str, item_id: str, marker: Dict[str, Any],
                                 horses: List[str]) -> Dict[str, Dict[str, Any]]:
    """Staff notes the unfinished move wrote before it stopped, by horse (core.care_staff_notes keys them by the
    writer, the horse and the derived request id)."""
    from core import care_staff_notes
    mover = (marker.get("by") or {}).get("user_id")
    found = {}
    for horse_id in horses:
        key = care_staff_notes._key(barn_id, mover, horse_id, _move_note_request_id(item_id, marker.get("request_id")))
        note = await db[care_staff_notes.COLLECTION].find_one({"_id": key, "archived": None}, {"_id": 0})
        if note:
            found[horse_id] = note
    return found


async def resume_move(db, user: Dict[str, Any], kind: str, item_id: str, body: Dict[str, Any], request=None,
                      now: Optional[datetime] = None) -> Dict[str, Any]:
    """Finish a move that claimed its record and stopped: the staff notes it had not written yet are written (any it
    did write are kept, not duplicated) and the marker finished. Nothing reaches the owner (founder, 1 Nov 2026
    05:14Z). A horse no longer in the barn refuses: send the note back to the list instead."""
    from core import audit, care_staff_notes
    barn_id = _gate(user)
    request_id, row, marker = await _unfinished(db, barn_id, kind, item_id, body)
    if not care_staff_notes.enabled():
        raise _bad(409, "legacy_note_staff_notes_off", "Staff notes are off for this barn, so a move cannot finish.")
    horses = _horses(kind, row)
    for horse_id in horses:
        try:
            await care_staff_notes._horse(db, user, barn_id, horse_id)
        except HTTPException:
            raise _bad(409, "legacy_note_horse_unavailable",
                       "A horse this note names is no longer in the barn, so the move cannot finish; send it back "
                       "to the list instead.")
    await audit.record_required(action="care.legacy_note.move_resumed", user=user, barn_id=barn_id, request=request,
                                resource_type=f"legacy_note.{kind}", resource_id=item_id,
                                metadata={"horse_ids": horses, "move_request_id": marker.get("request_id"),
                                          "request_id": request_id}, _db=db)
    written = await _notes_already_written(db, barn_id, kind, item_id, marker, horses)
    text = _staff_note_text(kind, row, _texts_and_times(kind, row)[0])
    note_ids = []
    for horse_id in horses:
        if horse_id in written:
            note_ids.append(written[horse_id]["id"])
            continue
        made = await care_staff_notes.write(db, user=user, barn_id=barn_id, horse_id=horse_id,
                                            body={"request_id": _move_note_request_id(item_id, marker["request_id"]),
                                                  "text": text})
        note_ids.append(made["note"]["id"])
    done = await db[_COLLECTIONS[kind]].update_one(
        {"id": item_id, "barn_id": barn_id, f"{release.REVIEW_FIELD}.request_id": marker.get("request_id"),
         f"{release.REVIEW_FIELD}.pending": True},
        {"$set": {f"{release.REVIEW_FIELD}.staff_note_ids": note_ids,
                  f"{release.REVIEW_FIELD}.resumed": {"by": _actor(user), "request_id": request_id,
                                                      "at": (now or datetime.now(timezone.utc)).isoformat()}},
         "$unset": {f"{release.REVIEW_FIELD}.pending": ""}})
    if done.matched_count != 1:
        raise _bad(409, "legacy_note_already_reviewed", "This note changed meanwhile. Refresh the list.")
    return {"state": "moved", "staff_note_ids": note_ids}


async def release_claim(db, user: Dict[str, Any], kind: str, item_id: str, body: Dict[str, Any], request=None,
                        now: Optional[datetime] = None) -> Dict[str, Any]:
    """Send an unfinished move back to the list: the claim is dropped (the note is under review again for the owner
    side) and any staff note the move had written is archived, so staff are not left a copy of a note that was not
    kept from the owner. Nothing reaches the owner."""
    from core import audit, care_staff_notes
    barn_id = _gate(user)
    request_id, row, marker = await _unfinished(db, barn_id, kind, item_id, body)
    horses = _horses(kind, row)
    await audit.record_required(action="care.legacy_note.move_claim_released", user=user, barn_id=barn_id,
                                request=request, resource_type=f"legacy_note.{kind}", resource_id=item_id,
                                metadata={"horse_ids": horses, "move_request_id": marker.get("request_id"),
                                          "request_id": request_id}, _db=db)
    done = await db[_COLLECTIONS[kind]].update_one(
        {"id": item_id, "barn_id": barn_id, f"{release.REVIEW_FIELD}.request_id": marker.get("request_id"),
         f"{release.REVIEW_FIELD}.pending": True},
        {"$unset": {release.REVIEW_FIELD: ""}})
    if done.matched_count != 1:
        raise _bad(409, "legacy_note_already_reviewed", "This note changed meanwhile. Refresh the list.")
    archived = 0
    for horse_id, note in (await _notes_already_written(db, barn_id, kind, item_id, marker, horses)).items():
        try:
            await care_staff_notes.archive(db, user=user, barn_id=barn_id, horse_id=horse_id, note_id=note["id"],
                                           body={"version": note.get("version"),
                                                 "reason": "The move did not finish; the note went back to review."},
                                           now=now)
            archived += 1
        except HTTPException:
            pass  # a horse now out of the barn, or a note changed meanwhile: left for staff, never shown to an owner
    return {"state": "under_review", "staff_notes_archived": archived}
