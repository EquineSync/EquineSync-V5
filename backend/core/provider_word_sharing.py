"""The owner shares what a provider typed (FF-46-R008-F1), behind ``PROVIDER_FEATURES=word_sharing``.

Founder, 31 Oct 2026 13:10Z: the provider's notes "should stay guarded and only be shared at owner's
approval". What a provider types on a result (``provider_visits.PROVIDER_WORDS``: notes, service performed,
remaining work) is read by the owner side, an active leasee and the provider; barn management and the
care ledger's readers see the structured rest only (#825). Here the owner side shares one result's words
with them. Design: providers-ff46-r008-f1-design-2026-10-31.md (lead and Care, 31 Oct 2026).

* **What.** One horse's result at one version, whole: the words the owner sees. A share stands only while
  its version is that horse's latest result and that result is completed.
* **A correction** (lead, 4 Nov 2026; ``follow_correction``, behind ``service_closure``). Approval is per result
  (lead L2) and attaches to that result's words. A correction that leaves them unchanged keeps the approval, which
  moves to the new version. One that changes them withdraws it, for good as any withdrawal is, they need a new
  approval, and every decider is told, with a link to the horse's page, where they can approve again.
* **Who.** The horse's deciders (``provider_dormancy.deciders``): a current adult owner, an owner named
  through an owner record, or a minor owner's verified guardian acting for the minor. Never the minor, an
  active leasee (lead L1), a payer or account link, or the provider.
* **Where.** Barn management's ``/horses/{id}/provider-visits`` (``provider_visits.for_horse`` reads the
  standing share) and the horse's care ledger, through Care's ``share_approved_words`` (Care #832) while
  ``service_closure`` is on. A ledger entry written later picks the share up (``ledger_share``).
* **Withdrawal.** Any current decider withdraws; the words leave both places. Care keeps the withdrawal so a
  late or retried share of that approval is refused for good.
* **The provider is told** when the owner side shares their words or withdraws them, with no veto (lead L3). A
  withdrawal their own correction caused tells them nothing they don't know.

The words themselves are never copied here: the share record names the result version and who approved, and
the words stay on the visit's result.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from fastapi import HTTPException

from core import provider_features
from core import provider_visits as pv

FEATURE = "word_sharing"
COLLECTION = "provider_visit_word_shares"
# A share is written ``pending``, becomes ``active`` only once Care has answered, and ends ``withdrawn`` (or
# ``failed`` when the result moved on before the ledger took it). Only an active share shows anywhere.
PENDING, ACTIVE, WITHDRAWN, FAILED = "pending", "active", "withdrawn", "failed"
CORRECTION = "provider_correction"   # withdrawn_by when the provider's correction ended a share, not a person
_OPERATION = re.compile(r"^[A-Za-z0-9_-]{8,80}$")


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def ensure_indexes(db) -> None:
    # One pending-or-active share per horse's result version (``holds``); an operation id names one share ever.
    await db[COLLECTION].create_index(
        [("visit_id", 1), ("horse_id", 1), ("result_version", 1)], name="word_share_one_holding",
        unique=True, partialFilterExpression={"holds": True})
    await db[COLLECTION].create_index([("operation_id", 1)], name="word_share_operation", unique=True,
                                      partialFilterExpression={"operation_id": {"$type": "string"}})
    await db[COLLECTION].create_index([("visit_id", 1), ("horse_id", 1)], name="word_share_by_visit_horse")


def _latest(visit: Dict[str, Any], horse_id: str) -> Optional[Dict[str, Any]]:
    mine = [r for r in visit.get("results") or [] if r.get("horse_id") == horse_id]
    return max(mine, key=lambda r: r.get("version") or 0) if mine else None


def _version(visit: Dict[str, Any], horse_id: str, version: Any) -> Dict[str, Any]:
    return next((r for r in visit.get("results") or [] if r.get("horse_id") == horse_id
                 and r.get("version") == version), {})


def _words(result: Dict[str, Any]) -> Dict[str, Any]:
    return {k: result.get(k) for k in pv.PROVIDER_WORDS}


def _view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("id", "visit_id", "horse_id", "barn_id", "result_version", "status",
                                    "approved_at", "withdrawn_at")} | {"acting_for_minor": bool(row.get("acting_for"))}


async def standing(db, rows: Iterable[Dict[str, Any]], horse_id: str) -> Dict[str, Dict[str, Any]]:
    """The share that stands on each visit for this horse, by visit id: active, and on the horse's latest result
    while that result is completed. Empty while the switch is off."""
    rows = list(rows)
    if not enabled() or not rows:
        return {}
    latest = {r.get("id"): _latest(r, horse_id) for r in rows}
    shares = await db[COLLECTION].find(
        {"visit_id": {"$in": sorted(i for i in latest if i)}, "horse_id": horse_id, "status": ACTIVE},
        {"_id": 0}).to_list(500)
    out: Dict[str, Dict[str, Any]] = {}
    for share in shares:
        res = latest.get(share.get("visit_id"))
        if res and res.get("outcome") == "completed" and res.get("version") == share.get("result_version"):
            out[share["visit_id"]] = share
    return out


async def _visit_and_horse(db, visit_id: str, horse_id: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    visit = await db[pv.COLLECTION].find_one({"id": visit_id}, {"_id": 0}) if isinstance(visit_id, str) else None
    if not visit or horse_id not in (visit.get("horse_ids") or []):
        raise HTTPException(404, "Visit not found")
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    if not horse:
        raise HTTPException(404, "Visit not found")
    return visit, horse


async def _decider(db, user: Dict[str, Any], visit: Dict[str, Any], horse: Dict[str, Any]) -> Optional[str]:
    """Whom the user decides for on this horse (None for themselves); 404 unless they are one of its deciders,
    so a stranger learns nothing about the visit. The provider never decides for their own words."""
    from core.provider_dormancy import deciders
    who = await deciders(db, horse)
    if user.get("id") not in who or user.get("id") == visit.get("provider_user_id"):
        raise HTTPException(404, "Visit not found")
    return who[user["id"]]


def _care_code(exc: HTTPException) -> Optional[str]:
    return exc.detail.get("code") if isinstance(exc.detail, dict) else None


def _conflict(code: str, message: str) -> HTTPException:
    return HTTPException(409, {"code": code, "message": message})


async def _to_ledger(db, share: Dict[str, Any], words: Dict[str, Any]) -> str:
    """Give Care the share. ``absent`` while the visit has no ledger entry (``ledger_share`` adds it when one is
    written); any other refusal is Care's answer and is raised."""
    from core import provider_service_closure as sc
    if not sc.enabled():
        return "off"
    from core import care_provider_visits as care
    try:
        await care.share_approved_words(
            db, barn_id=share["barn_id"], visit_id=share["visit_id"], horse_id=share["horse_id"],
            result_version=share["result_version"],
            approval={"approval_id": share["id"], "approved_by": share["approved_by"],
                      "acting_for": share.get("acting_for"), "approved_at": share["approved_at"]},
            words=words)
    except HTTPException as exc:
        if exc.status_code == 404 and _care_code(exc) is None:
            return "absent"
        raise
    return "shared"


