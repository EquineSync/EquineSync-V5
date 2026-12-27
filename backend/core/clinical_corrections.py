"""core/clinical_corrections.py: the barn's corrections of the clinical records it entered (FF-06-R008-A).

Behind ``HLC_FEATURES=clinical_corrections``.

Founder 14c (2026-11-09T01:54:27Z): "showing a corrected current entry while preserving the original and every
amendment". A factual or data-entry mistake gets "a linked corrected version, retaining the previous values, reason,
evidence, author, reviewer, and dates". Entered in error, duplicated or wrong horse: "Mark it accordingly and link any
replacement. Preserve its history." Answer 19 (2026-11-09T12:08:37Z): the care manager is "the barn owner/ manager or
trainer".

The lead's rulings (22 Nov 2026):
- Q1: correct in place, with every earlier version kept on the row (the medication-log shape,
  ``core/dose_corrections.py``), so every reader shows the current entry.
- Q2: "typed wrong" is fixed by the recorder or a care manager. "The vet's finding is wrong" is a request to its source
  only (R008-B), never a barn edit. A vet record's correction needs an evidence reference to the original document: an
  upload, or the document already on file. An injury's doesn't.
- Q3: a move, a sale or a share carries the label and each earlier version's kind, values and date. Never the typed
  reason, and never any person.
- Conditions: a row marked as on the wrong horse reaches only barn staff with care access. The AI week reads current
  values only. Provider reads show current values and the label, never the history's people or reasons. With the
  switch off, nothing here writes.

The readers' rules below apply whatever the switch says, so a row corrected while it was on keeps its history private
after it is turned off.
"""
from __future__ import annotations

import re
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Set

from fastapi import HTTPException

from core import barn_scope, hlc_features
from core.helpers import new_id
from core.retained_archive import not_archived

FEATURE = hlc_features.CLINICAL_CORRECTIONS
CORRECTED = "corrected"
ENTERED_IN_ERROR = "entered_in_error"
DUPLICATE = "duplicate"
WRONG_HORSE = "wrong_horse"
MARKED = (ENTERED_IN_ERROR, DUPLICATE, WRONG_HORSE)
NOT_MARKED = {"correction_state": {"$nin": list(MARKED)}}
NOT_ON_THE_WRONG_HORSE = {"correction_state": {"$ne": WRONG_HORSE}}
# A copy a move or sale carried to another barn, of an entry later found there to be on the wrong horse: another horse's
# record where it is, so everyone there reads it as removed, staff included (the lead, 2026-11-23T07:26:07Z).
REMOVED_COPY = "removed_copy"
# A row's version moved on, as version() reads it: anything but a positive whole number is version 0, so a null or
# missing one moves on to 1. A pipeline update's expression, since $inc can't add to a null.
_STORED_VERSION = "$correction_version"
_NEXT_VERSION = {"$add": [{"$cond": [{"$and": [{"$in": [{"$type": _STORED_VERSION}, ["int", "long"]]},
                                               {"$gt": [_STORED_VERSION, 0]}]}, _STORED_VERSION, 0]}, 1]}
# What a correction may change on each store: the fields the barn entered (routes/care.py VetRecordIn, InjuryIn). Never
# the horse: a row on the wrong horse is marked, and its replacement is recorded on the right one.
FIELDS = {
    "vet_records": ("type", "title", "date", "vet_name", "notes", "document_url", "cost"),
    "injuries": ("title", "description", "status", "severity", "start_date", "rehab_plan"),
}
# G-071, 3b (Care and Safety lead, 24 Dec 2026): on a vet visit for several horses, a request's horse's people apply a
# change to what every horse's record reads alike. Any other field is held from the owner side as the whole visit's
# (core/shared_visit_records.py), so changing it, or marking the visit, rewrites every horse's record.
SHARED_FACTS = {"vet_records": ("type", "date", "vet_name")}
# How much of a row someone may apply (can_apply): every field and a marking, or only SHARED_FACTS.
ALL, SHARED = "all", "shared"
# The feature modules whose generic PATCH becomes a correction with the switch on (lead ruling L4).
MODULES = frozenset({"injury-tracking", "health-documents"})
REASON_LIMIT = 500
EVIDENCE_LIMIT = 2048

NOT_YOURS = "Only the person who recorded this, or the barn's owner, manager or the horse's trainer, can correct it."
REASON_REQUIRED = "Say why this entry is being corrected."
REASON_TOO_LONG = f"Keep the reason to {REASON_LIMIT} characters."
EVIDENCE_REQUIRED = ("Add the original document: upload it, or use the one already on file. A vet record's "
                     "correction is checked against it.")
