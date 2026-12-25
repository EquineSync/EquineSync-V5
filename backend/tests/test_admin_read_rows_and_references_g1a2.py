"""G1a-2: read rows stay out of the "recent" lists, and a portal reference has one spelling.

Since G1a each view of a user leaves two rows naming that user (the handler's own
`admin.portal.read.user_detail` and the route class's `admin.read.access`), and every load of
the portal leaves an `admin.portal.me` row by the administrator. RR-1 to RR-6 hold the five
lists that are about one person or record to what was done: the user page, the support ticket,
subscription and facility pages leave out every read that was served, and Assist's account view
leaves out the portal's served reads and keeps its own (`admin.assist.read.*`), because who
opened an account is that view's own record. In each test the action is the oldest row and at
least the list's limit of served reads are newer, so the action is listed only if the reads are
left out before the limit is counted. A read that was not served stays listed: the portal's own
refused reads are `permission.denied` rows, and Assist's refused and missing-id reads are
`admin.assist.read.<scope>` rows whose outcome is `denied` or `not_found`. The full trail still
shows every row.

REF-1 to REF-6 hold `_resolve_admin_ref` to one spelling per record. `ObjectId` accepts
upper-case hex, so `as_507F...` opened the same record as `as_507f...` and was stored in the
access row as sent; a search of the rows by reference would then miss it. Only the exact text
`_admin_ref` gives resolves now, for all four prefixes and on the writes as on the reads.
"""
from __future__ import annotations

import asyncio
import re
import sys
import time
import uuid
from datetime import datetime, timezone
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
PORTAL_ME = "admin.portal.me"
ASSIST_READS = ("admin.assist.read.",)
LONGER = "admin.portal.merge_accounts"   # starts with the letters of admin.portal.me and is not a read
PREFIXES = ("al", "as", "st", "ae")   # audit row, subscription, support ticket, billing event
LETTERS = ObjectId("65a1b2c3d4e5f60718293a4b")   # an id whose hex has letters, so it has another spelling
NOW = "2026-12-01T00:00:00+00:00"
PLATFORM = audit.PLATFORM_AUDIT_BARN_ID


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


def _load_portal(actor, times: int):
    for _ in range(times):
        assert actor.client.get("/api/admin/portal/me", headers=actor.headers).status_code == 200


def _assist_view(actor) -> dict:
    r = actor.client.get(f"/api/admin/portal/assist/accounts/{actor.uid}", headers=actor.headers,
                         params={"reason": "G1a-2 check of the recent list"})
    assert r.status_code == 200, r.text[:200]
    return r.json()


def _pairs(rows) -> list:
    return [(r["action"], r.get("outcome")) for r in rows]


def _served_read(pair, *, assist_too: bool = True) -> bool:
    """A read action whose outcome says the view was returned."""
    action, outcome = pair
    read = action.startswith(PORTAL_READS + (ASSIST_READS if assist_too else ())) or action == PORTAL_ME
    return read and outcome == "success"


SERVED_ASSIST = ("admin.assist.read.account", "success")