async def _holding(db, user_id: str, where: Dict[str, Any], operation_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """The share this request continues, if any: one with its operation id (in any state), or this decider's own
    pending-or-active share on the same version. Another decider's holding share, a reused operation id, or a
    withdrawn one is refused."""
    if operation_id:
        prior = await db[COLLECTION].find_one({"operation_id": operation_id}, {"_id": 0})
        if prior:
            if prior.get("approved_by") != user_id or any(prior.get(k) != v for k, v in where.items()):
                raise _conflict("provider_visit_operation_reused", "This visit has changed. Review it and try again.")
            if prior.get("status") == WITHDRAWN:
                raise _conflict("provider_visit_approval_withdrawn", "This share was withdrawn. Share again.")
            if prior.get("status") == FAILED:
                raise _conflict("provider_visit_share_version_mismatch",
                                "That is not this horse's latest result. Review the latest one.")
            return prior
    holder = await db[COLLECTION].find_one({**where, "holds": True}, {"_id": 0})
    if holder and holder.get("approved_by") != user_id:
        raise _conflict("provider_visit_words_already_shared", "These words are already shared.")
    return holder


async def share(db, user: Dict[str, Any], *, visit_id: str, horse_id: str, result_version: Any,
                operation_id: Optional[str] = None) -> Dict[str, Any]:
    """The owner side shares this horse's result at ``result_version``: the latest, completed result only."""
    if operation_id is not None and (not isinstance(operation_id, str) or not _OPERATION.fullmatch(operation_id)):
        raise HTTPException(422, "operation_id is 8 to 80 letters, digits, _ or -")
    if not isinstance(result_version, int) or isinstance(result_version, bool) or result_version < 1:
        raise HTTPException(422, "result_version must be a whole number from 1")
    visit, horse = await _visit_and_horse(db, visit_id, horse_id)
    acting_for = await _decider(db, user, visit, horse)
    await ensure_indexes(db)
    where = {"visit_id": visit_id, "horse_id": horse_id, "result_version": result_version}
    row = await _holding(db, user["id"], where, operation_id)
    latest = _latest(visit, horse_id)
    if not row:
        if visit.get("barn_id") != horse.get("barn_id"):   # its ledger entry is at the old barn, where nobody sees it
            raise _conflict("provider_visit_share_other_barn",
                            "This visit was at another barn, so there's no barn to share it with.")
        if not latest or latest.get("version") != result_version:
            raise _conflict("provider_visit_share_version_mismatch",
                            "That is not this horse's latest result. Review the latest one.")
        if latest.get("outcome") != "completed":
            raise _conflict("provider_visit_share_not_completed", "Only a completed result can be shared.")
        words = _words(latest)
        if not any(isinstance(v, str) and v.strip() for v in words.values()):
            raise HTTPException(422, {"code": "provider_visit_no_words", "message": "There are no words to share."})
        row = {"id": "pvws_" + uuid.uuid4().hex, **where, "status": PENDING, "holds": True,
               "barn_id": visit.get("barn_id"), "provider_user_id": visit.get("provider_user_id"),
               "fields": [k for k in pv.PROVIDER_WORDS if isinstance(words.get(k), str) and words[k].strip()],
               "approved_by": user["id"], "acting_for": acting_for, "approved_at": _now(),
               "operation_id": operation_id, "withdrawn_by": None, "withdrawn_at": None}
        from pymongo.errors import DuplicateKeyError
        try:
            await db[COLLECTION].insert_one(dict(row))
        except DuplicateKeyError:   # a concurrent share for this version or operation id won
            row = await _holding(db, user["id"], where, operation_id)
            if not row:
                raise _conflict("provider_visit_words_already_shared", "These words are already shared.")
    row.pop("_id", None)
    if not latest or latest.get("version") != result_version or latest.get("outcome") != "completed":
        # An earlier share on a result since corrected no longer stands; it is never replayed as if it did.
        raise _conflict("provider_visit_share_version_mismatch",
                        "That is not this horse's latest result. Review the latest one.")
    if row.get("status") == ACTIVE:
        # A retry, or an owner asking again because the ledger lost it: Care takes the same approval safely.
        return {"share": _view(row), "ledger": await ledger_share(db, visit, horse_id) or "replayed", "replayed": True}
    # Pending: Care first, then active. A failure leaves it pending, shown nowhere, and a retry resumes it.
    try:
        ledger = await _to_ledger(db, row, _words(_version(visit, horse_id, result_version)))
    except HTTPException as exc:
        if _care_code(exc) not in ("provider_visit_share_version_mismatch", "provider_visit_retracted"):
            raise
        fresh = await db[pv.COLLECTION].find_one({"id": visit_id}, {"_id": 0}) or {}
        now_latest = _latest(fresh, horse_id) or {}
        if now_latest.get("version") == result_version and now_latest.get("outcome") == "completed":
            ledger = "behind"   # the ledger has not caught up with this result; its next write takes the share
        else:   # the result moved on: nothing was shared
            await db[COLLECTION].update_one({"id": row["id"], "status": PENDING},
                                            {"$set": {"status": FAILED}, "$unset": {"holds": ""}})
            raise
    moved = await db[COLLECTION].find_one_and_update(
        {"id": row["id"], "status": PENDING}, {"$set": {"status": ACTIVE, "activated_at": _now()}},
        projection={"_id": 0}, return_document=True)
    if not moved:   # withdrawn while Care was answering, or another retry activated it
        again = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0}) or {}
        if again.get("status") != ACTIVE:
            raise _conflict("provider_visit_approval_withdrawn", "This share was withdrawn. Share again.")
        return {"share": _view(again), "ledger": ledger, "replayed": True}
    await _tell_provider(db, moved, horse, shared=True)
    if ledger in ("absent", "behind"):
        # The ledger may have caught up while this share was pending (its heal skips pending shares): try again.
        try:
            again = await ledger_share(db, await db[pv.COLLECTION].find_one({"id": visit_id}, {"_id": 0}) or {},
                                       horse_id)
        except Exception:   # the share stands and the provider was told; the ledger's next write takes it
            logging.getLogger(__name__).exception("Word share %s: ledger retry failed", moved.get("id"))
            again = None
        ledger = "shared" if again == "shared" else ledger   # still behind or absent: its next write takes it
    return {"share": _view(moved), "ledger": ledger, "replayed": False}


