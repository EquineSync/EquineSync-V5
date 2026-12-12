"""G1a-2: read rows stay out of two "recent" lists, and a portal reference has one spelling.

Since G1a each view of a user leaves two rows naming that user (the handler's own
`admin.portal.read.user_detail` and the route class's `admin.read.access`), so five views fill
the user page's list of the newest ten rows with reads. RR-1 and RR-2 hold the two lists that
are about one person to what was done: the user page leaves out every read row, and Assist's
account view leaves out the portal's read rows and keeps its own (`admin.assist.read.*`),
because who opened an account is that view's own record. The full trail still shows every row.

REF-1 to REF-5 hold `_resolve_admin_ref` to one spelling per record. `ObjectId` accepts
upper-case hex, so `as_507F...` opened the same record as `as_507f...` and was stored in the
access row as sent; a search of the rows by reference would then miss it. Only the exact text
`_admin_ref` gives resolves now, for all four prefixes and on the writes as on the reads.
"""
from __future__ import annotations

import asyncio
import re
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from bson import ObjectId
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import audit  # noqa: E402
from core.audit_route import ACCESS_ACTION  # noqa: E402
from routes.admin_portal._helpers import _admin_ref, _resolve_admin_ref  # noqa: E402
from test_admin_audit_p01e2 import _super_admin  # noqa: E402

PORTAL_READS = ("admin.read.access", "admin.portal.read.")
ASSIST_READS = ("admin.assist.read.",)
PREFIXES = ("al", "as", "st", "ae")   # audit row, subscription, support ticket, billing event
LETTERS = ObjectId("65a1b2c3d4e5f60718293a4b")   # an id whose hex has letters, so it has another spelling
NOW = "2026-12-01T00:00:00+00:00"


def _other_spelling(ref: str) -> str:
    """The same reference with its hex in upper case: the same ObjectId, another text."""
    prefix, _, hexpart = ref.partition("_")
    other = f"{prefix}_{hexpart.upper()}"
    assert other != ref and ObjectId(hexpart.upper()) == ObjectId(hexpart), ref
    return other


def _ticket(client, db, uid: str, headers: dict):
    """A support ticket made through the app's own route, whose reference has another spelling."""
    for n in range(5):
        made = client.post("/api/support/tickets", headers=headers,
                           json={"subject": f"G1a-2 ticket {n}", "message": "A ticket for the recent lists to show."})
        assert made.status_code == 201, made.text[:200]
        row = db.support_tickets.find_one({"submitter_user_id": uid}, sort=[("created_at", -1)])
        if re.search("[a-f]", str(row["_id"])):
            return row
    raise AssertionError("five tickets in a row had an id with no letter in its hex")


@pytest.fixture
def actor(client, isolated_app_database):
    db = isolated_app_database
    uid, barn, headers = _super_admin(db)
    email = db.users.find_one({"id": uid})["email"]
    ticket = _ticket(client, db, uid, headers)
    return SimpleNamespace(db=db, client=client, uid=uid, barn=barn, headers=headers, email=email, ticket=ticket)


def _view(actor, times: int = 5):
    for _ in range(times):
        assert actor.client.get(f"/api/admin/portal/users/{actor.uid}", headers=actor.headers).status_code == 200


def _assist_view(actor) -> dict:
    r = actor.client.get(f"/api/admin/portal/assist/accounts/{actor.uid}", headers=actor.headers,
                         params={"reason": "G1a-2 check of the recent list"})
    assert r.status_code == 200, r.text[:200]
    return r.json()


# ---------------------------------------------------------------------------
# RR: the two lists about one person