def _older_rows(actor, monkeypatch) -> set:
    """Beside the ticket the administrator opened (the fixture), more rows by them that are
    not served reads, all older than any read the test then makes. The application makes
    three kinds: the portal refusing them (`permission.denied`), Assist looking up an account
    that does not exist (outcome `not_found`) and Assist refusing a facility read for want of
    an emergency-access grant (outcome `denied`). That last refusal also leaves a second
    `permission.denied` row, written by the route class, so there are six rows of five kinds.
    The fifth kind has an action that only starts with the letters of `admin.portal.me`; no
    route writes one today, so it is put in as a row. Returns the five kinds as
    (action, outcome)."""
    actor.db.users.update_one({"id": actor.uid}, {"$unset": {"platform_role": ""}})
    try:
        refused = actor.client.get("/api/admin/portal/me", headers=actor.headers)
        assert refused.status_code == 403, refused.text[:200]
        denied = None
        for _ in range(60):          # the refusal's row is written after the answer leaves
            denied = actor.db.audit_log.find_one({"action": "permission.denied", "actor_user_id": actor.uid})
            if denied:
                break
            time.sleep(0.05)
    finally:
        actor.db.users.update_one({"id": actor.uid}, {"$set": {"platform_role": "super_admin"}})
    assert denied and (denied.get("actor_email"), denied.get("barn_id")) == (actor.email, actor.barn), denied
    why = {"reason": "G1a-2 check of the recent list"}
    missing = actor.client.get(f"/api/admin/portal/assist/accounts/{uuid.uuid4().hex}", headers=actor.headers, params=why)
    assert missing.status_code == 404, missing.text[:200]
    with monkeypatch.context() as m:
        m.setenv("IDENTITY_FEATURES", "break_glass")
        no_grant = actor.client.get(f"/api/admin/portal/assist/facilities/{actor.barn}", headers=actor.headers, params=why)
    assert no_grant.status_code == 403, no_grant.text[:200]
    # Assist's reads pass a platform gate, so their rows name no barn and are filed with the platform.
    for action, outcome in (("admin.assist.read.account", "not_found"), ("admin.assist.read.facility", "denied")):
        row = actor.db.audit_log.find_one({"action": action, "outcome": outcome, "actor_user_id": actor.uid})
        assert row and (row.get("actor_email"), row.get("barn_id")) == (actor.email, PLATFORM), (action, row)
    longer = {"id": uuid.uuid4().hex, "ts": denied["ts"], "action": LONGER, "outcome": "success",
              "actor_user_id": actor.uid, "actor_email": actor.email, "barn_id": actor.barn,
              "resource_type": "user", "resource_id": actor.uid, "metadata": {}}
    actor.db.audit_log.insert_one(dict(longer))
    made = actor.db.audit_log.find_one({"action": "support.ticket.create", "resource_id": actor.ticket["id"]})
    assert made and (made.get("barn_id"), made.get("actor_user_id")) == (actor.barn, actor.uid), made
    return {("support.ticket.create", "success"), ("permission.denied", "denied"), (LONGER, "success"),
            ("admin.assist.read.account", "not_found"), ("admin.assist.read.facility", "denied")}


# ---------------------------------------------------------------------------
# RR: the lists about one person or record

def test_rr0_one_place_says_what_a_read_row_is():
    assert audit.PORTAL_READ_ACTION_PREFIXES == PORTAL_READS
    assert audit.PORTAL_READ_ACTIONS == (PORTAL_ME,)
    assert audit.ASSIST_READ_ACTION_PREFIXES == ASSIST_READS
    assert ACCESS_ACTION.startswith(PORTAL_READS)
    clause = audit.not_a_served_read()
    # a row is left out only if its action is a read action AND its outcome is exactly "success"
    assert list(clause) == ["$or"] and clause["$or"][1] == {"outcome": {"$ne": "success"}}
    assert list(clause["$or"][0]) == ["action"] and list(clause["$or"][0]["action"]) == ["$regex"]
    kept = re.compile(clause["$or"][0]["action"]["$regex"])
    # "admin.portal.readiness" differs from a prefix only where the prefix has a dot: a prefix is text, not a
    # pattern. `admin.portal.me` is a whole action: one that goes on after those letters is kept.
    for action in ("support.ticket.create", "admin.portal.support.add_note", "admin.user.suspend", "admin.readiness",
                   "admin.portal.readiness", "xadmin.read.access", "permission.denied", LONGER, "admin.portal.me2",
                   "admin.portal.me.", "adminXportal.me", "xadmin.portal.me"):
        assert kept.search(action), action
    for action in ("admin.read.access", "admin.portal.read.user_detail", "admin.assist.read.account", PORTAL_ME):
        assert not kept.search(action), action
    own = audit.not_a_served_read(keep_assist_reads=True)
    assert own["$or"][1] == clause["$or"][1]
    assist = re.compile(own["$or"][0]["action"]["$regex"])
    for action in ("admin.assist.read.account", "support.ticket.create", "permission.denied", LONGER):
        assert assist.search(action), action
    for action in ("admin.read.access", "admin.portal.read.user_detail", PORTAL_ME):
        assert not assist.search(action), action


def test_rr1_the_user_pages_recent_list_shows_what_was_done_and_no_read(actor, monkeypatch):
    """An administrator's own account. Six rows of five kinds that are not served reads (two
    of them Assist reads that were refused or found nothing), then ten loads of the portal,
    five views of the user and one served Assist read, all newer. The list of the newest ten
    shows all five kinds and no served read."""
    kept = _older_rows(actor, monkeypatch)
    _load_portal(actor, 10)
    _view(actor)
    _assist_view(actor)
    about = [r["action"] for r in actor.db.audit_log.find(
        {"$or": [{"resource_id": actor.uid, "resource_type": "user"}, {"actor_email": actor.email}]})]
    assert sum(a == PORTAL_ME for a in about) >= 10 and sum(a.startswith(PORTAL_READS) for a in about) >= 10
    assert "admin.assist.read.account" in about
    r = actor.client.get(f"/api/admin/portal/users/{actor.uid}", headers=actor.headers)
    assert r.status_code == 200
    listed = _pairs(r.json()["recent_audit"])
    assert kept <= set(listed), listed
    assert not [x for x in listed if _served_read(x)], listed
    assert SERVED_ASSIST in _pairs(actor.db.audit_log.find({"actor_user_id": actor.uid}))   # made, and left out


