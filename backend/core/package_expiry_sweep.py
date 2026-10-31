"""The at-expiry sweep for lesson package credits (FF-14-R006, Training's trigger).

Founder, 31 Oct 2026: a trainer may set a package's credits to expire, then be forfeit or
refunded. Training snapshots the terms on each purchase (core/package_terms.py); Finance's
core/trainer_package_expiry.apply_expiry acts on one purchase once. This sweep finds the
purchases whose credits have expired and hands each to apply_expiry. It moves nothing itself.

Selected: a purchase that is active or depleted, has no expiry_applied_key yet, and either has
expiring terms whose expiry has passed, has expiring terms with no readable expiry date, or had
terms that could not be read at activation (the last two are recorded for review); and, so a
lost notice is resent, any purchase whose refund-due notice is still pending, whatever its status
(a confirmed refund can move it on before the notice is written). apply_expiry writes the key on
every terminal outcome, so a finished purchase is never selected again unless its refund-due
notice is pending. Any writer that later changes a purchase's credit_expires_at or terms_version
must unset expiry_applied_key, or this sweep will not reconsider it. It must leave
expiry_notice_pending alone: clearing it would drop a notice that is still owed (Finance, 31 Oct).

A notice still owed after apply_expiry returns (notice_pending in its result, or a pending notice
on a purchase apply_expiry found not due) is counted under NOTICE_PENDING and, like a purchase that
raised, makes the pass a failure (failed()).

A "conflict" is retried on the next pass: a lesson used a credit between the read and the write,
or a refund is still held for receipt review (financial_effect set), which can last. A pass reads
every selected purchase in pages, up to PASS_LIMIT, so purchases that keep conflicting or failing
never keep newer expiries from being reached.

Dormant: a no-op unless TRAINING_FEATURES names packages.
"""
from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime, timezone
from typing import Dict, Optional

logger = logging.getLogger("equinesync.package_expiry_sweep")
PAGE = 200
PASS_LIMIT = 5000
NOTICE_PENDING = "notice_pending"


async def sweep(db, *, now: Optional[datetime] = None, page: int = PAGE, limit: int = PASS_LIMIT) -> Dict[str, int]:
    """One pass: outcome -> count ("error" for a purchase that raised). One purchase failing
    does not stop the others."""
    from core import training_features
    if not training_features.enabled(training_features.PACKAGES):
        return {}
    from core import trainer_package_expiry as expiry
    if now is not None and now.tzinfo is None:
        raise ValueError("now must carry a time zone")  # a naive time would be read as server-local
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    query = {
        "$or": [
            {"status": {"$in": list(expiry.APPLICABLE_STATUSES)},
             "expiry_applied_key": {"$exists": False},
             "$or": [{"credit_expiry.expires": True, "credit_expires_at": {"$lte": now.isoformat()}},
                     {"credit_expiry.expires": True, "credit_expires_at": {"$not": {"$type": "string"}}},
                     {"credit_expiry_unreadable": True}]},
            # Applied, but the trainer's refund-due notice has not been written yet, in any status:
            # apply_expiry resends it (outcome already_applied) and moves no credits.
            {"expiry_notice_pending": True},
        ],
    }
    cursor = db.trainer_package_purchases.find(query, {"_id": 0, "id": 1, "expiry_notice_pending": 1}).sort(
        [("credit_expires_at", 1), ("id", 1)]).batch_size(page).limit(limit)
    counts: Counter = Counter()
    async for row in cursor:
        try:
            result = await expiry.apply_expiry(db, row["id"], now=now)
            counts[result["outcome"]] += 1
            # The trainer's refund-due notice is still owed: apply_expiry could not write it, or found
            # the purchase not due (its expiry was reset after the notice was lost) and so never tried.
            if result.get("notice_pending") or (row.get("expiry_notice_pending") and result["outcome"] == expiry.NOT_DUE):
                counts[NOTICE_PENDING] += 1
            if result["outcome"] == expiry.NOT_DUE:  # a pending notice on a reset expiry, or a non-UTC date that sorts early
                logger.warning("package expiry sweep selected %s but apply_expiry found it not due", row["id"])
        except Exception:
            counts["error"] += 1
            logger.exception("package expiry sweep failed for purchase %s", row["id"])
    return dict(counts)


def failed(counts: Dict[str, int]) -> bool:
    """Whether a pass should show on readiness: a purchase raised, or a notice is still owed."""
    return bool(counts.get("error") or counts.get(NOTICE_PENDING))
