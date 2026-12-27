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


async def _a_change_at_or_after(db, horse_id, written, options):
    """Whether a recorded change of hands on this profile, or on any profile merged into it directly or through earlier
    merges (their changes stay with them, horse_merge_registry.STAYS), is dated at or after ``written`` or cannot be
    dated. A completed note or an accepted request counts. More profiles or changes than the cap, an unreadable
    ``written``, a missing id or a lookup error all count as one (fail closed); no recorded change at all does not."""
    from pymongo.errors import PyMongoError
    from core.ownership_period import HISTORY, HISTORY_CAP

    if not horse_id:
        return True
    try:
        profiles, frontier = [horse_id], [horse_id]
        while frontier:
            merged = await db.horses.find({"merged_into_horse_id": {"$in": frontier}}, {"_id": 0, "id": 1},
                                          **options).to_list(HISTORY_CAP + 1)
            frontier = [row["id"] for row in merged if row.get("id") and row["id"] not in profiles]
            profiles += frontier
            if len(profiles) > HISTORY_CAP:
                return True
        seen = 0
        for collection, finished, date_field in HISTORY:
            rows = await getattr(db, collection).find({"horse_id": {"$in": profiles}, "status": finished},
                                                      {"_id": 0, date_field: 1}, **options).to_list(HISTORY_CAP - seen + 1)
            seen += len(rows)
            if seen > HISTORY_CAP:
                return True
            for entry in rows:
                at = _moment(entry.get(date_field))
                if at is None or written is None or at >= written:
                    return True
    except PyMongoError:
        return True
    return False


async def end_by_recorded_changes(db, horse, *, session=None):
    """An instruction saved before ownership periods were recorded, on a horse with no ownership stamp (management notes
    wrote no stamp before #1083), has ended when any recorded change of hands is dated at or after it or cannot be dated,
    or when the person who set it can no longer write as its owner. Recorded history can end an instruction here, never
    keep one: a horse with a stamp is decided by ``current_record`` alone."""
    from pymongo.errors import PyMongoError

    row = horse.get(RECORD)
    if not isinstance(row, dict) or not row or "owner_period" in row or not current_record(horse)[0]:
        return horse
    period = ownership_period(horse)
    if period.get("transfer_id") or period.get("at"):
        return horse
    ended = {**horse, RECORD: None, CHANGE: {**period, "ended_record": True, "owner_change_confirmed": False}}
    options = {"session": session} if session is not None else {}
    if await _a_change_at_or_after(db, horse.get("id"), _moment(row.get("updated_at")), options):
        return ended
    try:
        setter = row.get("updated_by_user_id")
        if setter:
            from core.leasee_grants import may_write_as_owner
            person = await db.users.find_one({"id": setter}, {"_id": 0}, **options)
            if not person or not await may_write_as_owner(db, person, horse):
                return ended
    except PyMongoError:
        return ended
    return horse


def through_transfer(horse, transfer_id, at):
    """Carry the existing care period through a recorded operation that did not change owners."""
    return {**ownership_period(horse), "through_transfer": {"transfer_id": transfer_id, "at": at}}


async def _owner_relation(db, first, second, *, session=None):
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
    if not first.get(RECORD) and CHANGE not in first:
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
    resolved = await end_by_recorded_changes(db, horse, session=session)
    relation = await _owner_relation(db, resolved, next_owners, session=session)
    if relation == "same":
        care = {CHANGE: through_transfer(resolved, transfer_id, at)}
        active, _ = current_record(resolved)
        if active and "owner_period" not in active:
            # The carried period of a horse that had no stamp has no transfer either: bind the instruction to it now, so
            # this note, stamped after it, is never read as a change of hands that ended it.
            period = ownership_period(resolved)
            care[RECORD] = {**active, "owner_period": [period.get("transfer_id"), period.get("at")]}
        elif not active and current_record(horse)[0]:
            care[RECORD] = None   # the recorded changes ended it: clear it in the same update
        return care
    active, lapsed = current_record(resolved)
    return {RECORD: None, CHANGE: {"transfer_id": transfer_id, "at": at, "ended_record": bool(active) or lapsed,
                                   "owner_change_confirmed": bool(active) and relation == "changed"}}


async def _duplicate_history_keeps_record(db, kept, duplicate, active, transfer_id, at, session):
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
    # The two profiles name the same owner, who signed after the duplicate's latest ownership change. Transfer notes
    # cannot show a co-owner removed before that, so an instruction older than the carried stamp ends.
    return written > latest


async def merge_updates_for(db, kept, duplicate, stamp, *, owner_added, session):
    """When the duplicate's stamp is carried, its own history must support the kept instruction. When it is not carried
    (the kept stamp is newer) but names a different change of hands, the kept instruction must be newer than that too."""
    other_id, other_at = duplicate.get("ownership_transfer_last_id"), duplicate.get("ownership_transfer_last_at")
    if not stamp and not owner_added:
        kept = await end_by_recorded_changes(db, kept, session=session)
        active, _ = current_record(kept)
        if not active:
            return {}
        written = _moment(active.get("updated_at"))
        if not (other_id or other_at):
            # The other profile has no stamp, but its recorded changes of hands stay with it (horse_merge_registry.STAYS),
            # so the kept horse's own history never shows them: the instruction must be newer than every one.
            if not await _a_change_at_or_after(db, duplicate.get("id"), written,
                                               {"session": session} if session is not None else {}):
                return {}
        elif other_id == kept.get("ownership_transfer_last_id"):
            return {}
        else:
            other = _moment(other_at)
            if written and other and written > other:
                return {}
        return {RECORD: None, CHANGE: {**ownership_period(kept), "ended_record": True, "owner_change_confirmed": False}}
    transfer_id, at = stamp.get("ownership_transfer_last_id"), stamp.get("ownership_transfer_last_at")
    kept = await end_by_recorded_changes(db, kept, session=session)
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
