"""Per-environment switches for Reliability features.

Staging runs with ``APP_ENV=production`` (docs/PILOT_SUPPORT_RUNBOOK.md), so the environment name cannot tell staging
from production. Each Reliability feature is instead named in ``RELIABILITY_FEATURES``, a comma-separated list set per
Render service. Unset means every Reliability feature is off, which is the production default.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

ENV_VAR = "RELIABILITY_FEATURES"
# FF-40-R007: a critical notice's urgent text (core/sms_notices.py). Live sending also needs TWILIO_SMS_ENABLED.
SMS_NOTICES = "sms_notices"


def enabled(feature: str, env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return feature in {part.strip().lower() for part in raw.split(",") if part.strip()}