def test_rr0_the_shared_prefixes_name_the_rows_the_portal_writes_for_a_read():
    assert audit.PORTAL_READ_ACTION_PREFIXES == PORTAL_READS
    assert audit.ASSIST_READ_ACTION_PREFIXES == ASSIST_READS
    assert ACCESS_ACTION.startswith(PORTAL_READS)
    # the filter keeps an action that starts with none of the prefixes and drops one that does
    kept = re.compile(audit.action_not_starting_with(PORTAL_READS + ASSIST_READS)["$regex"])
    # "admin.portal.readiness" differs from a prefix only where the prefix has a dot: a prefix is text, not a pattern
    for action in ("support.ticket.create", "admin.portal.support.add_note", "admin.user.suspend", "admin.readiness",
                   "admin.portal.readiness", "xadmin.read.access"):
        assert kept.search(action), action
    for action in ("admin.read.access", "admin.portal.read.user_detail", "admin.assist.read.account"):
        assert not kept.search(action), action


def test_rr1_the_user_pages_recent_list_shows_what_was_done_and_no_read(actor):
    """Five views of one user and one Assist read leave eleven read rows naming them, all newer
    than the ticket they opened. The list of the newest ten shows the ticket and no read."""
    _view(actor)
    _assist_view(actor)
    about = [r["action"] for r in actor.db.audit_log.find(
        {"$or": [{"resource_id": actor.uid, "resource_type": "user"}, {"actor_email": actor.email}]})]
    assert sum(a.startswith(PORTAL_READS) for a in about) >= 10 and "admin.assist.read.account" in about
    r = actor.client.get(f"/api/admin/portal/users/{actor.uid}", headers=actor.headers)
    assert r.status_code == 200
    actions = [a["action"] for a in r.json()["recent_audit"]]
    assert "support.ticket.create" in actions, actions
    assert not [a for a in actions if a.startswith(PORTAL_READS + ASSIST_READS)], actions


def test_rr2_assists_account_view_keeps_its_own_read_rows_and_leaves_out_the_portals(actor):
    """After 26 portal views (52 read rows, more than the view's fifty, all newer than the
    ticket) and one Assist read, the Assist view shows the Assist read (who opened this account
    is its own record) and the ticket, and no portal read. The ticket is there only if the
    portal's rows are left out before the fifty are counted."""
    _view(actor, 26)
    assert actor.db.audit_log.count_documents(
        {"action": {"$regex": "^admin\\.(read\\.access|portal\\.read\\.)"}, "resource_id": actor.uid}) >= 52
    _assist_view(actor)                      # this read's row is written after its own view is built
    actions = [a["action"] for a in _assist_view(actor)["recent_audit"]]
    assert "admin.assist.read.account" in actions, actions
    assert "support.ticket.create" in actions, actions
    assert not [a for a in actions if a.startswith(PORTAL_READS)], actions


def test_rr3_the_full_trail_still_shows_every_read(actor):
    _view(actor)
    _assist_view(actor)
    for prefix, at_least in (("admin.read.access", 5), ("admin.portal.read.", 5), ("admin.assist.read.", 1)):
        r = actor.client.get("/api/admin/portal/audit-logs", headers=actor.headers,
                             params={"action_prefix": prefix, "limit": 100})
        assert r.status_code == 200 and len(r.json()["items"]) >= at_least, (prefix, r.text[:160])


# ---------------------------------------------------------------------------
# REF: one spelling per reference

def _refused(prefix: str, ref):
    with pytest.raises(HTTPException) as caught:
        _resolve_admin_ref(prefix, ref)
    assert (caught.value.status_code, caught.value.detail) == (404, "Not found."), ref


def test_ref1_the_exact_reference_resolves_for_every_prefix_and_no_other_spelling_does():
    for prefix in PREFIXES:
        exact = _admin_ref(prefix, LETTERS)
        assert exact == f"{prefix}_65a1b2c3d4e5f60718293a4b"
        assert _resolve_admin_ref(prefix, exact) == LETTERS
        _refused(prefix, _other_spelling(exact))
        _refused(prefix, f"{prefix}_65A1b2c3d4e5f60718293a4b")     # one letter in upper case
        # ObjectId skips spaces in 24 characters of hex and makes a shorter id of what is left
        _refused(prefix, f"{prefix}_65 a1 b2c3d4e5f60718293a")
        # what was refused before is refused still
        for bad in (None, "", exact[3:], f"zz_{LETTERS}", f"{prefix}_nothex", f"{prefix}_{str(LETTERS)[:-1]}",
                    exact.upper()):
            _refused(prefix, bad)


