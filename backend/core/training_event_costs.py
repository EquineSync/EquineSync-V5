"""Separate event cost estimates and an optional adult budget (FF-17-R006).

Behind ``TRAINING_FEATURES=events``.

Staff record the event's estimate inputs: line items for coaching, hauling,
stalls, preparation or other costs, each an amount in cents with a basis:

* ``per_rider``    each entered rider's party is estimated the amount;
* ``per_horse``    each entered horse is estimated the amount; a horse entered
                   by several riders has the amount split among them;
* ``shared``       the amount is split equally among the entered parties.

Every party's estimate lists each line, its basis, the inputs and the
arithmetic ("300.00 shared by 3 parties = 100.00"), so the method is never
hidden. An estimate is versioned and always labelled an estimate: it is not
an invoice, a charge or a promise of a price. Prices, allocation and payment
stay with Finance.

Money is shown only to adults: the adult rider's own account, or a minor
rider's guardian. A minor's own login never sees an amount.

An adult may set a private maximum budget for their rider's party. Only that
adult sees it, unless they choose to share it with the rider's own trainer
(FF-36-R006, lead 9 Dec: trainers_who_see, the rule in
core/barn_age_corrections.rider_trainer_ids kept to current trainers of the
rider's barn), and only when the rider has one. Sharing is a disclosure only: it authorises no spending
and sets no cap.

The record's ``version`` moves only with the lines, so a family saving its
limit never makes the trainer's open estimate stale (issue 1764). Each rider's
limit has its own count in ``budget_versions.<rider_id>``, kept apart from the
limit so that removing one doesn't start its count again, and a limit write
sets that rider's limit alone. A record from before has no counts: each starts
at 0. A limit saved before any lines makes a record with no ``version``, which
reads as 0. An older screen reads and sends one version only, so a family's
read adds its own riders' counts to it (``family_version``).
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

COSTS = "training_event_costs"
KINDS = ("coaching", "hauling", "stalls", "preparation", "other")
BASES = ("per_rider", "per_horse", "shared")
MAX_ITEMS, MAX_CENTS = 30, 10_000_000
ROSTER_LIMIT = 5000
LABEL = "Estimate only: not an invoice, a charge or a promised price."
PAYS, NEEDS_OWN_BILLING, NOT_PAYER = "pays", "needs_own_billing", "not_payer"


def _te():
    from core import training_events as te
    return te


def _clean_items(value: Any) -> List[Dict[str, Any]]:
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise HTTPException(422, f"Give at most {MAX_ITEMS} estimate lines.")
    out = []
    for item in value:
        if not isinstance(item, dict) or set(item) - {"kind", "label", "amount_cents", "basis"}:
            raise HTTPException(422, "Each estimate line has kind, label, amount_cents and basis only.")
        if item.get("kind") not in KINDS or item.get("basis") not in BASES:
            raise HTTPException(422, f"kind is one of {', '.join(KINDS)}; basis is one of {', '.join(BASES)}.")
        amount = item.get("amount_cents")
        if type(amount) is not int or not 0 <= amount <= MAX_CENTS:
            raise HTTPException(422, "amount_cents must be a whole number of cents.")
        label = item.get("label")
        if label is not None and (not isinstance(label, str) or len(label.strip()) > 120):
            raise HTTPException(422, "label is at most 120 characters.")
        out.append({"id": f"cst_{uuid.uuid4().hex[:10]}", "kind": item["kind"], "label": (label or "").strip() or item["kind"].title(),
                    "amount_cents": amount, "basis": item["basis"]})
    return out


def _money(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def party_estimates(items: List[Dict[str, Any]], entries: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Pure: one estimate per rider party from entered entries.

    Shared amounts are split equally in whole cents; any remainder cents go
    to the first parties in rider-id order, and the method says so.
    """
    from core.training_events import ENTERED
    entered = [e for e in entries if e.get("state") == ENTERED]
    riders = sorted({e["rider_id"] for e in entered})
    horses_by_rider: Dict[str, set] = {}
    riders_by_horse: Dict[str, set] = {}
    for entry in entered:
        if entry.get("horse_id"):
            horses_by_rider.setdefault(entry["rider_id"], set()).add(entry["horse_id"])
            riders_by_horse.setdefault(entry["horse_id"], set()).add(entry["rider_id"])
    out = {rider: {"lines": [], "total_cents": 0} for rider in riders}
    for item in items:
        if item["basis"] == "shared":
            if not riders:
                continue
            share, remainder = divmod(item["amount_cents"], len(riders))
            for index, rider in enumerate(riders):
                cents = share + (1 if index < remainder else 0)
                method = f"{_money(item['amount_cents'])} shared equally by {len(riders)} parties"
                if remainder:
                    method += f"; {remainder} remaining cent(s) to the first parties"
                out[rider]["lines"].append({"kind": item["kind"], "label": item["label"], "basis": "shared", "cents": cents,
                                            "inputs": {"amount_cents": item["amount_cents"], "parties": len(riders)}, "method": method})
                out[rider]["total_cents"] += cents
        elif item["basis"] == "per_rider":
            for rider in riders:
                out[rider]["lines"].append({"kind": item["kind"], "label": item["label"], "basis": "per_rider", "cents": item["amount_cents"],
                                            "inputs": {"amount_cents": item["amount_cents"]}, "method": f"{_money(item['amount_cents'])} per rider"})
                out[rider]["total_cents"] += item["amount_cents"]
        else:
            for horse in sorted(riders_by_horse):
                sharing = sorted(riders_by_horse[horse])
                share, remainder = divmod(item["amount_cents"], len(sharing))
                for index, rider in enumerate(sharing):
                    cents = share + (1 if index < remainder else 0)
                    method = f"{_money(item['amount_cents'])} per horse"
                    if len(sharing) > 1:
                        method += f", this horse shared equally by {len(sharing)} riders"
                        if remainder:
                            method += f"; {remainder} remaining cent(s) to the first riders"
                    out[rider]["lines"].append({"kind": item["kind"], "label": item["label"], "basis": "per_horse", "cents": cents,
                                                "inputs": {"amount_cents": item["amount_cents"], "horse_id": horse, "riders_sharing": len(sharing)},
                                                "method": method})
                    out[rider]["total_cents"] += cents
    return out


