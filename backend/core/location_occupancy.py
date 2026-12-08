"""FF-18-R003 planned occupancy over current, server-resolved placement revisions."""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import AbstractSet, Iterable


def _instant(value: datetime | None) -> datetime | None:
    if value is None or value.utcoffset() is None:
        return None
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class Placement:
    placement_id: str
    revision: int
    barn_id: str
    location_id: str
    horse_id: str
    start: datetime | None
    end: datetime | None

    def __post_init__(self):
        # Normalize before approval equality and boundary comparisons, including DST folds.
        object.__setattr__(self, "start", _instant(self.start))
        object.__setattr__(self, "end", _instant(self.end))


@dataclass(frozen=True)
class PlacementRead:
    placement: Placement
    state: str
    approved_snapshot: Placement | None


@dataclass(frozen=True)
class PlannedOccupancy:
    approved: int
    pending: int
    complete: bool


def count_planned_occupancy(rows: Iterable[PlacementRead], *, at: datetime, barn_id: str,
                            location_id: str, visible_horse_ids: AbstractSet[str],
                            source_complete: bool) -> PlannedOccupancy:
    """Consume current revisions only. An incomplete result contains known counts.

    The reader supplies canonical horse IDs and a completeness flag for this caller
    and location. Cursor errors must propagate or mark the source incomplete.
    """
    instant = _instant(at)
    if instant is None:
        raise ValueError("An occupancy query requires a timezone-aware instant")

    approved = set()
    pending = set()
    complete = source_complete
    for row in rows:
        placement = row.placement
        if (placement.barn_id != barn_id or placement.location_id != location_id
                or placement.horse_id not in visible_horse_ids):
            continue
        if row.state in {"withdrawn", "rejected", "superseded"}:
            continue
        if (not placement.placement_id or placement.revision < 1
                or placement.start is None or placement.end is None or placement.start >= placement.end):
            complete = False
            continue
        if row.state == "pending":
            members = pending
        elif row.state == "approved" and row.approved_snapshot == placement:
            members = approved
        else:
            complete = False
            continue
        if placement.start <= instant < placement.end:
            members.add(placement.horse_id)

    return PlannedOccupancy(len(approved), len(pending), complete)
