"""Providers Phase 4a (founder 14b and 20a–20c, 9 Nov 2026): a provider's recommendation on a horse they serve.

A provider may recommend a change to a horse's care. It never changes active care by itself (20c): the owner side
decides, with barn management too where barn staff carry the change out (20a; lead, 9 Nov 2026), and an accepted
medication becomes an order only through Care's own path, never a dose (20b; Phase 4c). This module is the record and
the provider's side of it: making one, reading their own with its status, and withdrawing one (20c). 4b adds deciding:
the owner side (an owner, or a minor owner's verified guardian: core/horse_ledger_grants.decides_as_owner) accepts or
declines, and barn management does too for the kinds barn staff carry out. Any decline ends it; it is accepted once every
side it needs has accepted. A decline may say why, and the provider reads those words, never who wrote them. Accepting
changes no care here (4c makes a medication order through Care, by a manager's own action). A provider declined may ask
again for that kind on that horse only after their next completed visit with it (20f; any visit mode counts).

Behind PROVIDER_FEATURES=provider_recommendations (every route is 404 while it is off). A recommendation records who
made it and their practice as they were then (14a, core/authorship.author_snapshot), as a visit does.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import provider_features
from core.provider_access import is_provider_user, require_provider_horse_access

FEATURE = "provider_recommendations"
COLLECTION = "provider_recommendations"
OPEN, ACCEPTED, DECLINED, WITHDRAWN = "open", "accepted", "declined", "withdrawn"
# A duplicate horse profile was merged into one that already had the same provider's open recommendation of this kind:
# this one closed into that one (core/horse_merge_registry.KEYED_BY_HORSE; lead, 9 Nov 2026).
MERGED = "merged"
# What a provider may recommend. Barn staff carry out the first five, so barn management decides those too; exercise
# and training are the owner side's alone, and the horse's trainer is told (lead, 9 Nov 2026, for 20a).
KINDS = ("medication", "feed", "turnout", "handling", "restriction", "exercise", "training")
BARN_WORK = frozenset({"medication", "feed", "turnout", "handling", "restriction"})
KIND_LABELS = {"medication": "Medication", "feed": "Feed", "turnout": "Turnout", "handling": "Handling",
               "restriction": "Stall rest or rehab restriction", "exercise": "Exercise", "training": "Training"}
TEXT_LIMIT = 2000
# A medication is recommended in the fields Care's order takes (core/medication_orders, #1304), so accepting it can
# become an order without anyone retyping it. Care validates them again when the order is made (4c).
MEDICATION_FIELDS = ("name", "dosage", "frequency", "route", "start_date", "end_date")
MEDICATION_REQUIRED = ("name", "dosage", "frequency")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# The provider's own view: never the decision trail's people (a grant may hide who owns the horse).
PROVIDER_FIELDS = ("id", "horse_id", "horse_name", "kind", "text", "medication", "status", "created_at", "decided_at",
                   "withdrawn_at", "decline_explanation", "merged_at")


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index("id", unique=True, name="provider_recommendations_id")
    # One open recommendation of a kind per provider per horse (20c: it stays open until decided or withdrawn).
    await db[COLLECTION].create_index("open_key", unique=True, name="provider_recommendations_one_open",
                                      partialFilterExpression={"open_key": {"$type": "string"}})
    await db[COLLECTION].create_index([("provider_user_id", 1), ("created_at", -1)], name="provider_recommendations_mine")
    await db[COLLECTION].create_index([("horse_id", 1), ("created_at", -1)], name="provider_recommendations_by_horse")


def _text(value: Any, field: str, limit: int, *, required: bool = False) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise HTTPException(422, f"{field} is required.")
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise HTTPException(422, f"{field} is text of at most {limit} characters.")
    return value.strip()


def _medication(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise HTTPException(422, "A medication recommendation names the medication, its dosage and how often.")
    unknown = set(value) - set(MEDICATION_FIELDS)
    if unknown:
        raise HTTPException(422, f"medication takes only: {', '.join(MEDICATION_FIELDS)}.")
    out: Dict[str, Any] = {}
    for key in MEDICATION_FIELDS:
        text = _text(value.get(key), f"medication.{key}", 200, required=key in MEDICATION_REQUIRED)
        if text is not None:
            if key in ("start_date", "end_date") and not _DAY.match(text):
                raise HTTPException(422, f"medication.{key} is a date (YYYY-MM-DD).")
            out[key] = text
    if out.get("start_date") and out.get("end_date") and out["end_date"] < out["start_date"]:
        raise HTTPException(422, "medication.end_date is on or after its start date.")
    return out


def provider_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in PROVIDER_FIELDS} | {"kind_label": KIND_LABELS.get(row.get("kind"), row.get("kind")),
                                                       "barn_decides": row.get("kind") in BARN_WORK,
                                                       # 4c: whether the barn made it an order; never which order or who
                                                       "on_medication_list": bool(row.get("order"))}


async def create(db, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """A provider recommends a change on a horse they currently serve (their grant or assignment)."""
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    kind = body.get("kind")
    if kind not in KINDS:
        raise HTTPException(422, f"kind must be one of: {', '.join(KINDS)}")
    horse = await require_provider_horse_access(db, user, body.get("horse_id"))
    await _may_ask_again(db, user, horse, kind)
    text = _text(body.get("text"), "text", TEXT_LIMIT, required=kind != "medication")
    medication = _medication(body.get("medication")) if kind == "medication" else None
    if kind != "medication" and body.get("medication") is not None:
        raise HTTPException(422, "Only a medication recommendation carries medication fields.")
    from core import provider_visits as pv   # at call time: harnesses stub core modules
    from core.authorship import author_snapshot
    author = await author_snapshot(db, user, org_name=await pv.practice_name(db, user))
    horse_id = horse.get("id")
    now = _now()
    row = {
        **author,
        "id": f"prec_{uuid.uuid4().hex[:24]}", "horse_id": horse_id, "horse_name": horse.get("name"),
        "barn_id": horse.get("barn_id"), "provider_user_id": user["id"], "kind": kind, "text": text,
        "medication": medication, "status": OPEN, "open_key": f"{user['id']}:{horse_id}:{kind}",
        "owner_decision": None, "management_decision": None, "decided_at": None, "withdrawn_at": None,
        "decline_explanation": None, "created_at": now, "updated_at": now, "version": 1,
    }
    await ensure_indexes(db)
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:
        raise HTTPException(409, f"You already have an open {KIND_LABELS[kind].lower()} recommendation for this horse. "
                                 "Withdraw it first, or wait for a decision.") from None
    return provider_view(row)


async def mine(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The provider's own recommendations with their status (20c), newest first."""
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    rows = await db[COLLECTION].find({"provider_user_id": user.get("id")}, {"_id": 0}).sort("created_at", -1).to_list(200)
    return [provider_view(r) for r in rows]