def estimate_version(record, entries):
    te = _te()
    return te._digest([record.get("version", 0), record["items"], sorted(
        (e["rider_id"], e.get("horse_id") or "", e["state"]) for e in entries if e["state"] == te.ENTERED)])


async def _record(db, event, **options) -> Dict[str, Any]:
    found = await db[COSTS].find_one({"event_id": event["id"], "barn_id": event["barn_id"]}, {"_id": 0}, **options)
    if found:
        found.setdefault("version", 0)
        found.setdefault("items", [])
    return found or {"event_id": event["id"], "barn_id": event["barn_id"], "version": 0, "items": [], "budgets": {}}


async def _entries(db, event, limit):
    te = _te()
    query = {"event_id": event["id"], "barn_id": event["barn_id"], "active": True, "state": te.ENTERED}
    return await db[te.ENTRIES].find(query, {"_id": 0}).limit(limit).to_list(limit)


async def payer_standing(db, user, event_id: str) -> Dict[str, str]:
    """For each of this account's riders, whether it speaks for the rider's money (PAYS), is the adult rider's own login
    before they take over their own billing (NEEDS_OWN_BILLING), or neither (NOT_PAYER).

    A rider's current event-signup guardian speaks for it, and a minor's own login never does. Turning 18 doesn't change
    that: the guardian goes on until the rider has taken over the billing (``core.rider_billing``). An adult rider with
    no such guardian speaks for themselves, and so does the account the barn bills for an adult rider."""
    te = _te()
    from core import rider_billing, training_event_guardians as guardians
    from core.tenancy import resolve_barn_id
    out: Dict[str, str] = {}
    for rider_id in sorted(await te._own_rider_ids(db, user)):
        rider = await te._rider(db, user, rider_id)
        student = await guardians.student_for_rider(db, user, rider)
        how = await guardians.relation(db, user, rider, student, event_id)
        if guardians.band(student) != guardians.MINOR_STATUS_ADULT:
            out[rider_id] = PAYS if how == guardians.GUARDIAN else NOT_PAYER
        elif how == guardians.SELF:
            waits = await guardians.still_guarded(db, user, event_id, student) and \
                not await rider_billing.taken_over(db, resolve_barn_id(user), student)
            out[rider_id] = NEEDS_OWN_BILLING if waits else PAYS
        else:
            out[rider_id] = PAYS if how in {guardians.ACCOUNT, guardians.GUARDIAN} else NOT_PAYER
    return out