def test_rr2_assists_account_view_keeps_its_own_read_rows_and_leaves_out_the_portals(actor, monkeypatch):
    """The same account through Assist, whose list is the newest fifty. Fifty loads of the
    portal and a view of the user (52 served reads, all newer than the older rows). The view
    shows the five kinds and its own served read, and no served portal read: the older rows
    are there only if the portal's rows are left out before the fifty are counted."""
    kept = _older_rows(actor, monkeypatch)
    _load_portal(actor, 50)
    _view(actor, 1)
    assert actor.db.audit_log.count_documents({"action": PORTAL_ME, "actor_user_id": actor.uid}) >= 50
    _assist_view(actor)                      # this read's row is written after its own view is built
    listed = _pairs(_assist_view(actor)["recent_audit"])
    assert SERVED_ASSIST in listed, listed
    assert kept <= set(listed), listed
    assert not [x for x in listed if _served_read(x, assist_too=False)], listed


def test_rr3_the_full_trail_still_shows_every_read(actor):
    _load_portal(actor, 2)
    _view(actor)
    _assist_view(actor)
    for prefix, at_least in (("admin.read.access", 5), ("admin.portal.read.", 5), ("admin.assist.read.", 1),
                             (PORTAL_ME, 2)):
        r = actor.client.get("/api/admin/portal/audit-logs", headers=actor.headers,
                             params={"action_prefix": prefix, "limit": 100})
        assert r.status_code == 200 and len(r.json()["items"]) >= at_least, (prefix, r.text[:160])


def test_rr4_the_support_tickets_recent_list_shows_what_was_done_and_no_read(actor):
    """The ticket's own row and a row whose action only starts with the letters of
    `admin.portal.me` first, then an Assist read row about the ticket and 21 views of it (the
    list is the newest 20). No route writes the second or third about a ticket today, so they
    are put in as rows. The two older rows are listed; Assist's read is left out here too."""
    def row(action, ts):
        return {"id": uuid.uuid4().hex, "ts": ts, "action": action, "outcome": "success", "actor_email": actor.email,
                "barn_id": actor.barn, "resource_type": "support_ticket", "resource_id": actor.ticket["id"],
                "metadata": {}}

    actor.db.audit_log.insert_many([row(LONGER, "2026-12-01T00:00:01+00:00"),
                                    row("admin.assist.read.account", "2026-12-01T00:00:02+00:00")])
    url = f"/api/admin/portal/support/{_admin_ref('st', actor.ticket['_id'])}"
    for _ in range(21):
        assert actor.client.get(url, headers=actor.headers).status_code == 200
    assert actor.db.audit_log.count_documents(
        {"action": "admin.portal.read.support_detail", "resource_id": actor.ticket["id"]}) >= 21
    listed = _pairs(actor.client.get(url, headers=actor.headers).json()["recent_activity"])
    assert {("support.ticket.create", "success"), (LONGER, "success")} <= set(listed), listed
    assert not [x for x in listed if _served_read(x)], listed


def test_rr5_the_subscriptions_recent_list_shows_what_was_done_and_no_read(actor):
    """The list joins rows under two resource types. Action rows and read rows of each kind
    (the portal's, the access row, Assist's, `admin.portal.me`) are put in under them (no
    route writes a row under `admin_portal` with a subscription's id today, so these are rows,
    not requests), then eleven views of the subscription (the list is the newest ten). The
    three that are not reads are listed and no read is."""
    sub = f"sub_g1a2{uuid.uuid4().hex[:12]}"
    actor.db.subscriptions.insert_one({
        "_id": LETTERS, "id": sub, "barn_id": actor.barn, "owner_user_id": actor.uid, "plan_id": "starter_barn",
        "plan_tier_code": "starter_barn", "stripe_subscription_id": sub, "status": "active",
        "billing_cycle": "monthly", "created_at": NOW, "updated_at": NOW, "last_event_at": NOW})

    def row(action, resource_type, ts):
        return {"id": uuid.uuid4().hex, "ts": ts, "action": action, "outcome": "success", "actor_email": actor.email,
                "barn_id": actor.barn, "resource_type": resource_type, "resource_id": sub, "metadata": {}}

    actor.db.audit_log.insert_many([
        row("admin.billing.comp.grant", "subscription", "2026-12-01T00:00:01+00:00"),
        row("admin.portal.subscription.flagged", "admin_portal", "2026-12-01T00:00:02+00:00"),
        row(LONGER, "subscription", "2026-12-01T00:00:02+00:00"),
        row("admin.portal.read.subscription_detail", "admin_portal", "2026-12-01T00:00:03+00:00"),
        row("admin.read.access", "subscription", "2026-12-01T00:00:04+00:00"),
        row("admin.assist.read.account", "subscription", "2026-12-01T00:00:05+00:00"),
        row(PORTAL_ME, "admin_portal", "2026-12-01T00:00:06+00:00")])
    url = f"/api/admin/portal/subscriptions/{_admin_ref('as', LETTERS)}"
    for _ in range(11):
        assert actor.client.get(url, headers=actor.headers).status_code == 200
    assert actor.db.audit_log.count_documents(
        {"action": "admin.portal.read.subscription_detail", "resource_type": "subscription", "resource_id": sub}) >= 11
    listed = actor.client.get(url, headers=actor.headers).json()["recent_activity"]
    assert sorted((a["action"], a["resource_type"]) for a in listed) == [
        ("admin.billing.comp.grant", "subscription"), (LONGER, "subscription"),
        ("admin.portal.subscription.flagged", "admin_portal")], listed


