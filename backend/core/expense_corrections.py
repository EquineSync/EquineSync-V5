"""Expense provenance, review and corrections (FF-36-R005, slice B).

Behind ``FINANCE_FEATURES=expense_corrections`` for every write. Off, an
expense is created and edited exactly as before.

On:

* a new expense records who entered it (``entered_by``), how it arrived
  (``entry_source``: ``entered``) and that nobody has reviewed it yet
  (``review_status``: ``unreviewed``);
* any change to an expense needs a reason and names the version it was made
  from (``seen_updated_at``); a newer stored version refuses it. The change is appended to
  ``corrections`` (when, who, why, and each changed field before and after)
  and the expense's first-recorded values are kept once in ``original``.
  Neither is ever rewritten or shortened, so a correction cannot erase what
  was first recorded;
* a reviewer with financial write access can mark the current version
  reviewed; a later correction makes it unreviewed again.

Reading is not switched: wherever an expense amount was shown before, a
corrected expense also shows its original amount, so turning the switch off
later hides nothing that was recorded.

An expense that already carries this state (an original, corrections or a
review status) keeps these rules even with the switch off, so a later edit can
never leave a stale "reviewed" or an unlogged change beside the kept original.

``original`` says which version it is. ``as_entered`` is the expense as it was
created. ``before_first_logged_correction`` is an expense that was edited
before the log began (before the switch, or while it was off): its kept values
are the version just before the first logged correction, credited to whoever
saved that version, never to the creator.

An expense is a reported spending record. A receipt or an imported screen is
evidence that someone reported it, not proof of bank settlement.
"""
from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any, Dict, Optional

from fastapi import HTTPException

logger = logging.getLogger(__name__)

ORIGINAL_FIELDS = ("vendor", "category", "amount", "currency", "spent_at", "receipt_url", "notes")
MAX_REASON = 500
# The same exact-integer limit the expense report puts on a current amount (routes/backlog.py _REPORT_MAX_CENTS).
MAX_CENTS = 9_007_199_254_740_991


def _changed(before: Dict[str, Any], after: Dict[str, Any]) -> list:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def amount_cents(raw: Any) -> Optional[int]:
    """An amount in whole cents, read by the expense report's rule; ``None`` when the report would hold it.

    Not a number ("$30", "30,00", a boolean, a blank), not finite ("NaN", "sNaN"), a fraction of a cent ("25.999")
    or past the exact-integer limit ("1e20"): routes/backlog.py _expense_report_rows holds every one of these.
    """
    if raw is None or isinstance(raw, bool):
        return None
    try:
        cents = Decimal(str(raw)) * 100
    except (ArithmeticError, ValueError):   # every decimal error (InvalidOperation, Overflow, ...) reads as unavailable
        return None
    # The size check comes before anything that builds the integer: a huge but in-range value would otherwise make
    # an integer too long to serialise, or take minutes to build.
    if not cents.is_finite() or abs(cents) > MAX_CENTS or cents != cents.to_integral_value():
        return None
    return int(cents)


def removal_reason(reason: Optional[str]) -> Optional[str]:
    """The reason given for removing (archiving) an expense, trimmed; ``None`` when none was given.

    Founder, 12 Nov 2026 (FF-36-R005 item 3f): "Explanation for removing an expense is optional, but it is recommended
    to support transparency principal". So a removal never needs one; a reason that is given is kept with the expense
    (``archive_reason``) and, through the archived record, in the audit entry. The request model caps it at
    ``MAX_REASON`` characters."""
    why = (reason or "").strip()
    return why or None


# FF-36-R005 slice D2: with the switch off a removal reason has nowhere to go, so it is refused rather than dropped.
# A code, so the screen tells this refusal apart from every other 409 (which all mean the expense changed).
REASON_NOT_KEPT = {"code": "reason_not_kept",
                   "message": "A reason can't be kept with this expense right now, so it was not archived. Reload, then archive it again."}


def carries_state(record: Dict[str, Any]) -> bool:
    """True once an expense has an original, corrections or a review status."""
    return any(key in record for key in ("original", "corrections", "review_status"))


# --- The correction record (FF-43-R004 PR 3f; core/corrections.py) ---------------------------------------------------
RECORD_KIND = "expense"
NOT_SAVED = {"code": "expense_correction_not_saved", "message": "The expense correction wasn't saved. Try again."}
UNCONFIRMED = {"code": "expense_correction_unconfirmed",
               "message": "The expense correction may have been saved. Check the expense before you save it again."}


def records_on() -> bool:
    """Whether a correction writes its record: the kind's switch and audit_context both on."""
    from core import corrections as records
    return records.kind_enabled(RECORD_KIND)


def unsaved_answer(error: Exception):
    """The answer to a store error from an expense correction's transaction (core.corrections.unsaved_answer)."""
    from core import corrections as records
    return records.unsaved_answer(error, not_saved=NOT_SAVED, unconfirmed=UNCONFIRMED, what="expense correction",
                                  log=logger)


async def authority(db, user: Dict[str, Any]) -> Dict[str, str]:
    """What allowed an expense correction, for its correction record (FF-43-R004 PR 3f; the owner's answer 7 and the
    lead's, #1672): a role that holds ``financial:write``, by its role; otherwise the active delegation granting it,
    as the session reads delegations (core/delegation.delegation_granting), the first by id. With none, the correction
    is refused before anything is written. No delegation can grant financial:write today
    (core/delegation.DELEGABLE_CAPABILITIES), so for now every correction is by a role."""
    from core import delegation, permissions
    role = permissions.user_role(user)
    if role in permissions.CAPABILITIES["financial:write"]:
        return {"kind": "barn_role", "ref": role}
    granted = await delegation.delegation_granting(db, user, "financial:write")
    if granted is None:
        raise HTTPException(403, "Only barn owners, managers and admins, or someone they delegated it to, correct an "
                                 "expense.")
    return {"kind": "delegation", "ref": granted["id"]}


