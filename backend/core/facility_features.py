"""Per-environment switches for Facilities group features.

Staging runs with ``APP_ENV=production`` (docs/PILOT_SUPPORT_RUNBOOK.md), so
the environment name cannot tell staging from production. Each Facilities
feature is named in ``FACILITY_FEATURES``, a comma-separated list set per
Render service. Unset means every Facilities feature is off, which is the
production default.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

ENV_VAR = "FACILITY_FEATURES"
MAINTENANCE = "maintenance"
INVENTORY_COUNTS = "inventory_counts"
# FF-37-R003 PR 2: a dry lot is its own kind of place (core/facility_locations.kinds), so the capacity report keeps it
# apart from paddocks and pastures. Off, the kinds are as before.
DRYLOT_KIND = "drylot_kind"


def enabled(feature: str, env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return feature in {part.strip().lower() for part in raw.split(",") if part.strip()}
