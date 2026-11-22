"""The standing emergency instruction belongs to one ownership period of a horse."""
from datetime import datetime, timezone


RECORD = "emergency_vet_authorization"
CHANGE = "emergency_vet_owner_change"


def ownership_period(horse):
    # Older horses already carry the transfer stamp alongside their owner fields.
    latest = {"transfer_id": horse.get("ownership_transfer_last_id"), "at": horse.get("ownership_transfer_last_at")}
    care = horse.get(CHANGE)
    if not isinstance(care, dict):
        return latest
    observed = care.get("through_transfer") or care
    if not isinstance(observed, dict):
        return latest
    if care and all(observed.get(k) == v for k, v in latest.items()):
        return care
    # A later merge or older application can carry a newer ownership stamp.
    return latest


def _moment(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return instant if instant.tzinfo else instant.replace(tzinfo=timezone.utc)


def current_record(horse):
    """Return the effective instruction and whether an earlier instruction ended."""
    row = horse.get(RECORD)
    period = ownership_period(horse)
    if row is not None and not isinstance(row, dict):
        return {}, True
    if not row:
        return {}, bool(period.get("ended_record"))
    if "owner_period" in row:
        current = row["owner_period"] == [period.get("transfer_id"), period.get("at")]
    elif not (period.get("transfer_id") or period.get("at")):
        current = True
    else:
        # A legacy instruction has no bound period. A missing, equal or unreadable
        # timestamp cannot establish that the new owner set it after the transfer.
        written, changed = _moment(row.get("updated_at")), _moment(period.get("at"))
        current = bool(written and changed and written > changed)
    return (row, False) if current else ({}, True)


def through_transfer(horse, transfer_id, at):
    """Carry the existing care period through a recorded operation that did not change owners."""
    return {**ownership_period(horse), "through_transfer": {"transfer_id": transfer_id, "at": at}}


def _same_owner_note(note, owner):
    # A historical from_owner_id alone could conceal a removed co-owner. Current contact links
    # cannot prove two differently named references represented the same person at that earlier time.
    return (note.get("from_owner_id") == owner and note.get("to_owner_id") == owner
            and note.get("from_owner_people") == [owner])


async def _historical_person(db, reference, options):
    # A failed ownership lookup stores raw contact IDs in from_owner_people. Only an
    # unambiguous account ID can identify the same individual in a dated note.
    if await db.owners.find_one({"id": reference}, {"_id": 1}, **options):
        return False
    people = await db.users.find({"id": reference}, {"_id": 1}, **options).to_list(2)
    return len(people) == 1


async def _latest_note_owner(db, horse_id, stamp_id, latest, options):
    note = await db.horse_transfers.find_one({"horse_id": horse_id, "id": stamp_id, "status": "completed"},
                                             {"_id": 0, "from_owner_id": 1, "to_owner_id": 1,
                                              "from_owner_people": 1, "created_at": 1}, **options)
    owner = (note or {}).get("to_owner_id")
    if isinstance(owner, str) and owner and _same_owner_note(note, owner) and _moment(note.get("created_at")) == latest:
        return owner
    return None


async def _historical_owner_matches(db, horse, owner, options):
    # The historical note itself must name one actual account. Only the current horse's
    # references may be resolved through today's contact records.
    if not await _historical_person(db, owner, options):
        return False
    return await _owner_relation(db, horse, {"owner_id": owner}, session=options.get("session"), resolve_aliases=True) == "same"


async def _continuous_history(db, horse_id, stamp_id, latest, written, bound, owner, options):
    from core.ownership_period import HISTORY, HISTORY_CAP

    # Legacy records have only a signature time. A bound record has an originating
    # transfer, or explicitly predates any transfer, so verify that period too.
    anchor = written if bound is None else _moment(bound[1])
    found_anchor = bound in (None, [None, None])
    found_stamp = False
    seen = 0
    for collection, finished, date_field in HISTORY:
        fields = {"_id": 0, "id": 1, "status": 1, date_field: 1,
                  "from_owner_id": 1, "to_owner_id": 1, "from_owner_people": 1}
        rows = await db[collection].find({"horse_id": horse_id}, fields, **options).to_list(HISTORY_CAP - seen + 1)
        seen += len(rows)
        if seen > HISTORY_CAP:
            return False
        for entry in rows:
            state = entry.get("status")
            if state in ("pending", "approved", "owner_approved", "barn_approved", "pending_acceptance",
                         "canceled", "cancelled", "declined"):
                continue
            at = _moment(entry.get(date_field))
            if state != finished or at is None or at > latest or at == written:
                return False
            if bound and anchor and at == anchor:
                if entry.get("id") != bound[0]:
                    return False
                found_anchor = True
                continue
            if anchor and at < anchor:
                # A duplicate's final same-owner note may already predate the kept instruction.
                if entry.get("id") == stamp_id and at == latest and collection == "horse_transfers" and _same_owner_note(entry, owner):
                    found_stamp = True
                continue
            if collection != "horse_transfers" or not _same_owner_note(entry, owner):
                return False
            if entry.get("id") == stamp_id and at == latest:
                found_stamp = True
    return found_anchor and found_stamp


async def resolve_historical_notes(db, horse, *, session=None):
    """Keep an older instruction only when the recorded history proves ownership never changed."""
    from pymongo.errors import PyMongoError
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS

    row = horse.get(RECORD) or {}
    if not isinstance(row, dict) or not row or not current_record(horse)[1]:
        return horse
    stamp_id = horse.get("ownership_transfer_last_id")
    stamp_at = horse.get("ownership_transfer_last_at")
    latest, written = _moment(stamp_at), _moment(row.get("updated_at"))
    if not horse.get("id") or not isinstance(stamp_id, str) or not stamp_id or not written or not latest or written >= latest:
        return horse
    bound = row.get("owner_period")
    anchor = None
    if "owner_period" in row:
        if not isinstance(bound, list) or len(bound) != 2:
            return horse
        anchor = _moment(bound[1])
        if bound != [None, None] and (not bound[0] or not anchor or anchor >= written):
            return horse

    # A care-specific sale stamp is evidence even when its historical transfer row is missing.
    known = horse.get(CHANGE) or {}
    if not isinstance(known, dict):
        return horse
    if "ended_record" in known:
        known_at = _moment(known.get("at"))
        if not known_at or known_at >= written:
            return horse
        if bound is not None and bound != [known.get("transfer_id"), known.get("at")] and (not anchor or known_at >= anchor):
            return horse

    options = {"session": session} if session is not None else {}
    try:
        # Most historical sales stop at this indexed lookup. Only a completed same-owner
        # management note can make the generic last-transfer stamp a false sale boundary.
        owner = await _latest_note_owner(db, horse["id"], stamp_id, latest, options)
        if not owner:
            return horse
        # The input may have a provider's redactions. Check the actual horse and this version
        # of the grant internally without adding any owner identity to its response.
        source = await db.horses.find_one({"id": horse["id"], "ownership_transfer_last_id": stamp_id,
                                           "ownership_transfer_last_at": stamp_at, RECORD + ".updated_at": row["updated_at"]},
                                          {field: 1 for field in (*OWNER_FIELDS, *OWNER_LIST_FIELDS)}, **options)
        if not await _historical_owner_matches(db, source or {}, owner, options):
            return horse
        if not await _continuous_history(db, horse["id"], stamp_id, latest, written, bound, owner, options):
            return horse
    except PyMongoError:
        return horse

    transfer_id, at = bound or (None, None)
    return {**horse, CHANGE: {"transfer_id": transfer_id, "at": at,
                              "through_transfer": {"transfer_id": stamp_id, "at": stamp_at}}}


async def _owner_relation(db, first, second, *, session=None, resolve_aliases=False):
    """Return same, changed between two identified sole owners, or unproven for this operation."""
    from core.horse_owner_needed import owners_named
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS, RECORD_PEOPLE_FIELDS, record_people
    from pymongo.errors import PyMongoError

    for horse in (first, second):
        if any(horse.get(f) is not None and not isinstance(horse[f], str) for f in OWNER_FIELDS):
            return "unproven"
        for field in OWNER_LIST_FIELDS:
            values = horse.get(field)
            if values is not None and (not isinstance(values, list) or any(not isinstance(v, str) or not v for v in values)):
                return "unproven"
    before, after = owners_named(first), owners_named(second)
    if not before or not after:
        return "unproven"

    def namespaces(horse):
        users = {uid for uid in (horse.get("owner_user_id"), *(horse.get("owner_user_ids") or [])) if uid}
        mixed = {uid for uid in (horse.get("owner_id"), horse.get("primary_owner_id"),
                                 *(horse.get("secondary_owner_ids") or [])) if uid}
        return users, mixed

    first_users, first_mixed = namespaces(first)
    second_users, second_mixed = namespaces(second)
    if first_users == second_users and first_mixed == second_mixed:
        return "same"   # exactly the same references in the same namespaces
    if not resolve_aliases and not first.get(RECORD) and CHANGE not in first:
        return "same" if before == after else "unproven"
    named = before | after
    options = {"session": session} if session is not None else {}
    fields = {"_id": 0, "id": 1, **{f: 1 for f in RECORD_PEOPLE_FIELDS}}
    try:
        # A horse keeps its named owner record when it moves barns. The transfer already
        # checked each newly chosen record's barn; resolve existing references by their IDs.
        records = await db.owners.find({"id": {"$in": sorted(named)}}, fields, **options).to_list(len(named) + 1)
        if not records and before == after:
            return "same"  # the same direct account references
        contacts = {}
        for row in records:
            people = record_people(row, require_valid=True)
            if row["id"] in contacts or len(people) != 1:
                return "unproven"
            contacts[row["id"]] = next(iter(people))
        # A typed user field cannot be interpreted as naming a contact instead.
        if (first_users | second_users) & set(contacts):
            return "unproven"
        principals = {contacts.get(ref, ref) for ref in named}
        # Check for a real, unambiguous person behind every reference. This is stronger than
        # the notification helper, which is allowed to ignore an unreachable co-owner.
        keys = principals | set(contacts)
        rows = await db.users.find({"id": {"$in": sorted(keys)}}, {"_id": 0, "id": 1}, **options).to_list(len(keys) + 1)
        found = [row["id"] for row in rows]
        if len(found) != len(set(found)) or set(found) != principals or set(contacts) & set(found):
            return "unproven"
    except PyMongoError:
        return "unproven"
    previous = {contacts.get(ref, ref) for ref in before}
    following = {contacts.get(ref, ref) for ref in after}
    if previous == following:
        return "same"
    return "changed" if len(previous) == len(following) == 1 else "unproven"


async def transfer_updates_for(db, horse, next_owners, transfer_id, at, *, session=None):
    """Include these care fields in the same transaction as the ownership write."""
    horse = await resolve_historical_notes(db, horse, session=session)
    relation = await _owner_relation(db, horse, next_owners, session=session)
    if relation == "same":
        return {CHANGE: through_transfer(horse, transfer_id, at)}
    active, lapsed = current_record(horse)
    return {RECORD: None, CHANGE: {"transfer_id": transfer_id, "at": at, "ended_record": bool(active) or lapsed,
                                   "owner_change_confirmed": bool(active) and relation == "changed"}}


async def _duplicate_history_keeps_record(db, kept, duplicate, active, transfer_id, at, session):
    from pymongo.errors import PyMongoError

    written, latest = _moment(active.get("updated_at")), _moment(at)
    if not written or not latest or not isinstance(transfer_id, str) or not transfer_id or not duplicate.get("id"):
        return False
    if await _owner_relation(db, kept, duplicate, session=session) != "same":
        return False
    # A previous merge's boundary can belong to a third profile. Its history is not on this duplicate.
    boundary = duplicate.get(CHANGE, {})
    if not isinstance(boundary, dict):
        return False
    if "ended_record" in boundary:
        boundary_at = _moment(boundary.get("at"))
        if not boundary_at or boundary_at >= written:
            return False
    options = {"session": session}
    try:
        owner = await _latest_note_owner(db, duplicate["id"], transfer_id, latest, options)
        if not owner or not await _historical_owner_matches(db, duplicate, owner, options):
            return False
        return await _continuous_history(db, duplicate["id"], transfer_id, latest, written, None, owner, options)
    except PyMongoError:
        return False


async def merge_updates_for(db, kept, duplicate, stamp, *, owner_added, session):
    """When the duplicate's stamp is carried, its own history must support the kept instruction."""
    if not stamp and not owner_added:
        return {}
    transfer_id, at = stamp.get("ownership_transfer_last_id"), stamp.get("ownership_transfer_last_at")
    kept = await resolve_historical_notes(db, kept, session=session)
    active, lapsed = current_record(kept)
    if not stamp:
        # C99 copies the duplicate's owners onto an ownerless profile. A legacy grant
        # there has no proven issuer. Preserve the ordinary ownership fence as it stands.
        if not active and not lapsed:
            return {}
        return {RECORD: None, CHANGE: {**ownership_period(kept), "ended_record": True, "owner_change_confirmed": False}}
    if active and await _duplicate_history_keeps_record(db, kept, duplicate, active, transfer_id, at, session):
        return {CHANGE: through_transfer(kept, transfer_id, at)}
    return {RECORD: None, CHANGE: {"transfer_id": transfer_id, "at": at, "ended_record": bool(active) or lapsed,
                                   "owner_change_confirmed": False}}


def for_horse_response(horse):
    """Keep the old owner's instructions out of general horse reads as well."""
    if horse.get(RECORD) is None and CHANGE not in horse:
        return horse
    out = dict(horse)
    out.pop(CHANGE, None)
    if horse.get(RECORD) is not None:
        current, _ = current_record(horse)
        out[RECORD] = {k: v for k, v in current.items() if k != "owner_period"} if current else None
    return out