async def withdraw(db, user: Dict[str, Any], *, visit_id: str, horse_id: str) -> Dict[str, Any]:
    """Any current decider withdraws the share on this horse's part of the visit. Care first: its withdrawal is
    kept even before a ledger entry exists and repeats safely, so a failure here changes nothing and a retry
    finishes the job; asking again re-sends Care the last withdrawal."""
    visit, horse = await _visit_and_horse(db, visit_id, horse_id)
    await _decider(db, user, visit, horse)
    from core import care_provider_visits as care
    row = await db[COLLECTION].find_one({"visit_id": visit_id, "horse_id": horse_id, "holds": True}, {"_id": 0},
                                        sort=[("result_version", -1)])
    if not row:
        last = await db[COLLECTION].find_one({"visit_id": visit_id, "horse_id": horse_id, "status": WITHDRAWN},
                                             {"_id": 0}, sort=[("withdrawn_at", -1)])
        if not last:
            raise HTTPException(404, "Nothing is shared for this visit")
        await care.withdraw_approved_words(db, barn_id=last["barn_id"], visit_id=visit_id, horse_id=horse_id,
                                           approval_id=last["id"], withdrawn_by=last.get("withdrawn_by") or user["id"])
        return {"share": _view(last), "withdrawn": False, "was_shown": False}   # already withdrawn
    await care.withdraw_approved_words(db, barn_id=row["barn_id"], visit_id=visit_id, horse_id=horse_id,
                                       approval_id=row["id"], withdrawn_by=user["id"])
    change = {"status": WITHDRAWN, "withdrawn_by": user["id"], "withdrawn_at": _now()}
    # An earlier approval a correction never reached ends too: stopping means all of it.
    older = await db[COLLECTION].find({"visit_id": visit_id, "horse_id": horse_id, "holds": True,
                                       "id": {"$ne": row["id"]}}, {"_id": 0}).to_list(50)
    for other in older:
        await care.withdraw_approved_words(db, barn_id=other["barn_id"], visit_id=visit_id, horse_id=horse_id,
                                           approval_id=other["id"], withdrawn_by=user["id"])
        await db[COLLECTION].update_one({"id": other["id"], "holds": True}, {"$set": change, "$unset": {"holds": ""}})
    before = await db[COLLECTION].find_one_and_update(
        {"id": row["id"], "holds": True}, {"$set": change, "$unset": {"holds": ""}},
        projection={"_id": 0}, return_document=False)
    if not before:
        again = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0}) or row
        return {"share": _view(again), "withdrawn": False, "was_shown": False}   # another decider withdrew it first
    after = {**{k: v for k, v in before.items() if k != "holds"}, **change}
    # As it stood when withdrawn (a retry may have activated it while Care answered): the provider told of the
    # share is told of its end; a share that never stood was never announced.
    was_shown = before.get("status") == ACTIVE
    if was_shown:
        await _tell_provider(db, after, horse, shared=False)
    return {"share": _view(after), "withdrawn": True, "was_shown": was_shown}