def _access_rows(db, template: str) -> int:
    return db.audit_log.count_documents({"action": ACCESS_ACTION, "metadata.route": f"GET {template}"})


def test_ref2_each_of_the_three_reads_refuses_another_spelling_and_writes_no_access_row(actor):
    sub = f"sub_g1a2{uuid.uuid4().hex[:12]}"
    actor.db.subscriptions.insert_one({
        "_id": LETTERS, "id": sub, "barn_id": actor.barn, "owner_user_id": actor.uid, "plan_id": "starter_barn",
        "plan_tier_code": "starter_barn", "stripe_subscription_id": sub, "status": "active",
        "billing_cycle": "monthly", "created_at": NOW, "updated_at": NOW, "last_event_at": NOW})
    audit_row = next(r for r in actor.db.audit_log.find({"actor_user_id": actor.uid})
                     if re.search("[a-f]", str(r["_id"])))
    reads = (("/api/admin/portal/subscriptions/{admin_ref}", _admin_ref("as", LETTERS)),
             ("/api/admin/portal/support/{ticket_ref}", _admin_ref("st", actor.ticket["_id"])),
             ("/api/admin/portal/audit-logs/{audit_ref}", _admin_ref("al", audit_row["_id"])))
    for template, exact in reads:
        url = re.sub(r"\{[^}]+\}", "{}", template)
        r = actor.client.get(url.format(_other_spelling(exact)), headers=actor.headers)
        assert r.status_code == 404, (template, r.status_code, r.text[:160])
        assert _access_rows(actor.db, template) == 0, template
        # the record is there and the exact reference opens it, with its row
        assert actor.client.get(url.format(exact), headers=actor.headers).status_code == 200, template
        rows = list(actor.db.audit_log.find({"action": ACCESS_ACTION, "metadata.route": f"GET {template}"}))
        assert [r["resource_id"] for r in rows] == [exact], template    # one row, under the one spelling


def test_ref3_the_support_writes_refuse_another_spelling_and_write_nothing(actor):
    oid = actor.ticket["_id"]
    exact = _admin_ref("st", oid)
    other = _other_spelling(exact)
    writes = (("status", {"status": "in_progress"}, "admin.portal.support.status_change"),
              ("assign", {"assignee_user_id": actor.uid}, "admin.portal.support.assign"),
              ("notes", {"body": "A note for G1a-2."}, "admin.portal.support.add_note"))
    before = actor.db.support_tickets.find_one({"_id": oid})
    for name, body, action in writes:
        r = actor.client.post(f"/api/admin/portal/support/{other}/{name}", headers=actor.headers, json=body)
        assert r.status_code == 404, (name, r.status_code, r.text[:160])
        assert actor.db.support_tickets.find_one({"_id": oid}) == before, name
        assert actor.db.audit_log.count_documents({"action": action}) == 0, name
    # each request was otherwise in order: with the exact reference it is done and recorded
    for name, body, action in writes:
        r = actor.client.post(f"/api/admin/portal/support/{exact}/{name}", headers=actor.headers, json=body)
        assert r.status_code == 200, (name, r.status_code, r.text[:160])
        assert actor.db.audit_log.count_documents({"action": action}) == 1, name
    after = actor.db.support_tickets.find_one({"_id": oid})
    assert (after["status"], after["assignee_user_id"], len(after["internal_notes"])) == ("in_progress", actor.uid, 1)


