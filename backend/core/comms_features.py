"""Per-environment switches for Communications features.

Staging runs with ``APP_ENV=production`` (docs/PILOT_SUPPORT_RUNBOOK.md), so
the environment name cannot tell staging from production. Each Communications
feature is instead named in ``COMMS_FEATURES``, a comma-separated list set per
Render service. Unset means every Communications feature is off, which is the
production default.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

ENV_VAR = "COMMS_FEATURES"
SIGNATURE_WEBHOOK_GATE = "signature_webhook_gate"
BROADCASTS = "broadcasts"
MESSAGE_CORRECTIONS = "message_corrections"


def enabled(feature: str, env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return feature in {part.strip().lower() for part in raw.split(",") if part.strip()}