async def ledger_share(db, visit: Dict[str, Any], horse_id: str) -> Optional[str]:
    """After the care ledger records this horse's result (``provider_service_closure.sync_ledger``): give it the
    active share on that version, if any. Safe to repeat (Care replays the same approval); a pending share is
    its own request's to finish. Care's refusals are answers, never retried here."""
    if not enabled():
        return None
    latest = _latest(visit, horse_id)
    if not latest or latest.get("outcome") != "completed":
        return None
    row = await db[COLLECTION].find_one({"visit_id": visit.get("id"), "horse_id": horse_id,
                                         "result_version": latest.get("version"), "status": ACTIVE}, {"_id": 0})
    if not row:
        return None
    try:
        return await _to_ledger(db, row, _words(latest))
    except HTTPException as exc:
        code = _care_code(exc)
        if code:
            logging.getLogger(__name__).warning("Care refused word share %s: %s", row.get("id"), code)
            return code
        raise


async def follow_correction(db, visit: Dict[str, Any], horse_id: str) -> List[Tuple[str, str]]:
    """After a provider writes a horse's result, before the care ledger hears of it
    (``provider_service_closure.sync_ledger``, which is what keeps this behind ``service_closure``): every active share
    on an earlier version follows the words. Returns what happened, as (``kept`` or ``withdrawn``, share id).

    A share is kept only if no version since it has changed its words, so a change is never forgotten because a later
    one put the words back, even if the write that made it never got here; and only if no later approval exists, in any
    state but failed, so one left over from a race can't outlive an approval the owner has since withdrawn. Anything else
    ends. So a write that stopped part way is finished by the next one, a retry or a new correction. Care clears the
    entry's words on a new version either way; ``ledger_share`` then gives a kept approval back at that version."""
    if not enabled():
        return []
    latest = _latest(visit, horse_id)
    if not latest:
        return []
    shares = await db[COLLECTION].find({"visit_id": visit.get("id"), "horse_id": horse_id}, {"_id": 0}) \
        .sort("result_version", -1).to_list(200)
    rows = [s for s in shares if s.get("status") == ACTIVE and s.get("result_version") < latest.get("version")]
    if not rows:
        return []
    from core import care_provider_visits as care
    results = [r for r in visit.get("results") or [] if r.get("horse_id") == horse_id]
    done: List[Tuple[str, str]] = []
    for row in rows:
        approved = _words(_version(visit, horse_id, row.get("result_version")))
        unchanged = all(_words(r) == approved for r in results if (r.get("version") or 0) > row.get("result_version"))
        latest_approval = not any(s.get("result_version") > row.get("result_version") and s.get("status") != FAILED
                                  for s in shares)   # a failed share was never shown, and so never withdrawn
        if unchanged and latest_approval \
                and not await db[care.WITHDRAWALS].find_one({"approval_id": row["id"]}, {"_id": 1}):
            kept = await _carry(db, row, latest.get("version"))
            if kept is not None:
                done.extend([("kept", row["id"])] if kept else [])
                continue
        await care.withdraw_approved_words(db, barn_id=row["barn_id"], visit_id=row["visit_id"], horse_id=horse_id,
                                           approval_id=row["id"], withdrawn_by=CORRECTION)
        ended = await db[COLLECTION].update_one(
            {"id": row["id"], "status": ACTIVE},
            {"$set": {"status": WITHDRAWN, "withdrawn_by": CORRECTION, "withdrawn_at": _now(),
                      "ended_by_version": latest.get("version")}, "$unset": {"holds": ""}})
        if ended.modified_count:
            done.append(("withdrawn", row["id"]))
            if latest_approval and not unchanged:   # the words the owner approved changed; a leftover ends quietly
                await _tell_deciders(db, visit, row, horse_id, latest)
    return done