def test_ref4_the_webhook_event_note_refuses_another_spelling_and_writes_nothing(actor):
    event = f"evt_g1a2{uuid.uuid4().hex[:12]}"
    actor.db.billing_events.insert_one({
        "_id": LETTERS, "id": event, "stripe_event_id": event, "event_type": "invoice.paid",
        "event_created_at": NOW, "barn_id": None, "summary": "", "processing_status": "processed"})
    exact = _admin_ref("ae", LETTERS)
    before = actor.db.billing_events.find_one({"_id": LETTERS})
    r = actor.client.post(f"/api/admin/billing/webhook-events/{_other_spelling(exact)}/note",
                          headers=actor.headers, json={"note": "Checked for G1a-2."})
    assert r.status_code == 404, (r.status_code, r.text[:160])
    assert actor.db.billing_events.find_one({"_id": LETTERS}) == before
    assert actor.db.audit_log.count_documents({"action": "admin.billing.webhook_event_note"}) == 0
    r = actor.client.post(f"/api/admin/billing/webhook-events/{exact}/note",
                          headers=actor.headers, json={"note": "Checked for G1a-2."})
    assert r.status_code == 200, (r.status_code, r.text[:160])
    assert actor.db.billing_events.find_one({"_id": LETTERS})["operator_note"] == "Checked for G1a-2."
    assert actor.db.audit_log.count_documents({"action": "admin.billing.webhook_event_note"}) == 1


def test_ref5_the_recovery_editors_support_target_refuses_another_spelling_before_it_reads():
    """A saved support draft names its ticket by the reference the portal gave. Another spelling
    gets the reference's own refusal and no read; a ticket that is gone keeps the editor's words."""
    from core import recovery_admin_editors as editors

    class _Tickets:
        def __init__(self, row):
            self.row, self.asked = row, []

        async def find_one(self, query):
            self.asked.append(query)
            return self.row

    exact = _admin_ref("st", LETTERS)
    tickets = _Tickets({"_id": LETTERS, "id": "ticket_g1a2"})
    context = {"adapter": "admin_support_editor", "subject_id": exact}
    assert asyncio.run(editors.target({"support_tickets": tickets}, context)) == (
        "support_tickets", {"_id": LETTERS}, tickets.row)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(editors.target({"support_tickets": tickets}, {**context, "subject_id": _other_spelling(exact)}))
    assert (caught.value.status_code, caught.value.detail) == (404, "Not found.")
    assert tickets.asked == [{"_id": LETTERS}]            # the refused spelling was never looked up
    gone = _Tickets(None)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(editors.target({"support_tickets": gone}, context))
    assert (caught.value.status_code, caught.value.detail) == (404, "The administration record is unavailable.")


def test_ref6_the_support_drawers_editor_routes_refuse_another_spelling_and_keep_nothing(actor):
    """The support drawer saves a note through the registered editor, which names the ticket by
    the portal's reference. Another spelling is refused at the source read and at the command;
    the ticket is unchanged and no receipt is kept for the refused command."""
    from core.editor_commands import COLLECTION

    oid = actor.ticket["_id"]
    exact = _admin_ref("st", oid)
    other = _other_spelling(exact)
    source = "/api/editor-sources/admin_support_editor"
    r = actor.client.get(source, headers=actor.headers, params={"subject_id": other})
    assert (r.status_code, r.json().get("detail")) == (404, "Not found."), r.text[:200]
    r = actor.client.get(source, headers=actor.headers, params={"subject_id": exact})
    assert r.status_code == 200, r.text[:200]

    def command(subject, request_id):
        return {"request_id": request_id, "base_version": r.json()["source_version"],
                "context": {"subject_id": subject, "source_version": "everyday-editor:v1", "record_id": "note"},
                "data": {"body": "A note through the editor."}}

    before = actor.db.support_tickets.find_one({"_id": oid})
    receipts = actor.db[COLLECTION].count_documents({})
    refused = actor.client.post("/api/editor-commands/admin_support_editor/notes", headers=actor.headers,
                                json=command(other, "g1a2-other-spelling"))
    assert (refused.status_code, refused.json().get("detail")) == (404, "Not found."), refused.text[:200]
    assert actor.db.support_tickets.find_one({"_id": oid}) == before
    assert actor.db[COLLECTION].count_documents({}) == receipts
    done = actor.client.post("/api/editor-commands/admin_support_editor/notes", headers=actor.headers,
                             json=command(exact, "g1a2-exact"))
    assert done.status_code == 200, done.text[:200]
    assert len(actor.db.support_tickets.find_one({"_id": oid})["internal_notes"]) == 1
