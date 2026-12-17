"""Trainer authority over a horse (C72, slice a), behind FACILITY_FEATURES=trainer_authority.

Founder, Facilities session, 3 Nov 2026 ~08:51Z: "A trainer may change a horse's turnout schedule and location if
the owner has granted the trainer permission, if the horse owner's profile is attached to the trainer's profile, if
the horse is actively enrolled in training, or if the trainer is also the horse's owner." And ~08:46Z: after a
training contract ends, "owners may opt for the trainer to continue to make recommendations regarding the horse's
care, as long as horse is housed in a facility the trainer has access to."

With the switch on, a trainer's horses (community_help.trainer_roster_horse_ids, read by turnout plans, community
help and its programs, tack setups, and tack and consumable recommendations) come only from these grounds:

* G1  the horse's owner side granted this trainer ``care_changes`` for the horse (revocable at any time);
* G2  the horse's owner side is this trainer's client: an invitation the client accepted, either side may end it
      (core/trainer_clients, C72 slice c; founder Q1, 3 Nov);
* G3  the horse is in an accepted training-program enrollment with this trainer that covers today
      (core/training_programs, FF-13-R001; one ended early runs to its end date);
* G4  the trainer is the horse's owner (named on it, or on an owner record it names; core/care_item_instructions).

Recommendation callers (purpose "recommend") also count the owner side's ``recommend`` opt-in, which keeps a trainer
recommending after the contract while the horse is at this facility. Past lessons, training-log entries and the
barn's plain trainer assignment on the horse record grant nothing here (C72 Q2). With the switch off nothing here
runs.

The owner side is the horse's owner, a person on its owner record, or a minor owner's verified guardian
(care_item_instructions.speaks_for_horse); only they grant or revoke, and a minor's own account never does. These
are owner horse grants under the founder's decision of 25 Oct 2026: a grant ends for good when its granter's account
ends, and a suspended owner's keeps running. A suspended guardian no longer speaks for the horse, so theirs stops
counting until they are reinstated. Its row stays as it was unless someone else on the owner side grants the same
thing afresh, which retires it (``_live_grant``).

``health_review`` is the owner's direct path in the review chain (founder C90, 4 Nov 2026): an owner who is independently
this trainer's client may let them review the horse's documents, without the barn owner's grant. It gives no authority
here, so ``roster`` never reads it, and core/care_document_review.may_review is its only reader.

The 25 Oct decision is about the granter. The other side is separate: when a barn ends a trainer's staff membership
(core/staff_offboarding_apply; founder, Facilities session, 4 Nov 2026, received before 19:52:01Z: "Yes, add it"), the
grants that trainer holds at that barn end for good and the owner is told, so a re-invite brings nothing back. Grants a
staff member gave as a horse's owner stay: leaving a staff role doesn't end owning the horse. And with this switch on,
someone who isn't a current trainer at the barn has no horses here, however they stopped being one.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Set

from fastapi import HTTPException

from core import facility_features

FEATURE = "trainer_authority"
GRANTS = "trainer_horse_grants"
CARE_CHANGES, RECOMMEND, HEALTH_REVIEW = "care_changes", "recommend", "health_review"
KINDS = {
    CARE_CHANGES: "May change this horse's care and turnout",
    RECOMMEND: "May keep recommending care for this horse",
    HEALTH_REVIEW: "May review this horse's health documents",
}
ADJUST, RECOMMENDING = "adjust", "recommend"
ACCOUNT_ENDED, REVIEW_LAPSED = "account_ended", "review_no_longer_stands"
TRAINER_LEFT = "trainer_left_barn"
# C72 Q2 (founder, 3 Nov 2026, "defaults okay"): the barn's plain trainer assignment on the horse record does not count.
ASSIGNMENT_COUNTS = False


def enabled() -> bool:
    return facility_features.enabled(FEATURE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _enrolled(db, barn_id: str, trainer_id: str) -> Set[str]:
    """G3: horses in an accepted enrollment with this trainer that covers today."""
    from core import training_programs as tp
    today = datetime.now(timezone.utc).date().isoformat()
    rows = await db[tp.ENROLLMENTS].find(
        {"barn_id": barn_id, "trainer_user_id": trainer_id, "effective_from": {"$lte": today},
         "$and": [{"$or": [{"state": tp.ACCEPTED}, {"state": tp.ENDED, "ended_from_state": tp.ACCEPTED}]},
                  {"$or": [{"effective_to": None}, {"effective_to": {"$gte": today}}]}]},
        {"_id": 0, "horse_id": 1}).to_list(None)
    return {r["horse_id"] for r in rows if r.get("horse_id")}


async def _current_here(db, barn_id: str, trainer_id: str) -> bool:
    """A current member here who can run a program (core/training_programs.TRAINER_ROLES: a barn manager can)."""
    from core import training_programs as tp
    from core.barn_members import members  # call time: harnesses stub core modules
    return trainer_id in await members(db, barn_id, tp.TRAINER_ROLES, only=[trainer_id])


async def current_here(db, barn_id: str, trainer_id: str) -> bool:
    """``_current_here`` by a public name: the check ``roster`` makes before any ground counts (FF-30-R006 F1c makes
    it before a client link tells a rider's own trainer)."""
    return await _current_here(db, barn_id, trainer_id)


async def is_enrolled(db, barn_id: str, trainer_id: str, horse_id: str) -> bool:
    """This horse is in an enrollment with this trainer that covers today, as ``_enrolled`` reads it: one that was accepted
    and has been ended stays until its end date. A trainer who has left has none: the enrollment stays until someone
    ends it (management, or with TRAINING_FEATURES=enrollment_handover on, the horse's owner side; founder item 11a)."""
    return await _current_here(db, barn_id, trainer_id) and horse_id in await _enrolled(db, barn_id, trainer_id)


async def _owned(db, barn_id: str, trainer_id: str) -> Set[str]:
    """G4: horses this trainer owns: named on the horse, or on an owner record the horse names."""
    from core import care_item_instructions as ci
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
    records = [r["id"] for r in await db.owners.find(
        {"$or": [{"user_id": trainer_id}, {"owner_user_id": trainer_id}, {"account_user_id": trainer_id},
                 {"linked_user_id": trainer_id}, {"user_ids": trainer_id}]}, {"_id": 0, "id": 1}).to_list(None) if r.get("id")]
    names = [trainer_id, *records]
    clauses = [{f: {"$in": names}} for f in (*OWNER_FIELDS, *OWNER_LIST_FIELDS)]
    out: Set[str] = set()
    async for horse in db.horses.find({"barn_id": barn_id, "archived_at": {"$exists": False}, "$or": clauses}, {"_id": 0}):
        basis = await ci.owner_side_basis(db, {"id": trainer_id}, horse, barn_id)
        if basis in (ci.OWNER_SIDE_OWNER, ci.OWNER_SIDE_RECORD):  # a guardian of a minor owner is not the owner
            out.add(horse["id"])
    return out


def _ended_fields() -> Dict[str, Any]:
    return {"active": False, "revoked_at": _now(), "revoked_by_user_id": None, "lapsed": ACCOUNT_ENDED}


async def _standing(db, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """``rows`` without those whose granter's account has ended (deleted, disabled or no record). Each of those ends
    here, on the row and on the dict passed in, so the account returning brings nothing back. A suspension ends
    nothing here."""
    if not rows:
        return []
    from core.account_memberships import MEMBERSHIP_STATUS_ENDED, PRINCIPAL_STATUS_PROJECTION, membership_status_for_user
    ids = sorted({r["granted_by_user_id"] for r in rows if r.get("granted_by_user_id")})
    granters = {u["id"]: u for u in await db.users.find({"id": {"$in": ids}}, PRINCIPAL_STATUS_PROJECTION).to_list(None)}
    out = []
    for row in rows:
        granter = granters.get(row.get("granted_by_user_id"))
        if granter and membership_status_for_user(granter) != MEMBERSHIP_STATUS_ENDED:
            out.append(row)
            continue
        ended = _ended_fields()
        await db[GRANTS].update_one({"id": row["id"], "active": True}, {"$set": ended})
        row.update(ended)
    return out


async def _granted(db, barn_id: str, trainer_id: str, kinds: tuple) -> Set[str]:
    """G1 (and the recommend opt-in): live grants from the horse's owner side to this trainer. A grant counts only
    while the horse is here and its granter still speaks for it: a sale, or a guardian link that lapsed, ends it."""
    from core import care_item_instructions as ci
    rows = await _standing(db, await db[GRANTS].find(
        {"barn_id": barn_id, "trainer_user_id": trainer_id, "kind": {"$in": list(kinds)}, "active": True},
        {"_id": 0, "id": 1, "horse_id": 1, "granted_by_user_id": 1}).to_list(None))
    horses = {h["id"]: h for h in await db.horses.find(
        {"barn_id": barn_id, "archived_at": {"$exists": False}, "id": {"$in": sorted({r["horse_id"] for r in rows})}},
        {"_id": 0}).to_list(None)}
    out: Set[str] = set()
    for row in rows:
        horse = horses.get(row.get("horse_id"))
        if horse and row["horse_id"] not in out and await ci.speaks_for_horse(
                db, {"id": row.get("granted_by_user_id")}, horse, barn_id):
            out.add(row["horse_id"])
    return out


async def roster(db, barn_id: str, trainer_id: Any, purpose: str = ADJUST) -> Set[str]:
    """The horses this trainer has authority for, on the C72 grounds. ``purpose`` "recommend" adds the opt-in."""
    if not isinstance(trainer_id, str) or not trainer_id or not await _current_here(db, barn_id, trainer_id):
        return set()
    kinds = (CARE_CHANGES, RECOMMEND) if purpose == RECOMMENDING else (CARE_CHANGES,)
    from core import trainer_clients
    return (await _granted(db, barn_id, trainer_id, kinds)) | (await _enrolled(db, barn_id, trainer_id)) | (
        await _owned(db, barn_id, trainer_id)) | (await trainer_clients.attached_horse_ids(db, barn_id, trainer_id))


# --- the owner side's grants -------------------------------------------------------

async def _horse(db, barn_id: str, horse_id: Any) -> Dict[str, Any]:
    if not isinstance(horse_id, str) or not horse_id:
        raise HTTPException(422, "Choose a horse.")
    horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id, "archived_at": {"$exists": False}}, {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


async def _owner_side(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> bool:
    from core import care_item_instructions as ci
    return await ci.speaks_for_horse(db, user, horse, barn_id)


async def _acting_owner_side(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> None:
    """Care's rule for acting for the horse: the owner side, never a minor's own account (their guardian acts)."""
    from core import care_item_instructions as ci
    if not await _owner_side(db, user, horse, barn_id):
        raise HTTPException(403, "Only the horse's owner or guardian can do this.")
    if await ci.stopped_as_a_minor(db, user, barn_id):
        raise HTTPException(403, "A minor owner's guardian gives or withdraws a trainer's permission.")


async def _live_grant(db, barn_id: str, horse: Dict[str, Any], trainer_id: str, kind: str) -> Dict[str, Any] | None:
    """The live grant for this horse, trainer and kind, if its granter still speaks for the horse. A row whose granter
    no longer does (a sale, a lapsed guardian link) is retired here, so the new owner side can grant afresh."""
    live = await db[GRANTS].find_one({"barn_id": barn_id, "horse_id": horse["id"], "trainer_user_id": trainer_id,
                                      "kind": kind, "active": True}, {"_id": 0})
    if live and not await _standing(db, [live]):
        return None
    if live and not await _owner_side(db, {"id": live.get("granted_by_user_id")}, horse, barn_id):
        await db[GRANTS].update_one({"id": live["id"], "active": True}, {"$set": {
            "active": False, "revoked_at": _now(), "revoked_by_user_id": None, "lapsed": "granter_no_longer_owner_side"}})
        return None
    return live


async def end_for_account(db, user_id: str) -> int:
    """An account is closing: what it gave or holds ends for good, on the row, so reactivating it brings nothing back. A
    grant from an owner named on the horse would otherwise keep counting: the horse still names the closed account."""
    done = await db[GRANTS].update_many(
        {"active": True, "$or": [{"granted_by_user_id": user_id}, {"trainer_user_id": user_id}]},
        {"$set": _ended_fields()})
    return int(getattr(done, "modified_count", 0) or 0)


async def end_held_here(db, barn_id: str, trainer_id: str, barn_name: str, run_id: str) -> int:
    """The barn ended this trainer's staff membership: the grants they hold here end for good, on the row, and each
    owner hears once per horse and run. Owners are told first, so a retry after a stop still tells them, and the notice
    has no link because no screen shows a grant yet. Safe to repeat. What they gave as an owner is not touched."""
    query = {"barn_id": barn_id, "trainer_user_id": trainer_id, "active": True}
    rows = await db[GRANTS].find(query, {"_id": 0}).to_list(None)
    horses = {h["id"]: h.get("name") for h in await db.horses.find(
        {"id": {"$in": sorted({r["horse_id"] for r in rows})}}, {"_id": 0, "id": 1, "name": 1}).to_list(None)}
    from core import turnout_approvals
    for granter, horse_id in sorted({(r["granted_by_user_id"], r["horse_id"]) for r in rows if r.get("granted_by_user_id")}):
        who = next(r.get("trainer_name") for r in rows if r["horse_id"] == horse_id) or "A trainer"
        await turnout_approvals._notify(
            db, [granter], barn_id=barn_id, event_id=f"{run_id}:{trainer_id}:{horse_id}",
            event_type="trainer_grant.ended_trainer_left", title=f"{who} no longer works at {barn_name}",
            summary=f"{who}'s permission for {horses.get(horse_id) or 'your horse'} has ended. If they return, you'd need to give it again.",
            category="trainer_clients")
    await db[GRANTS].update_many(query, {"$set": {**_ended_fields(), "lapsed": TRAINER_LEFT, "ended_run": run_id}})
    return await db[GRANTS].count_documents({"barn_id": barn_id, "trainer_user_id": trainer_id, "ended_run": run_id})


async def _current_trainer(db, barn_id: str, trainer_id: Any) -> Dict[str, Any]:
    from core.facility_maintenance import barn_principal
    person = await barn_principal(db, barn_id, trainer_id)
    if not person or person.get("role") != "trainer":
        raise HTTPException(422, "Choose a current trainer at this barn.")
    return person


async def _active_link(db, **match) -> Dict[str, Any] | None:
    from core import trainer_clients
    return await db[trainer_clients.LINKS].find_one({**match, "live": True, "state": trainer_clients.ACTIVE}, {"_id": 0})


async def active_link(db, **match) -> Dict[str, Any] | None:
    """``_active_link`` by a public name: the live, active client link matching these fields, or None (FF-30-R006
    F1c reads it to tell a rider's own trainer)."""
    return await _active_link(db, **match)


async def _review_link(db, barn_id: str, user: Dict[str, Any], horse: Dict[str, Any], trainer_id: str) -> Dict[str, Any]:
    """The client link a direct review authorization is given under: the giver's own, so a co-owner who is not this
    trainer's client cannot give it, and given by the health grant's rule for who acts."""
    from core import care_health_review_grant as health
    if not await health._gives_here(db, user, horse, barn_id):
        raise HTTPException(403, "Only the horse's owner can do this.")
    link = await _active_link(db, barn_id=barn_id, trainer_user_id=trainer_id, client_user_id=user.get("id"))
    if not link:
        raise HTTPException(422, "You can let a trainer review only if you are their client.")
    return link


async def _retire_review(db, row: Dict[str, Any]) -> None:
    """On the row and on the dict passed in, as ``_standing`` does."""
    ended = {**_ended_fields(), "lapsed": REVIEW_LAPSED}
    await db[GRANTS].update_one({"id": row["id"], "active": True}, {"$set": ended})
    row.update(ended)


async def _review_stands(db, horse: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """A direct review authorization counts while the very link it was given under is active, so ending the link ends it
    and a new link brings nothing back; while nothing has moved the horse or changed hands since, undone or not; and
    while its giver can still give it. Membership isn't read: a suspended owner's keeps running, and ``_standing`` has
    already seen to an ended one. A row that can never count again is retired here, because a live row holds the horse
    back from a merge: its link has gone and ``end_review_for_link`` may not have reached it, or the stamps say it moved
    or changed hands, which nothing clears. One whose giver can't act today stays: a guardian's link can recover."""
    from core import care_health_review_grant as health
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION
    if not await _active_link(db, id=row.get("client_link_id")):
        await _retire_review(db, row)
        return False
    if health.changed_since(horse, row.get("granted_at")):
        await _retire_review(db, row)
        return False
    granter = await db.users.find_one({"id": row.get("granted_by_user_id")}, PRINCIPAL_STATUS_PROJECTION)
    return bool(granter) and await health._acts(db, granter, horse)


async def end_review_for_link(db, link_id: str) -> None:
    """The client link ended, so what was given under it ends on the row too: ``_review_stands`` has already stopped it
    counting, and a live row would go on holding the horse back from a merge."""
    await db[GRANTS].update_many({"client_link_id": link_id, "active": True},
                                 {"$set": {**_ended_fields(), "lapsed": REVIEW_LAPSED}})


async def may_review_directly(db, horse: Dict[str, Any], trainer_id: Any) -> bool:
    """C90: this horse's owner, as this trainer's client, authorized them to review its documents."""
    if not enabled():
        return False
    row = await db[GRANTS].find_one({"barn_id": horse.get("barn_id"), "horse_id": horse.get("id"), "trainer_user_id": trainer_id,
                                     "kind": HEALTH_REVIEW, "active": True}, {"_id": 0})
    return bool(row and await _standing(db, [row]) and await _review_stands(db, horse, row))


def _view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("id", "horse_id", "trainer_user_id", "trainer_name", "kind", "active",
                                     "granted_at", "granted_by_user_id", "revoked_at", "revoked_by_user_id", "lapsed")} | {
        "kind_label": KINDS.get(row.get("kind"))}


async def ensure_indexes(db) -> None:
    await db[GRANTS].create_index([("barn_id", 1), ("horse_id", 1), ("trainer_user_id", 1), ("kind", 1)], unique=True,
                                  partialFilterExpression={"active": True}, name="trainer_horse_grants_live")
    await db[GRANTS].create_index([("barn_id", 1), ("trainer_user_id", 1), ("active", 1)], name="trainer_horse_grants_trainer")


async def list_grants(db, barn_id: str, user: Dict[str, Any], horse_id: str) -> List[Dict[str, Any]]:
    """The owner side and barn management see a horse's grants; a trainer sees their own."""
    from core import barn_scope
    horse = await _horse(db, barn_id, horse_id)
    query: Dict[str, Any] = {"barn_id": barn_id, "horse_id": horse["id"]}
    if not (await _owner_side(db, user, horse, barn_id) or barn_scope.is_barn_management(user)):
        if (user or {}).get("role") != "trainer":
            raise HTTPException(403, "Only the horse's owner, barn management or the trainer named sees these.")
        query["trainer_user_id"] = user.get("id")
    rows = await db[GRANTS].find(query, {"_id": 0}).sort([("granted_at", -1), ("id", 1)]).to_list(200)
    await _standing(db, [r for r in rows if r.get("active")])
    out = []
    for r in rows:  # in_force: an active grant counts only while its granter still speaks for the horse
        # Review is read first: it retires a dead row, and after a sale its giver no longer speaks for the horse.
        stands = not (r.get("active") and r.get("kind") == HEALTH_REVIEW) or await _review_stands(db, horse, r)
        in_force = stands and bool(r.get("active")) and await _owner_side(db, {"id": r.get("granted_by_user_id")}, horse, barn_id)
        out.append({**_view(r), "in_force": in_force})
    return out


async def grant(db, barn_id: str, user: Dict[str, Any], horse_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    horse = await _horse(db, barn_id, horse_id)
    await _acting_owner_side(db, user, horse, barn_id)
    kind = body.get("kind")
    if kind not in KINDS:
        raise HTTPException(422, "kind is care_changes, recommend or health_review.")
    trainer = await _current_trainer(db, barn_id, body.get("trainer_user_id"))
    if trainer["id"] == user.get("id"):
        raise HTTPException(422, "A trainer who owns the horse needs no grant.")
    link = await _review_link(db, barn_id, user, horse, trainer["id"]) if kind == HEALTH_REVIEW else None
    await ensure_indexes(db)
    live = await _live_grant(db, barn_id, horse, trainer["id"], kind)
    if live and link and not await _review_stands(db, horse, live):  # given under an earlier link: a replay would count for nothing
        await _retire_review(db, live)
        live = None
    if live:
        return {**_view(live), "replayed": True}
    row = {"id": f"tag_{uuid.uuid4().hex}", "barn_id": barn_id, "horse_id": horse["id"], "trainer_user_id": trainer["id"],
           "trainer_name": trainer["name"], "kind": kind, "active": True, "granted_at": _now(),
           "granted_by_user_id": user.get("id"), "revoked_at": None, "revoked_by_user_id": None,
           **({"client_link_id": link["id"]} if link else {})}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[GRANTS].insert_one(dict(row))
    except DuplicateKeyError:  # a concurrent grant of the same thing landed first
        live = await _live_grant(db, barn_id, horse, trainer["id"], kind)
        if not live:  # and was revoked again before this read, or its granter no longer speaks for the horse
            raise HTTPException(409, "This grant changed at the same time. Try again.")
        return {**_view(live), "replayed": True}
    return {**_view(row), "replayed": False}


async def revoke(db, barn_id: str, user: Dict[str, Any], grant_id: str) -> Dict[str, Any]:
    """The granter, or whoever speaks for the horse now, wherever the horse is (moved or archived included)."""
    row = await db[GRANTS].find_one({"id": grant_id}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Grant not found")
    if row.get("granted_by_user_id") != user.get("id"):
        horse = await db.horses.find_one({"id": row["horse_id"]}, {"_id": 0})
        if not horse:
            raise HTTPException(404, "Grant not found")
        await _acting_owner_side(db, user, horse, horse.get("barn_id") or barn_id)
    if not row.get("active"):
        return {**_view(row), "replayed": True}
    done = await db[GRANTS].update_one({"id": grant_id, "active": True},
                                       {"$set": {"active": False, "revoked_at": _now(), "revoked_by_user_id": user.get("id")}})
    row = await db[GRANTS].find_one({"id": grant_id}, {"_id": 0})
    return {**_view(row), "replayed": not done.modified_count}