EVIDENCE_LINK = "That document link can't be used. Upload the document, or use the one already on file."
NOTHING_CHANGED = "Nothing has changed."
CHANGED = "This entry changed since you opened it. Reload it and try again."
MARKED_ALREADY = "This entry is marked as {label}, so it can't be corrected or marked again."
NOT_A_MARK = "Mark it as entered in error, a duplicate, or recorded on the wrong horse."
NOT_A_REPLACEMENT = "Choose the entry that replaces this one: another entry recorded at this barn and still in use."
REPLACED_ON_THE_SAME_HORSE = ("A duplicate, or an entry made in error, is replaced by an entry on the same horse. If it "
                              "belongs to another horse, mark it as recorded on the wrong horse.")
REPLACED_ON_ANOTHER_HORSE = "An entry recorded on the wrong horse is replaced by the entry on the right horse."
SAME_HORSE_ONLY = ("A correction can't change which horse this record is about. If it names the wrong horse, archive it "
                   "and record it again on the right one.")
NOT_WHO_IT_IS_FOR = ("A correction changes what this record says. It can't change the horse or the people the record "
                     "is linked to. Archive it and record it again.")
MARKING_NOT_SAVED = "The marking wasn't saved. Reload the entry and try again."
CORRECTION_NOT_SAVED = "The correction wasn't saved. Reload the entry and try again."
LABELS = {ENTERED_IN_ERROR: "entered in error", DUPLICATE: "a duplicate", WRONG_HORSE: "recorded on the wrong horse"}


def enabled() -> bool:
    return hlc_features.enabled(FEATURE)


def refusal(user: Optional[Dict[str, Any]], row: Dict[str, Any], horse: Optional[Dict[str, Any]]) -> Optional[str]:
    """None when this person may correct the row. They must be barn staff at the horse's current barn, the barn that
    entered the row, and either have recorded it or manage its care (barn management, or the horse's trainer, per
    answer 19). A row with no recorded author can be corrected by a care manager only, so a missing stamp never widens
    who may change it. Owners never correct."""
    from core.leasee_grants import is_assigned_trainer
    barn = (horse or {}).get("barn_id")
    if not user or not barn or not barn_scope.is_barn_staff(user) or user.get("barn_id") != barn \
            or row.get("barn_id") != barn:
        return NOT_YOURS
    if barn_scope.is_barn_management(user) or is_assigned_trainer(user, horse):
        return None
    recorder = row.get("created_by_user_id")
    return None if isinstance(recorder, str) and recorder and recorder == user.get("id") else NOT_YOURS


async def asked_horse(db, request: Optional[Dict[str, Any]], horse: Optional[Dict[str, Any]]):
    """The horse a correction answering ``request`` is judged on: the one it was asked from (3b), which on a visit for
    several horses may not be the one the visit is stored under."""
    asked = (request or {}).get("horse_id")
    if not request or asked == (horse or {}).get("id"):
        return horse
    return await db.horses.find_one({"id": asked}, {"_id": 0}) if isinstance(asked, str) and asked else None


def _on(row: Dict[str, Any]) -> List[str]:
    from core import shared_visit_records as svr
    return sorted({h for h in svr.named_horses(row) if isinstance(h, str) and h})


