"""FF-24-R003: the person who raised a restock request is told, in the app and by email, when it is declined or
cancelled, with the reason as written (core/restock_notices.py). Real app, real dispatcher, MongoDB."""
from __future__ import annotations

import asyncio
import os
import pathlib
import re

import pytest

import notifications as N
from core import restock_notices
from core.auth import create_token
from core.mongo import mongo_client_kwargs
from core.notification_links import with_link

BARN = "barn_rstn"
ROOT = "/api/restock-requests"
MGR, MGR2, GROOM = ("mgr_rstn", "barn_manager"), ("mgr2_rstn", "barn_manager"), ("groom_rstn", "groom")
REASON = "Already have <b>two</b>\n  spares in the tack room"
ONE_LINE = "Already have <b>two</b> spares in the tack room"


def h(user, role):
    return {"Authorization": f"Bearer {create_token(user, role, BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "restock_requests")
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Notice Barn", "status": "active"})
    for uid, role in (MGR, MGR2, GROOM):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult"})
    return db


def raise_(client, by, rid="rstn-req-0001"):
    made = client.post(ROOT, headers=h(*by), json={"request_id": rid, "kind": "equipment", "item_label": "Broom"})
    assert made.status_code == 200, made.text
    return made.json()


def act(client, row, action, by=MGR, **extra):
    return client.post(f"{ROOT}/{row['id']}/actions", headers=h(*by),
                       json={"action": action, "version": row["version"], **extra})


def run(scenario):
    """Run ``scenario(mdb)`` against the app's database through Motor, as the dispatcher reads it."""
    from motor.motor_asyncio import AsyncIOMotorClient
    url = os.environ.get("MONGO_URL", "mongodb://localhost:27017")

    async def go():
        client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(url))
        try:
            return await scenario(client[os.environ["DB_NAME"]])
        finally:
            client.close()
    return asyncio.run(go())


def dispatch(sent):
    """Dispatch every waiting event once, with a mailer that records each send."""
    def send(**kwargs):
        sent.append(kwargs)
        return {"id": f"msg-{len(sent)}"}

    async def scenario(mdb):
        for row in await mdb.task_events.find({"dispatched_at": {"$exists": False}}, {"_id": 0, "id": 1}).to_list(None):
            await N.dispatch_now(mdb, row["id"], mailer={"send": send})
    run(scenario)


def bells(db, uid):
    return list(db.notifications.find({"user_id": uid}, {"_id": 0}))


def only(rows):
    """The one row a test expects, by an assert, so a fault that leaves none or several fails the test here."""
    assert len(rows) == 1, rows
    return rows[0]


def test_a_declined_request_tells_the_requester_in_the_bell_and_by_email_with_the_reason(client, db):
    row = raise_(client, MGR2)
    declined = act(client, row, "decline", reason=REASON)
    assert declined.status_code == 200 and declined.json()["status"] == "declined"
    events = list(db.task_events.find({"event_type": "restock_request.declined"}, {"_id": 0}))
    assert [e["recipient_user_ids"] for e in events] == [[MGR2[0]]]
    sent = []
    dispatch(sent)
    bell = only(bells(db, MGR2[0]))
    assert bell["title"] == "Restock Request Declined"
    assert bell["summary"] == f"Your request for Broom was declined. Reason: {ONE_LINE}"
    linked = with_link(bell, {"id": MGR2[0], "role": "barn_manager"})
    assert (linked["link"], linked["link_label"]) == ("/inventory", "Open Inventory")
    assert bells(db, MGR[0]) == []   # the person who decided is not told
    email = only(sent)
    assert email["to"] == f"{MGR2[0]}@example.test"
    assert email["subject"] == f"EquineSync · {bell['summary']}"
    assert "Already have &lt;b&gt;two&lt;/b&gt; spares" in email["html"] and "<b>two</b>" not in email["html"]
    assert bell["summary"] in email["text"]


def test_a_cancelled_order_tells_the_groom_who_raised_it_without_a_link_they_cannot_open(client, db):
    row = raise_(client, GROOM)
    row = act(client, row, "approve").json()
    assert db.task_events.count_documents({}) == 0   # an approval tells no one here
    row = act(client, row, "order").json()
    assert act(client, row, "cancel", reason="Backordered until March").status_code == 200
    sent = []
    dispatch(sent)
    bell = only(bells(db, GROOM[0]))
    assert bell["title"] == "Restock Request Cancelled"
    assert bell["summary"] == "Your request for Broom was cancelled. Reason: Backordered until March"
    assert "link" not in with_link(bell, {"id": GROOM[0], "role": "groom"})
    assert [e["to"] for e in sent] == [f"{GROOM[0]}@example.test"]


def test_nobody_is_told_about_a_decision_on_their_own_request(client, db):
    row = raise_(client, MGR)
    assert act(client, row, "decline", reason="Not needed after all").status_code == 200
    assert db.task_events.count_documents({}) == 0


def test_one_decision_is_one_notice_and_one_email_however_often_it_is_written_or_sent(client, db):
    row = raise_(client, MGR2)
    assert act(client, row, "decline", reason="Duplicate").status_code == 200
    saved = db.restock_requests.find_one({"id": row["id"]}, {"_id": 0})

    async def again(mdb):
        return [await restock_notices.emit_closed(mdb, saved, "decline", {"id": MGR[0]}) for _ in range(2)]
    first, second = run(again)
    assert first == second == restock_notices.event_id(row["id"], "decline", MGR2[0])
    assert db.task_events.count_documents({}) == 1
    sent = []
    dispatch(sent)
    dispatch(sent)
    assert len(bells(db, MGR2[0])) == 1 and len(sent) == 1


