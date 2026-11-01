"""Per-environment switches for Horse Lifecycle (HLC) features.

Staging runs with ``APP_ENV=production`` (docs/PILOT_SUPPORT_RUNBOOK.md), so
the environment name cannot tell staging from production. Each HLC feature is
instead named in ``HLC_FEATURES``, a comma-separated list set per Render
service. Unset means every HLC feature is off, which is the production default.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

ENV_VAR = "HLC_FEATURES"
STAGED_TRANSFERS = "staged_transfers"
# FF-05-R009: optional Gmail inbox import (docs/INBOX_GMAIL_IMPORT.md).
INBOX_GMAIL = "inbox_gmail"
# FF-07-R004 gap 3: a transfer holds the previous owner's grants for the new
# owner's review (core/transfer_grant_review.py).
TRANSFER_GRANT_REVIEW = "transfer_grant_review"
# FF-06-R004: the passport projection read (core/horse_passport_projection.py).
PASSPORT_PROJECTION = "passport_projection"


def enabled(feature: str, env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return feature in {part.strip().lower() for part in raw.split(",") if part.strip()}
