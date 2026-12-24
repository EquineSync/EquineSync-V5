"""G1 WS-E identity (ES-FEAT-IDENTITY-012): delegation.

A manager or trainer hands a named capability to a named barn member for a
window (a week of leave, a show weekend), with a reason. The grant is
recorded, audited, revocable, and merged into the delegate's session on
every request, so the permission core sees it without any role change.
Only capabilities on the delegable list can be delegated, only by someone
who holds them, never platform roles or billing.

FF-04-R004 (IDENTITY_FEATURES=delegation_acceptance): with the switch on, a
new delegation is an offer. It is stored ``pending`` and grants nothing until
the person it names accepts it (``respond``), which makes it ``active``, the
only status that grants anything; declining makes it ``declined``. Only that
person answers, and only once. An offer nobody answered lapses at its
``ends_at``. The delegator or a manager can withdraw one before it is answered,
and a withdrawal ends whatever is still open.
With the switch off, a delegation is ``active`` at once, as before; an offer
left from a time the switch was on can still be withdrawn. Rows that are
``active`` when the switch comes on stay ``active``.

FF-04-R004 PR 2, with the switch on: a new offer and its in-app notice to the
person it names are saved in one transaction (``_save_offer``; C47 decides who
gets a minor's notice), and the notice
needs action in the bell while the offer waits for their answer
(``awaiting_answer``). Accepting re-checks the delegator
(``_delegator_still_qualifies``, the lead's ruling 6 on #1672): an offer may
have been made weeks earlier, so ``grant``'s check is made again at the moment
of acceptance, and a refusal changes nothing. The listing says who may answer
an offer and who may withdraw it.

#1761: whatever the switch says, a new delegation's window is stored in UTC,
because every reader that grants compares the stored ``starts_at`` and
``ends_at`` text with the time now in UTC, and ISO strings in different offsets
don't sort as the instants they name. Rows stored before #1761 keep the offset
they were sent in: nothing converts them (no backfill without the lead's OK),
and each ends within 90 days.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from core.access_editor_commands import update_one as access_update, final_insert, acknowledge_noop

from fastapi import HTTPException

from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
from core.permissions import has_capability
from core.tenancy import resolve_barn_id

logger = logging.getLogger(__name__)

COLLECTION = "delegations"
DELEGABLE_CAPABILITIES = (
    "operations:write", "training:write", "health:write", "incident:resolve", "safety_stop:lift",
    "care:acknowledge_miss", "stall_rest:manage", "service_request:approve", "service_request:decline",
    "owner_update:publish", "ai_draft:review", "staff:read",
)
DELEGATOR_ROLES = {"admin", "barn_manager", "trainer"}
MAX_DAYS = 90
ENV_VAR = "IDENTITY_FEATURES"
FEATURE = "delegation_acceptance"
# The statuses an ended account or departed staff member ends: ``active`` (live, not yet started or past its end),
# and an offer not yet answered.
OPEN_STATUSES = ("active", "pending")


def acceptance_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def _lapsed(row: Dict[str, Any], now: datetime) -> bool:
    """An offer has lapsed once its end has passed, decided on the moment, not on the stored text, so a row with
    another offset (not written by grant, which has always stored offers in UTC) still lapses at its real end. One with no readable end has
    lapsed."""
    try:
        end = _parse(row.get("ends_at"))
    except HTTPException:
        return True
    return end is None or now >= end


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, "Dates must be ISO 8601")
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def active_delegated_capabilities(db, user: Dict[str, Any], *, strict: bool = False) -> List[str]:
    """The capabilities delegated to this user right now, for the session. ``strict`` (may_offer): a store that cannot
    answer raises instead of granting nothing, so neither an offer nor its acceptance is refused as if the delegator
    held nothing by delegation (the independent review of the lead's hold on #1778, 6 Dec)."""
    out: List[str] = []
    for r in await _active_rows(db, user, strict=strict):
        for c in r.get("capabilities") or []:
            if c in DELEGABLE_CAPABILITIES and c not in out:
                out.append(c)
    return out


async def delegation_granting(db, user: Dict[str, Any], capability: str) -> Optional[Dict[str, Any]]:
    """The active delegation that grants ``capability`` to this user right now, as the session reads them
    (active_delegated_capabilities): the first by id where there are several, so the same one is named each time; None
    when none does. For a correction record's authority (FF-43-R004 PR 3f). A store that cannot answer raises."""
    if capability not in DELEGABLE_CAPABILITIES:
        return None
    rows = [r for r in await _active_rows(db, user, strict=True) if capability in (r.get("capabilities") or [])]
    return min(rows, key=lambda r: str(r.get("id") or "")) if rows else None


async def _active_rows(db, user: Dict[str, Any], *, strict: bool) -> List[Dict[str, Any]]:
    """The delegations to this user live right now whose delegator is a current principal at the barn."""
    uid = user.get("id")
    if not uid:
        return []
    now_iso = _now().isoformat()
    barn_id = resolve_barn_id(user)  # a blank barn id is the primary barn
    try:
        rows = await db[COLLECTION].find(
            {"to_user_id": uid, "barn_id": barn_id, "status": "active", "starts_at": {"$lte": now_iso}, "ends_at": {"$gt": now_iso}},
            {"_id": 0, "id": 1, "capabilities": 1, "from_user_id": 1},
        ).to_list(50)
        # FF-04-R009 (founder decision, 25 Oct 2026): a delegation passes on
        # the delegator's staff authority, so it works only while the
        # delegator is a current principal. Suspended pauses it (it works
        # again on reinstatement, nothing to re-grant); ended stops it. Read
        # at this barn: an account can be current while its row here has ended.
        from core.barn_members import ANY_ROLE, members
        delegators = {r.get("from_user_id") for r in rows if r.get("from_user_id")}
        current = set(await members(db, barn_id, ANY_ROLE, only=delegators)) if delegators else set()
    except Exception:  # a store that cannot answer grants nothing; the role's own capabilities stand
        if strict:
            raise
        return []
    return [r for r in rows if r.get("from_user_id") in current]


async def grant(db, user: Dict[str, Any], *, to_user_id: str, capabilities: List[str], starts_at: Optional[str],
                ends_at: str, reason: str) -> Dict[str, Any]:
    if (user.get("role") or "").strip().lower() not in DELEGATOR_ROLES:
        raise HTTPException(403, "Only an admin, barn manager or trainer can delegate")
    caps = sorted({c.strip() for c in capabilities if c and c.strip()})
    if not caps:
        raise HTTPException(422, "Choose at least one capability")
    bad = [c for c in caps if c not in DELEGABLE_CAPABILITIES]
    if bad:
        raise HTTPException(422, f"{bad[0]} cannot be delegated")
    missing = [c for c in caps if not has_capability(user, c)]
    if missing:
        raise HTTPException(403, f"You do not hold {missing[0]} yourself")
    if to_user_id == user.get("id"):
        raise HTTPException(422, "Delegate to someone else")
    target = await db.users.find_one({"id": to_user_id}, {**PRINCIPAL_STATUS_PROJECTION, "barn_id": 1, "full_name": 1, "role": 1})
    if not target or target.get("barn_id") != user.get("barn_id"):
        raise HTTPException(404, "That person was not found in this barn")
    if (target.get("account_status") or "").lower() == "suspended":
        raise HTTPException(409, "That account is suspended")
    if not principal_is_current(target):
        raise HTTPException(409, "That account is not active")
    if not (reason or "").strip():
        raise HTTPException(422, "A reason is required")
    start = _parse(starts_at) or _now()
    end = _parse(ends_at)
    if not end or end <= start:
        raise HTTPException(422, "ends_at must be after starts_at")
    if (end - start).days > MAX_DAYS:
        raise HTTPException(422, f"A delegation runs at most {MAX_DAYS} days; renew it if it must go on")
    now = _now().isoformat()
    offered = acceptance_enabled()  # FF-04-R004: an offer, until the person it names accepts it
    if offered and not await may_offer(db, user.get("id"), user.get("barn_id"), caps):
        raise HTTPException(403, NOT_CURRENT)  # PR 2: no offer that its acceptance would refuse
    # #1761: stored in UTC, so every reader's text comparison agrees with the moments the window names.
    try:
        start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    except OverflowError:  # a moment whose UTC time falls outside the dates Python can hold
        raise HTTPException(422, "Dates must fall between 0001-01-01 and 9999-12-31 in UTC") from None
    row = {
        "id": f"dlg_{uuid.uuid4().hex[:24]}", "barn_id": user.get("barn_id"), "status": "pending" if offered else "active",
        "from_user_id": user.get("id"), "from_name": user.get("full_name"), "from_role": user.get("role"),
        "to_user_id": to_user_id, "to_name": target.get("full_name"), "to_role": target.get("role"),
        "capabilities": caps, "reason": reason.strip()[:1000],
        "starts_at": start.isoformat(), "ends_at": end.isoformat(), "created_at": now,
        **({"offered_at": now} if offered else {}),
    }
    if offered:
        await _save_offer(db, row)
    else:
        await final_insert(db, COLLECTION, row)
    return row


def _named(capabilities: List[str]) -> str:
    return ", ".join(str(c).replace(":", " ").replace("_", " ") for c in capabilities)


UNSAVED = "The offer could not be confirmed as saved. Check the list before offering again."
NOT_CURRENT = "Only a current member here who holds each capability can offer it"
NOT_CHECKED = "Whether you can offer this could not be checked just now, so nothing was offered. Try again."


async def _save_offer(db, row: Dict[str, Any]) -> None:
    """FF-04-R004 PR 2: an offer and its in-app notice to the person it names, in one transaction, so a notice that
    cannot be written saves no offer (under the card's editor the offer carries the command's proof, so its receipt
    never reads complete while the notice write failed). The notice goes through the one notice writer, so C47 decides
    who gets it: for a minor it may go to their guardian too, to the guardian only, or be held when no guardian may
    receive it, and the offer is saved all the same. It names the delegate, so a guardian's copy is true for its reader.
    C47's ids-free routing audit row is written outside the transaction, as for the other notices written in one, so
    a retried attempt records it again and an aborted one leaves it behind."""
    from pymongo.errors import OperationFailure, PyMongoError
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern

    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    caps = _named(row.get("capabilities") or [])
    to = row.get("to_name") or "the person it names"
    notice = {
        "id": f"delegation-offer:{row['id']}", "user_id": row["to_user_id"], "barn_id": row.get("barn_id"),
        "event_id": row["id"], "event_type": "delegation.offered", "category": "delegation",
        "title": f"Delegation offered: {caps}",
        "summary": f"{row.get('from_name') or 'A colleague'} offers {to} {caps}. It grants nothing until {to} accepts "
                   "it, in Settings under Delegation, before it ends.",
        "link": "/settings", "link_label": "Answer", "task_id": None, "subject_horse_ids": [],
        "occurred_at": row["created_at"], "created_at": row["created_at"], "read_at": None,
    }

    async def apply(session):
        await final_insert(db, COLLECTION, row, session=session)
        await in_app_notices.insert_one(db, dict(notice), session=session)

    try:
        for name in (COLLECTION, in_app_notices.COLLECTION):  # a collection is not created inside a transaction here
            try:
                await db.create_collection(name, check_exists=False)
            except OperationFailure as error:
                if error.code != 48:  # NamespaceExists
                    raise
        async with await db.client.start_session() as session:
            await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                           write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except PyMongoError:
        logger.warning("delegation offer %s: not confirmed as saved", row.get("id"), exc_info=True)
        raise HTTPException(503, UNSAVED) from None


async def awaiting_answer(db, delegation_ids, user_id: Optional[str]) -> set:
    """FF-04-R004 PR 2, for the bell's Action needed: of these delegations, the offers that wait for this person's
    answer now (the switch on, still ``pending``, offered to them, not lapsed)."""
    ids = sorted({i for i in delegation_ids or () if isinstance(i, str) and i})
    if not acceptance_enabled() or not user_id or not ids:
        return set()
    moment = _now()
    rows = await db[COLLECTION].find({"id": {"$in": ids}, "to_user_id": user_id, "status": "pending"},
                                     {"_id": 0, "id": 1, "ends_at": 1}).to_list(None)
    return {r["id"] for r in rows if not _lapsed(r, moment)}


async def _delegator_still_qualifies(db, row: Dict[str, Any]) -> bool:
    """The lead's ruling 6 (#1672): ``grant``'s check, made again for the delegator when the offer is accepted."""
    return await may_offer(db, row.get("from_user_id"), row.get("barn_id"), row.get("capabilities") or [])


async def may_offer(db, giver: Any, barn_id: Any, caps: List[str]) -> bool:
    """Whether ``giver`` may offer ``caps`` at ``barn_id`` now, read from the stored state: a current member there, in
    a role there that delegates, holding each capability now (by that role, or by a delegation of their own that is
    live now, as their session would), each still delegable. ``grant`` asks it when it offers (with the switch on), so
    no offer starts out unacceptable, and ``respond`` asks it again at acceptance."""
    from core.barn_members import ANY_ROLE, members
    if not isinstance(giver, str) or not giver:
        return False
    role = (await members(db, barn_id, ANY_ROLE, only=[giver])).get(giver)
    if (role or "").strip().lower() not in DELEGATOR_ROLES:
        return False
    delegator: Dict[str, Any] = {"id": giver, "role": role, "barn_id": barn_id}
    delegator["delegated_capabilities"] = await active_delegated_capabilities(db, delegator, strict=True)
    return bool(caps) and all(c in DELEGABLE_CAPABILITIES and has_capability(delegator, c) for c in caps)


# #1780 (the acting lead's decision of 7 Dec 2026): delegated authority reaches no further than the delegator's own.
REACH_FEATURE = "delegated_reach"
REACH_UNCHECKED = "Whether your delegated authority reaches this horse could not be checked just now. Try again."
REACH_UNCHECKED_HORSES = "Whether your delegated authority reaches these horses could not be checked just now. Try again."
AUTHORITY_UNCHECKED = "Whether your delegated authority still applies could not be checked just now. Try again."


class ReachUnchecked(HTTPException):
    """503: whether a delegated authority reaches a horse could not be checked. It is raised by a read, before any
    write, so a caller holding a Quick Add claim may release it (core.quick_add_commands.refusal_writes_nothing) and the
    form may send again."""

    def __init__(self, detail: str) -> None:
        super().__init__(503, detail)


def reach_enforced(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return REACH_FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


async def holds_for_horse(db, person: Dict[str, Any], capability: str, horse: Dict[str, Any]) -> bool:
    """Whether ``person`` holds ``capability`` for ``horse`` now. ``person`` is in the horse's barn, with their role
    there.

    Nobody the horse's owner removed holds anything for it (FD-27; never an owner). Otherwise ``person`` holds it by
    their own role, or by a delegation of it that is live now (active, inside its window, at this barn) from a
    current member here who holds it for the horse by this same rule. That delegator's role is read now, so a demotion
    to a role without the capability passes on nothing while it lasts. The grant itself is not touched. Each
    capability is judged on its own.

    The search runs outward a level at a time: the delegators of ``person``, then the delegators of those who hold it
    only by delegation, and so on. Each person is looked at once, so delegations that name each other end it, and it
    reads the delegations and the members once per level, however many ways lead through them. Every delegator is
    read, never a capped page."""
    from core.horse_ledger_grants import is_removed_custodian  # call time: core.delegation is imported early
    from core.permissions import CAPABILITIES, user_role
    pid = person.get("id")
    if not isinstance(pid, str) or not pid or capability not in CAPABILITIES:
        return False
    if is_removed_custodian(person, horse):
        return False
    if user_role(person) in CAPABILITIES[capability]:
        return True
    if capability not in DELEGABLE_CAPABILITIES:
        return False
    from core.barn_members import ANY_ROLE, members
    barn_id = resolve_barn_id(person)
    now_iso = _now().isoformat()
    seen, level = {pid}, [pid]
    while level:
        found = await db[COLLECTION].distinct("from_user_id", {
            "to_user_id": {"$in": level}, "barn_id": barn_id, "status": "active", "capabilities": capability,
            "starts_at": {"$lte": now_iso}, "ends_at": {"$gt": now_iso}})
        grantors = sorted({g for g in found if isinstance(g, str) and g} - seen)
        seen.update(grantors)
        # The current members among them, each with their role here now.
        roles = await members(db, barn_id, ANY_ROLE, only=grantors) if grantors else {}
        level = []
        for grantor in grantors:
            if grantor not in roles:
                continue   # no longer a current member here: passes on nothing
            standing = {"id": grantor, "role": roles[grantor], "barn_id": barn_id}
            if is_removed_custodian(standing, horse):
                continue   # removed from this horse by its owner: passes on nothing for it
            if user_role(standing) in CAPABILITIES[capability]:
                return True
            level.append(grantor)   # may hold it by a live delegation of their own
    return False


async def require_for_horse(db, user: Dict[str, Any], capability: str, horse: Dict[str, Any]) -> None:
    """With ``IDENTITY_FEATURES=delegated_reach``: refuse ``user`` (as ``core.permissions.require`` does) unless they
    hold ``capability`` for ``horse`` (``holds_for_horse``). A store that cannot answer refuses with 503. A route asks
    it after its own capability gate and after finding the horse, so the actor's own removal stays a 404. With the
    switch off it reads nothing and changes nothing."""
    if not reach_enforced():
        return
    try:
        holds = await holds_for_horse(db, user, capability, horse)
    except Exception:
        logger.exception("delegated reach check failed")
        raise ReachUnchecked(REACH_UNCHECKED) from None
    if not holds:
        from core.permissions import refuse
        refuse(user, capability)


async def require_for_horse_ids(db, user: Dict[str, Any], capability: str, horse_ids) -> None:
    """``require_for_horse`` for a record that names several horses (a missed-care record names every horse its task
    does): ``user`` needs ``capability`` for each one, and each is judged on its own. A record naming none still needs
    it from a source that holds it now (their role, or a delegator who does), with no horse to fence. A horse no longer
    on file fences nobody, as the route fence reads it. The horses nobody was removed from get one answer between
    them, as the removed lists are all that tell horses apart here. A store that cannot answer refuses with 503. With
    the switch off it reads nothing and changes nothing."""
    if not reach_enforced():
        return
    ids = sorted({i for i in (horse_ids or ()) if isinstance(i, str) and i})
    from core.horse_ledger_grants import FENCE_FIELDS, fences_nobody  # call time: core.delegation is imported early
    try:
        rows = await db.horses.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, **FENCE_FIELDS}).to_list(None) if ids else []
        on_file = {row["id"]: row for row in rows if isinstance(row, dict) and row.get("id")}
        asked, unfenced = [], False
        for horse_id in ids:
            horse = on_file.get(horse_id) or {"id": horse_id}
            if not fences_nobody(horse):
                asked.append(horse)
            elif not unfenced:   # nobody removed from it: the same answer as every other such horse
                unfenced = True
                asked.append(horse)
        holds = True
        for horse in asked or [{}]:   # naming none: still from a source that holds it now
            if not await holds_for_horse(db, user, capability, horse):
                holds = False
                break
    except Exception:
        logger.exception("delegated reach check failed")
        raise ReachUnchecked(REACH_UNCHECKED if len(ids) == 1 else REACH_UNCHECKED_HORSES if ids
                             else AUTHORITY_UNCHECKED) from None
    if not holds:
        from core.permissions import refuse
        refuse(user, capability)