async def adult_payer_riders(db, user, event_id: str) -> List[str]:
    """Riders whose money this account may see and decide (``payer_standing``)."""
    return [rider_id for rider_id, standing in (await payer_standing(db, user, event_id)).items() if standing == PAYS]


def family_version(record, rider_ids) -> int:
    """The one version a family's read carries: the lines' version plus the counts of its own riders' limits. An older
    screen sends it back with a limit, so its save is refused once the lines or one of those limits changed, and
    another family's limit never moves it. Each part only goes up, so an equal sum means nothing changed."""
    counts = record.get("budget_versions") or {}
    return record["version"] + sum(counts.get(rider_id, 0) for rider_id in rider_ids)


async def adult_riders(db, user, rider_ids) -> List[str]:
    """Which of these riders are adults, by the band the money rule reads (training_event_guardians.band)."""
    te = _te()
    from core import training_event_guardians as guardians
    out = []
    for rider_id in rider_ids:
        rider = await te._rider(db, user, rider_id)
        if guardians.band(await guardians.student_for_rider(db, user, rider)) == guardians.MINOR_STATUS_ADULT:
            out.append(rider_id)
    return out


async def estimate_view(db, user, event_id: str) -> Dict[str, Any]:
    from core import finance_features, training_shared_allocations as allocations

    te = _te()
    te._require_participant_read(user)
    event = await te._event(db, user, te._id(event_id, "event_id"))
    staff = te.is_staff(user)
    if event["status"] == te.DRAFT and not staff:
        raise HTTPException(404, "Event not found")
    record = await _record(db, event)
    show_allocations = staff and allocations.available(user)
    roster = await _entries(db, event, ROSTER_LIMIT + 1 if show_allocations else ROSTER_LIMIT)
    # Only the editor needs the overflow sentinel. The ordinary estimate uses its original roster.
    entries = roster[:ROSTER_LIMIT]
    estimates = party_estimates(record["items"], entries)
    # The figures depend on the inputs and on who is entered, so the estimate's
    # own version covers both; ``version`` is the lines' write version (a family's read adds its own limits' counts).
    basis = estimate_version(record, entries)
    base = {"event_id": event["id"], "version": record["version"], "estimate_version": basis, "label": LABEL}
    if finance_features.enabled(finance_features.ESTIMATE_REVIEW):
        from core.event_estimate_reviews import nomination_parties
        base["nomination_parties"] = await nomination_parties(db, user, event["id"], estimates.keys())
    if staff:
        if show_allocations:
            base.update(await allocations.cost_surface(db, event, roster))
        return {**base, "items": record["items"], "parties": estimates, "shared_budgets": await shared_with_me(db, user, record)}
    mine = await adult_payer_riders(db, user, event["id"])
    budgets = record.get("budgets") or {}
    counts = record.get("budget_versions") or {}
    return {**base, "version": family_version(record, mine), "parties": {rid: estimates[rid] for rid in mine if rid in estimates},
            "my_budgets": {rid: {k: budgets[rid].get(k) for k in ("max_cents", "share_with_trainer", "at")} for rid in mine if rid in budgets},
            # What a limit write names as the version it read (issue 1764, item 3).
            "limit_versions": {rid: counts.get(rid, 0) for rid in mine},
            # A child's limit is shared by their event-signup guardians, and a minor's own login never sees it, so
            # the screen can say so without "if" (issue 1764, item 4).
            "adult_riders": await adult_riders(db, user, mine),
            "trainer_linked": await riders_with_a_trainer(db, user, mine)}


