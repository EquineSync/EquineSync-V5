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
    """A task event the owner timeline shows with its text held: not a completion owners always read in full."""
    import task_engine
    if event.get("event_type") not in task_engine.OWNER_TIMELINE_EVENT_TYPES:
        return False
    if event.get("category") not in task_engine.CATEGORIES:
        return False
    return not (event.get("event_type") == "task.completed"
                and event.get("category") in task_engine.OWNER_VISIBLE_CATEGORIES)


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
    horses = list(row.get("subject_horse_ids") or []) if kind == "event" else [row.get("horse_id")]
    return {"kind": kind, "id": row["id"], "horses": [{"id": h, "name": names.get(h)} for h in horses if h],
            "at": _earliest(times), "texts": texts, "movable": kind in MOVABLE,
            "category": row.get("category") if kind == "event" else row.get("check_type") or row.get("alert_type")}


async def _candidates(db, barn_id: str, horse_id: Optional[str]) -> List[tuple]:
    """Rows that may hold legacy text. The query only narrows by time (UTC ISO strings, as the app stores them);
    _is_item decides."""
    start = release.release_from().astimezone(timezone.utc).isoformat()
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
    for kind, query in (("check", checks), ("alert", alerts), ("event", events)):
        async for row in db[_COLLECTIONS[kind]].find(query, {"_id": 0}):
            if _is_item(kind, row):
                out.append((kind, row))
    return out


async def legacy_items(db, user: Dict[str, Any], horse_id: Optional[str] = None) -> Dict[str, Any]:
    barn_id = _gate(user)
    rows = await _candidates(db, barn_id, horse_id)
    ids = {h for kind, r in rows for h in ((r.get("subject_horse_ids") or []) if kind == "event" else [r.get("horse_id")]) if h}
    names = {h["id"]: h.get("name") async for h in db.horses.find({"id": {"$in": sorted(ids)}, "barn_id": barn_id},
                                                                  {"_id": 0, "id": 1, "name": 1})} if ids else {}
    items = sorted((_item(k, r, names) for k, r in rows), key=lambda i: i["at"] or "")
    auto = release.release_from() + timedelta(days=release.AUTO_RELEASE_DAYS)
    return {"items": items[:MAX_LIST], "total": len(items), "truncated": len(items) > MAX_LIST,
            "releases_automatically_on": auto.isoformat()}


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
    await _mark(db, barn_id, kind, item_id, {"state": "released", "by": _actor(user), "at": stamp,
                                             "request_id": request_id})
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
    if prior:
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
    await audit.record_required(action="care.legacy_note.released_all", user=user, barn_id=barn_id, request=request,
                                resource_type="legacy_note", resource_id=request_id,
                                metadata={"count": expected, "horse_id": horse_id,
                                          "items": [f"{k}:{r['id']}" for k, r in rows]}, _db=db)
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
    from pymongo.errors import DuplicateKeyError
    try:
        await db[REVIEWS].insert_one({"_id": key, "barn_id": barn_id, "user_id": user.get("id"),
                                      "request_id": request_id, "at": stamp, "result": result})
    except DuplicateKeyError:
        pass
    return {**result, "replayed": False}


def _staff_note_text(kind: str, row: Dict[str, Any], texts: Dict[str, str]) -> str:
    when = _earliest(_texts_and_times(kind, row)[1]) or "an earlier date"
    lines = [f"Moved from the {str(row.get('category') or 'care').replace('_', ' ')} record of {when[:10]} "
             "(kept from the owner)."] + [f"{label.capitalize()}: {value}" for label, value in texts.items()]
    return "\n".join(lines)


async def move_to_staff_note(db, user: Dict[str, Any], kind: str, item_id: str, body: Dict[str, Any],
                             request=None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Copy a legacy note into a staff note on each horse it names, then mark the record moved: the owner side never
    reads it. The record keeps its text for staff."""
    from core import audit, care_staff_notes
    barn_id = _gate(user)
    request_id = _request_id(body)
    if kind not in MOVABLE:
        raise _bad(409, "legacy_note_move_not_offered",
                   "The horse's owner already reads this note, so it cannot be moved; it can be released.")
    if not care_staff_notes.enabled():
        raise _bad(409, "legacy_note_staff_notes_off", "Staff notes are off for this barn, so a note cannot be moved.")
    row = await _row(db, barn_id, kind, item_id)
    replay = _replay_or_conflict(row, request_id, "moved")
    if replay:
        return replay
    if not _is_item(kind, row):
        raise _bad(409, "legacy_note_nothing_to_review", "This record has no older note to review.")
    horses = _horses(kind, row)
    if not horses:
        raise _bad(409, "legacy_note_no_horse", "This record names no horse to keep a staff note on.")
    text = _staff_note_text(kind, row, _texts_and_times(kind, row)[0])
    await audit.record_required(action="care.legacy_note.moved", user=user, barn_id=barn_id, request=request,
                                resource_type=f"legacy_note.{kind}", resource_id=item_id,
                                metadata={"horse_ids": horses}, _db=db)
    note_ids = []
    for horse_id in horses:  # request ids derived from this move, so a resend replays the same notes
        written = await care_staff_notes.write(db, user=user, barn_id=barn_id, horse_id=horse_id,
                                               body={"request_id": f"legacy-move.{item_id[:40]}.{request_id[:40]}",
                                                     "text": text})
        note_ids.append(written["note"]["id"])
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    await _mark(db, barn_id, kind, item_id, {"state": "moved", "staff_note_ids": note_ids, "by": _actor(user),
                                             "at": stamp, "request_id": request_id})
    return {"state": "moved", "staff_note_ids": note_ids, "replayed": False}
