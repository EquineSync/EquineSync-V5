"""Read-only lifecycle projection of a stored trainer billing agreement (FF-14-R008-a).

For an already authorized caller comparing terms. This internal view neither resolves
access nor changes the agreement. Its parties refer to the requested version.
"""
from copy import deepcopy

from fastapi import HTTPException

from core import agreement_lifecycle as lifecycle


_BASE_TERMS = ("price_cents", "currency", "cadence", "allowance_count", "allowance_unit", "allowance_period")
SUBJECT = lifecycle.Subject(
    kind="trainer_agreement",
    terms_keys=(*_BASE_TERMS, "proration_method"),
    pause_effect_keys=("charges", "allowance", "makeups", "standing_slot"),
    continuation_terms_keys=("price_cents", "allowance_count", "allowance_period", "notice_days"),
    notice_days_key="notice_days",
    ending_soon_days_key="ending_soon_days",
)


def _version(row):
    terms = {key: row[key] for key in _BASE_TERMS}
    # Older stored terms use day-based proration. A missing optional rate or
    # custom count carries no explicit value; a stored zero is meaningful.
    terms["proration_method"] = row.get("proration_method", "by_day")
    for key in ("custom_count", "group_lesson_quarters", "ending_soon_days"):
        if key in row:
            terms[key] = row[key]
    return {
        "number": row["version"],
        "status": lifecycle.PROPOSED if row["status"] == "pending" else row["status"],
        "effective_from": row["effective_from"],
        "ends_on": row.get("effective_through"),
        "payer_user_id": row["payer_user_id"],
        "beneficiary": deepcopy(row["beneficiary"]),
        "terms": terms,
        "terms_hash": row["source_hash"],
    }


def view(doc, number):
    """Map the stored terms for shared-library comparison of version number."""
    versions = [_version(row) for row in doc["versions"]]
    target = next((row for row in versions if row["number"] == number), None)
    if target is None:
        raise HTTPException(404, "Version not found")
    return {
        "id": doc["id"],
        "subject_kind": SUBJECT.kind,
        "subject_id": doc["program_id"],
        "revision": doc["revision"],
        "offeror_id": doc["trainer_user_id"],
        "acceptor_ids": [target["payer_user_id"]],
        "versions": versions,
        "pauses": deepcopy(doc.get("pauses", [])),
        "end_decisions": deepcopy(doc.get("end_decisions", [])),
    }