async def respond(db, user: Dict[str, Any], delegation_id: str, *, decision: str,
                  reason: Optional[str] = None) -> Dict[str, Any]:
    """FF-04-R004: the person an offer names accepts it (it becomes ``active``) or declines it. With the switch off
    it answers 404 to a signed-in caller."""
    if not acceptance_enabled():
        raise HTTPException(404, "Not found")
    row = await db[COLLECTION].find_one({"id": delegation_id, "barn_id": user.get("barn_id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Delegation not found")
    if row.get("to_user_id") != user.get("id"):
        raise HTTPException(403, "Only the person this delegation is offered to can answer it")
    if row.get("status") != "pending":
        raise HTTPException(409, "This delegation is not awaiting an answer")
    moment = _now()
    if _lapsed(row, moment):
        raise HTTPException(409, "This offer has lapsed")
    now = moment.isoformat()
    if decision == "accept":
        # Ruling 6: whether the delegator can still pass it on is decided now, not when it was offered.
        if not await _delegator_still_qualifies(db, row):
            raise HTTPException(409, "This offer can no longer be accepted")
        changes: Dict[str, Any] = {"status": "active", "accepted_at": now}
    elif decision == "decline":
        changes = {"status": "declined", "declined_at": now,
                   "decline_reason": (reason or "").strip()[:1000] or None}
    else:
        raise HTTPException(422, "Answer accept or decline")
    # Written only while the row is still pending: an answer or withdrawal saved since it was read wins.
    result = await access_update(db, COLLECTION, {"id": delegation_id, "status": "pending"}, {"$set": changes},
                                 final_result={"id": delegation_id, "status": changes["status"]})
    if result.matched_count != 1:
        raise HTTPException(409, "This delegation is not awaiting an answer")
    return await db[COLLECTION].find_one({"id": delegation_id}, {"_id": 0})


async def revoke(db, user: Dict[str, Any], delegation_id: str, *, reason: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": delegation_id, "barn_id": user.get("barn_id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Delegation not found")
    role = (user.get("role") or "").strip().lower()
    if row.get("from_user_id") != user.get("id") and role not in {"admin", "barn_manager"}:
        raise HTTPException(403, "Only the delegator or a manager revokes a delegation")
    # FF-04-R004: an offer not yet answered can be withdrawn too, with the switch on or off (one can be left from a
    # time it was on). With it on, a revoke through this route is written only while the row is still open: an
    # acceptance saved since the read is ended with it, and a decline saved since then wins. Through the editor-command
    # layer the row is pinned as it was reviewed, so any change since (an acceptance too) holds the revoke unchanged.
    offers = acceptance_enabled()
    if row.get("status") not in OPEN_STATUSES:
        raise HTTPException(409, "Delegation is not active")
    if not (reason or "").strip():
        raise HTTPException(422, "A reason is required")
    now = _now().isoformat()
    match = {"id": delegation_id, "status": {"$in": list(OPEN_STATUSES)}} if offers else {"id": delegation_id}
    result = await access_update(db, COLLECTION, match, {"$set": {"status": "revoked", "revoked_at": now, "revoked_by_user_id": user.get("id"),
                                                                     "revoked_by_name": user.get("full_name"), "revoke_reason": reason.strip()[:1000]}}, final_result={"id":delegation_id,"status":"revoked"})
    if offers and result.matched_count != 1:
        raise HTTPException(409, "This delegation changed before it could be revoked; nothing was changed")
    return await db[COLLECTION].find_one({"id": delegation_id}, {"_id": 0})


async def end_for_account(db, user_id: str, *, now: str) -> int:
    """FF-04-R009: an ended account's delegations, given or received, are
    revoked at deletion so the records match. Reads already ignore them.
    FF-04-R004: offers not yet answered end too, so none can be accepted later."""
    result = await db[COLLECTION].update_many(
        {"status": {"$in": list(OPEN_STATUSES)}, "$or": [{"from_user_id": user_id}, {"to_user_id": user_id}]},
        {"$set": {"status": "revoked", "revoked_at": now, "revoked_by_user_id": None,
                  "revoked_by_name": "EquineSync", "revoke_reason": "Account ended"}},
    )
    return int(getattr(result, "modified_count", 0) or 0)


async def list_for(db, user: Dict[str, Any]) -> Dict[str, Any]:
    barn_id = user.get("barn_id")
    role = (user.get("role") or "").strip().lower()
    q: Dict[str, Any] = {"barn_id": barn_id}
    if role not in {"admin", "barn_manager"}:
        q["$or"] = [{"from_user_id": user.get("id")}, {"to_user_id": user.get("id")}]
    rows = await db[COLLECTION].find(q, {"_id": 0}).sort("created_at", -1).to_list(200)
    now = _now().isoformat()
    offers = acceptance_enabled()
    moment = _now()
    for r in rows:
        r["live"] = r.get("status") == "active" and r.get("starts_at", "") <= now < r.get("ends_at", "")
        if offers:  # FF-04-R004: an offer nobody answered by its ends_at has lapsed
            r["lapsed"] = r.get("status") == "pending" and _lapsed(r, moment)
        if r.get("status") == "pending":
            # PR 2: who may answer it (the person it names, until it lapses; only with the switch on, as respond) and
            # who may withdraw it on the card (the delegator or a manager, as revoke, with the switch on or off, while
            # in a role that delegates: the card withdraws through its editor, which serves only those roles).
            r["can_respond"] = offers and r.get("to_user_id") == user.get("id") and not r["lapsed"]
            r["can_withdraw"] = role in DELEGATOR_ROLES and (r.get("from_user_id") == user.get("id")
                                                             or role in {"admin", "barn_manager"})
    out = {"delegations": rows, "delegable_capabilities": list(DELEGABLE_CAPABILITIES),
           "can_delegate": role in DELEGATOR_ROLES, "active_for_me": await active_delegated_capabilities(db, user)}
    if offers:
        out["acceptance_required"] = True  # PR 2: the card offers, and says it applies once accepted
    return out
