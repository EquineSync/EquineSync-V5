"""FF-02-R006 (IDENTITY_FEATURES=onboarding_gates): setup steps are gates of their own, not a share of a total.

Clause 2: ``GET /onboarding/progress`` (routes/onboarding.py) also names the step to resume (``resume_step``): the
first step, in the setup's own order, that is neither complete nor skipped, among the steps the setup page shows (it
hides the deferred ones). With every shown step complete or skipped, the first skipped one; with all complete, none.
The dashboard card (components/dashboard/SetupConciergeCard.jsx) then shows no percentage, and Resume and each step
open that step. With the switch off the answer is as before.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional, Sequence

ENV_VAR = "IDENTITY_FEATURES"
FEATURE = "onboarding_gates"
FINISHED = ("complete", "skipped")


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def resume_step(step_ids: Sequence[str], statuses: Mapping[str, str]) -> Optional[str]:
    """The step to resume, from the shown steps in order and each one's saved status."""
    unfinished = [step for step in step_ids if statuses.get(step) not in FINISHED]
    if unfinished:
        return unfinished[0]
    skipped = [step for step in step_ids if statuses.get(step) == "skipped"]
    return skipped[0] if skipped else None
