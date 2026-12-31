"""Where a notification takes you (9 Oct 2026, founder: "clicking on
notifications needs to take the user to the related page").

Most notifications are written without a link; the money ones carry their
own. This derives one for the rest from the event type, the ids on the row
and the reader's role, so the bell can open the related page. Derived at
read time: nothing is stored, old rows gain a link too, and a route rename
is one edit here. An event with no sensible destination gets no link rather
than a wrong one.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

STAFF_ROLES = {"admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"}
OWNER_ROLES = {"horse_owner", "parent", "rider"}
PROVIDER_ROLES = {"service_provider", "veterinarian", "farrier"}


def _role(user: Optional[Dict[str, Any]]) -> str:
    return str((user or {}).get("role") or "").strip().lower()


def _one_horse(notification: Dict[str, Any]) -> Optional[str]:
    horses = [h for h in (notification.get("subject_horse_ids") or []) if h]
    return horses[0] if len(horses) == 1 else None


# Who the /horse-transfers route admits (frontend/src/App.js). Anyone else told about a transfer opens the horse.
TRANSFER_PAGE_ROLES = frozenset({"horse_owner", "rider", "parent", "admin", "barn_manager", "barn_owner", "trainer", "groom", "working_student",
                                 "service_provider", "veterinarian", "farrier"})
TRANSFER_FINISHED = frozenset({"horse_transfer.accepted", "horse_transfer.accepted_barn", "horse_transfer.canceled"})


HANDOVER_TO_OWNERS = frozenset({"provider_succession.requested", "provider_succession.accepted_by_owner",
                                "provider_succession.declined_by_owner", "provider_succession.name_requested",
                                "provider_succession.named_by_owner"})


def _horse_page(notification: Dict[str, Any], role: str) -> Tuple[str, str]:
    horse = _one_horse(notification)
    if role in OWNER_ROLES:
        return (f"/owner/horses/{horse}", "Open horse") if horse else ("/owner-portal", "Open owner portal")
    return (f"/horses/{horse}", "Open horse") if horse else ("/horses", "Open horses")


def link_for(notification: Dict[str, Any], user: Optional[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    """(path, label) for a notification, or None when no page fits."""
    if notification.get("no_link"):
        return None
    et = str(notification.get("event_type") or "")
    role = _role(user)
    if et == "provider_dormancy.owner_notice" and role in OWNER_ROLES and notification.get("subject_horse_ids"):
        # Rows sent earlier carry a link to no page. The first horse's page names them all.
        return f"/owner/horses/{notification['subject_horse_ids'][0]}#provider-dormant", "Review"
    if et == "provider_dormancy.ended" and notification.get("link") == "/service-provider/listing":
        return "/dashboard/service-provider", notification.get("link_label") or "Open"   # sent before that page existed
    if et in HANDOVER_TO_OWNERS and role in OWNER_ROLES and _one_horse(notification):
        # A guardian's copy carries no link, and rows sent earlier carry one an owner can't open.
        return f"/owner/horses/{_one_horse(notification)}#provider-handover", "Review"
    if notification.get("link"):
        return notification["link"], notification.get("link_label") or "Open"

    if et == "break_glass_review_overdue":   # derived, so a notice already written opens the screen too
        return "/admin/portal/emergency-access", "Review it"
    if et.startswith("community_help."):
        return "/community-help", "Open community help"
    if et == "care.missed":
        return ("/today", "Open Today's Tasks") if role in STAFF_ROLES else _horse_page(notification, role)
    if et.startswith("provider_visit.group_"):   # a barn's group visit, told to the horse's owner side
        return _horse_page(notification, role)
    if et.startswith("task."):
        return ("/today", "Open Today's Tasks") if role in STAFF_ROLES else _horse_page(notification, role)
    if et.startswith("incident."):   # /incidents admits staff only; the owner side reads its horse's Incidents part
        if role in OWNER_ROLES:
            horse = _one_horse(notification)
            if horse:
                return f"/owner/horses/{horse}#incidents", "Open incidents"
            return "/owner-portal", "Open owner portal"
        return "/incidents", "Open incidents"
    if et == "provider_document_handoff.received":
        # FF-26-R006: the horse's page where this person reads the documents a provider handed them
        # (DocumentHandoffsReceived): the owner's horse page, or the Care Ledger tab for the barn's people.
        horse = _one_horse(notification)
        if horse and role in OWNER_ROLES:
            return f"/owner/horses/{horse}", "Open Documents"
        if horse and role in STAFF_ROLES:
            return f"/horses/{horse}?tab=care", "Open Documents"
        return None
    if et.startswith("document."):
        return ("/owner-documents", "Open documents") if role in OWNER_ROLES else ("/documents", "Open documents")
    if et.startswith(("leasee_grant.", "ledger_grant.", "barn_board.")):
        return _horse_page(notification, role)
    if et in TRANSFER_FINISHED:
        return None   # the page lists open transfers, and the previous owner no longer reads the horse
    if et.startswith("horse_transfer."):
        return ("/horse-transfers", "Open transfers") if role in TRANSFER_PAGE_ROLES else _horse_page(notification, role)
    if et.startswith("provider_client_request."):
        return ("/dashboard/service-provider", "Open Home") if role in PROVIDER_ROLES else ("/owner-portal", "Open owner portal")
    if et in HANDOVER_TO_OWNERS:
        return _horse_page(notification, role)
    if et.startswith(("provider.kyc.", "practice.membership.", "provider.payout.")):   # payout: FF-33-R007 PR 2
        return "/billing", "Open billing"
    if et.startswith("restock_request."):
        # FF-24-R003: the restock list is on the inventory page, which only these roles open (App.js).
        from core.restock_notices import INVENTORY_PAGE_ROLES
        return ("/inventory", "Open Inventory") if role in INVENTORY_PAGE_ROLES else None
    if et == "message.received":
        # FF-28-R001: the participant inbox and the staff Messaging page both
        # open the conversation itself (the frontend's conversationHref);
        # providers read their messages on one dashboard card.
        conversation = notification.get("conversation_id")
        if role in PROVIDER_ROLES:
            return "/dashboard/service-provider", "Open messages"
        if role in OWNER_ROLES | STAFF_ROLES and conversation:
            return f"/messaging?{urlencode({'conversation': conversation})}", "Open conversation"
        return "/messaging", "Open messages"
    return None


def with_link(notification: Dict[str, Any], user: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    resolved = link_for(notification, user)
    if not resolved:
        return notification
    link, label = resolved
    return {**notification, "link": link, "link_label": notification.get("link_label") or label}
