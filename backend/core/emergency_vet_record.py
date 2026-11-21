"""The standing emergency instruction belongs to one ownership period of a horse."""
from datetime import datetime, timezone


RECORD = "emergency_vet_authorization"
CHANGE = "emergency_vet_owner_change"


def ownership_period(horse):
    # Older horses already carry the transfer stamp alongside their owner fields.
    latest = {"transfer_id": horse.get("ownership_transfer_last_id"), "at": horse.get("ownership_transfer_last_at")}
    care = horse.get(CHANGE) or {}
    observed = care.get("through_transfer") or care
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
    row = horse.get(RECORD) or {}
    period = ownership_period(horse)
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


def transfer_updates(horse, new_owner_id, transfer_id, at):
    """Include these fields in the same transaction as the ownership write."""
    from core.horse_transfer_continuity import owner_ids

    if set(owner_ids(horse)) == {new_owner_id}:
        # A management note may restate the same ownership. Keep the actual
        # ownership boundary even though this note receives a new transfer ID.
        return {CHANGE: {**ownership_period(horse), "through_transfer": {"transfer_id": transfer_id, "at": at}}}
    active, _ = current_record(horse)
    return {RECORD: None, CHANGE: {"transfer_id": transfer_id, "at": at, "ended_record": bool(active)}}


def for_horse_response(horse):
    """Keep the old owner's instructions out of general horse reads as well."""
    if not horse.get(RECORD) and CHANGE not in horse:
        return horse
    out = dict(horse)
    out.pop(CHANGE, None)
    if horse.get(RECORD):
        current, _ = current_record(horse)
        out[RECORD] = {k: v for k, v in current.items() if k != "owner_period"} if current else None
    return out