def test_rr6_the_facilitys_recent_list_shows_what_was_done_and_no_read(actor, monkeypatch):
    """The list is the newest ten rows filed under the barn, whoever made them. The older rows
    first (the ticket, the portal's refusal, the longer action; Assist's refused and missing-id
    reads are filed with the platform, so they are not this list's). The portal's and Assist's
    reads now pass a platform gate and are filed with the platform too, so the served reads
    that are newer here are the ones filed under the barn before that: ten loads of the
    portal, five views and one Assist read. Every older kind is listed and no served read is.
    A safeguarding case row filed under the barn stays out for an administrator who is a party
    to the case, and is listed for one who is not: the new clause and the case clause both
    apply."""
    from core.safeguarding import REPORTS_COLLECTION

    kept = {pair for pair in _older_rows(actor, monkeypatch) if not pair[0].startswith(ASSIST_READS)}
    report = uuid.uuid4().hex
    actor.db[REPORTS_COLLECTION].insert_one({
        "id": report, "barn_id": actor.barn, "reported_by_user_id": actor.uid, "about_user_id": uuid.uuid4().hex,
        "student_profile_id": uuid.uuid4().hex, "status": "open", "created_at": NOW})
    actor.db.audit_log.insert_one({
        "id": uuid.uuid4().hex, "ts": "2026-12-01T00:00:05+00:00", "action": "safeguarding.guardian_notice_held",
        "outcome": "success", "barn_id": actor.barn, "resource_type": "safeguarding_report", "resource_id": report,
        "metadata": {"held": 1}})
    _load_portal(actor, 10)
    _view(actor)
    _assist_view(actor)                           # these pass the platform gate: filed with the platform
    assert actor.db.audit_log.count_documents(
        {"barn_id": PLATFORM, "action": "admin.assist.read.account", "outcome": "success"}) == 1
    assert actor.db.audit_log.count_documents({"barn_id": PLATFORM, "action": PORTAL_ME}) >= 10
    assert actor.db.audit_log.count_documents(
        {"barn_id": PLATFORM, "action": "admin.portal.read.user_detail", "outcome": "success"}) >= 5
    reads = {"$in": [PORTAL_ME, "admin.portal.read.user_detail", "admin.assist.read.account"]}
    assert actor.db.audit_log.count_documents({"barn_id": actor.barn, "action": reads}) == 0
    # Served reads filed under the barn before they went to the platform stay there, newer than the older rows.
    when = datetime.now(timezone.utc).isoformat()
    actor.db.audit_log.insert_many([
        {"id": uuid.uuid4().hex, "ts": when, "action": action, "outcome": "success", "actor_user_id": actor.uid,
         "actor_email": actor.email, "barn_id": actor.barn, "resource_type": "user", "resource_id": actor.uid,
         "metadata": {}}
        for action in [PORTAL_ME] * 10 + ["admin.portal.read.user_detail"] * 5 + ["admin.assist.read.account"]])
    url = f"/api/admin/portal/facilities/{actor.barn}"
    r = actor.client.get(url, headers=actor.headers)
    assert r.status_code == 200, r.text[:200]
    listed = _pairs(r.json()["recent_activity"])
    assert kept <= set(listed), listed
    assert not [x for x in listed if _served_read(x)], listed
    assert "safeguarding.guardian_notice_held" not in [a for a, _ in listed], listed
    # an administrator who is not a party to the case sees the case row, and still no read
    _, _, other_headers = _super_admin(actor.db)
    r = actor.client.get(url, headers=other_headers)
    assert r.status_code == 200, r.text[:200]
    listed = _pairs(r.json()["recent_activity"])
    assert "safeguarding.guardian_notice_held" in [a for a, _ in listed] and kept <= set(listed), listed
    assert not [x for x in listed if _served_read(x)], listed