async def _riders(db, user, rider_ids) -> List[Dict[str, Any]]:
    from core.tenancy import barn_filter
    ids = sorted({str(rid) for rid in rider_ids})
    if not ids:
        return []
    return await db.riders.find(barn_filter(user, {"id": {"$in": ids}}), {"_id": 0}).to_list(len(ids))


async def trainers_who_see(db, rider) -> set:
    """FF-36-R006 (lead, 9 Dec): who sees this rider's shared limit. The rider's own trainers by the one rule in
    core/barn_age_corrections.rider_trainer_ids, kept only while each is a current member of the rider's barn whose
    role there is trainer (as core/trainer_clients.attached_horse_ids keeps a trainer's clients). The staff read and
    the offer to share both ask this, so a family is never told a limit is shared with someone who cannot see it."""
    from core.barn_age_corrections import rider_trainer_ids
    from core.facility_maintenance import barn_principals
    ids = await rider_trainer_ids(db, rider)
    if not ids or not rider.get("barn_id"):
        return set()
    people = await barn_principals(db, rider["barn_id"], sorted(ids))
    return {uid for uid, person in people.items() if (person.get("role") or "").strip().lower() == "trainer"}


async def shared_with_me(db, user, record) -> Dict[str, int]:
    """A shared limit is seen only by that rider's own trainer (trainers_who_see). Barn managers, administrators and
    anyone given training management see none, whatever their link to the rider, and a limit that is not shared is
    never returned."""
    uid = str(user.get("id") or "")
    shared = {rid: b["max_cents"] for rid, b in (record.get("budgets") or {}).items() if b.get("share_with_trainer")}
    if not uid or not shared or (user.get("role") or "").strip().lower() != "trainer":
        return {}
    out = {}
    for rider in await _riders(db, user, shared):
        if uid in await trainers_who_see(db, rider):
            out[rider["id"]] = shared[rider["id"]]
    return out


async def riders_with_a_trainer(db, user, rider_ids) -> List[str]:
    """Which of these riders have a trainer who would see a shared limit (trainers_who_see). A family is offered
    sharing, and a new share is accepted, only for them: sharing with no one to see it would promise something that
    does not happen."""
    out = []
    for rider in await _riders(db, user, rider_ids):
        if await trainers_who_see(db, rider):
            out.append(rider["id"])
    return sorted(out)


