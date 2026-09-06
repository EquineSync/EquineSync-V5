"""Shared schedule-conflict classification.

Both the task engine (``task_engine.py``) and care-records medication logs
(``routes/care.py``) run the same "did this overlap an existing
non-terminal row?" state machine, differing only in how they build the
``overlaps`` list (their queries scope by different fields) and the reason
code attached to a review-required result. This module holds that shared
state machine so the two call sites can't drift out of sync.
"""
from __future__ import annotations

from typing import Any, Dict, List


def classify_schedule_conflict(
    *,
    overlaps: List[Dict[str, Any]],
    allow_override: bool,
    reason: str,
) -> Dict[str, Any]:
    """Turn an already-fetched list of overlapping rows into a conflict verdict.

    ``overlaps`` is expected to already be filtered down (barn/tenant scope,
    terminal-status exclusion, whatever else the caller's query needs) — this
    function only decides clear / override_accepted / review_required.
    """
    if not overlaps:
        return {"state": "clear", "overlaps": [], "requires_review": False}
    if allow_override:
        return {
            "state": "override_accepted",
            "overlaps": overlaps,
            "requires_review": False,
            "reason": "explicit_schedule_conflict_override",
        }
    return {
        "state": "review_required",
        "overlaps": overlaps,
        "requires_review": True,
        "reason": reason,
    }
