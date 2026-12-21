"""The DocuSign emergency veterinary care authorization covers one horse in one ownership period (#1588).

A request for this form names the horse (``authorization_horse_id``) and the horse's ownership period when it was made
(``owner_period``), the same pair the Authorization Record's own PUT stores (routes/safeguarding.py). A completed
form counts for that horse only while that period is still the horse's current one, as core/emergency_vet_record
reads it for the record. An accepted sale to new owners begins a new period, so the form stops counting with no write
to the form. A form made before this rule names no horse and counts for no horse.

The horse is kept under its own key, never ``horse_id``: core/signed_copy_readers and core/signed_copy_footing read
``horse_id`` to let a horse's trainers open a signed copy, and this form opens to no new reader.
"""
from typing import Any, Dict, Iterable, List, Optional, Tuple

from fastapi import HTTPException

DOCUMENT_TYPE = "emergency_vet_authorization"
HORSE_FIELD = "authorization_horse_id"
PERIOD_FIELD = "owner_period"

HORSE_REQUIRED = {"code": "authorization_horse_required", "message": "Choose the horse this authorization is for."}
NOT_THIS_FORM = {"code": "authorization_horse_not_for_this_form",
                 "message": "Only the emergency veterinary care authorization names a horse."}
HORSE_NOT_HERE = {"code": "authorization_horse_not_found", "message": "That horse isn't a current horse at this barn."}
NOT_AN_OWNER = {"code": "authorization_subject_not_owner",
                "message": "The person this form is for doesn't own that horse."}

# The paperwork review's reasons for a horse with no form that counts (core/paperwork_review).
FROM_AN_EARLIER_OWNERSHIP = "form_from_an_earlier_ownership"
NAMES_NO_HORSE = "form_names_no_horse"

# Why DocuSign Send issues no new envelope for a form whose binding is no longer current (send_binding).
SEND_NAMES_NO_HORSE = {"code": "authorization_form_names_no_horse",
                       "message": "This form names no horse. Make a new request for the horse and its current owner."}
SEND_HORSE_NOT_HERE = {"code": "authorization_horse_not_found",
                       "message": "This form's horse isn't a current horse at this barn. Make a new request."}
# The lead's review of #2195, point 4: the period also moves when a merge carries a newer stamp with the same owners
# (core/horse_owner_needed.stamp_to_carry), so these words don't say the owners changed.
SEND_OUTDATED = {"code": "authorization_form_outdated",
                 "message": "The horse's ownership record has changed since this form was requested. Make a new "
                            "request for its current owner."}
SEND_NO_NAME = {"code": "authorization_horse_has_no_name",
                "message": "This horse has no name on record. Add its name, then send the form."}

def _of_barn(barn_id: str) -> Dict[str, Any]:
    """This barn's horses that aren't merged-away profiles; whether each is still here is horse_still_here's to say."""
    from core.horse_scope import NOT_MERGED
    return {"barn_id": barn_id, **NOT_MERGED}


def _current(horse: Optional[Dict[str, Any]]) -> bool:
    """A current horse of the barn (the lead's review of #2195, point 2): not merged away, archived, deceased or
    inactive, by the one rule core/horse_owner_needed.horse_still_here holds."""
    from core.horse_owner_needed import horse_still_here
    return bool(horse) and horse_still_here(horse)


def printed_name(horse: Dict[str, Any]) -> Optional[str]:
    """The horse's name as its envelope prints it, or None when it would print as nothing: empty, spaces only, or only
    invisible characters such as a zero-width space (the lead's review of #2195, point 1). A name needs at least one
    letter, digit, punctuation mark or symbol; spaces, controls, formatting characters and marks alone don't count."""
    import unicodedata
    name = str(horse.get("name") or "").strip()
    seen = unicodedata.normalize("NFKC", name)
    return name if any(unicodedata.category(ch)[0] in "LNPS" for ch in seen) else None


def period_of(horse: Dict[str, Any]) -> List[Optional[str]]:
    from core.emergency_vet_record import ownership_period
    period = ownership_period(horse)
    return [period.get("transfer_id"), period.get("at")]


