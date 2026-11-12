"""The preview /settings/your-data shows before a person deletes their account (FF-43-R002; lead, 12 Nov 2026) says
what is removed now, what ends, what is kept and what is held. Each line is pinned here to the code it describes
(core.account_lifecycle.anonymize_and_deactivate_user and core/retention.py), so the words cannot drift from what
deletion does. The real app over a real MongoDB: a seeded account is deleted through POST /api/account/delete.
"""
from __future__ import annotations

import uuid

import pytest

from _signup_fixtures import signup_fields
from core import retention
from core.account_lifecycle import DELETION_PREVIEW


def _section(kind):
    return next(s for s in DELETION_PREVIEW if s["kind"] == kind)


def test_the_preview_has_its_four_parts_in_order_and_the_page_can_read_it(client, isolated_app_database):
    assert [s["kind"] for s in DELETION_PREVIEW] == ["removed", "ended", "kept", "held"]
    r = client.post("/api/auth/signup", json={"email": f"pv_{uuid.uuid4().hex[:8]}@example.com", "password": "securepass1",
                                              "full_name": "Pat Preview", "role": "horse_owner",
                                              "tier": "individual_owner", **signup_fields("horse_owner")})
    headers = {"Authorization": f"Bearer {r.json()['token']}"}
    assert client.get("/api/account/deletion-preview", headers=headers).json() == {"sections": DELETION_PREVIEW}


@pytest.fixture
def deleted(client, isolated_app_database, monkeypatch):
    """A person with a little of everything, deleted through the real route."""
    db = isolated_app_database
    calls = {}

    async def purge(db_, user_id, *, at):
        calls["rider_health"] = user_id
        return {}

    async def revoke(db_, user_id):
        calls["gmail"] = user_id

    monkeypatch.setattr("core.rider_health.purge_for_account", purge)
    monkeypatch.setattr("core.inbox_gmail.revoke_for_user", revoke)
    r = client.post("/api/auth/signup", json={"email": f"pv_{uuid.uuid4().hex[:8]}@example.com", "password": "securepass1",
                                              "full_name": "Pat Preview", "role": "horse_owner",
                                              "tier": "individual_owner", "phone": "555-0100",
                                              **{k: v for k, v in signup_fields("horse_owner").items() if k != "phone"}})
    body = r.json()
    user, headers = body["user"], {"Authorization": f"Bearer {body['token']}"}
    uid, barn = user["id"], user["barn_id"]
    db.users.update_one({"id": uid}, {"$set": {"photo_url": "https://example.invalid/me.jpg"}})
    db.owner_tack_items.insert_one({"id": "tack_1", "owner_user_id": uid})
    db.recurring_orders.insert_one({"id": "ro_1", "owner_user_id": uid})
    db.guardian_links.insert_one({"id": "gl_1", "guardian_user_id": uid, "status": "active", "barn_id": barn})
    db.account_memberships.insert_one({"id": "am_1", "user_id": uid, "membership_status": "active"})
    db.horses.insert_one({"id": "h_1", "barn_id": barn, "owner_id": uid, "name": "Bramble"})
    db.invoices.insert_one({"id": "inv_1", "barn_id": barn, "owner_id": uid, "total": 50})
    db.payments.insert_one({"id": "pay_1", "barn_id": barn, "amount_cents": 5000})
    db.subscriptions.insert_one({"id": "sub_1", "owner_user_id": uid, "barn_id": barn, "billing_provider": "manual",
                                 "status": "canceled"})
    db.messages.insert_one({"id": "msg_1", "from_user_id": uid, "from_name": "Pat Preview", "body": "Hello"})
    db.incidents.insert_one({"id": "inc_1", "barn_id": barn, "reported_by_user_id": uid, "reported_by": "Pat Preview"})
    db.audit_log.insert_one({"id": "a_1", "actor_user_id": uid, "action": "horse.updated", "barn_id": barn})
    assert client.post("/api/account/delete", headers=headers, json={"confirm": True}).status_code == 200
    return db, uid, user["email"], calls


