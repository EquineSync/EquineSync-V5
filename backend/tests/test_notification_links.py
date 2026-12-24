"""Every notification opens its related page (9 Oct 2026)."""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core.notification_links import link_for, with_link  # noqa: E402

OWNER = {"id": "o", "role": "horse_owner"}
MANAGER = {"id": "m", "role": "barn_manager"}
PROVIDER = {"id": "p", "role": "service_provider"}


def _n(event_type, **extra):
    return {"id": "n1", "event_type": event_type, "subject_horse_ids": [], **extra}


def test_community_help_notifications_open_the_community_help_page_for_everyone():
    for et in ("community_help.report_approved", "community_help.alert", "community_help.report_superseded"):
        assert link_for(_n(et), OWNER) == ("/community-help", "Open community help")
        assert link_for(_n(et), MANAGER) == ("/community-help", "Open community help")


def test_task_and_missed_care_notifications_open_today_for_staff_and_the_horse_for_an_owner():
    feed = _n("task.completed", category="feed", subject_horse_ids=["h-1"])
    assert link_for(feed, MANAGER) == ("/today", "Open Today's Tasks")
    assert link_for(feed, OWNER) == ("/owner/horses/h-1", "Open horse")
    assert link_for(_n("care.missed", subject_horse_ids=["h-1", "h-2"]), OWNER) == ("/owner-portal", "Open owner portal")
    assert link_for(_n("care.missed"), MANAGER) == ("/today", "Open Today's Tasks")


def test_the_other_event_families_land_on_their_pages_and_unknown_ones_get_no_link():
    assert link_for(_n("incident.escalated"), MANAGER) == ("/incidents", "Open incidents")
    assert link_for(_n("document.requested"), OWNER)[0] == "/owner-documents"
    assert link_for(_n("document.requested"), MANAGER)[0] == "/documents"
    assert link_for(_n("leasee_grant.granted", subject_horse_ids=["h-1"]), MANAGER) == ("/horses/h-1", "Open horse")
    assert link_for(_n("barn_board.moved", subject_horse_ids=["h-1"]), OWNER) == ("/owner/horses/h-1", "Open horse")
    assert link_for(_n("provider_client_request.received"), PROVIDER)[0] == "/dashboard/service-provider"
    assert link_for(_n("provider_client_request.approved"), OWNER)[0] == "/owner-portal"
    assert link_for(_n("provider.kyc.deadline_reminder"), PROVIDER) == ("/billing", "Open billing")
    assert link_for(_n("something.new"), OWNER) is None
    assert "link" not in with_link(_n("something.new"), OWNER)


def test_a_notification_that_already_carries_a_link_keeps_it():
    n = _n("barn_invoice.sent", link="/billing/invoices/inv-1", link_label="View invoice")
    assert with_link(n, OWNER)["link"] == "/billing/invoices/inv-1"
    assert with_link(n, OWNER)["link_label"] == "View invoice"


def test_a_transfer_notice_opens_the_transfers_page_for_whoever_that_page_admits():
    notice = _n("horse_transfer.barn_approval_needed", subject_horse_ids=["h-1"])
    assert link_for(notice, MANAGER) == ("/horse-transfers", "Open transfers")
    assert link_for(notice, OWNER) == ("/horse-transfers", "Open transfers")
    assert link_for(notice, {"id": "g", "role": "parent"}) == ("/horse-transfers", "Open transfers")
    assert link_for(notice, {"id": "s", "role": "trainer"}) == ("/horse-transfers", "Open transfers")   # a guardian can be staff
    assert link_for(notice, {"id": "p", "role": "veterinarian"}) == ("/horse-transfers", "Open transfers")   # so can a provider
    assert link_for(notice, {"id": "x", "role": "a_role_the_page_refuses"}) == ("/horses/h-1", "Open horse")
    assert link_for({**notice, "no_link": True}, OWNER) is None   # a guardian with nothing to do there


def test_a_finished_transfer_has_no_link_and_one_with_work_left_opens_the_page():
    for stage in ("accepted", "accepted_barn", "canceled"):
        assert link_for(_n(f"horse_transfer.{stage}", subject_horse_ids=["h-1"]), OWNER) is None
    assert link_for(_n("horse_transfer.barn_approved_from"), OWNER) == ("/horse-transfers", "Open transfers")   # still open
    held = _n("horse_transfer.accepted_barn", link="/horse-transfers", link_label="Open transfers")
    assert link_for(held, MANAGER) == ("/horse-transfers", "Open transfers")


def test_the_roles_a_transfer_notice_links_are_the_ones_the_route_admits():
    import re
    from core.notification_links import TRANSFER_PAGE_ROLES
    app = (BACKEND.parent / "frontend" / "src" / "App.js").read_text()
    admitted = re.search(r"permit\(<HorseTransfers />, \[([^\]]+)\]\)", app).group(1)
    assert set(re.findall(r'"([a-z_]+)"', admitted)) == TRANSFER_PAGE_ROLES
