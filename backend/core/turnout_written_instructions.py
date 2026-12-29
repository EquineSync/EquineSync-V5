"""FF-09-R005 piece 1: each horse's own written weather and gear instructions beside its turnout.

Behind ``CARE_WEATHER_CONTEXT_ENABLED`` (off). With it on, the staff turnout read (``recovery_turnout.decorate``)
adds ``turnout_written_instructions`` to each turnout task it shows: for each linked horse whose Care Ledger has
them, its ``turnout.weather_rules`` and ``turnout.required_apparel``, as people wrote them there. Blankets, fly gear
and sun sheets are whatever those instructions say (product answer of 24 Nov 2026, CE-4c).

Context only (QR-095): nothing here reads a weather reading, applies a threshold or decides what a horse wears. The
performer reads what is written and records what they did, as today. The read it joins is barn staff only, and it
shows no task for a horse the reader cannot read (FD-27), so these lines reach nobody else. With the switch off, the
read is as before, with no new field.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Iterable, Mapping, Optional

SWITCH = "CARE_WEATHER_CONTEXT_ENABLED"
FIELDS = ("weather_rules", "required_apparel")   # the Care Ledger's turnout section (routes/horse_ledger.py)


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(SWITCH) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _written(value: Any) -> Optional[str]:
    """The text as written; an older list of items is joined. Nothing written is None, never an empty line."""
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, list):
        return ", ".join(item.strip() for item in value if isinstance(item, str) and item.strip()) or None
    return None


async def by_horse(db, horse_ids: Iterable[str]) -> Dict[str, Dict[str, str]]:
    """{horse id: {field: text}} for the horses given that have either instruction written; the caller has already
    decided the reader may read each of these horses."""
    ids = sorted({horse_id for horse_id in horse_ids if isinstance(horse_id, str) and horse_id})
    if not ids:
        return {}
    rows = await db.horse_care_profiles.find(
        {"horse_id": {"$in": ids}}, {"_id": 0, "horse_id": 1, **{f"turnout.{field}": 1 for field in FIELDS}},
    ).to_list(length=None)
    out: Dict[str, Dict[str, str]] = {}
    for row in rows:
        turnout = row.get("turnout") if isinstance(row.get("turnout"), dict) else {}
        written = {field: _written(turnout.get(field)) for field in FIELDS}
        if any(written.values()):
            out[row["horse_id"]] = {field: text for field, text in written.items() if text}
    return out


def for_task(task: Dict[str, Any], written: Dict[str, Dict[str, str]]) -> list:
    """The task's linked horses that have instructions written, in the task's own order, each once."""
    return [{"horse_id": horse_id, **written[horse_id]}
            for horse_id in dict.fromkeys(task.get("linked_horse_ids") or []) if horse_id in written]