def test_email_off_sends_only_the_bell_and_a_rule_for_this_notice_still_decides(client, db):
    db.notification_preferences.insert_one({"user_id": MGR2[0], "email_enabled": False})
    db.notification_preferences.insert_one({"user_id": GROOM[0], "inbox_rules": {"restock_request.declined": []}})
    for by, rid in ((MGR2, "rstn-req-0001"), (GROOM, "rstn-req-0002")):
        assert act(client, raise_(client, by, rid), "decline", reason="No budget").status_code == 200
    sent = []
    dispatch(sent)
    assert len(bells(db, MGR2[0])) == 1 and bells(db, GROOM[0]) == []
    assert [e["to"] for e in sent] == [f"{GROOM[0]}@example.test"]


def test_a_requester_who_left_the_barn_before_it_went_out_is_not_told(client, db):
    row = raise_(client, MGR2)
    assert act(client, row, "decline", reason="Duplicate").status_code == 200
    db.users.update_one({"id": MGR2[0]}, {"$set": {"account_status": "suspended"}})
    sent = []
    dispatch(sent)
    assert bells(db, MGR2[0]) == [] and sent == []


AGES = {"under_13": "2018-05-01", "minor_13_to_17": "2011-05-01", "unknown": None}


def make_minor(db, status):
    """The groom as a young person the barn records, with a guardian whose link stands (the chokepoint tests' seed)."""
    db.users.update_one({"id": GROOM[0]}, {"$unset": {"minor_status": ""}})
    db.student_profiles.insert_one({"id": "sp-rstn", "barn_id": BARN, "user_id": GROOM[0], "minor_status": status,
                                    **({"birthdate": AGES[status]} if AGES[status] else {})})
    db.users.insert_one({"id": "mom_rstn", "email": "mom_rstn@example.test", "full_name": "Mo", "role": "parent",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "birthdate": "1980-01-01", "minor_status": "adult"})
    db.guardian_links.insert_one({"id": "gl-rstn", "barn_id": BARN, "student_profile_id": "sp-rstn",
                                  "guardian_user_id": "mom_rstn", "status": "active",
                                  "authority_scopes": ["COMMUNICATION"], "version": 1})


@pytest.mark.parametrize("c47", [False, True], ids=["c47-off", "c47-on"])
@pytest.mark.parametrize("status", sorted(AGES))
def test_a_young_requester_is_told_under_the_full_minor_rules(client, db, monkeypatch, status, c47):
    """The email always follows the full rules (it is not on the allowlist of schedule and system notices): under 13 or unknown age, the
    guardian instead; 13 to 17, the requester and a guardian copy. The bell row is written as every bell row is: as
    given with C47 off, and by the same rules with it on."""
    make_minor(db, status)
    if c47:
        monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    row = raise_(client, GROOM)
    assert act(client, row, "decline", reason="Duplicate").status_code == 200
    sent = []
    dispatch(sent)
    teen = status == "minor_13_to_17"
    told = sorted(e["to"] for e in sent)
    assert told == sorted(["mom_rstn@example.test"] + ([f"{GROOM[0]}@example.test"] if teen else []))
    summary = "Your request for Broom was declined. Reason: Duplicate"
    assert all(summary in e["text"] for e in sent)
    own = bells(db, GROOM[0])
    copies = bells(db, "mom_rstn")
    if not c47:
        assert [b["summary"] for b in own] == [summary] and copies == []
    else:
        assert [b["summary"] for b in own] == ([summary] if teen else [])
        assert [(b["guardian_copy_for"], b["summary"]) for b in copies] == [(GROOM[0], summary)]


def test_a_notice_that_cannot_be_written_leaves_the_decision_and_its_reply_as_they_were(client, db, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("notice words unavailable")
    monkeypatch.setattr(restock_notices, "summary", broken)
    row = raise_(client, MGR2)
    declined = act(client, row, "decline", reason="Duplicate")
    assert declined.status_code == 200 and declined.json()["status"] == "declined"
    assert set(declined.json()) == {"id", "item_label", "inventory_item_id", "kind", "quantity_text", "note", "status",
                                    "source", "requested_by", "assignee", "combined_into", "decline_reason",
                                    "cancel_reason", "history", "version", "created_at", "updated_at"}
    assert db.restock_requests.find_one({"id": row["id"]})["status"] == "declined"
    assert db.task_events.count_documents({}) == 0


def test_with_the_switch_off_no_notice_is_written(client, db, monkeypatch):
    row = raise_(client, MGR2)
    assert act(client, row, "decline", reason="Duplicate").status_code == 200
    saved = db.restock_requests.find_one({"id": row["id"]}, {"_id": 0})
    db.task_events.delete_many({})
    monkeypatch.setenv("FACILITY_FEATURES", "")
    assert run(lambda mdb: restock_notices.emit_closed(mdb, saved, "decline", {"id": MGR[0]})) is None
    assert db.task_events.count_documents({}) == 0


def test_the_roles_given_the_inventory_link_are_the_roles_app_js_lets_open_it():
    app = (pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src" / "App.js").read_text()
    roles = re.search(r"inventoryWorkflow:\s*\[([^\]]*)\]", app).group(1)
    assert frozenset(re.findall(r'"([a-z_]+)"', roles)) == restock_notices.INVENTORY_PAGE_ROLES
    route = '<Route path="/inventory" element={permit(<Inventory />, BN17D_DIRECT_ROUTE_ROLES.inventoryWorkflow)} />'
    assert route in app
