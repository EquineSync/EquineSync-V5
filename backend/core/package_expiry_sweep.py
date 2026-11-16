"""The at-expiry sweep for lesson package credits (FF-14-R006, Training's trigger).

Founder, 31 Oct 2026: a trainer may set a package's credits to expire, then be forfeit or
refunded. Training snapshots the terms on each purchase (core/package_terms.py); Finance's
core/trainer_package_expiry.apply_expiry acts on one purchase once. This sweep finds the
purchases whose credits have expired and hands each to apply_expiry. It moves nothing itself.

Selected: a purchase that is active or depleted, has no expiry_applied_key yet, and either has
expiring terms whose expiry has passed, has expiring terms with no readable expiry date, or had
terms that could not be read at activation (the last two are recorded for review); and, so a
lost notice is resent, any purchase whose refund-due notice is still pending, whatever its status
(a confirmed refund can move it on before the notice is written), and likewise any purchase with
a buyer's account-credit notice still owed (Finance, FU-FIN-01). apply_expiry writes the key on
every terminal outcome, so a finished purchase is never selected again unless its refund-due
notice is pending. Any writer that later changes a purchase's credit_expires_at or terms_version
must unset expiry_applied_key, or this sweep will not reconsider it, and must keep the terms' in_force
marker as it was (it records when the purchase was made, not the new terms). It must leave
expiry_notice_pending alone: clearing it would drop a notice that is still owed (Finance, 31 Oct).

apply_expiry settles a pending notice before anything else, so its result alone says whether one
is still owed: notice_pending there is counted under NOTICE_PENDING and, like a purchase that
raised, makes the pass a failure (failed()).

A "conflict" is retried on the next pass: a lesson used a credit between the read and the write,
or a refund is still held for receipt review (financial_effect set), which can last. A pass reads
every selected purchase in pages, up to PASS_LIMIT, so purchases that keep conflicting or failing
never keep newer expiries from being reached.

Dormant: a no-op unless TRAINING_FEATURES names packages. Expiry itself has its own switch (lead,
16 Nov 2026): the first branch above runs only while TRAINING_FEATURES also names credit_expiry, and
only for purchases whose terms carry the in_force marker (made while expiry was on; see
core/package_terms.py). With credit_expiry off, a pass only resends notices still owed for an expiry
that already happened.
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
    from core import package_terms, training_features
    if not training_features.enabled(training_features.PACKAGES):
        return {}
    from core import trainer_package_expiry as expiry
    if now is not None and now.tzinfo is None:
        raise ValueError("now must carry a time zone")  # a naive time would be read as server-local
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    branches = [
        # The trainer's refund-due notice has not been written yet, in any status:
        # apply_expiry resends it before anything else.
        {"expiry_notice_pending": True},
        # A buyer's account-credit notice is still owed (Finance FU-FIN-01), in any status.
        {"account_credit_notices_owed.0": {"$exists": True}},
    ]
    if package_terms.expiry_on():
        branches.insert(0, {
            "status": {"$in": list(expiry.APPLICABLE_STATUSES)},
            "expiry_applied_key": {"$exists": False},
            "credit_expiry.expires": True,
            "credit_expiry.in_force": True,  # made while expiry was on: never one bought while it was off
            "$or": [{"credit_expires_at": {"$lte": now.isoformat()}},
                    {"credit_expires_at": {"$not": {"$type": "string"}}},
                    {"credit_expiry_unreadable": True}]})
    query = {"$or": branches}
    cursor = db.trainer_package_purchases.find(query, {"_id": 0, "id": 1}).sort(
        [("credit_expires_at", 1), ("id", 1)]).batch_size(page).limit(limit)
    counts: Counter = Counter()
    async for row in cursor:
        try:
            result = await expiry.apply_expiry(db, row["id"], now=now)
            counts[result["outcome"]] += 1
            if result.get("notice_pending"):  # a refund-due or account-credit notice could not be written, or its entry is missing
                counts[NOTICE_PENDING] += 1
            # Expected now and then: a notice resent on a reset expiry, an owed account-credit notice resent
            # for a purchase not yet due (Finance FU-FIN-01), or a non-UTC date that sorts early.
            if result["outcome"] == expiry.NOT_DUE:
                logger.warning("package expiry sweep selected %s but apply_expiry found it not due", row["id"])
        except Exception:
            counts["error"] += 1
            logger.exception("package expiry sweep failed for purchase %s", row["id"])
    return dict(counts)


def failed(counts: Dict[str, int]) -> bool:
    """Whether a pass should show on readiness: a purchase raised, or a notice is still owed."""
    return bool(counts.get("error") or counts.get(NOTICE_PENDING))