def record_plan(user: Dict[str, Any], existing: Dict[str, Any], entry: Dict[str, Any], authority: Dict[str, str], *,
                audit_row_id: str) -> Dict[str, Any]:
    """The correction record of an expense correction (core/corrections.py, kind ``expense``), built and checked
    before anything is written: the entry this expense's own history keeps (``corrections``), with its fields, their
    values before and after and its reason, and the backlog audit row that names it (``audit_row_id``). One that can't
    be completed raises core.corrections.CorrectionRecordInvalid (503), with nothing written."""
    from core import corrections as records
    return records.build(kind="expense", target={"resource_type": "expense", "id": existing["id"],
                                                 "barn_id": existing.get("barn_id")},
                         fields=list(entry["fields"]), before=dict(entry["before"]), after=dict(entry["after"]),
                         reason={"text": entry["reason"]}, user=user, authority=authority, audit_action_id=audit_row_id)


def new_expense_fields(user: Dict[str, Any]) -> Dict[str, Any]:
    """Server-set provenance for an expense entered by hand."""
    return {"entered_by": user.get("id"), "entry_source": "entered", "review_status": "unreviewed"}


def correction_fields(existing: Dict[str, Any], data: Dict[str, Any], user: Dict[str, Any],
                      reason: Optional[str], *, now: str) -> Dict[str, Any]:
    """The fields an expense change adds. ``{}`` when nothing changed (nothing is written)."""
    previous = existing.get("data") if isinstance(existing.get("data"), dict) else {}
    changed = _changed(previous, data)
    if not changed:
        return {}
    if "amount" in changed and amount_cents(data.get("amount")) is None:
        # A corrected amount the reports cannot read would hold every total and the accounting export.
        raise HTTPException(422, "Amount must be a number in whole cents (no more than 2 decimal places), within the supported range.")
    why = (reason or "").strip()
    if not why:
        raise HTTPException(422, "Say why this expense is being corrected.")
    if len(why) > MAX_REASON:
        raise HTTPException(422, f"Keep the reason to {MAX_REASON} characters.")
    entry = {"at": now, "by": user.get("id"), "reason": why, "fields": changed,
             "before": {k: previous.get(k) for k in changed}, "after": {k: data.get(k) for k in changed}}
    corrections = [*(existing.get("corrections") or []), entry]
    fields: Dict[str, Any] = {"corrections": corrections, "correction_count": len(corrections),
                              "review_status": "unreviewed"}
    if not isinstance(existing.get("original"), dict):
        edited_before = bool(existing.get("updated_at")) and existing.get("updated_at") != existing.get("created_at")
        if edited_before:
            basis = {"basis": "before_first_logged_correction",
                     "recorded_by": existing.get("updated_by"), "recorded_at": existing.get("updated_at")}
        else:
            basis = {"basis": "as_entered", "recorded_by": existing.get("created_by"), "recorded_at": existing.get("created_at")}
        fields["original"] = {**{k: previous.get(k) for k in ORIGINAL_FIELDS}, **basis}
    return fields


_SEEN_REFUSALS = {
    "review": ("Say which version you reviewed (seen_updated_at).",
               "This expense changed since you looked at it. Review the current version."),
    "correction": ("Say which version you are correcting (seen_updated_at).",
                   "This expense changed since you opened it. Reload and correct the current version."),
    "archive": ("Say which version you are archiving (seen_updated_at).",
                "This expense changed since you opened it. Reload and archive the current version."),
}


def require_seen_version(existing: Dict[str, Any], seen_updated_at: Any, action: str = "review") -> None:
    """A review, correction or archive names the version the person looked at; a newer version is refused.

    A correction made from an older version would stack on a change the person never saw, so two
    people correcting the same expense cannot silently overwrite each other's reasons.
    """
    missing, stale = _SEEN_REFUSALS[action]
    if not isinstance(seen_updated_at, str) or not seen_updated_at:
        raise HTTPException(422, missing)
    if seen_updated_at != existing.get("updated_at"):
        raise HTTPException(409, stale)


def review_fields(existing: Dict[str, Any], user: Dict[str, Any], *, now: str) -> Dict[str, Any]:
    return {"review_status": "reviewed", "reviewed_by": user.get("id"), "reviewed_at": now,
            "reviewed_correction_count": len(existing.get("corrections") or [])}


def original_amount_cents(record: Dict[str, Any]) -> Optional[int]:
    """The first-recorded amount in cents, or ``None`` when there is no readable original."""
    original = record.get("original")
    if not isinstance(original, dict):
        return None
    return amount_cents(original.get("amount"))


def report_fields(record: Dict[str, Any]) -> Dict[str, Any]:
    """Extra report-row fields for a corrected expense; ``{}`` for one never corrected."""
    if not isinstance(record.get("original"), dict):
        return {}
    original = record["original"]
    return {"original_amount_cents": original_amount_cents(record),
            "original_currency": str(original.get("currency") or "USD").upper(),
            "original_basis": original.get("basis") if original.get("basis") == "before_first_logged_correction" else "as_entered",
            "correction_count": len(record.get("corrections") or [])}
