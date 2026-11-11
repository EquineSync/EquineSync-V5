"""Completed provider visits in the horse's care ledger (FF-08; Providers FF-46-R008).

Founder, 31 Oct 2026 (via the lead): once a provider marks a visit complete,
what the visit already shows the owner goes into the horse's care ledger
automatically. Providers authorizes the provider and the completion and calls
``record_completed_visit`` once per horse; Care keeps the entry, tagged with
its provenance (source ``provider_visit``, source id the visit, author the
provider), and the ledger history shows it as ``provider_visit``.

Only structured facts are accepted: the visit's category (one of Providers'
fixed categories), a follow-up date, and the provider's name. There is no
service catalogue yet, so ``services`` must be empty: a typed service label
or what was performed is the provider's own words too. The provider's free-text
notes stay with the visit (founder, 31 Oct 2026 13:10Z, superseding an earlier
"include": "it should stay guarded and only be shared at owner's approval"),
because barn staff and vets read the ledger but not the visit. A free-text
``result`` or ``follow_up`` is refused, and the history never shows one an
older entry may hold. Sharing the provider's words with the owner's approval is Providers'
FF-46-R008-F1: Providers records the owner's approval of one result version and calls
``share_approved_words``, which keeps the words on that version only (a newer version or a retraction
clears them) and shows them as shared by the owner; ``withdraw_approved_words`` blanks them again,
keeping only the approval and withdrawal events, and a withdrawn approval can never be shared again. One entry per (barn, visit,
horse), following the provider's result version: the same version again is a
replay (or refused if its facts differ); a newer version supersedes it and
keeps the earlier facts; a result corrected to one no longer complete is
retracted from the history (``retract_completed_visit``). Pass the visit's own
barn: a horse that has since left it is not found, and nothing is written.

Inert unless Providers calls it (Providers' own switch decides that).
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from typing import Iterable, Any, Dict, List, Optional

from fastapi import HTTPException

COLLECTION = "horse_provider_visit_entries"
# A withdrawn approval, kept on its own so it holds even when the visit has no ledger entry yet (a ledger write that
# failed and heals later): a share of that approval is refused whenever it arrives.
WITHDRAWALS = "horse_provider_visit_word_withdrawals"
# The provider's own words (core/provider_visits.PROVIDER_WORDS), with Providers' caps; a test keeps the names equal.
WORD_LIMITS = {"notes": 4000, "service_performed": 500, "remaining_work": 4000}
# Providers' visit categories (core/provider_visits.CATEGORIES; a test keeps the two equal).
CATEGORIES = ("vet", "farrier", "body_worker", "rehab", "other")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _bad(message: str) -> HTTPException:
    return HTTPException(422, {"code": "provider_visit_entry_invalid", "message": message})


def _text(value: Any, field: str, limit: int, *, required: bool) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise _bad(f"{field} is required.")
        return None
    if not isinstance(value, str):
        raise _bad(f"{field} must be text.")
    value = value.strip()
    if len(value) > limit:
        raise _bad(f"{field} must be at most {limit} characters.")
    return value


EARLIEST, LATEST = datetime(2000, 1, 1, tzinfo=timezone.utc), datetime(2100, 1, 1, tzinfo=timezone.utc)


def _instant(value: Any, field: str = "completed_at") -> str:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise _bad(f"{field} must include a time zone offset.")
        parsed = parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        raise _bad(f"{field} must be an ISO 8601 date and time.")
    if not EARLIEST <= parsed < LATEST:
        raise _bad(f"{field} must be between 2000 and 2100.")
    return parsed.isoformat()


def _id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise _bad(f"{field} must be an id.")
    return value


def _key(barn_id: str, visit_id: str, horse_id: str) -> str:
    return "cpv_" + hashlib.sha256(json.dumps(["provider_visit", barn_id, visit_id, horse_id]).encode()).hexdigest()[:32]


def _follow_up(value: Any) -> Optional[Dict[str, Any]]:
    """A follow-up is a date, never free text. ``services`` is accepted only empty (no catalogue yet)."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"due_date", "services"}:
        raise _bad("follow_up is a due_date, not free text.")
    if value.get("services") not in (None, []):
        raise _bad("follow_up.services must be empty: there is no service catalogue to name from.")
    due = value.get("due_date")
    if due is None:
        return None
    try:
        if not isinstance(due, str) or not _DAY.match(due):
            raise ValueError
        parsed = date.fromisoformat(due)
    except ValueError:
        raise _bad("follow_up.due_date must be a date (YYYY-MM-DD).")
    if not EARLIEST.year <= parsed.year < LATEST.year:
        raise _bad("follow_up.due_date must be between 2000 and 2099.")
    return {"due_date": parsed.isoformat(), "services": []}


