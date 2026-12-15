"""FF-28-R009 PR 2 (#1701 item 11), switched behind COMMS_FEATURES=message_ack_required: barn staff ask the people a
message names to acknowledge it; participants can acknowledge it; outcomes count who was asked against who has.

Only a message to named people can ask: they are the ones with a recipient record (core/message_outcomes) to count
against, so a barn-wide or role-addressed send that asks is refused in words. Of them, only those who read it where
Acknowledge is offered (the participant inbox or the staff messages page) are counted, decided as it is sent, so a
provider or anyone else it reaches is never left outstanding for good. The message stores
``acknowledgment_required: true``; an unticked box stores nothing, so request-id fingerprints stay as they were.
Acknowledging is the existing ``POST /messages/{id}/read``. With the switch off the field is refused, and a row stored
with it shows and counts nothing extra.
"""
from typing import Any, Dict, List

from fastapi import HTTPException

from core import comms_features

FIELD = "acknowledgment_required"
UNAVAILABLE = "Asking people to acknowledge a message isn't available."
STAFF_ONLY = "Only barn staff can ask people to acknowledge a message."
NO_ONE_NAMED = ("Choose the people who must acknowledge it. A message to everyone in the barn, or to a role, "
                "can't ask for acknowledgment.")


def enabled() -> bool:
    return comms_features.enabled(comms_features.MESSAGE_ACK_REQUIRED)


def requested(row: Dict[str, Any]) -> bool:
    """Whether this stored message asks for acknowledgment now: it was sent asking, and the switch is on."""
    return row.get(FIELD) is True and enabled()


async def asked(db, row: Dict[str, Any], user_id: Any) -> bool:
    """Whether this reader is asked by this message now: it asks, and they were counted as asked when it was sent
    (``acknowledge_offered`` on their outcome record, core/message_outcomes.record_send). Anyone else, the author
    included, reads it as a plain message, so nobody is asked whom the sender's count leaves out (the lead, #1701
    comment 7667143793)."""
    if not requested(row) or not user_id or row.get("from_user_id") == user_id:
        return False
    from core.message_outcomes import COLLECTION, outcome_key  # call time: harnesses stub other core modules
    record = await db[COLLECTION].find_one({"_id": outcome_key(row["id"], str(user_id))},
                                           {"_id": 0, "acknowledge_offered": 1})
    return bool(record) and record.get("acknowledge_offered") is True


def take(payload: Dict[str, Any], user: Dict[str, Any]) -> None:
    """``POST /messages``: an unticked box (absent, null or false) leaves the payload as it was before this switch. A
    ticked one is kept only for barn staff writing to named people, with the switch on."""
    if not payload.pop(FIELD, None):
        return
    if not enabled():
        raise HTTPException(422, UNAVAILABLE)
    from core import barn_scope
    if not barn_scope.is_barn_staff(user):
        raise HTTPException(403, STAFF_ONLY)
    me = str(user.get("id") or "")
    if payload.get("horse_id"):
        named = {str(v).strip() for v in (payload.get("selected_recipient_ids") or []) if str(v or "").strip()}
        asks_someone = bool(named - {me})
    else:
        # A direct send needs its addressee: without one it is stored as a notice every member of the barn reads
        # (barn_scope.message_visible_to), whoever else it lists, so there is nobody to count against.
        addressee = str(payload.get("to_user_id") or "").strip()
        asks_someone = bool(addressee) and addressee != me
    if payload.get("to_role") or not asks_someone:
        raise HTTPException(422, NO_ONE_NAMED)
    payload[FIELD] = True


def annotate(rows: List[Dict[str, Any]], projected: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The staff list and conversation: a row that asks says so while the switch is on. Every message response, these
    included, is projected without the flag (minor_communication.message_response_projection)."""
    for row, out in zip(rows, projected):
        if requested(row):
            out[FIELD] = True
    return projected


def outcome_state(acknowledged_at: Any, record: Dict[str, Any]) -> str:
    """One named person's place in the count. Who was asked is fixed as it was sent: the people who read it where
    Acknowledge is offered (``acknowledge_offered``, core/message_outcomes.record_send). They have acknowledged it, or it
    is outstanding. Anyone else (a minor whose guardian receives it, someone who may not be able to read it here, a
    provider) is not counted, whatever they do later, so the count never grows under the sender."""
    if record.get("acknowledge_offered") is not True:
        return "not_counted"
    return "acknowledged" if acknowledged_at else "outstanding"
