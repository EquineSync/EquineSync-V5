"""Registered communications recovery contexts; no send or approval authority."""
from fastapi import HTTPException
from core.permissions import require
from core.tenancy import barn_filter

FIELDS = {
    "participant_reply": {"form", "pendingCreate"},
    "message_composer": {"form", "pendingCreate"},
    "owner_update_create": {"form", "pendingCreate"},
    "owner_update_edit": {"form", "pendingCreate"},
    "owner_update_review": {"form", "pendingCreate"},
}
FORM_FIELDS = {
    "participant_reply": {"body", "attachment_ids"},
    # FF-28-R010 PR 1: draft_attachment_ids are the private draft files the author chose, so one that goes missing holds
    # Send. They stay in the draft and are never part of POST /messages.
    "message_composer": {"subject", "body", "visibility", "horse_id", "selected_recipient_ids", "recipient_context_version",
                         "draft_attachment_ids",
                         # FF-28-R009 PR 2: the "ask each person to acknowledge" box, while the switch is on.
                         "acknowledgment_required"},
    "owner_update_create": {"kind", "visibility", "body", "sensitive"},
    "owner_update_edit": {"kind", "visibility", "body", "sensitive"},
    "owner_update_review": {"review_note"},
}

async def authorize(db, user, context):
    adapter = context["adapter"]
    if adapter == "participant_reply":
        from core.participant_replies import authorize_recovery
        await authorize_recovery(db, user, context)
        return
    if adapter == "message_composer":
        # Existing /messages accepts any active authenticated author. Recipient
        # and guardian gates run only at explicit send; restoration grants none.
        return
    require(user, "owner_update:review" if adapter == "owner_update_review" else "owner_update:create")
    # #1888 (carried), FD-27: a horse whose owner removed this person is the horse's own 404 here too, as on the list and
    # the single read; as a guardian of its minor owner they read only the child's copy there, never a staff draft.
    from core import horse_scope
    horse = await db.horses.find_one(horse_scope.horse_read_filter(user, {"id": context.get("subject_id")}))
    if not horse:
        raise HTTPException(404, "This recovery context is unavailable.")
    if adapter == "owner_update_create":
        return
    row = await db.owner_updates.find_one(barn_filter(user, {"id": context.get("record_id"), "horse_id": context.get("subject_id")}))
    if not row:
        raise HTTPException(404, "This recovery context is unavailable.")
    action = "review" if adapter == "owner_update_review" else "edit"
    expected = "pending_review" if action == "review" else "draft"
    version = context.get("source_version")
    # A completed own command keeps its pending private receipt readable. It
    # never authorizes another edit or a fresh review of the changed record.
    own_receipt = any(r.get("actor_id") == user["id"] and r.get("action") == action and r.get("source_version") == version for r in row.get("recovery_receipts", []))
    if not own_receipt and (row.get("updated_at") != version or row.get("status") != expected):
        raise HTTPException(409, "The update changed. Review its current version before editing.")