async def set_items(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    from core.permissions import require_permission
    require_permission(user, "training:write")
    items = _clean_items(body.get("items"))

    async def change(event, record):
        if event["status"] == te.CANCELLED:
            raise te._changed("event_cancelled", "This event is cancelled.")
        return {"items": items}
    return await _step(db, user, event_id, body, "items", change)


async def set_budget(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The adult's private maximum for their rider's party, optionally shared."""
    te = _te()
    te._require_participant_read(user)
    rider_id = te._id(body.get("rider_id"), "rider_id")
    if "max_cents" not in body:
        raise HTTPException(422, "Give max_cents, or null to remove the budget.")
    max_cents = body.get("max_cents")
    share = body.get("share_with_trainer", False)
    if max_cents is not None and (type(max_cents) is not int or not 0 <= max_cents <= MAX_CENTS):
        raise HTTPException(422, "max_cents must be a whole number of cents, or empty to remove it.")
    if type(share) is not bool:
        raise HTTPException(422, "share_with_trainer must be true or false.")

    async def change(event, record):
        if max_cents is None:
            return None
        # A share already made stays until the family stops it; a new one needs a trainer to see it.
        kept = ((record.get("budgets") or {}).get(rider_id) or {}).get("share_with_trainer") is True
        if share and not kept and not await riders_with_a_trainer(db, user, [rider_id]):
            raise te._changed("no_rider_trainer", "This rider has no trainer at this barn yet, so the limit can't be shared.")
        return {"max_cents": max_cents, "share_with_trainer": share, "set_by_user_id": user.get("id"), "at": te._now()}
    return await _step(db, user, event_id, body, f"budget:{rider_id}", change, rider_id=rider_id)


def _limit_version(body: Dict[str, Any]) -> int:
    value = body.get("limit_version")
    if type(value) is not int or value < 0:
        raise HTTPException(422, "limit_version must be the whole-number limit version you last read.")
    return value


async def _step(db, user, event_id, body, op, change, rider_id=None):
    te = _te()
    request_id = te.request_id_of(body.get("request_id"))
    # A limit write names the version of that rider's limit. An older screen sends only the one version its read
    # carried (family_version), which is still checked.
    own_count = rider_id is not None and "limit_version" in body
    version = _limit_version(body) if own_count else te._version(body)

    def changed():
        if own_count:
            return te._changed("limit_changed", "This spending limit changed. Review it again.")
        return te._changed("estimate_changed", "The event's estimate changed. Review it again.")
    event = await te._event(db, user, te._id(event_id, "event_id"))
    if event["status"] == te.DRAFT and not te.is_staff(user):
        raise HTTPException(404, "Event not found")
    from pymongo.errors import DuplicateKeyError
    async def ensure_index():
        await db[COSTS].create_index([("event_id", 1)], unique=True, name="training_event_costs_one_per_event")

    async def write(session=None):
        options = {"session": session} if session is not None else {}
        current = await te._event(db, user, event_id, session=session) if options else event
        record = await _record(db, current, **options)
        body_hash = te._digest([op, body])
        if te._logged(record, request_id, body_hash):
            return
        expected = record["version"]
        if rider_id is not None:
            # Only a rider this account pays for, so the id below is one of its own riders' stored ids. Asked before the
            # version is compared: a refused version would say whether another family has set a limit.
            mine = await adult_payer_riders(db, user, event["id"])
            if rider_id not in mine or "." in rider_id or rider_id.startswith("$"):
                raise HTTPException(404, "Rider not found")
            count = (record.get("budget_versions") or {}).get(rider_id, 0)
            expected = count if own_count else family_version(record, mine)
        if version != expected:
            raise changed()
        changes = await change(current, record)
        if options:
            current = await te._fence(db, user, event["id"], session)
        else:
            await ensure_index()
        stamp = {"updated_at": te._now(), "updated_by_user_id": user.get("id")}
        log = te._push_log(te._log_entry(request_id, op, user, body_hash))
        if rider_id is None:
            first = record["version"] == 0
            update = {"$set": {**changes, **stamp}, "$inc": {"version": 1}, "$push": log}
            guard = {"version": {"$exists": False}} if first else {"version": record["version"]}
            if first:
                update["$setOnInsert"] = {"budgets": {}}
            if not options:
                # A first share can start tracking after this legacy writer
                # reads the event. Retry through the fenced path in that case.
                guard["estimate_review_tracked"] = {"$ne": True}
        else:
            # That rider's limit alone, and its own count: a limit another family saves at the same moment stays.
            first = count == 0
            path = f"budgets.{rider_id}"
            update = {"$set": {**({path: changes} if changes is not None else {}), **stamp},
                      "$inc": {f"budget_versions.{rider_id}": 1}, "$push": log}
            if changes is None:
                update["$unset"] = {path: ""}
            guard = {f"budget_versions.{rider_id}": {"$exists": False} if first else count}
            if not own_count:
                guard["version"] = record["version"] or {"$exists": False}
            if first:
                update["$setOnInsert"] = {"items": []}
        try:
            result = await db[COSTS].update_one(
                {"event_id": event["id"], "barn_id": event["barn_id"], **guard}, update, upsert=first, **options)
        except DuplicateKeyError:
            raise changed() from None
        if not (result.modified_count == 1 or result.upserted_id):
            raise changed()
        # Replacing identical items assigns new storage IDs, but the estimate
        # displays only their kind, label, basis and amount, in item order.
        if rider_id is None and session is not None and _displayed_items(record["items"]) != _displayed_items(changes["items"]):
            from core.event_estimate_reviews import source_changed
            await source_changed(db, current, session)

    from core import finance_features
    if op == "items" and (event.get("estimate_review_revision") or finance_features.enabled(finance_features.ESTIMATE_REVIEW)):
        await ensure_index()
        await te._transaction(db, write)
    else:
        await write(None)
    return await estimate_view(db, user, event["id"])


def _displayed_items(items):
    return [(item["kind"], item["label"], item["basis"], item["amount_cents"]) for item in items]