def test_removed_now_is_what_deletion_removes(client, deleted):
    db, uid, email, calls = deleted
    lines = _section("removed")["items"]
    row = db.users.find_one({"id": uid}, {"_id": 0})
    # "Your name, email address, phone number and photo, from your account. You can no longer sign in."
    assert "name, email address, phone number and photo" in lines[0]
    assert row["full_name"] == "Deleted User" and row["email"] != email and row["email"].startswith("deleted-")
    assert row["phone"] is None and row["photo_url"] is None and row["password_hash"].startswith("!")
    assert client.post("/api/auth/login", json={"email": email, "password": "securepass1"}).status_code in (401, 403)
    # "Your rider health records, your tack list and your recurring orders."
    assert calls["rider_health"] == uid
    assert db.owner_tack_items.count_documents({"owner_user_id": uid}) == 0
    assert db.recurring_orders.count_documents({"owner_user_id": uid}) == 0
    # "Your Gmail connection, if you connected one."
    assert calls["gmail"] == uid


def test_ended_now_is_what_deletion_ends_and_keeps(deleted):
    db, uid, _, _ = deleted
    assert "guardian links and barn memberships" in _section("ended")["items"][0]
    link = db.guardian_links.find_one({"id": "gl_1"}, {"_id": 0})
    assert link["status"] == "revoked"                                   # ended, and the row kept as history
    assert db.account_memberships.find_one({"id": "am_1"}, {"_id": 0})["membership_status"] == "ended"


def test_kept_is_what_deletion_leaves(deleted):
    db, uid, _, _ = deleted
    kept = _section("kept")["items"]
    assert kept[0].startswith("Horse records") and db.horses.find_one({"id": "h_1"})
    assert kept[1].startswith("Bills, payments and your plan's history")
    assert db.invoices.find_one({"id": "inv_1"}) and db.payments.find_one({"id": "pay_1"})
    assert db.subscriptions.find_one({"id": "sub_1"})
    # "...where they name you, your name stays as it was written."
    assert db.messages.find_one({"id": "msg_1"})["from_name"] == "Pat Preview"
    assert db.incidents.find_one({"id": "inc_1"})["reported_by"] == "Pat Preview"
    assert db.audit_log.find_one({"id": "a_1"})


def test_the_periods_said_are_the_periods_the_code_keeps():
    kept = _section("kept")["items"]
    # "kept for at least seven years": the audit trail is a legal record, and no pass removes one sooner.
    assert "at least seven years" in kept[3]
    assert "audit_log" in retention.LEGAL_RECORD_COLLECTIONS
    assert retention.LEGAL_RECORD_RETENTION_DAYS >= 7 * 365
    # Lines with no period: no retention pass removes these records at all, so none is promised.
    removable = set(retention.SOFT_DELETE_COLLECTIONS) | set(retention.DELETED_ACCOUNT_COLLECTIONS) | \
        set(retention.LEGAL_RECORD_COLLECTIONS)
    for collection in ("horses", "invoices", "payments", "subscriptions", "messages", "incidents"):
        assert collection not in removable, collection
    for line in kept[:3] + _section("removed")["items"] + _section("ended")["items"]:
        assert not any(word in line for word in ("days", "year", "month")), line
    # The legal page's unbuilt promises never appear here (lead, 12 Nov 2026).
    text = " ".join(item for s in DELETION_PREVIEW for item in s["items"])
    for untrue in ("30 days", "90 days", "backup", "export your records for"):
        assert untrue not in text, untrue


def test_held_is_the_legal_hold(deleted):
    assert _section("held")["items"] == ["Anything under a legal hold is kept until the hold is lifted."]
    assert retention.LEGAL_HOLDS_COLLECTION == "legal_holds"