async def withdraw(db, user: Dict[str, Any], recommendation_id: str) -> Dict[str, Any]:
    """The provider may withdraw their own open recommendation (20c). A decided one stays as decided."""
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    if not isinstance(recommendation_id, str):
        raise HTTPException(404, "Recommendation not found")
    now = _now()
    done = await db[COLLECTION].update_one(
        {"id": recommendation_id, "provider_user_id": user.get("id"), "status": OPEN},
        {"$set": {"status": WITHDRAWN, "withdrawn_at": now, "updated_at": now, "open_key": None}, "$inc": {"version": 1}})
    row = await db[COLLECTION].find_one({"id": recommendation_id, "provider_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Recommendation not found")
    if not done.modified_count:
        raise HTTPException(409, "This recommendation has already been decided, withdrawn or combined with another.")
    return provider_view(row)


async def tell_merged(db, recommendation_id: str) -> None:
    """After a horse merge closed this recommendation into the provider's open one on the kept horse: tell the provider,
    once (a stable id), then mark it told. Only while the feature is on, since the page it points to is off otherwise;
    until then it stays untold and the merge sweep (core/horse_merge_run.sweep) tells them once it is on."""
    if not enabled():
        return
    row = await db[COLLECTION].find_one({"id": recommendation_id, "status": MERGED},
                                        {"_id": 0, "provider_user_id": 1, "barn_id": 1, "kind": 1, "horse_name": 1,
                                         "merged_into": 1})
    if not row:
        return
    held = await db[COLLECTION].find_one({"id": row.get("merged_into")}, {"_id": 0, "horse_id": 1, "horse_name": 1}) or {}
    kind = KIND_LABELS.get(row.get("kind"), "care").lower()
    horse = held.get("horse_name") or row.get("horse_name") or "a horse"
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    now = _now()
    notice_id = f"prec_merged_{recommendation_id}"
    try:
        await in_app_notices.insert_one(db, {
            "_id": notice_id, "id": notice_id, "user_id": row.get("provider_user_id"), "barn_id": row.get("barn_id"),
            "event_id": recommendation_id,
            "event_type": "provider.recommendation.merged", "category": "providers",
            "title": f"Two of your {kind} recommendations for {horse} were combined",
            # Only what was true when the merge committed: the one it closed into may be decided or withdrawn by the time
            # a late notice (the sweep) is read, so this never says it is still open.
            "summary": (f"The barn merged a duplicate profile into {horse}'s. You already had an open {kind} "
                        f"recommendation for {horse}, so the one on the duplicate was combined into it."),
            "link": "/service-provider/recommendations", "link_label": "Open", "task_id": None,
            "subject_horse_ids": [h for h in (held.get("horse_id"),) if h], "occurred_at": now, "read_at": None,
            "created_at": now})
    except DuplicateKeyError:
        pass   # told already
    except Exception:  # noqa: BLE001 - the close stands; the sweep tries again
        logging.getLogger(__name__).exception("Merged-recommendation notice failed for %s", recommendation_id)
        return
    await db[COLLECTION].update_one({"id": recommendation_id, "merge_told": False}, {"$set": {"merge_told": True}})


# ---- 4b: deciding (founder 20a, 20c, 20f; lead, 9 Nov 2026) ------------------------------------------------------------

OWNER_SIDE, MANAGEMENT_SIDE = "owner", "management"
SIDES = (OWNER_SIDE, MANAGEMENT_SIDE)
EXPLANATION_LIMIT = 1000
# What a decider reads: the provider and their practice as they were when they made it (14a), never their account id.
DECIDER_FIELDS = ("id", "horse_id", "horse_name", "kind", "text", "medication", "status", "created_at", "decided_at",
                  "decline_explanation", "created_by_name", "created_by_role", "created_by_org")


def _decision_view(decision: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    return {k: decision.get(k) for k in ("decision", "at", "by_name", "as_role")} if decision else None


def _one_person_both(row: Dict[str, Any]) -> bool:
    """The same person decided as the owner side and as barn management (lead, 9 Nov 2026, reading 20a)."""
    owner, management = row.get("owner_decision") or {}, row.get("management_decision") or {}
    return bool(owner.get("by_user_id")) and owner.get("by_user_id") == management.get("by_user_id")


def needs(row: Dict[str, Any]) -> tuple:
    """The sides whose acceptance it needs: the owner side always, and management where barn staff carry it out."""
    return SIDES if row.get("kind") in BARN_WORK else (OWNER_SIDE,)


def _when(value: Any) -> Optional[datetime]:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None
    return moment.replace(tzinfo=moment.tzinfo or timezone.utc) if moment else None


def current_decision(row: Dict[str, Any], horse: Dict[str, Any], side: str) -> Optional[Dict[str, Any]]:
    """A side's decision while it still stands for the horse as it is now (the stamps
    core/care_health_review_grant.changed_since reads). Management's is the barn the horse is at now: made at another
    barn, or before the horse's latest move (A to B and back to A brings nothing back), it isn't this barn's. The owner
    side's is the owners the horse has now: made before an ownership change, it isn't theirs."""
    made = row.get(f"{side}_decision")
    if not made:
        return None
    at = _when(made.get("at"))
    if side == MANAGEMENT_SIDE:
        if made.get("barn_id") != horse.get("barn_id"):
            return None
        changed = _when(horse.get("moved_at"))
    else:
        changed = _when(horse.get("ownership_transfer_last_at"))
    return None if changed and (at is None or at <= changed) else made   # at the change itself lapses, as changed_since


def as_of(row: Dict[str, Any], horse: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """While it is open, each side's decision as it stands for the horse now; decided ones keep their history."""
    if row.get("status") != OPEN or not horse:
        return row
    return {**row, **{f"{s}_decision": current_decision(row, horse, s) for s in SIDES}}


def decider_view(row: Dict[str, Any], side: str, viewer_id: Optional[str] = None,
                 horse: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Each side sees the other's decision (20a), and whether it may decide now. Someone who holds both roles decides
    each side as its own, explicit decision (lead, 9 Nov 2026): ``also_decided_other_side`` lets the second screen say
    so, and one click never counts for both. ``horse`` is the horse as it is now (as_of)."""
    row = as_of(row, horse)
    other = next((s for s in needs(row) if s != side), None)
    can = row.get("status") == OPEN and side in needs(row) and not row.get(f"{side}_decision")
    return {**{k: row.get(k) for k in DECIDER_FIELDS},
            "kind_label": KIND_LABELS.get(row.get("kind"), row.get("kind")), "barn_decides": row.get("kind") in BARN_WORK,
            "owner_decision": _decision_view(row.get("owner_decision")),
            "management_decision": _decision_view(row.get("management_decision")),
            "can_decide": can,
            # 4c: an accepted medication becomes Care's order only by management's own action, and only while both
            # acceptances still stand for the horse now: its owners (lead, 10 Nov 2026) and this barn (create_order).
            "order": ({k: (row.get("order") or {}).get(k) for k in ("id", "at")} if row.get("order") else None),
            "can_order": bool(side == MANAGEMENT_SIDE and row.get("kind") == "medication"
                              and row.get("status") == ACCEPTED and not row.get("order")
                              and horse is not None and horse.get("lifecycle_state") != "merged"
                              and current_decision(row, horse, OWNER_SIDE) is not None
                              and current_decision(row, horse, MANAGEMENT_SIDE) is not None),
            "also_decided_other_side": bool(can and other and viewer_id
                                            and (row.get(f"{other}_decision") or {}).get("by_user_id") == viewer_id)}


async def _owner_horse(db, user: Dict[str, Any], horse_id: Any) -> Dict[str, Any]:
    from core import horse_ledger_grants as hlg   # at call time: harnesses stub core modules
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0}) if isinstance(horse_id, str) else None
    if not horse or not await hlg.decides_as_owner(db, user, horse):
        raise HTTPException(404, "Horse not found")
    return horse


async def _management_horse(db, user: Dict[str, Any], horse_id: Any) -> Dict[str, Any]:
    from core.barn_scope import is_barn_management
    from core.horse_scope import horse_read_filter
    if not is_barn_management(user) or not isinstance(horse_id, str):
        raise HTTPException(404, "Horse not found")
    horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


async def _side_horse(db, user: Dict[str, Any], side: str, horse_id: Any) -> Dict[str, Any]:
    if side not in SIDES:
        raise HTTPException(422, f"side must be one of: {', '.join(SIDES)}")
    return await (_owner_horse if side == OWNER_SIDE else _management_horse)(db, user, horse_id)


async def for_horse(db, user: Dict[str, Any], horse_id: str, side: str) -> List[Dict[str, Any]]:
    """The horse's recommendations for one side to read and decide, newest first. Management reads only the kinds it
    decides: exercise and training are the owner side's alone. Management is the horse's barn now, wherever it was
    when the provider made it: the barn that would carry it out. A combined one (a horse merge) isn't shown."""
    horse = await _side_horse(db, user, side, horse_id)
    query: Dict[str, Any] = {"horse_id": horse["id"], "status": {"$ne": MERGED}}
    if side == MANAGEMENT_SIDE:
        # Open ones to decide, and decided ones made or decided here. A barn the horse has left keeps its own trail
        # (its staff names and decline words), as a move leaves staff names behind (core/horse_moves).
        here = horse.get("barn_id")
        query |= {"kind": {"$in": sorted(BARN_WORK)},
                  "$or": [{"status": OPEN}, {"barn_id": here}, {"management_decision.barn_id": here}]}
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(100)
    if side == OWNER_SIDE:
        # The owners the horse has now: open ones, and ones decided since the latest ownership change. An earlier
        # owner's decided history (their name, their decline words) stays theirs, as a move leaves a barn's behind.
        changed = _when(horse.get("ownership_transfer_last_at"))
        if changed:
            rows = [r for r in rows if r.get("status") == OPEN or ((_when(r.get("decided_at")) or changed) > changed)]
    return [decider_view(r, side, user.get("id"), horse) for r in rows]


async def decide(db, user: Dict[str, Any], recommendation_id: str, side: str, decision: str,
                 explanation: Optional[str]) -> Dict[str, Any]:
    """One side's decision. Any decline ends it; it is accepted once every side it needs has accepted. Each side
    decides once, and a decided recommendation is never re-opened."""
    if decision not in ("accept", "decline"):
        raise HTTPException(422, "decision must be accept or decline")
    if decision == "accept" and explanation not in (None, ""):
        raise HTTPException(422, "Only a decline carries an explanation.")
    words = _text(explanation, "explanation", EXPLANATION_LIMIT) if decision == "decline" else None
    row = await db[COLLECTION].find_one({"id": recommendation_id}, {"_id": 0}) if isinstance(recommendation_id, str) else None
    if not row:
        raise HTTPException(404, "Recommendation not found")
    try:
        horse = await _side_horse(db, user, side, row.get("horse_id"))
    except HTTPException as refused:
        if refused.status_code == 404:
            raise HTTPException(404, "Recommendation not found") from None
        raise
    if row.get("provider_user_id") == user.get("id"):
        raise HTTPException(403, "You can't decide your own recommendation.")
    if side not in needs(row):
        raise HTTPException(404, "Recommendation not found")   # management doesn't read the owner side's kinds
    if row.get("status") == OPEN and current_decision(row, horse, side):
        raise HTTPException(409, "This recommendation has already been decided, withdrawn or combined with another.")
    now = _now()
    from core import horse_ledger_grants as hlg
    from core.barn_scope import role_of
    # The side it was made for (its field) and the role it relied on (lead, 9 Nov 2026): on the owner side an owner in
    # their own right (named on the horse, or on an owner record it names) or else a minor owner's guardian, the same
    # split decides_as_owner makes; on management's, the barn role.
    if side == OWNER_SIDE:
        as_role = "owner" if await hlg.owns_in_own_right(db, user, horse) else "guardian"
    else:
        as_role = role_of(user)
    here = horse.get("barn_id")
    stamp = {"decision": "accepted" if decision == "accept" else "declined", "at": now, "by_user_id": user.get("id"),
             "by_name": user.get("full_name") or user.get("name") or None, "as_role": as_role, "barn_id": here}
    change: Dict[str, Any] = {f"{side}_decision": stamp, "updated_at": now}
    if decision == "decline":
        change |= {"status": DECLINED, "decided_at": now, "decline_explanation": words, "open_key": None}
    # Undecided, or decided by a decision that no longer stands (current_decision): replace exactly that one, so a
    # decision made meanwhile is never overwritten.
    lapsed = row.get(f"{side}_decision")
    undecided: Dict[str, Any] = {f"{side}_decision.at": lapsed.get("at")} if lapsed else {f"{side}_decision": None}
    done = await db[COLLECTION].update_one({"id": recommendation_id, "status": OPEN, **undecided},
                                           {"$set": change, "$inc": {"version": 1}})
    if not done.modified_count:
        raise HTTPException(409, "This recommendation has already been decided, withdrawn or combined with another.")
    if decision == "accept":
        # Whichever side accepts last finds every acceptance standing, in either order. It completes on exactly the
        # decisions it judged, so a change to either meanwhile leaves it open.
        fresh = await db[COLLECTION].find_one({"id": recommendation_id}, {"_id": 0}) or {}
        standing = {s: current_decision(fresh, horse, s) for s in needs(fresh)}
        if fresh.get("status") == OPEN and all(d and d.get("decision") == "accepted" for d in standing.values()):
            complete = {"id": recommendation_id, "status": OPEN,
                        **{f"{s}_decision.at": d["at"] for s, d in standing.items()},
                        **{f"{s}_decision.by_user_id": d["by_user_id"] for s, d in standing.items()}}
            await db[COLLECTION].update_one(complete, {"$set": {"status": ACCEPTED, "decided_at": now, "open_key": None,
                                                                "updated_at": now}, "$inc": {"version": 1}})
    return {**(await db[COLLECTION].find_one({"id": recommendation_id}, {"_id": 0}) or {}), "_horse": horse}


async def _may_ask_again(db, user: Dict[str, Any], horse: Dict[str, Any], kind: str) -> None:
    """20f: after a decline the provider may recommend that kind for that horse again only once they have completed a
    visit with it since. On that visit, their first result for the horse was recorded after the decline (a correction
    to an earlier visit's result is no new visit) and their latest result for it is still completed (a correction can
    undo one)."""
    declined = await db[COLLECTION].find({"provider_user_id": user.get("id"), "horse_id": horse.get("id"), "kind": kind,
                                          "status": DECLINED}, {"_id": 0, "decided_at": 1}).sort("decided_at", -1).to_list(1)
    if not declined or not declined[0].get("decided_at"):
        return
    since = declined[0]["decided_at"]
    visits = await db.provider_visits.find(
        {"provider_user_id": user.get("id"), "horse_ids": horse.get("id"), "status": {"$ne": "cancelled"},
         "results": {"$elemMatch": {"horse_id": horse.get("id"), "outcome": "completed", "recorded_at": {"$gt": since}}}},
        {"_id": 0, "results": 1}).sort("created_at", -1).to_list(50)
    for visit in visits:
        mine = sorted((r for r in visit.get("results") or [] if r.get("horse_id") == horse.get("id")),
                      key=lambda r: r.get("version") or 0)
        if mine and mine[-1].get("outcome") == "completed" and str(mine[0].get("recorded_at") or "") > since:
            return
    raise HTTPException(409, f"Your last {KIND_LABELS[kind].lower()} recommendation for this horse was declined. You can "
                             "recommend it again after your next completed visit with this horse.")


# ---- 4b notices (in_app_notices only; a lost notice is logged, never a failed decision) --------------------------------

def _trainer_summary(who: str, words: str) -> str:
    """The provider's words for the horse's trainer, who has no screen with them: whole, or plainly shortened and saying
    where the rest is (the owner side's panel shows it in full), never cut mid-sentence as if it were all."""
    if not words:
        return f"From {who}."
    whole = f"{who} recommended: {words}"
    if len(whole) <= 300:
        return whole
    tail = "… The owner has the full recommendation."
    return whole[:300 - len(tail)].rstrip() + tail


def _who(row: Dict[str, Any]) -> str:
    name = row.get("created_by_name") or "A provider"
    return f"{name} ({row['created_by_org']})" if row.get("created_by_org") else name


async def _write(db, *, uid: str, key: str, barn_id: Any, event: str, title: str, summary: str, link: str,
                 horse_id: Any, now: str, already_routed: bool = False) -> None:
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    notice_id = f"{key}:{uid}"
    await in_app_notices.update_one(db, {"id": notice_id}, {"$setOnInsert": {
        "id": notice_id, "user_id": uid, "barn_id": barn_id, "event_id": key, "event_type": event,
        "category": "providers", "title": title[:200], "summary": summary[:300], "link": link, "link_label": "Open",
        "task_id": None, "subject_horse_ids": [horse_id], "occurred_at": now, "read_at": None, "created_at": now}},
        upsert=True, already_routed=already_routed)


OWNER_PAGE_ROLES = frozenset({"horse_owner", "rider", "parent"})   # who opens /owner/horses/:id as their own page


def owner_side_link(role: Optional[str], horse_id: str) -> str:
    """Where this owner-side reader decides: the owner's horse page, or, for someone whose role here is staff (a barn
    owner or trainer who owns the horse), the staff horse page, which shows the owner side's panel to them too."""
    return f"/owner/horses/{horse_id}" if role in OWNER_PAGE_ROLES else f"/horses/{horse_id}"


async def _tell_owner_side(db, horse: Dict[str, Any], *, key: str, event: str, title: str, summary: str,
                           exclude: List[Any], now: str, minor_summary: Optional[str] = None) -> None:
    """The owner side, guardians routed as HLC notices route them. ``minor_summary`` is what a minor owner reads instead
    on a notice that asks for a decision (their guardian decides)."""
    from core import barn_members, hlc_notices
    from core import horse_identity_requests as requests
    from core.barn_scope import BARN_LEAD_ROLES
    from core.minor_communication import resolve_minor_recipients
    people = await requests.owner_people(db, horse)
    routed = await hlc_notices.routed(db, barn_id=horse.get("barn_id"), user_ids=people, exclude=exclude)
    ids = [uid for uid, _ in routed]
    roles = {u["id"]: u.get("role") for u in await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "role": 1}).to_list(None)}
    # A person's role here, which may differ from their home role when they work here by a membership (as _tell).
    roles.update(await barn_members.members(db, horse.get("barn_id"), BARN_LEAD_ROLES | {"groom", "working_student"}))
    minors = {m.get("user_id") for m in await resolve_minor_recipients(db, barn_id=horse.get("barn_id"), user_ids=ids)}
    for uid, as_guardian in routed:
        minor = uid in minors and not as_guardian
        await _write(db, uid=uid, key=key, barn_id=horse.get("barn_id"), event=event,
                     title=hlc_notices.GUARDIAN_TITLE if as_guardian else title,
                     summary=(hlc_notices.GUARDIAN_SUMMARY if as_guardian
                              else minor_summary if minor and minor_summary else summary),
                     link=owner_side_link(roles.get(uid), horse["id"]), horse_id=horse["id"], now=now, already_routed=True)


async def _tell_management(db, horse: Dict[str, Any], *, key: str, event: str, title: str, summary: str,
                           exclude: List[Any], now: str) -> None:
    from core import barn_members
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    from core.horse_ledger_grants import is_removed_custodian
    for uid in await barn_members.member_ids(db, horse.get("barn_id"), BARN_MANAGEMENT_ROLES):
        # FD-27: never a manager the owner removed (as core/care_owner_requests)
        if uid not in exclude and not is_removed_custodian({"id": uid}, horse):
            await _write(db, uid=uid, key=key, barn_id=horse.get("barn_id"), event=event, title=title, summary=summary,
                         link=f"/horses/{horse['id']}", horse_id=horse["id"], now=now)


async def tell_created(db, recommendation_id: str) -> None:
    """Whoever decides: the owner side, and barn management for barn work."""
    try:
        row = await db[COLLECTION].find_one({"id": recommendation_id}, {"_id": 0})
        horse = await db.horses.find_one({"id": (row or {}).get("horse_id")}, {"_id": 0}) if row else None
        if not row or not horse:
            return
        now, kind = _now(), KIND_LABELS.get(row.get("kind"), "care").lower()
        title = f"{_who(row)} recommended a {kind} change for {horse.get('name') or 'a horse'}"
        exclude = [row.get("provider_user_id")]
        both = row.get("kind") in BARN_WORK
        await _tell_owner_side(db, horse, key=f"prec_new:{recommendation_id}", event="provider.recommendation.created",
                               title=title, now=now, exclude=exclude, minor_summary="Your guardian decides it.",
                               summary=("Nothing changes until it's accepted. Barn management decides too, because barn "
                                        "staff would carry it out." if both else "Nothing changes until it's accepted."))
        if both:
            await _tell_management(db, horse, key=f"prec_new:{recommendation_id}", event="provider.recommendation.created",
                                   title=title, now=now, exclude=exclude,
                                   summary="Nothing changes until the owner side and barn management both accept it.")
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("Recommendation notice failed for %s", recommendation_id)


async def tell_decided(db, row: Dict[str, Any], side: str, user: Dict[str, Any], decision: str) -> None:
    """After one side decides: the other side, the provider on the outcome (the decliner's words, never who) and the
    horse's trainer when exercise or training is accepted (lead, 9 Nov 2026). ``decision`` is what this side decided:
    the stored status may be the other side's concurrent decline. Each group of notices stands on its own, and every
    line stays true when read later."""
    log = logging.getLogger(__name__)
    horse = row.get("_horse") or await db.horses.find_one({"id": row.get("horse_id")}, {"_id": 0}) or {}
    if not horse.get("id"):
        return
    now, kind = _now(), KIND_LABELS.get(row.get("kind"), "care").lower()
    name, rid, status = horse.get("name") or "a horse", row["id"], row.get("status")
    did = "accepted" if decision == "accept" else "declined"
    this = "The owner side" if side == OWNER_SIDE else "Barn management"
    other = next((s for s in needs(row) if s != side), None)
    if other:
        try:
            title = f"{this} {did} {_who(row)}'s {kind} recommendation for {name}"
            # One notice per decision, not per side: a side that decides again after its first decision lapsed (a move,
            # an ownership change) is a new decision, and the other side hears of it.
            key = f"prec_{side}:{rid}:{(row.get(f'{side}_decision') or {}).get('at') or now}"
            if status == OPEN:
                summary, minor = ("Open the horse to see whether it still needs your decision. Nothing changes until it's "
                                  "accepted."), "Your guardian decides it."
            else:
                summary, minor = f"It was {status}: nothing is waiting on you.", None
            if other == OWNER_SIDE:
                await _tell_owner_side(db, horse, key=key, event="provider.recommendation.decided",
                                       title=title, summary=summary, minor_summary=minor, now=now,
                                       exclude=[user.get("id"), row.get("provider_user_id")])
            else:
                await _tell_management(db, horse, key=key, event="provider.recommendation.decided",
                                       title=title, summary=summary, now=now,
                                       exclude=[user.get("id"), row.get("provider_user_id")])
        except Exception:  # noqa: BLE001
            log.exception("Recommendation notice to the other side failed for %s", rid)
    if status in (ACCEPTED, DECLINED):
        from core import in_app_notices  # C47 (call time)
        notice_id = f"prec_outcome_{rid}"
        if status == ACCEPTED:
            summary = ("It was accepted by one person deciding both as the owner side and as barn management. "
                       if _one_person_both(row) else "It was accepted. ")
            summary += "Nothing changes by itself: the barn or the owner carries it out."
        else:
            why = row.get("decline_explanation")
            summary = f"It was declined. Their reason: {why}" if why else "It was declined. No reason was given."
            if len(summary) > 300:   # the full reason is on the provider's page
                summary = summary[:297].rstrip() + "…"
        try:
            await in_app_notices.insert_one(db, {
                "_id": notice_id, "id": notice_id, "user_id": row.get("provider_user_id"), "barn_id": horse.get("barn_id"),
                "event_id": rid, "event_type": f"provider.recommendation.{status}", "category": "providers",
                "title": f"Your {kind} recommendation for {name} was {status}", "summary": summary[:300],
                "link": "/service-provider/recommendations", "link_label": "Open", "task_id": None,
                "subject_horse_ids": [horse["id"]], "occurred_at": now, "read_at": None, "created_at": now})
        except DuplicateKeyError:
            pass
        except Exception:  # noqa: BLE001
            log.exception("Recommendation outcome notice failed for %s", rid)
    if status == ACCEPTED and row.get("kind") in ("exercise", "training"):
        try:
            from core.community_help import assigned_trainer_id
            trainer = await assigned_trainer_id(db, horse.get("barn_id"), horse)
            from core.horse_ledger_grants import is_removed_custodian
            if trainer and trainer not in (user.get("id"), row.get("provider_user_id")) \
                    and not is_removed_custodian({"id": trainer}, horse):   # FD-27: never a removed trainer
                words = (row.get("text") or "").strip()
                await _write(db, uid=trainer, key=f"prec_trainer:{rid}", barn_id=horse.get("barn_id"),
                             event="provider.recommendation.trainer_told",
                             title=f"An accepted {kind} recommendation for {name}",
                             summary=_trainer_summary(_who(row), words),
                             link=f"/horses/{horse['id']}", horse_id=horse["id"], now=now)
        except Exception:  # noqa: BLE001
            log.exception("Recommendation trainer notice failed for %s", rid)


# ---- 4d: one reminder after seven days undecided (founder 20c; lead, 9 Nov 2026) --------------------------------------

REMINDER_DAYS = 7


def _deciders(horse: Dict[str, Any], side: str) -> tuple:
    """Who decides a side now, as a key, and when that last changed: the owners since the latest ownership change, and
    management at the barn the horse is at since its latest move (the stamps current_decision reads)."""
    if side == OWNER_SIDE:
        changed = horse.get("ownership_transfer_last_at")
        return f"owners:{changed or ''}", _when(changed)
    changed = horse.get("moved_at")
    return f"barn:{horse.get('barn_id')}:{changed or ''}", _when(changed)


async def remind_undecided(db, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Each side still to decide an open recommendation is reminded once it has waited seven days for them: from when
    it was made, or from when that side's deciders changed (a move, an ownership change), whichever is later. Once per
    side per set of deciders (``reminded``), so new owners or a new barn get their own. The notice has a stable id and
    the stamp follows it, so a crash between them never sends twice. Every open one is read each day (recommendations
    never expire, so a cap would leave the newest never read); one bad row is logged and never stops the rest. Runs in
    the daily care-reminders loop."""
    if not enabled():
        return {"reminded": 0, "failed": 0, "off": True}
    now = now or datetime.now(timezone.utc)
    wait = timedelta(days=REMINDER_DAYS)
    reminded = failed = 0
    async for row in db[COLLECTION].find({"open_key": {"$type": "string"}, "status": OPEN}, {"_id": 0}):
        try:
            made = _when(row.get("created_at"))
            if not made or now - made < wait:
                continue
            horse = await db.horses.find_one({"id": row.get("horse_id")}, {"_id": 0})
            if not horse:
                continue
            for side in needs(row):
                key, changed = _deciders(horse, side)
                if now - max(made, changed or made) < wait or (row.get("reminded") or {}).get(side) == key:
                    continue
                # As it is now, not as the sweep first read it: a side that decided meanwhile isn't told it was waiting.
                fresh = await db[COLLECTION].find_one({"id": row["id"], "status": OPEN}, {"_id": 0})
                if not fresh or current_decision(fresh, horse, side):
                    continue
                await _remind(db, fresh, horse, side, key, made)
                await db[COLLECTION].update_one({"id": row["id"], "status": OPEN}, {"$set": {f"reminded.{side}": key}})
                reminded += 1
        except Exception:  # noqa: BLE001 - tried again tomorrow; the stable id never sends twice
            logging.getLogger(__name__).exception("Recommendation reminder failed for %s", row.get("id"))
            failed += 1
    return {"reminded": reminded, "failed": failed}


async def _remind(db, row: Dict[str, Any], horse: Dict[str, Any], side: str, key: str, made: datetime) -> None:
    kind = KIND_LABELS.get(row.get("kind"), "care").lower()
    name, now = horse.get("name") or "a horse", _now()
    title = f"Reminder: {_who(row)} recommended a {kind} change for {name}"
    # True whenever it is read: when it was made, and that it was waiting when this was sent.
    from core.barn_clock import barn_zone
    local = made.astimezone(await barn_zone(db, horse.get("barn_id")))   # the barn's day, not UTC's
    day = f"{local.day} {local.strftime('%b %Y')}"
    summary = (f"It was made on {day} and was still waiting for your decision when this was sent. "
               "Nothing changes until it's accepted.")
    notice_key = f"prec_remind:{row['id']}:{side}:{key}"
    exclude = [row.get("provider_user_id")]
    if side == OWNER_SIDE:
        await _tell_owner_side(db, horse, key=notice_key, event="provider.recommendation.reminder", title=title,
                               summary=summary, minor_summary="Your guardian decides it.", exclude=exclude, now=now)
    else:
        await _tell_management(db, horse, key=notice_key, event="provider.recommendation.reminder", title=title,
                               summary=summary, exclude=exclude, now=now)


# ---- 4c: an accepted medication becomes Care's order, by management's own action (founder 20b; lead, 9-10 Nov 2026) -----

async def create_order(db, user: Dict[str, Any], recommendation_id: str, route: Any = None) -> Dict[str, Any]:
    """Management at the horse's barn now turns an accepted medication recommendation into Care's medication order,
    through Care's own path (core/medication_orders.create_medication_order, which never records a dose). Only while
    both acceptances still stand for the horse as it is now: the owners it has now (lead, 10 Nov 2026) and this barn.
    After a sale or a move it can't become an order; the provider can recommend it again for the new deciders. The
    provider's route is used as given; where they gave none the manager may name one (founder C54: never filled in
    for them). The order carries the recommendation as its source, so a retry returns the same order."""
    row = await db[COLLECTION].find_one({"id": recommendation_id}, {"_id": 0}) if isinstance(recommendation_id, str) else None
    if not row:
        raise HTTPException(404, "Recommendation not found")
    try:
        horse = await _management_horse(db, user, row.get("horse_id"))
    except HTTPException:
        raise HTTPException(404, "Recommendation not found") from None
    if row.get("kind") != "medication":
        raise HTTPException(409, "Only a medication recommendation becomes a medication order.")
    if row.get("status") != ACCEPTED:
        raise HTTPException(409, "Only an accepted recommendation becomes a medication order.")
    if row.get("order"):
        raise HTTPException(409, "This recommendation is already on the barn's medication list.")
    if horse.get("lifecycle_state") == "merged":   # FF-06-R005: nothing new is recorded on a merged profile
        raise HTTPException(409, "This horse's profile was merged into another, so nothing new is recorded here.")
    if not current_decision(row, horse, OWNER_SIDE):
        raise HTTPException(409, "The horse's owners have changed since it was accepted, so it can't become an order. "
                                 "The provider can recommend it again for the owners to decide.")
    if not current_decision(row, horse, MANAGEMENT_SIDE):
        raise HTTPException(409, "It was accepted for the barn the horse was at before, so it can't become an order "
                                 "here. The provider can recommend it again for this barn to decide.")
    medication = row.get("medication") or {}
    chosen = _text(route, "route", 200)
    if chosen and medication.get("route"):
        raise HTTPException(422, "The provider named the route; it is used as they gave it.")
    fields = {k: medication[k] for k in ("name", "dosage", "frequency", "route", "start_date", "end_date") if medication.get(k)}
    if chosen:
        fields["route"] = chosen
    if row.get("text"):
        fields["notes"] = row["text"]
    from core.medication_orders import create_medication_order   # Care's own path (call time)
    order = await create_medication_order(
        db, user, horse={"id": horse["id"]}, fields=fields,
        source={"kind": "provider_recommendation", "id": row["id"], "provider_user_id": row["provider_user_id"]})
    # Whose order it is decides the answer, not who records it first. Care's source key hands a concurrent press the
    # order another press made (with that press's route), so only the press whose order it is hears it was added; the
    # other is told it already was, after recording it (so the button can't loop). The person recorded is Care's author.
    # The same person retrying (a lost record, a double press) made it, and hears it was added.
    made_by = order.get("created_by_user_id")
    now = _now()
    await db[COLLECTION].update_one({"id": row["id"], "status": ACCEPTED, "order": None},
                                    {"$set": {"order": {"id": order.get("id"), "at": now, "by_user_id": made_by},
                                              "updated_at": now}, "$inc": {"version": 1}})
    if made_by != user.get("id"):
        raise HTTPException(409, "This recommendation is already on the barn's medication list.")
    return {"recommendation": await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0}), "horse": horse, "order": order}


async def tell_ordered(db, row: Dict[str, Any], horse: Dict[str, Any]) -> None:
    """The provider hears their recommendation is on the barn's medication list (once; a stable id)."""
    try:
        from core import in_app_notices  # C47 (call time)
        name = horse.get("name") or "a horse"
        notice_id = f"prec_ordered_{row['id']}"
        now = _now()
        await in_app_notices.insert_one(db, {
            "_id": notice_id, "id": notice_id, "user_id": row.get("provider_user_id"), "barn_id": horse.get("barn_id"),
            "event_id": row["id"], "event_type": "provider.recommendation.ordered", "category": "providers",
            "title": f"Your medication recommendation for {name} was added to the barn's medication list",
            "summary": "The barn added it as a medication order. No dose is recorded until the barn gives one.",
            "link": "/service-provider/recommendations", "link_label": "Open", "task_id": None,
            "subject_horse_ids": [horse.get("id")], "occurred_at": now, "read_at": None, "created_at": now})
    except DuplicateKeyError:
        pass
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("Recommendation order notice failed for %s", row.get("id"))
