"""Per-environment switches for Experience features.

Staging runs with ``APP_ENV=production`` (docs/PILOT_SUPPORT_RUNBOOK.md), so
the environment name cannot tell staging from production. Each Experience
feature is instead named in ``EXPERIENCE_FEATURES``, a comma-separated list set
per Render service. Unset means every Experience feature is off, which is the
production default.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

ENV_VAR = "EXPERIENCE_FEATURES"
LEAD_FORM = "lead_form"


def enabled(feature: str, env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return feature in {part.strip().lower() for part in raw.split(",") if part.strip()}