async def _carry(db, row: Dict[str, Any], version: int) -> Optional[bool]:
    """Move an active share to ``version``. False if another write moved or ended it meanwhile (if moved, the next
    write to this result takes it on); None if another approval already holds that version, so it has no place to go."""
    from pymongo.errors import DuplicateKeyError
    try:
        moved = await db[COLLECTION].update_one(
            {"id": row["id"], "status": ACTIVE, "result_version": row["result_version"]},
            {"$set": {"result_version": version, "carried_at": _now()},
             "$push": {"carried_from": row["result_version"]}})
    except DuplicateKeyError:
        return None
    return bool(moved.modified_count)


def _can_be_shared(result: Dict[str, Any]) -> bool:
    words = any(isinstance(result.get(k), str) and result[k].strip() for k in pv.PROVIDER_WORDS)
    return words and result.get("outcome") == "completed"


async def _tell_deciders(db, visit: Dict[str, Any], row: Dict[str, Any], horse_id: str, latest: Dict[str, Any]) -> None:
    """Each decider but the provider hears that the shared words changed, and none of the words, and what they can do
    now, by the tests ``owner_choices`` applies: a result that can't be shared, or a visit at a barn the horse has left,
    has nothing to decide. Co-owners hear it too, so the words fit whoever approved. The notice names the horse's
    current barn, which isn't the one the words were shared with after a move. The approval has already ended; a lost
    notice is logged, never a failed result, and never costs the next decider theirs."""
    try:
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        from core.provider_dormancy import deciders
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0}) or {}
        name = horse.get("name") or "your horse"
        provider = visit.get("provider_name") or ""   # an email stands in for a missing name, and isn't for a bell
        provider = "Your provider" if not provider or "@" in provider else provider
        here = visit.get("barn_id") == horse.get("barn_id")
        next_step = ("Review it to decide whether to share it." if here and _can_be_shared(latest)
                     else "Review it on the horse's page.")
        barn = "the barn" if here else "a previous barn"
        now = _now()
        who = await deciders(db, horse)
    except Exception:
        logging.getLogger(__name__).exception("Word-approval notice failed for %s", row.get("id"))
        return
    for user_id in who:
        if user_id == visit.get("provider_user_id"):
            continue
        try:
            await in_app_notices.insert_one(db, {
                "id": str(uuid.uuid4()), "user_id": user_id, "barn_id": horse.get("barn_id") or row.get("barn_id"),
                "event_id": row["id"],
                "event_type": "provider_visit.words_approval_ended", "category": "providers",
                "title": f"{provider} corrected their notes on {name}",
                "summary": f"{provider} corrected what was shared with {barn} about {name}, so it's no longer shared. "
                           f"{next_step}",
                "link": f"/owner/horses/{horse_id}#provider-visits", "link_label": "Review", "task_id": None,
                "subject_horse_ids": [horse_id], "occurred_at": now, "read_at": None, "created_at": now})
        except Exception:
            logging.getLogger(__name__).exception("Word-approval notice failed for %s", row.get("id"))