def public_follow_up(value: Any) -> Optional[Dict[str, Any]]:
    """The follow-up as the ledger shows it: its date only. Free text an older entry may hold is
    never shown."""
    if not isinstance(value, dict) or not isinstance(value.get("due_date"), str) or not _DAY.match(value["due_date"]):
        return None
    return {"due_date": value["due_date"], "services": []}


def _earlier(row: Dict[str, Any]) -> Dict[str, Any]:
    """One earlier version as kept in previous_versions: structured facts only."""
    return {**{k: row.get(k) for k in ("result_version", "completed_at", "retracted")}, **public_facts(row)}


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    keep = ("id", "horse_id", "visit_id", "result_version", "provider_name", "completed_at", "retracted", "source")
    return {**{k: row.get(k) for k in keep}, **public_facts(row), "shared_words": shared_words(row)}


def shared_words(row: Dict[str, Any], *, current_owner_ids: Optional[Iterable[str]] = None) -> Optional[Dict[str, Any]]:
    """The provider's words the owner approved for this exact version, or None. The role, never the approver's
    name: "Shared by the owner on {date}", or "the owner's guardian" when a guardian acted for a minor.

    FD11 (founder, 10 Nov 2026): released words follow the horse. Given the horse's current owners, words released
    by someone who is no longer its owner, nor acting for one, say ``shared_by: "previous_owner"``. They never say
    whether a guardian acted for a minor, so a buyer learns nothing about a minor on the seller's side."""
    shared = row.get("approved_words")
    if not isinstance(shared, dict) or shared.get("result_version") != row.get("result_version") or row.get("retracted"):
        return None
    words = {k: shared.get(k) for k in WORD_LIMITS if isinstance(shared.get(k), str) and shared.get(k)}
    if not words:
        return None
    current = None if current_owner_ids is None else set(current_owner_ids)
    if current is not None and not ({shared.get("approved_by"), shared.get("acting_for")} & current):
        return {**{k: words.get(k) for k in WORD_LIMITS}, "shared_by": "previous_owner",
                "approval_id": shared.get("approval_id"), "approved_at": shared.get("approved_at"),
                "acting_for_minor": False}
    return {**{k: words.get(k) for k in WORD_LIMITS}, "shared_by": "owner", "approval_id": shared.get("approval_id"),
            "approved_at": shared.get("approved_at"), "acting_for_minor": bool(shared.get("acting_for"))}


def public_facts(row: Dict[str, Any]) -> Dict[str, Any]:
    """The visit facts any ledger reader sees: a known category, no services, the follow-up date.
    Text an older entry may hold is never shown."""
    return {"category": row.get("category") if row.get("category") in CATEGORIES else "other",
            "services": [], "follow_up": public_follow_up(row.get("follow_up"))}


