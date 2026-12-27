"""FF-36-R002. Event-scoped trainer planning lines and their immutable approved splits."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError

from core import finance_features, training_event_costs as costs, training_events as te, training_features
from core.active_barn import apply_active_barn, strict_membership_reads
from core.barn_members import PERSON_PROJECTION, person_is_current
from core.student_contact_authority import Store
from core.tenancy import resolve_barn_id

ALLOCATIONS = "training_event_shared_allocations"
DRAFT = {"line_id", "label", "currency", "total_cents", "method", "inputs", "prior_allocation_id"}
PUBLIC = {"_id": 0, "command_digest": 0}
TERM_SCOPE = {"barn_id", "event_id", "line_id", "rider_id", "allocation_version"}
TERM_FIELDS = TERM_SCOPE | {"id", "term_version", "accepted_by_user_id", "accepted_at", "content_digest", "disposition"}


def available(user):
    return (training_features.enabled(training_features.EVENTS)
            and finance_features.enabled(finance_features.SHARED_EXPENSE_SPLIT)
            and user.get("role") == "trainer" and person_is_current(user) and te.is_staff(user))


def require_trainer(user):
    if not available(user):
        raise HTTPException(404, "Shared allocation unavailable.")


def scope(event):
    return {"barn_id": event["barn_id"], "event_id": event["id"]}


def changed():
    return te._changed("allocation_changed", "The event or allocation changed. Open the current line and preview again.")


def unavailable():
    return HTTPException(503, "Check the current allocation and retry the same action.")


async def current_trainer(db, user, session):
    """Re-resolve the role from the same snapshot as the event and its roster."""
    person = await db.users.find_one({"id": user["id"]}, {**PERSON_PROJECTION, "full_name": 1}, session=session)
    if not person_is_current(person or {}):
        raise HTTPException(403, "Shared allocation unavailable.")
    person["barn_id"] = resolve_barn_id(person)
    with strict_membership_reads():
        await apply_active_barn(Store(db, session), person, resolve_barn_id(user))
    require_trainer(person)
    return person


async def party_names(db, event, ids, session=None):
    people = db.riders.find({"barn_id": event["barn_id"], "id": {"$in": sorted(ids)}},
                            {"_id": 0, "id": 1, "full_name": 1}, session=session)
    return {p["id"]: p.get("full_name") or "Rider" async for p in people}


async def summaries(db, event, *, session=None):
    return await db[ALLOCATIONS].find(scope(event), {"_id": 0, "id": 1, "version": 1, "label": 1}, session=session).sort(
        [("approved_at", -1), ("id", 1)]).to_list(None)


async def cost_surface(db, event, entries):
    # The estimate reader includes one extra entered row when this editor is available.
    parties = None
    if len(entries) <= costs.ROSTER_LIMIT:
        groups = {}
        for entry in entries:
            groups.setdefault(entry["rider_id"], []).append(entry["id"])
        names = await party_names(db, event, groups)
        parties = [{"rider_id": rid, "rider_name": names.get(rid, "Rider"), "entry_ids": sorted(groups[rid])}
                   for rid in sorted(groups)]
    return {"can_preview_shared_allocation": True, "shared_allocation_parties": parties,
            "shared_allocations": await summaries(db, event)}


# FF-36-R002: the rule a weighted split records; frontend/src/components/SharedAllocation.jsx words each rule.
ROUNDING_RULE = "largest_remainder_then_rider_id"

def units(value, maximum):
    if type(value) is not int or not 0 <= value <= maximum:
        raise te._bad("Enter a whole number of units within the allowed range.")
    return value


def weight(method, values, event):
    fields = {"days": {"start_date", "end_date"}, "fixed": {"cents"}, "percentages": {"basis_points"}}
    if not isinstance(values, dict) or set(values) != fields[method]:
        raise te._bad("Supply the selected method's input for each entered rider.")
    if method == "fixed":
        return units(values["cents"], costs.MAX_CENTS)
    if method == "percentages":
        return units(values["basis_points"], 10000)
    start = te._date(values["start_date"], "start_date")
    end = te._date(values["end_date"], "end_date")
    if not (start and end and event.get("start_date") and event.get("end_date")
            and event["start_date"] <= start <= end <= event["end_date"]):
        raise te._bad("Each rider needs an inclusive date range within the event dates.")
    return (date.fromisoformat(end) - date.fromisoformat(start)).days + 1


def calculate(body, event, rows):
    inputs, method = body["inputs"], body["method"]
    total = units(body["total_cents"], costs.MAX_CENTS)
    if body["currency"] != "USD" or method not in ("fixed", "days", "percentages"):
        raise te._bad("Choose a supported USD allocation method.")
    label = te._text(body["label"], "Line label", 120, required=True)
    if not isinstance(inputs, dict) or not rows or set(inputs) != {row["rider_id"] for row in rows}:
        raise te._bad("Enter inputs for every active entered rider.")
    weights = {row["rider_id"]: weight(method, inputs[row["rider_id"]], event) for row in rows}
    denominator = sum(weights.values())
    recipients = []
    if method == "fixed":
        if denominator != total:
            raise te._bad("The fixed amounts must add up to the line total.")
        cents = weights
    else:
        if not denominator or (method == "percentages" and denominator != 10000):
            raise te._bad("The weights must have a positive total and percentages must add up to 100%.")
        # FF-36-R002: largest remainder. Each rider gets the whole cents of total * weight / denominator; the cents left
        # over go one each to the largest remainders (total * weight mod denominator), ties broken by stable rider ID.
        # A zero weight has no remainder, so it never gets one. Receipts approved before keep "floor_then_rider_id".
        exact = {rid: divmod(total * value, denominator) for rid, value in weights.items()}
        cents = {rid: whole for rid, (whole, _) in exact.items()}
        ranked = sorted((rid for rid in weights if weights[rid] > 0), key=lambda rid: (-exact[rid][1], rid))
        recipients = sorted(ranked[:total - sum(cents.values())])
        for rid in recipients:
            cents[rid] += 1
    return {**body, "label": label, "rows": [{**row, "cents": cents[row["rider_id"]]} for row in rows],
            "remainder_recipients": recipients, "rounding_rule": "exact_cents" if method == "fixed" else ROUNDING_RULE}


async def displayed(db, person, event, body, session, *, expected=None):
    if set(body) != DRAFT:
        raise te._bad("Supply only the planning line, method, party inputs and prior allocation.")
    if event["status"] == te.CANCELLED:
        raise te._changed("event_cancelled", "A cancelled event cannot take a new allocation.")
    line_id = te._id(body["line_id"], "line_id")
    latest = await db[ALLOCATIONS].find_one({**scope(event), "line_id": line_id}, {"id": 1, "version": 1},
                                            sort=[("version", -1)], session=session)
    if body["prior_allocation_id"] != (latest["id"] if latest else None):
        raise changed()
    entries = await db[te.ENTRIES].find(
        {**scope(event), "active": True, "state": te.ENTERED},
        {"_id": 0, "id": 1, "version": 1, "rider_id": 1}, session=session,
    ).limit(costs.ROSTER_LIMIT + 1).to_list(costs.ROSTER_LIMIT + 1)
    if len(entries) > costs.ROSTER_LIMIT:
        raise te._changed("roster_too_large", "The entered roster exceeds 5,000 entries. A complete split is unavailable.")
    groups = {}
    for entry in sorted(entries, key=lambda e: e["id"]):
        groups.setdefault(entry["rider_id"], []).append({"id": entry["id"], "version": entry["version"]})
    names = await party_names(db, event, groups, session)
    rows = [{"rider_id": rid, "rider_name": names.get(rid, "Rider"), "entries": groups[rid]} for rid in sorted(groups)]
    # admission_revision also advances on the fence itself. Bind the actual source instead.
    fingerprint = te._digest([scope(event), person["id"], event["version"], event.get("start_date"),
                              event.get("end_date"), rows, body])
    if expected is not None and fingerprint != expected:
        raise changed()
    return {**calculate(body, event, rows), "event_id": event["id"], "event_version": event["version"],
            "start_date": event.get("start_date"), "end_date": event.get("end_date"),
            "preview_version": fingerprint}, (latest["version"] + 1 if latest else 1)


async def preview(db, user, event_id, body):
    require_trainer(user)
    async with await db.client.start_session(snapshot=True) as session:
        person = await current_trainer(db, user, session)
        event = await te._event(db, person, event_id, session=session)
        shown, _ = await displayed(db, person, event, body, session)
        return shown


async def approve(db, user, event_id, body):
    require_trainer(user)
    request_id = te.request_id_of(body.get("request_id"))
    expected = te._id(body.get("preview_version"), "preview_version")
    draft = {k: v for k, v in body.items() if k not in {"request_id", "preview_version"}}
    digest = te._digest(body)
    collection = db[ALLOCATIONS]

    async def commit(session):
        person = await current_trainer(db, user, session)
        event = await te._event(db, person, event_id, session=session)
        key = {**scope(event), "approved_by_user_id": person["id"], "request_id": request_id}
        existing = await collection.find_one(key, {"_id": 0}, session=session)
        if existing:
            if existing.pop("command_digest") != digest:
                raise te._changed("request_id_reused", "That request id was already used for a different allocation.")
            return existing
        event = await te._fence(db, person, event_id, session)
        shown, version = await displayed(db, person, event, draft, session, expected=expected)
        receipt = {**shown, **key, "id": te._new("allocation"), "version": version,
                   "approved_by_name": person.get("full_name") or "Trainer", "approved_at": te._now()}
        await collection.insert_one({**receipt, "_id": receipt["id"], "command_digest": digest}, session=session)
        return receipt

    try:
        await te._event(db, user, event_id)
        await collection.create_index([("barn_id", 1), ("event_id", 1), ("line_id", 1), ("version", 1)], unique=True)
        await collection.create_index([("barn_id", 1), ("event_id", 1), ("approved_by_user_id", 1), ("request_id", 1)], unique=True)
        try:
            return await te._transaction(db, commit)
        except DuplicateKeyError:
            # Re-enter on a fresh snapshot: exact receipt, reused key, or competing prior version.
            return await te._transaction(db, commit)
    except PyMongoError:
        raise unavailable() from None
    except HTTPException as error:
        if error.status_code == 503:
            raise unavailable() from None
        raise


def matching_withdrawal_term(scope, *, withdrawn_at, evidence):
    """Compare trusted immutable evidence supplied by its owner. There is no live hauling-term source yet."""
    if set(scope) != TERM_SCOPE or not evidence or any(evidence.get(k) != v for k, v in scope.items()):
        return None
    if (evidence.get("status") != "accepted" or evidence.get("disposition") not in ("released", "retained")
            or not all(evidence.get(k) for k in ("id", "term_version", "accepted_by_user_id", "content_digest"))):
        return None
    try:
        accepted, withdrawn = datetime.fromisoformat(evidence["accepted_at"]), datetime.fromisoformat(withdrawn_at)
        if accepted.utcoffset() is not None and withdrawn.utcoffset() is not None and accepted < withdrawn:
            return evidence
    except (KeyError, TypeError, ValueError):
        pass
    return None


def allocation_readback(receipt, withdrawals, *, accepted_terms=()):
    amounts = {row["rider_id"]: row["cents"] for row in receipt["rows"]}
    dispositions = []
    for fact in withdrawals:
        rid = fact["rider_id"]
        term_scope = {"barn_id": receipt["barn_id"], "event_id": receipt["event_id"], "line_id": receipt["line_id"],
                      "allocation_version": receipt["version"], "rider_id": rid}
        candidates = [e for e in accepted_terms if all(e.get(k) == v for k, v in term_scope.items())]
        term = matching_withdrawal_term(term_scope, withdrawn_at=fact["withdrawn_at"],
                                        evidence=candidates[0]) if len(candidates) == 1 else None
        dispositions.append({**fact, "approved_cents": amounts[rid],
                             "accepted_term": {k: term[k] for k in TERM_FIELDS} if term else None,
                             "status": term["disposition"] if term else "unresolved"})
    return {"receipt": receipt, "withdrawals": dispositions}


def _instant(value):
    try:
        instant = datetime.fromisoformat(value)
        return instant if instant.utcoffset() is not None else None
    except (TypeError, ValueError):
        return None


def _entered_at(entry):
    if entry.get("entered_at"):
        return _instant(entry["entered_at"])
    if not (entry["active"] or entry.get("withdrawn_from_state") == te.ENTERED):
        # A legacy terminal row without its previous state might only have waited.
        return None
    # Legacy entries can be admitted first to the waitlist and then to a
    # place. Once entered they cannot be admitted again. A retained final
    # admit therefore establishes entry for a row known to have held a place.
    for operation in reversed(entry.get("request_log") or []):
        if operation.get("op") == "admit":
            return _instant(operation.get("at"))
        if operation.get("op") == "create":
            return _instant(entry.get("created_at"))
    if entry.get("version") == 1 and entry.get("state") == te.ENTERED:
        return _instant(entry.get("created_at"))
    return None


async def _entry_history(db, event, riders, session):
    query = {**scope(event), "rider_id": {"$in": list(riders)}, "$or": [
        {"state": te.ENTERED, "active": True},
        {"state": te.WITHDRAWN, "active": False, "withdrawn_from_state": {"$in": [te.ENTERED, None]}},
    ]}
    fields = {key: 1 for key in ("id", "rider_id", "active", "state", "version", "created_at", "updated_at",
                                 "entered_at", "entered_revision", "withdrawn_revision", "withdrawn_from_state",
                                 "request_log.op", "request_log.at", "request_log.request_id")}
    parties = defaultdict(dict)
    async for entry in db[te.ENTRIES].find(query, fields, session=session):
        parties[entry["rider_id"]][entry["id"]] = entry
    return parties


def _withdrawal_fact(entry):
    return {"rider_id": entry["rider_id"], "entry_id": entry["id"], "entry_version": entry["version"],
            "withdrawn_at": entry["updated_at"]}


def _consistent_clock(entries):
    """A mixed legacy/new history needs UTC times that agree with the known fence order."""
    transitions = {}
    for entry in entries:
        for rev_field, time_field in (("entered_revision", "entered_at"), ("withdrawn_revision", "updated_at")):
            revision = entry.get(rev_field)
            if revision is None:
                continue
            instant = _instant(entry.get(time_field))
            if instant is None or transitions.setdefault(revision, instant) != instant:
                return False
    times = [transitions[revision] for revision in sorted(transitions)]
    return all(earlier < later for earlier, later in zip(times, times[1:]))


@dataclass
class Participation:
    exit_entry: dict | None = None
    joint_exits: list = field(default_factory=list)
    originals_withdrawn: list = field(default_factory=list)
    active: bool = False
    unknown: bool = False


def _participation(row, entries):
    """Find the first gap in entered places since this receipt, even after a return.

    The original places overlapped at approval. Extend their last exit only
    through intervals that already held a place before that exit.
    """
    result = Participation(active=any(entry["active"] for entry in entries.values()))
    original_ids = {e["id"] for e in row["entries"]}
    if not original_ids or not original_ids.issubset(entries):
        result.unknown = True
        return result
    originals = [entries[key] for key in original_ids]
    if any(entry["active"] for entry in originals):
        return result

    others = [entry for key, entry in entries.items() if key not in original_ids]
    # All modern transitions are ordered by the same event fence, including
    # all exits in one cancellation. Older records have UTC operation times.
    ordered = (all(isinstance(e.get("withdrawn_revision"), int) for e in entries.values() if not e["active"])
               and all(isinstance(e.get("entered_revision"), int) for e in others))
    if not ordered and not _consistent_clock(entries.values()):
        result.unknown = True
        return result

    def end(e):
        return e["withdrawn_revision"] if ordered else _instant(e.get("updated_at"))

    if any(_instant(e.get("updated_at")) is None for e in entries.values() if not e["active"]):
        result.unknown = True
        return result
    original_facts = sorted(originals, key=lambda e: e["id"])
    last = max(originals, key=lambda e: (end(e), e["id"]))
    known, uncertain = [], []
    for entry in others:
        if not entry["active"] and end(entry) <= end(last):
            continue
        start = entry["entered_revision"] if ordered else _entered_at(entry)
        if start is None:
            uncertain.append((_instant(entry.get("created_at")), entry))
            # Even when the admission itself aged out, a confirmation proves
            # that the rider was already entered then. Use it only as an upper bound.
            proofs = [_instant(op.get("at")) for op in (entry.get("request_log") or [])
                      if op.get("op", "").startswith("confirmation:")]
            if entry["active"]:
                proofs.append(_instant(entry.get("updated_at")))
            proved = min((at for at in proofs if at is not None), default=None)
            if proved is not None:
                known.append((proved, entry))
        else:
            known.append((start, entry))
    for start, entry in sorted(known, key=lambda pair: (pair[0], pair[1]["id"])):
        if start > end(last):
            break
        if start == end(last):
            # Without distinct operation order, equality cannot prove overlap.
            uncertain.append((start, entry))
        elif entry["active"]:
            result.originals_withdrawn = original_facts
            return result
        elif end(entry) > end(last):
            last = entry

    for earliest, entry in uncertain:
        if (earliest is None or earliest <= end(last)) and (entry["active"] or end(entry) > end(last)):
            result.unknown = True
            result.originals_withdrawn = original_facts
            return result
    # One bulk cancellation can remove several places atomically. Preserve
    # that joint cause without inventing an order between those entries.
    simultaneous = [e for e in entries.values() if not e["active"] and end(e) == end(last)]
    if len(simultaneous) > 1:
        if not ordered:
            commands = {next((op.get("request_id") for op in reversed(e.get("request_log") or [])
                              if op.get("op") == "cancel_with_withdrawals"), None) for e in simultaneous}
            if len(commands) != 1 or None in commands:
                result.unknown = True
                return result
        result.joint_exits = sorted(simultaneous, key=lambda e: e["id"])
        last = result.joint_exits[0]
    result.exit_entry = last
    if last["id"] not in original_ids:
        result.originals_withdrawn = original_facts
    return result


async def entry_impact(db, event, entry, session):
    """Original contribution or a later place whose removal ends continuous participation."""
    if entry["state"] != te.ENTERED:
        return [], {}
    rider_id = entry["rider_id"]
    query = {**scope(event), "rows.rider_id": rider_id}
    fields = {"_id": 0, "id": 1, "label": 1, "version": 1, "rows": {"$elemMatch": {"rider_id": rider_id}}}
    saved, amounts = [], {}
    history = None
    async for receipt in db[ALLOCATIONS].find(query, fields, session=session).sort([("approved_at", -1), ("id", 1)]):
        row, = receipt.pop("rows")
        if not any(e["id"] == entry["id"] for e in row["entries"]):
            if history is None:
                history = (await _entry_history(db, event, [rider_id], session))[rider_id]
            if any(e["active"] and e["id"] != entry["id"] for e in history.values()):
                continue
            state = _participation(row, history)
            if state.exit_entry or not state.active:
                continue
            # When older provenance is incomplete this existing line is
            # still relevant to the review; opening it shows the uncertainty.
        saved.append(receipt)
        amounts[receipt["id"]] = row["cents"]
    return saved, amounts


async def read(db, user, event_id, allocation_id):
    require_trainer(user)
    async with await db.client.start_session(snapshot=True) as session:
        person = await current_trainer(db, user, session)
        event = await te._event(db, person, event_id, session=session)
        receipt = await db[ALLOCATIONS].find_one({**scope(event), "_id": allocation_id}, PUBLIC, session=session)
        if not receipt:
            raise HTTPException(404, "Shared allocation unavailable.")
        history = await _entry_history(db, event, (r["rider_id"] for r in receipt["rows"]), session)
        exits, contributing, returned, unknown = [], [], [], []
        for row in receipt["rows"]:
            rid = row["rider_id"]
            state = _participation(row, history[rid])
            # A cancelled event can have surviving places in older data.
            # Flag the conflict alongside any independently established exit.
            if state.unknown or (event["status"] == te.CANCELLED and state.active):
                unknown.append(rid)
            if state.exit_entry:
                fact = _withdrawal_fact(state.exit_entry)
                if state.joint_exits:
                    fact["joint_entries"] = [{"entry_id": e["id"], "entry_version": e["version"]} for e in state.joint_exits]
                exits.append(fact)
                if state.active:
                    returned.append(rid)
            contributing.extend(_withdrawal_fact(e) for e in state.originals_withdrawn)
        view = allocation_readback(receipt, exits)
        if contributing:
            view["contributing_entry_withdrawals"] = contributing
        if returned:
            view["entered_again"] = returned
        if unknown:
            view["unavailable_entry_history"] = unknown
        return view