async def owner_choices(db, user: Dict[str, Any], horse: Dict[str, Any], items: List[Dict[str, Any]]) -> None:
    """On the owner side's read of a horse's visits: what stands on each visit's latest result and what this person
    may do about it, so the page never works it out. What the barn sees is what its Care Ledger holds, the screen its
    staff read, whatever the switches or an approval's row say: ``shared`` means these words, ``earlier_shown`` an
    earlier version's (a correction the ledger never took), and ``on_hold`` an approval showing nothing. Sharing is on
    offer only where it would show there: with the ledger on, and an entry for this version at the barn the horse is
    in now. Withdrawing stays open with the switch off, as its route does, so shared words can always be taken back."""
    if not items:
        return
    from core import care_provider_visits as care, provider_service_closure as sc
    from core.provider_dormancy import deciders
    who = await deciders(db, horse)
    ids = [i.get("id") for i in items]
    held = await db[COLLECTION].find({"visit_id": {"$in": ids}, "horse_id": horse.get("id"), "holds": True},
                                     {"_id": 0}).to_list(500)
    entries = await db[care.COLLECTION].find({"visit_id": {"$in": ids}, "horse_id": horse.get("id"),
                                              "barn_id": horse.get("barn_id")}, {"_id": 0}).to_list(500)
    shown = {e.get("visit_id"): e.get("result_version") for e in entries if care.shared_words(e)}
    entered = {(e.get("visit_id"), e.get("result_version")) for e in entries if not e.get("retracted")}
    for item in items:
        mine = [r for r in held if r.get("visit_id") == item.get("id")]
        result = item.get("result") or {}
        decides = user.get("id") in who and user.get("id") != item.get("provider_user_id")
        here = [r for r in mine if r.get("result_version") == result.get("version")]
        showing = item.get("id") in shown
        shared = showing and shown[item.get("id")] == result.get("version")
        # Another decider's share still being finished holds this version; your own is yours to finish.
        taken = any(r.get("approved_by") != user.get("id") for r in here)
        item["word_share"] = {"shared": shared,
                              "earlier_shown": showing and not shared,
                              "can_share": bool(enabled() and sc.enabled() and decides and not shared and not taken
                                                and (item.get("id"), result.get("version")) in entered
                                                and _can_be_shared(result)),
                              "can_withdraw": bool(decides and mine),
                              "on_hold": bool(mine) and not showing}   # approved, and showing nothing