async def record_completed_visit(db, *, barn_id: str, visit_id: str, horse_id: str, result_version: int,
                                 provider: Dict[str, Any], completed_at: str, category: str,
                                 services: Optional[List[str]] = None,
                                 result: Optional[str] = None,
                                 follow_up: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Record (or bring up to date) one horse's completed visit. Pass the visit's own barn: a horse no
    longer in that barn is 404 and nothing is written (another barn's staff never see the visit).
    ``result_version`` is the provider's result version: the same version again is a replay (or 409 if
    its facts differ); a newer one supersedes the entry, keeping the earlier facts in its history; an
    older one is a stale retry and changes nothing. ``result`` must be None: the provider's free-text
    notes stay with the visit."""
    if result is not None:
        raise HTTPException(422, {"code": "provider_visit_notes_guarded",
                                  "message": "A provider's notes stay with the visit; they are shared only with the "
                                             "owner's approval. Send result=None."})
    barn_id, horse_id = _id(barn_id, "barn_id"), _id(horse_id, "horse_id")
    visit_id = _id(visit_id, "visit_id")
    if not isinstance(result_version, int) or isinstance(result_version, bool) or result_version < 1:
        raise _bad("result_version must be a whole number from 1.")
    if not isinstance(provider, dict) or not provider.get("user_id"):
        raise _bad("provider names the provider's user_id and name.")
    if services not in (None, []):
        raise _bad("services must be empty: there is no service catalogue to name from.")
    if category not in CATEGORIES:
        raise _bad(f"category must be one of: {', '.join(CATEGORIES)}.")
    facts = {"category": category, "services": [],
             "follow_up": _follow_up(follow_up),
             "completed_at": _instant(completed_at)}
    name = _text(provider.get("name") or "Provider", "provider.name", 160, required=True)
    # 14a: the visit's own record of who made it and their practice, carried as it is (never re-read from today's
    # profile). Absent for a visit made before 14a: the entry then has none either.
    from core.authorship import AUTHOR_FIELDS   # at call time: harnesses stub core modules
    author = {k: provider[k] for k in AUTHOR_FIELDS if k in provider}
    horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0, "id": 1})
    if not horse:
        raise HTTPException(404, "Horse not found")
    key = _key(barn_id, visit_id, horse_id)
    # A provider renaming their profile is the same entry.
    fingerprint = hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()
    now = datetime.now(timezone.utc).isoformat()
    for _ in range(3):
        prior = await db[COLLECTION].find_one({"_id": key})
        if prior is None:
            row = {"_id": key, "id": key, "barn_id": barn_id, "horse_id": horse_id, "visit_id": visit_id,
                   "result_version": result_version, **facts, "provider_user_id": str(provider["user_id"]),
                   "provider_name": name, **author, "fingerprint": fingerprint, "retracted": False, "previous_versions": [],
                   "source": {"system": "provider_visit", "source_id": visit_id,
                              "author_user_id": str(provider["user_id"])},
                   "recorded_at": now}
            from pymongo.errors import DuplicateKeyError
            try:
                await db[COLLECTION].insert_one(dict(row))
            except DuplicateKeyError:
                continue  # the same call raced in: judge again
            return {"entry": view(row), "replayed": False}
        version = int(prior.get("result_version") or 0)
        if result_version < version:
            return {"entry": view(prior), "replayed": True, "stale": True}
        if result_version == version:
            if prior.get("retracted"):  # this version is the correction that took it out
                return {"entry": view(prior), "replayed": True, "stale": True}
            if prior.get("fingerprint") != fingerprint:
                raise HTTPException(409, {"code": "provider_visit_entry_changed",
                                          "message": "This result version was recorded with different details."})
            return {"entry": view(prior), "replayed": True}
        earlier = _earlier(prior)  # no free text carried forward, from this version or any before it
        moved = await db[COLLECTION].update_one(
            {"_id": key, "result_version": version},
            {"$set": {**facts, "result_version": result_version, "provider_name": name, **author, "fingerprint": fingerprint,
                      "provider_user_id": str(provider["user_id"]),
                      "source": {"system": "provider_visit", "source_id": visit_id,
                                 "author_user_id": str(provider["user_id"])},
                      "retracted": False, "updated_at": now, "result": None, "approved_words": None,
                      "previous_versions": [*(_earlier(v) for v in prior.get("previous_versions") or []
                                              if isinstance(v, dict)), earlier]}})
        if moved.matched_count:
            return {"entry": view(await db[COLLECTION].find_one({"_id": key})), "replayed": False, "superseded": True}
    raise HTTPException(409, {"code": "provider_visit_entry_busy", "message": "This visit's entry is changing; retry."})


async def retract_completed_visit(db, *, barn_id: str, visit_id: str, horse_id: str,
                                  result_version: int) -> Dict[str, Any]:
    """A completed result was corrected to one that is no longer complete: the entry leaves the ledger
    history (its facts stay recorded). With no entry yet (the completion's own call is still on its way)
    a retracted placeholder is kept at this version, so that late completion lands as stale."""
    barn_id, horse_id, visit_id = _id(barn_id, "barn_id"), _id(horse_id, "horse_id"), _id(visit_id, "visit_id")
    if not isinstance(result_version, int) or isinstance(result_version, bool) or result_version < 1:
        raise _bad("result_version must be a whole number from 1.")
    key = _key(barn_id, visit_id, horse_id)
    now = datetime.now(timezone.utc).isoformat()
    for _ in range(3):
        prior = await db[COLLECTION].find_one({"_id": key})
        if prior is None:
            from pymongo.errors import DuplicateKeyError
            try:
                await db[COLLECTION].insert_one({
                    "_id": key, "id": key, "barn_id": barn_id, "horse_id": horse_id, "visit_id": visit_id,
                    "result_version": result_version, "retracted": True, "previous_versions": [],
                    "source": {"system": "provider_visit", "source_id": visit_id}, "recorded_at": now})
            except DuplicateKeyError:
                continue  # the completion raced in: judge again
            return {"entry": view(await db[COLLECTION].find_one({"_id": key})), "retracted": True}
        version = int(prior.get("result_version") or 0)
        if version > result_version:
            return {"entry": view(prior), "retracted": False}
        moved = await db[COLLECTION].update_one(
            {"_id": key, "result_version": prior.get("result_version")},
            {"$set": {"retracted": True, "result_version": result_version, "updated_at": now, "approved_words": None}})
        if moved.matched_count:
            return {"entry": view(await db[COLLECTION].find_one({"_id": key})), "retracted": True}
    raise HTTPException(409, {"code": "provider_visit_entry_busy", "message": "This visit's entry is changing; retry."})


def _share_bad(code: str, message: str) -> HTTPException:
    return HTTPException(409, {"code": code, "message": message})


async def share_approved_words(db, *, barn_id: str, visit_id: str, horse_id: str, result_version: int,
                               approval: Dict[str, Any], words: Dict[str, Any]) -> Dict[str, Any]:
    """Providers recorded the owner's approval of this horse's result version: keep the provider's words on the
    entry at exactly that version. A different version, or a retracted entry, is refused (Providers moves an
    approval to a correction that leaves the words unchanged, and sends it again at that version). The same approval again is a replay; another approval while one stands is refused; an approval
    that was withdrawn, even before this call arrived, is refused for good, so no retry brings the words back."""
    barn_id, horse_id, visit_id = _id(barn_id, "barn_id"), _id(horse_id, "horse_id"), _id(visit_id, "visit_id")
    if not isinstance(result_version, int) or isinstance(result_version, bool) or result_version < 1:
        raise _bad("result_version must be a whole number from 1.")
    if not isinstance(approval, dict) or set(approval) - {"approval_id", "approved_by", "acting_for", "approved_at"}:
        raise _bad("approval names approval_id, approved_by, acting_for and approved_at only.")
    approval_id = _id(approval.get("approval_id"), "approval.approval_id")
    approved_by = _id(approval.get("approved_by"), "approval.approved_by")
    acting_for = approval.get("acting_for")
    if acting_for is not None:
        acting_for = _id(acting_for, "approval.acting_for")
    approved_at = _instant(approval.get("approved_at"), "approval.approved_at")
    if not isinstance(words, dict) or set(words) - set(WORD_LIMITS):
        raise _bad(f"words are {', '.join(WORD_LIMITS)} only.")
    clean = {k: _text(words.get(k), k, limit, required=False) for k, limit in WORD_LIMITS.items()}
    if not any(clean.values()):
        raise _bad("There are no words to share.")
    shared = {"approval_id": approval_id, "approved_by": approved_by, "acting_for": acting_for,
              "approved_at": approved_at, "result_version": result_version, **clean}
    key = _key(barn_id, visit_id, horse_id)
    for _ in range(3):
        if await _withdrawn(db, barn_id, visit_id, horse_id, approval_id):
            raise _share_bad("provider_visit_approval_withdrawn", "This approval was withdrawn.")
        prior = await db[COLLECTION].find_one({"_id": key, "barn_id": barn_id})
        if prior is None:
            raise HTTPException(404, "This visit is not in the horse's care ledger")
        if approval_id in (prior.get("withdrawn_approval_ids") or []):
            raise _share_bad("provider_visit_approval_withdrawn", "This approval was withdrawn.")
        if prior.get("retracted"):
            raise _share_bad("provider_visit_retracted", "This result was taken out of the ledger.")
        if prior.get("result_version") != result_version:
            raise _share_bad("provider_visit_share_version_mismatch",
                             "The words approved belong to another version of this result.")
        current = prior.get("approved_words")
        if isinstance(current, dict) and current.get("result_version") == result_version:
            if all(current.get(k) == v for k, v in shared.items()):
                return {"entry": view(prior), "replayed": True}
            raise _share_bad("provider_visit_words_already_shared", "Words are already shared for this version.")
        rev = prior.get("words_rev")
        history = [*(prior.get("approved_words_history") or []),
                   {"event": "shared", "approval_id": approval_id, "approved_by": approved_by, "acting_for": acting_for,
                    "approved_at": approved_at, "result_version": result_version}]
        # Applied only to the revision read, so the event list rewritten here is the one that was read; and never
        # for a withdrawn approval, whatever landed in between.
        moved = await db[COLLECTION].update_one(
            {"_id": key, "words_rev": rev, "result_version": result_version, "retracted": {"$ne": True},
             "withdrawn_approval_ids": {"$nin": [approval_id]},
             "$or": [{"approved_words": None}, {"approved_words.result_version": {"$ne": result_version}}]},
            {"$set": {"approved_words": shared, "approved_words_history": history, "words_rev": (rev or 0) + 1}})
        if moved.matched_count:
            if await _withdrawn(db, barn_id, visit_id, horse_id, approval_id):
                # A withdrawal landed while this share was being written: it wins.
                await withdraw_approved_words(db, barn_id=barn_id, visit_id=visit_id, horse_id=horse_id,
                                              approval_id=approval_id, withdrawn_by="withdrawal_record")
                raise _share_bad("provider_visit_approval_withdrawn", "This approval was withdrawn.")
            return {"entry": view(await db[COLLECTION].find_one({"_id": key})), "replayed": False}
    raise HTTPException(409, {"code": "provider_visit_entry_busy", "message": "This visit's entry is changing; retry."})


def _withdrawal_key(barn_id: str, visit_id: str, horse_id: str, approval_id: str) -> str:
    raw = json.dumps(["provider_visit_word_withdrawal", barn_id, visit_id, horse_id, approval_id])
    return "cpw_" + hashlib.sha256(raw.encode()).hexdigest()[:32]


async def _withdrawn(db, barn_id: str, visit_id: str, horse_id: str, approval_id: str) -> bool:
    return await db[WITHDRAWALS].find_one({"_id": _withdrawal_key(barn_id, visit_id, horse_id, approval_id)}) is not None


async def withdraw_approved_words(db, *, barn_id: str, visit_id: str, horse_id: str, approval_id: str,
                                  withdrawn_by: str) -> Dict[str, Any]:
    """The owner side withdrew an approval: the words leave the entry; the approval and its withdrawal stay as
    events, without the words. The withdrawal is kept on its own record even when the approval is not (or not yet) on
    the entry, or the visit has no entry yet, so a share that arrives late, or a retry of one, is refused.
    Withdrawing again changes nothing."""
    barn_id, horse_id, visit_id = _id(barn_id, "barn_id"), _id(horse_id, "horse_id"), _id(visit_id, "visit_id")
    approval_id, withdrawn_by = _id(approval_id, "approval_id"), _id(withdrawn_by, "withdrawn_by")
    key = _key(barn_id, visit_id, horse_id)
    # First, the withdrawal itself, which needs no entry: it refuses this approval's share whenever it arrives.
    wkey = _withdrawal_key(barn_id, visit_id, horse_id, approval_id)
    if not await db[WITHDRAWALS].find_one({"_id": wkey}):
        from pymongo.errors import DuplicateKeyError
        try:
            await db[WITHDRAWALS].insert_one({"_id": wkey, "barn_id": barn_id, "visit_id": visit_id,
                                              "horse_id": horse_id, "approval_id": approval_id,
                                              "withdrawn_by": withdrawn_by,
                                              "withdrawn_at": datetime.now(timezone.utc).isoformat()})
        except DuplicateKeyError:
            pass  # the same withdrawal raced in
    for _ in range(3):
        prior = await db[COLLECTION].find_one({"_id": key, "barn_id": barn_id})
        if prior is None:
            return {"entry": None, "withdrawn": False}  # nothing on the ledger yet; the withdrawal still holds
        standing = (prior.get("approved_words") or {}).get("approval_id") == approval_id
        if approval_id in (prior.get("withdrawn_approval_ids") or []) and not standing:
            return {"entry": view(prior), "withdrawn": False}  # already withdrawn
        rev = prior.get("words_rev")
        change: Dict[str, Any] = {
            "withdrawn_approval_ids": sorted({*(prior.get("withdrawn_approval_ids") or []), approval_id}),
            "approved_words_history": [*(prior.get("approved_words_history") or []),
                                       {"event": "withdrawn", "approval_id": approval_id, "withdrawn_by": withdrawn_by,
                                        "withdrawn_at": datetime.now(timezone.utc).isoformat(),
                                        "words_were_shown": standing}],
            "words_rev": (rev or 0) + 1}
        if standing:
            change["approved_words"] = None
        moved = await db[COLLECTION].update_one({"_id": key, "barn_id": barn_id, "words_rev": rev}, {"$set": change})
        if moved.matched_count:
            return {"entry": view(await db[COLLECTION].find_one({"_id": key})), "withdrawn": standing}
    raise HTTPException(409, {"code": "provider_visit_entry_busy", "message": "This visit's entry is changing; retry."})