async def bind(db, *, barn_id: str, document_type: str, horse_id: Optional[str],
               owner_ids: Iterable[Optional[str]]) -> Dict[str, Any]:
    """The fields a new request stores, or a 422 that writes nothing. ``owner_ids``: the accounts the request is for
    (its subject, or the accounts its student profile names); one of them must own the horse."""
    if document_type != DOCUMENT_TYPE:
        if horse_id:
            raise HTTPException(status_code=422, detail=NOT_THIS_FORM)
        return {}
    if not horse_id:
        raise HTTPException(status_code=422, detail=HORSE_REQUIRED)
    horse = await db.horses.find_one({"id": horse_id, **_of_barn(barn_id)}, {"_id": 0})
    if not _current(horse):
        raise HTTPException(status_code=422, detail=HORSE_NOT_HERE)
    from core.leasee_grants import is_owner_of
    if not any(is_owner_of({"id": uid}, horse) for uid in owner_ids if uid):
        raise HTTPException(status_code=422, detail=NOT_AN_OWNER)
    return {HORSE_FIELD: horse["id"], PERIOD_FIELD: period_of(horse)}


async def owned_horses(db, *, barn_id: str, user_id: str) -> List[Dict[str, Any]]:
    """The current horses of this barn the member owns, in name order."""
    from core.emergency_vet_record import CHANGE
    from core.horse_owner_needed import STILL_HERE_FIELDS
    from core.leasee_grants import owner_clause
    rows = await db.horses.find(
        {**_of_barn(barn_id), **owner_clause(user_id)},
        {"_id": 0, "id": 1, "name": 1, "ownership_transfer_last_id": 1, "ownership_transfer_last_at": 1, CHANGE: 1,
         **{f: 1 for f in STILL_HERE_FIELDS}},
    ).to_list(None)
    rows = [{k: v for k, v in h.items() if k not in STILL_HERE_FIELDS} for h in rows if _current(h)]
    return sorted(rows, key=lambda h: (str(h.get("name") or ""), str(h.get("id") or "")))


async def send_binding(db, row: Dict[str, Any]) -> Tuple[Optional[str], Optional[Dict[str, str]]]:
    """For DocuSign Send (routes/docusign_sending): the horse's current name to print on this form's envelope, or why
    no new envelope is issued for it: it names no horse (made before #1588), its horse isn't a current horse of the
    request's barn (core/horse_owner_needed.horse_still_here), or the horse's ownership period has moved on since it
    was requested, so it would count for nobody; or the horse has no name that would print, so the signed form would
    name no horse. (None, None) for any other form. Read from the request itself, never a guardian's copy (which names no horse).
    The name only: the horse's id is never printed."""
    if row.get("document_type") != DOCUMENT_TYPE:
        return None, None
    if not row.get(HORSE_FIELD):
        return None, dict(SEND_NAMES_NO_HORSE)
    horse = await db.horses.find_one({"id": row[HORSE_FIELD], **_of_barn(row["barn_id"])}, {"_id": 0})
    if not _current(horse):
        return None, dict(SEND_HORSE_NOT_HERE)
    if not counts_for(row, horse):
        return None, dict(SEND_OUTDATED)
    name = printed_name(horse)
    if not name:
        return None, dict(SEND_NO_NAME)
    return name, None


def counts_for(row: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """Whether a request is this horse's, in the horse's current ownership period."""
    return row.get(HORSE_FIELD) == horse.get("id") and row.get(PERIOD_FIELD) == period_of(horse)


def why_none_counts(completed: List[Dict[str, Any]], horse: Dict[str, Any]) -> Optional[str]:
    """Why the member's completed forms don't count for this horse, when that is all that is on file."""
    if any(row.get(HORSE_FIELD) == horse.get("id") for row in completed):
        return FROM_AN_EARLIER_OWNERSHIP
    if any(not row.get(HORSE_FIELD) for row in completed):
        return NAMES_NO_HORSE
    return None
