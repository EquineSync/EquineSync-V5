"""FF-31-R002 PR B: a message attachment opens only once a scan has found it clean. Dormant.

Behind ``COMMS_FEATURES=attachment_scan_gate``. Every file a message can carry starts ``pending`` when it is confirmed,
or prepared from a private draft. Only ``record_result`` moves it on:
- ``clean``, which is final;
- ``infected``, which is final;
- ``unavailable``: the scanner couldn't answer, so it may be tried again.

With the switch on, a send refuses any file that isn't clean, and a download or a list of a message's files shows
only clean ones. No scanner is chosen yet (Q18), so with the switch on every file stays pending and nothing opens.
A file confirmed while the switch was off has no state, and counts as not clean once it is on; a scanner may still
record a result for it. With the switch off no state is written when a file arrives and nothing is gated. The one
exception is ``record_result``, the scanner's writer, which works either way, so files can be scanned before the
switch goes on.

FF-31-R002 PR C (``COMMS_FEATURES=attachment_read_recheck``, dormant) rechecks every read against the file's state now:
- a file is **withheld** once someone withholds it (the uploader or barn management: core/attachment_withholding.py),
  or once a scan finds it infected. A list shows a neutral placeholder in its place (``placeholder``): its id,
  ``"withheld": true``, and a fixed name, type and size that are never the file's own. Nothing opens it. The message
  itself stays;
- with the gate on too, a file sent before the gate (no scan state) stays readable while a background scan runs, an
  unavailable answer for it included (founder 3e1-2: "They stay open while they're scanned"); a new file waits for a
  clean result, as under PR B alone;
- a withheld file is never clean enough to send;
- a clean result counts, for sending and for reading, only when it is bound to the exact bytes scanned (B34 controls,
  core/attachment_scan_evidence.py): a scanner's answer names the API's own submission of the file's retained object,
  and the object is still that one when it is read, and when it is sent;
- so clean is final only for the verdict that made it: a bound clean answer replaces a clean state bound to nothing
  (recorded under the gate alone) or to another submission, and an infected answer closes a clean file. Every answer
  is kept, with its evidence, in ``scan_verdicts``.
With the recheck off, everything is as PR B left it, but for one rule (B4, the lead on #2110): a file someone withheld
stays withheld whatever the switches say. Every filter of what may be read or sent leaves it out, so its download is
refused and a list that reads the files omits it; a list that reads no file rows (the message list with both switches
off) can't tell, and still names it. Nothing else changes: until a file is withheld the rule matches every file.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from core import comms_features

GATE = "attachment_scan_gate"
RECHECK = "attachment_read_recheck"

PENDING = "pending"
CLEAN = "clean"
INFECTED = "infected"
UNAVAILABLE = "unavailable"
RESULTS = (CLEAN, INFECTED, UNAVAILABLE)

# Exactly the value "clean". A bare {"scan_state": CLEAN} would also match a stored list holding it, which is_clean
# (Python ==) doesn't count; every database check uses this, so all of them agree.
CLEAN_MATCH: Dict[str, Any] = {"$eq": CLEAN, "$not": {"$type": "array"}}

# With the recheck on, a clean result counts only with evidence bound to the bytes scanned (B34 controls).
BOUND_MATCH: Dict[str, Any] = {"$eq": True, "$not": {"$type": "array"}}   # as CLEAN_MATCH: never a list holding it

# What a sender is told when a file they chose hasn't been found clean. It reads true in every state, an infected
# file included, and only the uploader ever sees it.
NOT_CLEAN = "A file hasn't passed its safety check, so it can't be sent."

# What a list shows in place of a withheld file (lead, #1701 8021765240). An older copy of the app checks every listed
# file for a text ``filename`` (frontend/src/lib/participantInbox.js before #2110), so with ``{"id", "withheld": true}``
# alone one withheld file in any listed conversation stopped its whole Inbox loading. The placeholder carries the
# fields a readable file is listed with, with the same types, and fixed values: never the file's name, type or size.
# New screens key on ``withheld``.
WITHHELD_FILENAME = "File withheld"
WITHHELD_MIME_TYPE = "application/octet-stream"
WITHHELD_BYTE_SIZE = 0


def enabled() -> bool:
    return comms_features.enabled(GATE)


def recheck_enabled() -> bool:
    return comms_features.enabled(RECHECK)


def _exactly(value: Any) -> Dict[str, Any]:
    """Exactly this value, never a stored list holding it (CLEAN_MATCH's rule), so Python and the database agree."""
    return {"$eq": value, "$not": {"$type": "array"}}


def withheld(row: Optional[Dict[str, Any]]) -> bool:
    """Withheld by someone (any ``withheld`` field: only the writer sets one, and a malformed one still withholds),
    whatever the switches say (B4: switching the recheck off must not reopen a file someone withheld); or, with the
    recheck on, found infected."""
    row = row or {}
    return "withheld" in row or (recheck_enabled() and row.get("scan_state") == INFECTED)


def _bound(row: Optional[Dict[str, Any]]) -> bool:
    return ((((row or {}).get("scan_result") or {}).get("evidence") or {}).get("bound")) is True


def _clean(row: Optional[Dict[str, Any]]) -> bool:
    """A clean result that counts: with the recheck on, only one bound to the bytes scanned."""
    return (row or {}).get("scan_state") == CLEAN and (not recheck_enabled() or _bound(row))


def _sent_before_the_gate(row: Dict[str, Any]) -> bool:
    """No scan state (confirmed before the gate), or a background scan of such a file that came back unavailable."""
    return "scan_state" not in row or (row.get("scan_legacy") is True and row.get("scan_state") == UNAVAILABLE)


def readable(row: Optional[Dict[str, Any]]) -> bool:
    """Whether a sent file may be listed and opened now. A file with no row is readable only while the gate is off."""
    if row is None:
        return not enabled()
    if withheld(row):
        return False
    if not enabled() or _clean(row):
        return True
    return recheck_enabled() and _sent_before_the_gate(row)


def withheld_clause() -> Dict[str, Any]:
    """``withheld`` as a filter on message attachments (recheck on)."""
    return {"$or": [{"withheld": {"$exists": True}}, {"scan_state": _exactly(INFECTED)}]}


async def withheld_ids(db, ids: Iterable[Any]) -> set:
    """Of these file ids, those with any withheld row. A file is judged by id, however many rows it has (review 1:
    legacy duplicates), so one withheld copy withholds them all. Empty, with nothing read, while the recheck is off."""
    wanted = sorted({i for i in (ids or []) if isinstance(i, str)})
    if not (recheck_enabled() and wanted):
        return set()
    rows = await db.message_attachments.find({"id": {"$in": wanted}, **withheld_clause()},
                                             {"_id": 0, "id": 1}).to_list(None)
    return {r["id"] for r in rows if isinstance(r.get("id"), str)}


async def readable_file(db, query: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The one row a download may open: it matches ``query`` and ``readable_clause``, and no copy of the same file is
    withheld (review 1). None otherwise."""
    row = await db.message_attachments.find_one({**query, **readable_clause()}, {"_id": 0})
    if row and isinstance(row.get("id"), str) and row["id"] in await withheld_ids(db, [row["id"]]):
        return None
    return row


def readable_clause() -> Dict[str, Any]:
    """``readable`` as a filter on message attachments. With the recheck off it is ``clean_clause``: PR B's, and never
    a withheld file (B4)."""
    if not recheck_enabled():
        return clean_clause()
    parts: List[Dict[str, Any]] = [{"withheld": {"$exists": False}}, {"$nor": [{"scan_state": _exactly(INFECTED)}]}]
    if enabled():
        parts.append({"$or": [{"scan_state": dict(CLEAN_MATCH), "scan_result.evidence.bound": dict(BOUND_MATCH)},
                              {"scan_state": {"$exists": False}},
                              {"scan_legacy": _exactly(True), "scan_state": _exactly(UNAVAILABLE)}]})
    return {"$and": parts}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_file_fields(at: str) -> Dict[str, Any]:
    """The state a newly confirmed file starts in: pending, from ``at``. Nothing while the switch is off."""
    return {"scan_state": PENDING, "scan_state_at": at} if enabled() else {}


def clean_clause() -> Dict[str, Any]:
    """A filter on message attachments that keeps only files that may be sent: none that is withheld, whatever the
    switches say (B4); clean ones while the gate is on; and none found infected while the recheck is on. While both
    are off it matches every file no one has withheld."""
    clause: Dict[str, Any] = {"withheld": {"$exists": False}}
    if enabled():
        clause["scan_state"] = dict(CLEAN_MATCH)
    if recheck_enabled():
        clause["$nor"] = [{"scan_state": _exactly(INFECTED)}]
        if enabled():
            clause["scan_result.evidence.bound"] = dict(BOUND_MATCH)
    return clause


def is_clean(row: Optional[Dict[str, Any]]) -> bool:
    """Whether a file may be sent. While both switches are off, true for every file no one has withheld (B4)."""
    return (not enabled() or _clean(row)) and not withheld(row)


async def clean_attachments_only(db, rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """With the switch on, drop from each message's ``attachments`` every file that isn't clean, with one read for
    them all. The rows are changed in place and returned. While the switch is off they are returned untouched,
    with no read."""
    rows = list(rows)
    if recheck_enabled():
        return await _recheck(db, rows)
    if not enabled():
        return rows
    ids = sorted({a["id"] for row in rows for a in _files(row) if _string_id(a)})
    clean = set()
    if ids:
        # A file row whose own id isn't a string (legacy data) can't be one of these files.
        clean = {r["id"] for r in await db.message_attachments.find(
            # Not capped at len(ids): nothing indexes id, so legacy duplicates must not push a clean file out. Clean
            # and not withheld (B4: a withhold outlives the recheck's switch).
            {"id": {"$in": ids}, **clean_clause()}, {"_id": 0, "id": 1}).to_list(None)
            if isinstance(r.get("id"), str)}
    for row in rows:
        if row.get("attachments"):
            # The same checks as above: a list that isn't a list holds no files, and an id that isn't a string
            # (legacy data) is left out, never looked up.
            row["attachments"] = [a for a in _files(row) if _string_id(a) and a["id"] in clean]
    return rows


async def _recheck(db, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """PR C: each file of each message as it stands now, with one read for them all. A withheld one becomes a
    placeholder (``placeholder``), a readable one stays, any other is left out. With legacy duplicate rows for one id,
    any withheld copy withholds it, and otherwise any readable copy keeps it."""
    ids = sorted({a["id"] for row in rows for a in _files(row) if _string_id(a)})
    copies: Dict[str, List[Dict[str, Any]]] = {}
    held = await withheld_ids(db, ids)
    if ids:
        fields = {"_id": 0, "id": 1, "scan_state": 1, "scan_legacy": 1, "withheld": 1,
                  "scan_result.evidence.bound": 1}   # B34: a clean result counts only when bound
        for found in await db.message_attachments.find({"id": {"$in": ids}}, fields).to_list(None):
            if isinstance(found.get("id"), str):
                copies.setdefault(found["id"], []).append(found)
    for row in rows:
        if row.get("attachments"):
            shown = []
            for entry in _files(row):
                if not _string_id(entry):
                    continue
                these = copies.get(entry["id"]) or []
                if entry["id"] in held or any(withheld(c) for c in these):
                    shown.append(placeholder(entry))
                elif any(readable(c) for c in these) if these else readable(None):
                    shown.append(entry)
            row["attachments"] = shown
    return rows


def placeholder(asset: Dict[str, Any]) -> Dict[str, Any]:
    """What a reader sees in place of a withheld file: its id, that it is withheld, and the fixed name, type and size
    above. Never its own name, type or size, and nothing else of its row. Every list builds it here."""
    return {"id": asset["id"], "withheld": True, "filename": WITHHELD_FILENAME, "mime_type": WITHHELD_MIME_TYPE,
            "byte_size": WITHHELD_BYTE_SIZE}


def _files(row: Dict[str, Any]) -> List[Any]:
    files = row.get("attachments")
    return files if isinstance(files, list) else []


def _string_id(entry: Any) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("id"), str)


async def clean_attachments_of(db, row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """``clean_attachments_only`` for one message, which may be missing."""
    if row:
        await clean_attachments_only(db, [row])
    return row


# A clean answer is bound again, at most this many times in all, when a newer verdict lands while it is written.
_BIND_ATTEMPTS = 3


def _submission_of(row: Dict[str, Any]) -> Any:
    found = row.get("scan_result")
    found = found.get("evidence") if isinstance(found, dict) else None
    return found.get("submission_id") if isinstance(found, dict) else None


async def _clean_verdicts(db, query: Dict[str, Any]) -> List[Any]:
    """The submission each clean copy matching ``query`` is bound to now (None: bound to nothing), each once."""
    found: List[Any] = []
    for row in await db.message_attachments.find({**query, "scan_state": dict(CLEAN_MATCH)},
                                                 {"_id": 0, "scan_result.evidence.submission_id": 1}).to_list(None):
        if _submission_of(row) not in found:
            found.append(_submission_of(row))
    return found


def _moves(state: str, takes_clean: Optional[Dict[str, Any]] = None) -> List[tuple]:
    """The writes that give every copy of a file this answer, as (filter, extra fields), in order. Each copy is matched
    by one of them only (minor-1). A final answer takes every copy with a state in one write, a clean one it may
    replace (``takes_clean``) included (arch-4): a read that demotes a clean copy meanwhile lands either first, and
    the copy is taken as pending, or after, and finds it answered."""
    # A file confirmed before the switch has no state: PR C marks it, so it stays readable while it's scanned.
    legacy = ({"scan_state": {"$exists": False}}, {"scan_legacy": True})
    # exactly pending or unavailable: $in alone would also take an array holding one of them
    waiting: Dict[str, Any] = {"scan_state": {"$in": [PENDING, UNAVAILABLE], "$not": {"$type": "array"}}}
    if takes_clean:
        waiting = {"$or": [waiting, takes_clean]}
    if state == UNAVAILABLE:
        return [(waiting, {}), legacy]   # the legacy move last: the copy it answers is unavailable, which waiting takes
    # The legacy move first: a final answer racing another's legacy move then finds the copy either still without a
    # state, or answered, and takes it in its second write.
    return [legacy, (waiting, {})]


async def _answer(db, query: Dict[str, Any], moves: List[tuple], result: Dict[str, Any]) -> int:
    moved = 0
    for where, extra in moves:
        changed = await db.message_attachments.update_many({**query, **where}, {"$set": {**result, **extra}})
        moved += changed.modified_count
    return moved


async def record_result(db, attachment_id: str, *, state: str, scanner: str, at: Optional[str] = None,
                        submission_id: Optional[str] = None, scanned_sha256: Any = None) -> bool:
    """Record a scanner's answer for one confirmed file. This is the only writer of a result.

    Moves a file from pending, unavailable or no state (a file confirmed before the switch) to ``state``, and from
    nothing else. Returns False, and changes nothing, when there's no such confirmed file, when it is already clean or
    infected (final), when its stored state is anything else (unknown or malformed: it stays as it is, and held), or
    when the same answer at the same moment is already recorded. Two final answers (clean or infected) for the same
    file can't both land: the second finds the first's final state. An unavailable answer can be followed by another:
    that is the retry. Every copy of the file takes the answer (review 1: legacy duplicate rows share an id, and one
    answer is about the file), each in one write.

    With the recheck on (B34 controls), a clean answer must be bound to the bytes scanned: it names the API's own
    submission (``submission_id``, from core/attachment_scan_evidence.submit), and any hash the scanner reports for
    what it scanned (``scanned_sha256``) must equal the submission's. An answer that isn't bound changes no state and
    returns False. A bound clean answer's evidence is the file's ``scan_result.evidence``, and it moves only the copies
    on the submitted object. An infected or unavailable answer moves every copy, but its evidence of a submitted object
    is written only to the copies on that object; the others record that it was another copy's (4972799279). The
    day-90 digest (``scan_result.sha256``) is written only with final-byte evidence, and never for an unavailable
    answer, which vouches for no bytes. Every answer under the recheck, one that moves nothing included, is kept with
    its evidence in each copy's ``scan_verdicts`` (the last 20). Under the recheck, clean is final only for the verdict
    that made it so (review 5):
    - a bound clean answer also replaces a clean state that isn't bound (one recorded under the gate alone, before the
      binding) or that is bound to another submission (an earlier object), but only one the file held before the
      answer's object was checked: a verdict that lands after that check (on a newer object) is left as it is, and
      the answer is bound again (4972799270);
    - an infected answer, bound or not, closes a clean file too: infected always closes;
    - an unavailable answer never moves a clean file."""
    if state not in RESULTS:
        raise ValueError(f"a scan result is one of {RESULTS}")
    if not isinstance(attachment_id, str) or not attachment_id:
        return False   # an id, never a filter
    at = at or _now_iso()
    result = {"scan_state": state, "scan_state_at": at, "scan_result": {"state": state, "scanner": scanner, "at": at}}
    file = {"id": attachment_id, "status": "uploaded"}
    if not recheck_enabled():
        return await _answer(db, file, _moves(state), result) > 0
    from core import attachment_scan_evidence
    moved = 0
    for attempt in range(_BIND_ATTEMPTS):
        # 4972799270: the clean verdicts this answer may replace are the ones the file holds before the bind checks
        # its object; one that lands after that check is never replaced on this check's word.
        seen = await _clean_verdicts(db, file) if state == CLEAN else []
        evidence = await attachment_scan_evidence.bind(db, attachment_id, submission_id=submission_id,
                                                       scanned_sha256=scanned_sha256)
        result["scan_result"]["evidence"] = evidence
        result["scan_result"].pop("sha256", None)
        if evidence.get("bound") is True and evidence.get("retention_eligible") is True and state != UNAVAILABLE:
            # The digest the day-90 retention reader matches against the file's own attachment_sha256 (Reliability's
            # core/retention.py reads scan_result.sha256): written only for final-byte evidence, never for an unbound
            # verdict, one bound by the surrogate identity or an unavailable one, and removed when the verdict goes
            # stale.
            result["scan_result"]["sha256"] = evidence["sha256"]
        if state != CLEAN or not evidence["bound"]:
            break
        here = {**file, **attachment_scan_evidence.copies(evidence)}
        replaces = {"scan_state": dict(CLEAN_MATCH), "scan_result.evidence.submission_id": {"$in": seen},
                    "$nor": [{"scan_result.evidence.bound": dict(BOUND_MATCH),
                              "scan_result.evidence.submission_id": evidence["submission_id"]}]}
        moved += await _answer(db, here, _moves(state, replaces), result)
        # A verdict that landed meanwhile on a copy here (neither one seen nor this one) was left as it is: bind again.
        if all(s in seen or s == evidence["submission_id"] for s in await _clean_verdicts(db, here)):
            break
    verdict = {"state": state, "scanner": scanner, "at": at, "evidence": evidence}
    await db.message_attachments.update_many(file, {"$push": {"scan_verdicts": {"$each": [verdict], "$slice": -20}}})
    if state == CLEAN:
        return moved > 0
    moves = _moves(state, {"scan_state": dict(CLEAN_MATCH)} if state == INFECTED else None)
    if not evidence.get("identity_kind"):   # names no submitted object: every copy takes the same answer
        return await _answer(db, file, moves, result) > 0
    scanned = attachment_scan_evidence.copies(evidence)
    elsewhere = {**result, "scan_result": {"state": state, "scanner": scanner, "at": at,
                                           "evidence": attachment_scan_evidence.other_copy()}}
    return (await _answer(db, {**file, **scanned}, moves, result)
            + await _answer(db, {**file, "$nor": [scanned]}, moves, elsewhere)) > 0