async def _horses(db, ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    ids = sorted(set(ids))
    return {h["id"]: h async for h in db.horses.find({"id": {"$in": ids}}, {"_id": 0})} if ids else {}


def _every_horse_refusal_in(user: Dict[str, Any], collection: str, row: Dict[str, Any],
                            horses: Dict[str, Dict[str, Any]]) -> Optional[str]:
    """None when this person may correct a vet visit for every horse it is on that is still at its barn (3b). A horse
    that moved away took its own copy (horse_moves.carry_health_history), so this row no longer holds its record.
    ``horses`` holds the horses already read, by id."""
    from core import shared_visit_records as svr
    if collection != svr.VET:
        return None
    here = [horses[h] for h in _on(row) if h in horses and horses[h].get("barn_id") == row.get("barn_id")]
    return next((why for why in (refusal(user, row, h) for h in here) if why), None)


async def every_horse_refusal(db, user: Dict[str, Any], collection: str, row: Dict[str, Any]) -> Optional[str]:
    return _every_horse_refusal_in(user, collection, row, await _horses(db, _on(row)))


def asks_only_held(collection: str, changes: Any) -> bool:
    """A request (its ``changes``) for held fields alone (3b). Changing a shared fact would close it as applied while
    what it asks for stays as it is, so it needs whoever applies it to pass the every-horse check."""
    asked = set(changes) if isinstance(changes, dict) else set()
    return bool(asked) and not asked & set(SHARED_FACTS.get(collection, FIELDS[collection]))


def _level(user: Dict[str, Any], collection: str, row: Dict[str, Any], acting: Optional[Dict[str, Any]],
           horses: Dict[str, Dict[str, Any]]) -> Optional[str]:
    """ALL when this person, acting from ``acting``, may change every field of the row and mark it; SHARED when only
    what every horse's record reads alike (SHARED_FACTS); None when neither (3b, the screen half)."""
    if row.get("correction_state") in MARKED or refusal(user, row, acting):
        return None
    return SHARED if _every_horse_refusal_in(user, collection, row, horses) else ALL


async def apply_level(db, user: Dict[str, Any], collection: str, row: Dict[str, Any],
                      acting: Optional[Dict[str, Any]]) -> Optional[str]:
    return _level(user, collection, row, acting, await _horses(db, _on(row)))


async def _for_every_horse(db, user: Dict[str, Any], collection: str, row: Dict[str, Any]) -> None:
    refused = await every_horse_refusal(db, user, collection, row)
    if refused:
        raise HTTPException(403, refused)


def version(row: Dict[str, Any]) -> int:
    value = row.get("correction_version")
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _at_version(expected: int) -> Dict[str, Any]:
    if expected:
        return {"correction_version": expected}
    return {"$or": [{"correction_version": {"$exists": False}}, {"correction_version": None}, {"correction_version": 0}]}


def _guarded(scope: Dict[str, Any], expected: int, collection: str, on_horse: Optional[str]) -> Dict[str, Any]:
    """The guarded write's filter: the row at the version read and, when it answers a request, still on the horse the
    request was asked on. A vet visit for several horses (G-071) is on every horse its ``horse_ids`` names, and a merge
    rewrites those too, so a request asked from any of them is answered on it, and one whose horse a merge moved off it
    is refused as changed."""
    if not on_horse:
        return {**scope, **_at_version(expected)}
    on = ({"$or": [{"horse_id": on_horse}, {"horse_ids": on_horse}]} if collection == "vet_records"
          else {"horse_id": on_horse})
    return {**scope, "$and": [_at_version(expected), on]}


def _same(a: Any, b: Any) -> bool:
    """A blank and nothing are the same value: clearing a field that was already blank is no change."""
    return a == b or (a in (None, "") and b in (None, ""))


def _reason(text: Any) -> str:
    why = text.strip() if isinstance(text, str) else ""
    if not why:
        raise HTTPException(422, REASON_REQUIRED)
    if len(why) > REASON_LIMIT:
        raise HTTPException(422, REASON_TOO_LONG)
    return why


def _by(user: Dict[str, Any], now: str) -> Dict[str, Any]:
    return {"corrected_by_user_id": user.get("id"), "corrected_by_name": user.get("full_name") or None,
            "corrected_by_role": user.get("role") or None, "corrected_at": now}


def _check(user: Dict[str, Any], row: Dict[str, Any], horse: Optional[Dict[str, Any]], expected: Any) -> None:
    refused = refusal(user, row, horse)
    if refused:
        raise HTTPException(403, refused)
    if row.get("correction_state") in MARKED:
        raise HTTPException(409, MARKED_ALREADY.format(label=LABELS[row["correction_state"]]))
    if not isinstance(expected, int) or isinstance(expected, bool) or expected != version(row):
        raise HTTPException(409, CHANGED)


def _link(value: Any) -> str:
    """A document reference a screen can open: a web address or a path on this app, never another kind of link."""
    url = value.strip() if isinstance(value, str) else ""
    if not url:
        return ""
    if len(url) > EVIDENCE_LIMIT or not re.match(r"^(https?://|/)", url, re.I) or url.startswith("//"):
        raise HTTPException(422, EVIDENCE_LINK)
    return url


def _evidence(collection: str, row: Dict[str, Any], evidence_url: Any, evidence_on_file: Any) -> Dict[str, Any]:
    url = _link(evidence_url)
    if url:
        return {"evidence_url": url}
    if evidence_on_file is True and _link(row.get("document_url")):
        return {"evidence": "on_file", "evidence_url": row["document_url"].strip()}
    if collection == "vet_records":   # Q2: checked against the original document
        raise HTTPException(422, EVIDENCE_REQUIRED)
    return {}


async def _write(db, collection: str, row: Dict[str, Any], fields: Dict[str, Any], entry: Dict[str, Any],
                 expected: int, now: str) -> Dict[str, Any]:
    scope = {"id": row["id"], "barn_id": row["barn_id"]}
    # A row archived since it was read is refused as changed, and left as the archive keeps it (the lead on #2298,
    # 8115658672): every write here carries the clause, as tests/test_clinical_archive_read_guard.py checks.
    written = await db[collection].update_one(
        not_archived({**scope, **_at_version(expected)}),
        {"$set": {**fields, "correction_version": expected + 1, "updated_at": now}, "$push": {"corrections": entry}})
    if not written.matched_count:   # corrected or marked since it was read: a correction never stacks on one unseen
        raise HTTPException(409, CHANGED)
    return await db[collection].find_one(not_archived(scope), {"_id": 0})


async def correct(db, user: Dict[str, Any], collection: str, row: Dict[str, Any], horse: Optional[Dict[str, Any]], *,
                  values: Dict[str, Any], reason: Any, evidence_url: Any = None, evidence_on_file: Any = False,
                  expected_version: Any, now: str, request: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A "typed wrong" correction. ``values`` holds the correctable fields as they should read, already checked by the
    store's own input model. The row takes them, and the version it had is kept in ``corrections``. ``request`` is the
    owner side's request it answers (R008-B), answered in the same transaction."""
    _check(user, row, await asked_horse(db, request, horse), expected_version)
    why = _reason(reason)
    changes = {f: values[f] for f in FIELDS[collection] if f in values and not _same(values[f], row.get(f))}
    if not changes:
        raise HTTPException(422, NOTHING_CHANGED)
    held = set(changes) - set(SHARED_FACTS.get(collection, FIELDS[collection]))
    if held or asks_only_held(collection, (request or {}).get("changes")):   # with a request or without
        await _for_every_horse(db, user, collection, row)
    evidence = _evidence(collection, row, evidence_url, evidence_on_file)
    entry = {"id": new_id(), "kind": CORRECTED, "before": {f: row.get(f) for f in changes}, "after": changes,
             "reason": why, **evidence, **_by(user, now), **_asked(request)}
    fields = {**changes, "correction_state": CORRECTED}
    if request is None:
        return await _write(db, collection, row, fields, entry, expected_version, now)
    from core import clinical_correction_requests as requests   # imports this module
    seen = await requests.as_its_asker_reads(db, request, collection, {**row, **changes})
    return await _write_in_transaction(db, collection, row, fields, entry, expected_version, now, target=None,
                                       label_copies=False, also=_answer(db, request, user, CORRECTED, now, seen),
                                       not_saved=CORRECTION_NOT_SAVED, on_horse=request.get("horse_id"))


def _asked(request: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """An entry made from a request names it, and quotes the owner's reason beside the reviewer's own."""
    return {"request_id": request["id"], "asked_reason": request.get("reason")} if request else {}


def _answer(db, request: Dict[str, Any], user: Dict[str, Any], result: str, now: str, entry: Dict[str, Any]):
    from core import clinical_correction_requests as requests   # imports this module
    return requests.answered_in(db, request, user, result=result, now=now,
                                asked=requests.as_asked(request, result, entry))


async def mark(db, user: Dict[str, Any], collection: str, row: Dict[str, Any], horse: Optional[Dict[str, Any]], *,
               state: Any, reason: Any, replaced_by: Any = None, expected_version: Any, now: str,
               request: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Entered in error, a duplicate, or recorded on the wrong horse. The row stays, labelled, with its history, and may
    link the entry that replaces it. ``request``, as for ``correct``."""
    if state not in MARKED:
        raise HTTPException(422, NOT_A_MARK)
    _check(user, row, await asked_horse(db, request, horse), expected_version)
    horses = await _horses(db, _on(row))
    refused = _every_horse_refusal_in(user, collection, row, horses)   # a marking labels every horse's record
    if refused:
        raise HTTPException(403, refused)
    # The copies a move carried are labelled only while the horse this row is stored under is still at its barn, so
    # whoever marks was checked for it. One that moved took its own copy (3b), which a marking made from another horse
    # on the visit never reaches.
    stored_here = (horses.get(row.get("horse_id")) or {}).get("barn_id") == row.get("barn_id")
    why = _reason(reason)
    link = None
    if replaced_by not in (None, ""):
        if not isinstance(replaced_by, str) or replaced_by == row["id"]:
            raise HTTPException(422, NOT_A_REPLACEMENT)
        link = replaced_by
    entry = {"id": new_id(), "kind": state, "reason": why, **({"replaced_by": link} if link else {}), **_by(user, now),
             **_asked(request)}
    fields = {"correction_state": state, **({"replaced_by": link} if link else {})}
    if not link and state != WRONG_HORSE and request is None:
        return await _write(db, collection, row, fields, entry, expected_version, now)
    target = await _check_replacement(db, user, collection, row, state, link) if link else None
    return await _write_in_transaction(db, collection, row, fields, entry, expected_version, now, target=target,
                                       label_copies=state == WRONG_HORSE and stored_here,
                                       also=_answer(db, request, user, state, now, row) if request else None,
                                       on_horse=request.get("horse_id") if request else None)


async def _check_replacement(db, user: Dict[str, Any], collection: str, row: Dict[str, Any], state: str,
                             link: str) -> Dict[str, Any]:
    """Claiming the replacement changes what it records and moves its version on, so whoever marks must be able to
    correct it too; one they couldn't is refused as one that isn't there would be. Its link reaches the marked entry's
    own readers, so it points to an entry on a horse they read: a duplicate or an entry made in error is replaced on the
    same horse, and one recorded on the wrong horse on another. It's read as the marked entry is, through the care
    fence (FD-27). The claim uses the same filter, so inside the transaction it checks again that the entry is still in
    use at this barn; the fence in it is as read here, just before."""
    from core.horse_scope import care_read_filter
    scope = await care_read_filter(db, user, {"id": link, "barn_id": row["barn_id"], **NOT_MARKED})
    target = await db[collection].find_one(not_archived(scope), {"_id": 0})
    horse_id = (target or {}).get("horse_id")
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0}) if isinstance(horse_id, str) and horse_id else None
    if not target or refusal(user, target, horse):
        raise HTTPException(422, NOT_A_REPLACEMENT)
    if state == WRONG_HORSE and horse_id == row.get("horse_id"):
        raise HTTPException(422, REPLACED_ON_ANOTHER_HORSE)
    if state != WRONG_HORSE and horse_id != row.get("horse_id"):
        raise HTTPException(422, REPLACED_ON_THE_SAME_HORSE)
    return scope


async def _write_in_transaction(db, collection: str, row: Dict[str, Any], fields: Dict[str, Any], entry: Dict[str, Any],
                                expected: int, now: str, *, target: Optional[Dict[str, Any]], label_copies: bool,
                                also: Optional[Callable[[Any], Awaitable[None]]] = None,
                                not_saved: str = MARKING_NOT_SAVED, on_horse: Optional[str] = None) -> Dict[str, Any]:
    """A marking that also writes other rows, all in its own transaction, so either all of it commits or none does.
    ``also`` writes one more thing in it after this row (R008-B: the request a correction or marking answers).

    ``on_horse`` (R008-B, CodeRabbit on #1702): the horse the answered request was asked on. The request was checked
    against it before this transaction, and a merge's run can move the row to the kept profile in between, changing
    neither its id, its barn nor its version. So the guarded write names the horse as well: a row moved since is
    refused as changed, nothing is written, and the request is left unanswered, to close as merged when next read.

    A replacement (``target``) is claimed: it must still be in use, at this barn, when the marking commits. It records
    what it replaces (``replaces``), and its version moves on, so a correction or marking of it made from a read before
    the claim is refused as changed. Two markings naming each other each write the other's row, so they can't both
    commit: the later is read again and refused.

    On the wrong horse (``label_copies``), every copy a move or sale already carried of this entry, in any barn, is
    labelled: the label and ``REMOVED_COPY`` only, never the reason, a person or this barn. Its version moves on too, so
    a correction there made from an earlier read can't turn it back into a readable entry. The copies are labelled
    before this row's guarded write, so a marking refused as changed labels nothing. Like the app's other
    transactional writes, it needs a replica set."""
    from pymongo.errors import PyMongoError
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    scope = {"id": row["id"], "barn_id": row["barn_id"]}
    # A row is marked once (a second marking of it is refused, and a racing one rolls back with its claim), so its id is
    # never on the list already. $literal keeps an id from being read as one of the replacement's own fields.
    claim = [{"$set": {
        "replaces": {"$concatArrays": [{"$ifNull": ["$replaces", []]}, [{"$literal": row["id"]}]]},
        "correction_version": _NEXT_VERSION}}]
    # Every copy not yet labelled, including one its own barn had marked as on the wrong horse.
    copies = {"carried_origin_id": row.get("carried_origin_id") or row["id"], "horse_id": row.get("horse_id"),
              "id": {"$ne": row["id"]}, REMOVED_COPY: {"$ne": True}}
    label = [{"$set": {"correction_state": WRONG_HORSE, REMOVED_COPY: True, "correction_version": _NEXT_VERSION}}]

    async def apply(session):
        if target is not None:
            claimed = await db[collection].update_one(not_archived(target), claim, session=session)
            if not claimed.matched_count:
                raise HTTPException(422, NOT_A_REPLACEMENT)
        if label_copies:
            # An archived copy is left as the archive keeps it: it is never read or carried again.
            await db[collection].update_many(not_archived(copies), label, session=session)
            if row.get("carried_origin_id"):   # a copy: the entry it came from is written too (its version only), so
                # a move carrying that entry, which writes it as well, never interleaves with this marking
                # (an archived entry is never carried, so there's nothing to keep apart from: it's left alone)
                await db[collection].update_one(
                    not_archived({"id": row["carried_origin_id"], "horse_id": row.get("horse_id")}),
                    [{"$set": {"correction_version": _NEXT_VERSION}}], session=session)
        written = await db[collection].update_one(
            not_archived(_guarded(scope, expected, collection, on_horse)),
            {"$set": {**fields, "correction_version": expected + 1, "updated_at": now}, "$push": {"corrections": entry}},
            session=session)
        if not written.matched_count:
            raise HTTPException(409, CHANGED)
        if also is not None:
            await also(session)

    try:
        async with await db.client.start_session() as session:
            await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                           write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except PyMongoError:
        raise HTTPException(409, not_saved) from None
    return await db[collection].find_one(not_archived(scope), {"_id": 0})


async def carry_copy(db, collection: str, entry: Dict[str, Any], build: Callable[[Dict[str, Any]], Dict[str, Any]]) -> bool:
    """A move or sale's copy of an entry (``build`` makes it from the entry), in one transaction that reads the entry
    again and writes it: its version moves on. A correction or a wrong-horse marking writes the entry too, so neither
    interleaves with the copy. One committed first is what the copy is made from (a marked entry isn't copied at all);
    one made from a read before the copy is refused as changed, and a marking made again labels the copy. False when
    nothing was copied. A copy of an entry another copy of which was found to be on the wrong horse is made labelled
    (``REMOVED_COPY``). A wrong-horse marking of a copy writes the entry it came from, so that check never misses one
    committing alongside. Like the app's other transactional writes, it needs a replica set."""
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    scope = {"id": entry["id"], "barn_id": entry["barn_id"], **NOT_ON_THE_WRONG_HORSE}

    async def apply(session):
        fresh = await db[collection].find_one(not_archived(scope), {"_id": 0}, session=session)
        if not fresh:   # marked on the wrong horse since the move read it
            return False
        await db[collection].update_one(not_archived(scope), [{"$set": {"correction_version": _NEXT_VERSION}}],
                                        session=session)
        copy = build(fresh)
        origin = copy.get("carried_origin_id")
        if origin and await db[collection].find_one(
                {"carried_origin_id": origin, "horse_id": copy.get("horse_id"), "correction_state": WRONG_HORSE},
                {"_id": 0, "id": 1}, session=session):
            # Another copy of it was found to be on the wrong horse: this one is another horse's record too.
            copy.update({"correction_state": WRONG_HORSE, REMOVED_COPY: True})
        await db[collection].insert_one(copy, session=session)
        return True

    async with await db.client.start_session() as session:
        return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                              write_concern=WriteConcern("majority"), max_commit_time_ms=10000)


# ---------------- What each reader sees ----------------

def _people_free(entry: Dict[str, Any]) -> Dict[str, Any]:
    """An earlier version as it travels, or as a reader outside the barn and the owner side sees it: its kind, values
    and date. Never the typed reason, never a person, never the evidence (lead Q3)."""
    out = {"kind": entry.get("kind"), "at": entry.get("corrected_at") or entry.get("at")}   # a carried copy keeps "at"
    if entry.get("kind") == CORRECTED:
        out.update(before=dict(entry.get("before") or {}), after=dict(entry.get("after") or {}))
    return out


def _owner_entry(entry: Dict[str, Any], *, names: bool) -> Dict[str, Any]:
    """The owner side reads the reason too, and who corrected it under 14d's attribution: a name and a role, never an
    account id or the evidence."""
    out = {**_people_free(entry), "reason": entry.get("reason")}
    if names:
        out.update(by_name=entry.get("corrected_by_name"), by_role=entry.get("corrected_by_role"))
    return out


def removed(row: Dict[str, Any]) -> Dict[str, Any]:
    """Condition 1: on the wrong horse, a reader outside the barn's staff reads that an entry was removed, and none of
    it."""
    return {"id": row.get("id"), "horse_id": row.get("horse_id"), "correction_state": WRONG_HORSE}


def for_the_owner_side(rows: Iterable[Dict[str, Any]], *, owner_side: Set[str], names: bool) -> List[Dict[str, Any]]:
    """Rows a reader who isn't barn staff lists. On a horse whose owner side they are, each earlier version shows its
    reason, and who corrected it when ``names`` (14d's attribution is on). Anyone else, such as a lessee or a rider,
    reads the versions without people or reasons. A row on the wrong horse reads as removed."""
    out = []
    for row in rows:
        if row.get("correction_state") == WRONG_HORSE:
            out.append(removed(row))
            continue
        if not row.get("corrections"):   # never corrected, though a move may have moved its version on
            out.append({k: v for k, v in row.items() if k not in ("replaces", "correction_version")})
            continue
        mine = row.get("horse_id") in owner_side
        history = [_owner_entry(e, names=names) if mine else _people_free(e) for e in row.get("corrections") or []]
        out.append({**{k: v for k, v in row.items() if k not in ("corrections", "correction_version", "replaces")},
                    "corrections": history})
    return out


def carried(row: Dict[str, Any], fields: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """What a move, a sale or a share carries of a row's corrections: the label and each version's kind, values and
    date (Q3). ``fields`` are the fields the copy itself carries, when it carries fewer than the row has: each version
    then holds only those (a move copies a vet record without its document link or cost, so its versions do too)."""
    out: Dict[str, Any] = {}
    if row.get("correction_state"):
        out["correction_state"] = row["correction_state"]
    if row.get("corrections"):
        versions = [_people_free(e) for e in row["corrections"]]
        if fields is not None:
            keep = set(fields)
            versions = [{**v, **{side: {k: x for k, x in v[side].items() if k in keep} for side in ("before", "after")
                                 if side in v}} for v in versions]
        out["corrections"] = versions
    return out


HISTORY_FIELDS = ("correction_state", "corrections", "replaced_by", "correction_version", "replaces")


def for_a_share(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A ledger share's rows, with corrections as they travel. Its query leaves out rows on the wrong horse
    (``NOT_ON_THE_WRONG_HORSE``), so its caps count only what it shows."""
    return [{**{k: v for k, v in row.items() if k not in HISTORY_FIELDS}, **carried(row)} for row in rows]


def for_a_module_reader(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Module records read outside the barn's staff (the owner portal): the label and each version's kind, values and
    date. A module record names its horse by text, so no reader there is known to be its owner side: never the reason,
    never a person."""
    return [{**{k: v for k, v in row.items() if k not in ("corrections", "correction_version")},
             **({"corrections": [_people_free(e) for e in row["corrections"]]} if row.get("corrections") else {})}
            for row in rows]


def for_a_provider(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A provider's rows (condition 3): current values and the label. None on the wrong horse, and no history."""
    return [{k: v for k, v in row.items() if k not in ("corrections", "replaced_by", "correction_version", "replaces")}
            for row in rows if row.get("correction_state") != WRONG_HORSE]


async def owner_side_horses(db, user: Dict[str, Any], rows: Iterable[Dict[str, Any]]) -> Set[str]:
    """The horses among these rows whose owner side this reader is (core/authorship.reads_as_owner)."""
    from core.authorship import reads_as_owner
    ids = sorted({r["horse_id"] for r in rows if isinstance(r.get("horse_id"), str) and r["horse_id"]
                  and ("corrections" in r)})
    mine: Set[str] = set()
    if ids:
        async for horse in db.horses.find({"id": {"$in": ids}}, {"_id": 0}):
            if await reads_as_owner(db, user, horse):
                mine.add(horse["id"])
    return mine


async def for_a_reader(db, user: Dict[str, Any], rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Barn staff read their barn's rows whole, except a copy of another horse's record (``REMOVED_COPY``), which reads
    as removed to them too. Anyone else reads them as ``for_the_owner_side`` says."""
    if barn_scope.is_barn_staff(user):
        return [removed(r) if r.get(REMOVED_COPY) else r for r in rows]
    from core.authorship import historical_attribution_on
    return for_the_owner_side(rows, owner_side=await owner_side_horses(db, user, rows), names=historical_attribution_on())


async def with_can_correct(db, user: Dict[str, Any], rows: List[Dict[str, Any]], *, collection: str,
                           acting: Optional[str] = None) -> List[Dict[str, Any]]:
    """Switch on, each row a member of staff reads says how much of it they may correct or mark, so a screen offers
    only what the server allows.

    ``can_apply`` (ALL, SHARED, or None when neither) is judged from ``acting``, the horse the reader is on, when the
    row is on it, else from the horse the row is stored under. It is sent on every row that isn't marked, so the new
    app falls back to ``can_correct`` only for an older server, which sends no such key. A marked row keeps its shape.

    ``can_correct`` is judged on the horse the row is stored under, as an older copy of the app's save is (it names no
    horse), so its buttons are the ones it always had and never fail every time (3b, ruled in 8034060683)."""
    if not enabled() or not barn_scope.is_barn_staff(user):
        return rows
    horses = await _horses(db, [h for r in rows for h in [*_on(r), r.get("horse_id"), acting]
                                if isinstance(h, str) and h])
    out = []
    for row in rows:
        stored = row.get("horse_id")
        on = acting if isinstance(acting, str) and acting in _on(row) else stored
        level = _level(user, collection, row, horses.get(on) if isinstance(on, str) else None, horses)
        if on != stored:
            older = _level(user, collection, row, horses.get(stored) if isinstance(stored, str) else None, horses)
        else:
            older = level
        marked = row.get("correction_state") in MARKED
        out.append({**row, "can_correct": older is not None, **({} if marked else {"can_apply": level})})
    return out


# ---------------- Feature modules (lead ruling L4) ----------------

def _named(horses: Iterable[Dict[str, Any]], name: Any) -> Optional[Dict[str, Any]]:
    """The one horse among these a module record names, if exactly one has that name (or barn name), any case."""
    if not isinstance(name, str) or not name.strip():
        return None
    key = name.strip().lower()
    found = [h for h in horses if key in {str(h.get(f) or "").strip().lower() for f in ("name", "barn_name")}]
    return found[0] if len(found) == 1 else None


async def live_horses(db, barn_id: str) -> List[Dict[str, Any]]:
    """The barn's live horses, with what ``_named`` and ``is_assigned_trainer`` read."""
    from core.leasee_grants import TRAINER_FIELDS
    return await db.horses.find({"barn_id": barn_id, "lifecycle_state": {"$ne": "merged"}},
                                {"_id": 0, "id": 1, "name": 1, "barn_name": 1, **{f: 1 for f in TRAINER_FIELDS}}).to_list(None)


async def module_refusal(db, user: Dict[str, Any], record: Dict[str, Any], *,
                         horses: Optional[List[Dict[str, Any]]] = None) -> Optional[str]:
    """The same rule for a module record: whoever recorded it (``created_by``), barn management, or the trainer of the
    one horse its name matches. The modules' ``health:write`` holders, grooms and care partners included, no longer
    overwrite one another's records."""
    from core.leasee_grants import is_assigned_trainer
    barn = record.get("barn_id")
    if not barn or not barn_scope.is_barn_staff(user) or user.get("barn_id") != barn:
        return NOT_YOURS
    if barn_scope.is_barn_management(user):
        return None
    recorder = record.get("created_by")
    if isinstance(recorder, str) and recorder and recorder == user.get("id"):
        return None
    if barn_scope.role_of(user) == "trainer":   # ``horses``: the barn's live horses, read once for a whole list
        horse = _named(horses if horses is not None else await live_horses(db, barn),
                       (record.get("data") or {}).get("horse_name"))
        if horse and is_assigned_trainer(user, horse):
            return None
    return NOT_YOURS


def require_seen(existing: Dict[str, Any], seen_updated_at: Any) -> None:
    """A module correction names the version it was made from, so it never stacks on a change the person didn't see."""
    if not isinstance(seen_updated_at, str) or not seen_updated_at or seen_updated_at != existing.get("updated_at"):
        raise HTTPException(409, CHANGED)


def module_correction_fields(existing: Dict[str, Any], data: Dict[str, Any], user: Dict[str, Any], reason: Any, *,
                             now: str, horses: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The fields a module record's correction adds. ``{}`` when nothing changed, so nothing is written."""
    previous = existing.get("data") if isinstance(existing.get("data"), dict) else {}
    changed = sorted(k for k in set(previous) | set(data) if not _same(previous.get(k), data.get(k)))
    if not changed:
        return {}
    # The horse and people it's linked to (keys ending in _id or _ids) set who reads it and its history, so they never
    # change here.
    if any(k.endswith(("_id", "_ids")) for k in changed):
        raise HTTPException(422, NOT_WHO_IT_IS_FOR)
    # Its horse is named in text, and the health fence (FD-27) and the trainer's rights read that name: how it's written
    # may change, never which of the barn's live horses (``horses``) it names.
    if "horse_name" in changed:
        was, named = _named(horses, previous.get("horse_name")), _named(horses, data.get("horse_name"))
        if not was or not named or was.get("id") != named.get("id"):
            raise HTTPException(422, SAME_HORSE_ONLY)
    why = _reason(reason)
    entry = {"id": new_id(), "kind": CORRECTED, "before": {k: previous.get(k) for k in changed},
             "after": {k: data.get(k) for k in changed}, "reason": why, **_by(user, now)}
    return {"corrections": [*(existing.get("corrections") or []), entry], "correction_state": CORRECTED}