async def _tell_provider(db, row: Dict[str, Any], horse: Dict[str, Any], *, shared: bool) -> None:
    """A notice to the provider (lead L3): no veto, and no word of who approved beyond the role."""
    provider_id = row.get("provider_user_id")
    if not provider_id:
        return
    name = horse.get("name") or "a horse"
    who = "the owner's guardian" if row.get("acting_for") else "the owner"
    title = (f"Your visit notes for {name} were shared with the barn" if shared
             else f"Your visit notes for {name} are no longer shared")
    summary = (f"{who.capitalize()} shared what you wrote on this visit with the barn."
               if shared else f"{who.capitalize()} withdrew the sharing of what you wrote on this visit.")
    now = _now()
    try:
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.insert_one(db, {
            "id": str(uuid.uuid4()), "user_id": provider_id, "barn_id": row.get("barn_id"), "event_id": row["id"],
            "event_type": "provider_visit.words_shared" if shared else "provider_visit.words_withdrawn",
            "category": "providers", "title": title, "summary": summary, "link": "/service-provider/visits",
            "link_label": "Open visits", "task_id": None, "subject_horse_ids": [row.get("horse_id")],
            "occurred_at": now, "read_at": None, "created_at": now})
    except Exception:   # the share stands; a lost notice is logged, never a failed share
        logging.getLogger(__name__).exception("Word-sharing notice failed for %s", row.get("id"))


def apply_standing(items: List[Dict[str, Any]], originals: Dict[str, List[Dict[str, Any]]],
                   shares: Dict[str, Dict[str, Any]]) -> None:
    """Put the shared words back on the stripped view of each visit with a standing share: on its latest result
    and that version's history entry only, marked as shared by the owner side."""
    for item in items:
        share = shares.get(item.get("id"))
        if not share:
            continue
        full = {r.get("version"): r for r in originals.get(item.get("id")) or []}
        source = full.get(share["result_version"])
        if not source:
            continue
        mark = {"shared_by": "owner", "approved_at": share.get("approved_at"),
                "acting_for_minor": bool(share.get("acting_for"))}
        for entry in [item.get("result"), *(item.get("result_history") or [])]:
            if isinstance(entry, dict) and entry.get("version") == share["result_version"]:
                entry.update({k: source.get(k) for k in pv.PROVIDER_WORDS})
                entry["shared_words"] = mark