# The drawers label each row with its outcome, and a row without one shows no label, so it would
# read as done. The two reads must keep sending it.
def _with_outcomes(actor, resource_type: str, resource_id: str) -> dict:
    stored = {f"admin.g1a2.{outcome}": outcome for outcome in ("refused", "failed", "uncertain")}
    actor.db.audit_log.insert_many([
        {"id": uuid.uuid4().hex, "ts": NOW, "action": action, "outcome": outcome, "actor_email": actor.email,
         "barn_id": actor.barn, "resource_type": resource_type, "resource_id": resource_id, "metadata": {}}
        for action, outcome in stored.items()])
    return stored


def test_rr7_the_support_ticket_sends_each_rows_outcome(actor):
    stored = _with_outcomes(actor, "support_ticket", actor.ticket["id"])
    r = actor.client.get(f"/api/admin/portal/support/{_admin_ref('st', actor.ticket['_id'])}", headers=actor.headers)
    assert r.status_code == 200, r.text[:200]
    sent = {a["action"]: a.get("outcome") for a in r.json()["recent_activity"]}
    assert {action: sent.get(action) for action in stored} == stored


def test_rr8_the_subscription_sends_each_rows_outcome(actor):
    sub = f"sub_g1a2{uuid.uuid4().hex[:12]}"
    actor.db.subscriptions.insert_one({
        "_id": LETTERS, "id": sub, "barn_id": actor.barn, "owner_user_id": actor.uid, "plan_id": "starter_barn",
        "plan_tier_code": "starter_barn", "stripe_subscription_id": sub, "status": "active",
        "billing_cycle": "monthly", "created_at": NOW, "updated_at": NOW, "last_event_at": NOW})
    stored = _with_outcomes(actor, "subscription", sub)
    r = actor.client.get(f"/api/admin/portal/subscriptions/{_admin_ref('as', LETTERS)}", headers=actor.headers)
    assert r.status_code == 200, r.text[:200]
    sent = {a["action"]: a.get("outcome") for a in r.json()["recent_activity"]}
    assert {action: sent.get(action) for action in stored} == stored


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
    keyed = {**actor.headers, "Idempotency-Key": "g1a2-" + uuid.uuid4().hex[:12]}
    before = actor.db.support_tickets.find_one({"_id": oid})
    for name, body, action in writes:
        r = actor.client.post(f"/api/admin/portal/support/{other}/{name}", headers=keyed, json=body)
        assert r.status_code == 404, (name, r.status_code, r.text[:160])
        assert actor.db.support_tickets.find_one({"_id": oid}) == before, name
        assert actor.db.audit_log.count_documents({"action": action}) == 0, name
    # each request was otherwise in order: with the exact reference it is done and recorded
    for name, body, action in writes:
        r = actor.client.post(f"/api/admin/portal/support/{exact}/{name}", headers=keyed, json=body)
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
    keyed = {**actor.headers, "Idempotency-Key": "g1a2-" + uuid.uuid4().hex[:12]}
    r = actor.client.post(f"/api/admin/billing/webhook-events/{_other_spelling(exact)}/note",
                          headers=keyed, json={"note": "Checked for G1a-2."})
    assert r.status_code == 404, (r.status_code, r.text[:160])
    assert actor.db.billing_events.find_one({"_id": LETTERS}) == before
    assert actor.db.audit_log.count_documents({"action": "admin.billing.webhook_event_note"}) == 0
    r = actor.client.post(f"/api/admin/billing/webhook-events/{exact}/note",
                          headers=keyed, json={"note": "Checked for G1a-2."})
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
    assert (refused.status_code, refused.json().get("detail")) == (
        404, {"code": "editor_command_rejected", "message": "Not found."}), refused.text[:200]
    assert actor.db.support_tickets.find_one({"_id": oid}) == before
    assert actor.db[COLLECTION].count_documents({}) == receipts
    done = actor.client.post("/api/editor-commands/admin_support_editor/notes", headers=actor.headers,
                             json=command(exact, "g1a2-exact"))
    assert done.status_code == 200, done.text[:200]
    assert len(actor.db.support_tickets.find_one({"_id": oid})["internal_notes"]) == 1
