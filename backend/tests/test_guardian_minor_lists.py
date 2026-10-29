"""Founder B7-5 (28 Oct): a minor owner's tack list and Recurring orders are the minor's;
their verified guardian also reads and manages them, and the minor keeps read access.
A guardian is reached only through an active guardian link, never an account link.
Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_gml"
USERS = {"guardian_gml": "parent", "minor_gml": "horse_owner", "adult_gml": "parent", "owner_gml": "horse_owner",
         "payer_gml": "parent"}
TACK = "/api/owner-tack"
ORDERS = "/api/recurring-orders"


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Guardian Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             **({"minor_status": "minor_13_to_17", "student_profile_id": "s_gml"} if uid == "minor_gml"
                                else {"minor_status": "adult"})})
    db.student_profiles.insert_one({"id": "s_gml", "barn_id": BARN, "minor_status": "minor_13_to_17", "user_id": "minor_gml"})
    db.guardian_links.insert_one({"id": "gl_gml", "barn_id": BARN, "guardian_user_id": "guardian_gml",
                                  "student_profile_id": "s_gml", "status": "active"})
    # A paying-account link is not guardianship (#684): it gives payer_gml nothing here.
    db.riders.insert_one({"id": "r_gml", "barn_id": BARN, "student_profile_id": "s_gml", "account_user_id": "payer_gml",
                          "minor_status": "minor_13_to_17"})
    db.horses.insert_one({"id": "h_gml", "barn_id": BARN, "name": "Pony", "owner_user_id": "minor_gml"})
    db.horses.insert_one({"id": "h_other", "barn_id": BARN, "name": "Other", "owner_user_id": "owner_gml"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "owner_tack,tack_recommendations,consumable_recommendations")


FOR_MINOR = {"for_user_id": "minor_gml"}


def test_the_guardian_manages_the_minors_tack_and_the_minor_reads_it(client, db, on):
    caps = client.get(f"{TACK}/capabilities", headers=h("guardian_gml")).json()
    assert caps["managed_minors"] == [{"user_id": "minor_gml", "name": "minor_gml"}] and caps["read_only"] is False
    assert client.get(f"{TACK}/capabilities", headers=h("minor_gml")).json()["read_only"] is True
    made = client.post(TACK, params=FOR_MINOR, headers=h("guardian_gml"),
                       json={"request_id": "gml-tack-1", "name": "Pony saddle", "category": "saddle"})
    assert made.status_code == 200, made.text
    item = db.owner_tack_items.find_one({"id": made.json()["id"]})
    assert item["owner_user_id"] == "minor_gml"  # the minor's list, not the guardian's
    assert [i["name"] for i in client.get(TACK, headers=h("minor_gml")).json()] == ["Pony saddle"]  # the minor reads it
    assert [i["name"] for i in client.get(TACK, params=FOR_MINOR, headers=h("guardian_gml")).json()] == ["Pony saddle"]
    assert client.get(TACK, headers=h("guardian_gml")).json() == []  # the guardian's own list is separate
    changed = client.patch(f"{TACK}/{item['id']}", params=FOR_MINOR, headers=h("guardian_gml"), json={"version": 1, "condition": "fair"})
    assert changed.status_code == 200 and changed.json()["condition"] == "fair"
    # The minor keeps read access only.
    assert client.post(TACK, headers=h("minor_gml"), json={"request_id": "gml-tack-2", "name": "Mine"}).status_code == 403
    assert client.patch(f"{TACK}/{item['id']}", headers=h("minor_gml"), json={"version": 2, "condition": "good"}).status_code == 403
    assert client.post(f"{TACK}/{item['id']}/archive", headers=h("minor_gml"), json={"version": 2}).status_code == 403
    assert client.post(f"{TACK}/{item['id']}/archive", params=FOR_MINOR, headers=h("guardian_gml"), json={"version": 2}).status_code == 200


@pytest.mark.parametrize("who", ["adult_gml", "payer_gml", "owner_gml"])
def test_an_adult_who_is_not_the_verified_guardian_is_refused(client, db, on, who):
    db.owner_tack_items.insert_one({"id": "otk_gml", "owner_user_id": "minor_gml", "name": "Pony saddle", "category": "saddle",
                                    "version": 1, "create_request_id": "seed-otk_gml"})
    assert client.get(TACK, params=FOR_MINOR, headers=h(who)).status_code == 403
    assert client.post(TACK, params=FOR_MINOR, headers=h(who), json={"request_id": "gml-x-1", "name": "Nope"}).status_code == 403
    assert client.patch(f"{TACK}/otk_gml", params=FOR_MINOR, headers=h(who), json={"version": 1, "name": "Mine"}).status_code == 403
    assert client.get(ORDERS, params=FOR_MINOR, headers=h(who)).status_code == 403
    assert client.get(f"{TACK}/capabilities", headers=h(who)).json()["managed_minors"] == []
    assert db.owner_tack_items.find_one({"id": "otk_gml"})["name"] == "Pony saddle"


def test_an_ended_guardian_link_gives_nothing(client, db, on):
    db.guardian_links.update_one({"id": "gl_gml"}, {"$set": {"status": "revoked"}})
    assert client.get(TACK, params=FOR_MINOR, headers=h("guardian_gml")).status_code == 403
    assert client.get(f"{TACK}/capabilities", headers=h("guardian_gml")).json()["managed_minors"] == []


def test_the_guardian_manages_the_minors_recurring_orders(client, db, on):
    made = client.post(ORDERS, params=FOR_MINOR, headers=h("guardian_gml"),
                       json={"request_id": "gml-order-1", "horse_id": "h_gml", "item_name": "Pony feed", "kind": "feed",
                             "how_often": "One bag a month"})
    assert made.status_code == 200, made.text
    order = db.recurring_orders.find_one({"id": made.json()["id"]})
    assert order["owner_user_id"] == "minor_gml" and order["horse_name"] == "Pony"
    # Only a horse the minor owns can be named.
    assert client.post(ORDERS, params=FOR_MINOR, headers=h("guardian_gml"),
                       json={"request_id": "gml-order-2", "horse_id": "h_other", "item_name": "x", "kind": "feed",
                             "how_often": "Weekly"}).status_code == 422
    assert [o["item_name"] for o in client.get(ORDERS, headers=h("minor_gml")).json()] == ["Pony feed"]
    assert client.post(ORDERS, headers=h("minor_gml"),
                       json={"request_id": "gml-order-3", "item_name": "x", "kind": "feed", "how_often": "Weekly"}).status_code == 403
    assert client.post(f"{ORDERS}/{order['id']}/archive", headers=h("minor_gml"), json={"version": 1}).status_code == 403
    changed = client.patch(f"{ORDERS}/{order['id']}", params=FOR_MINOR, headers=h("guardian_gml"),
                           json={"version": 1, "how_often": "Two bags a month"})
    assert changed.status_code == 200 and changed.json()["how_often"] == "Two bags a month"
    caps = client.get("/api/consumable-recommendations/capabilities", headers=h("guardian_gml")).json()
    assert caps["managed_minors"] == [{"user_id": "minor_gml", "name": "minor_gml"}]


def test_a_minor_cannot_answer_a_recommendation_and_the_guardian_can(client, db, on):
    for coll, rec_id, extra in (("tack_recommendations", "trec_gml", {"category": "saddle", "owner_tack_item_id": None}),
                                ("consumable_recommendations", "crec_" + "a" * 32,
                                 {"kind": "supplement", "how_often": "Daily", "recurring_order_id": None, "care_change_id": None})):
        db[coll].insert_one({"id": rec_id, "barn_id": BARN, "horse_id": "h_gml", "horse_name": "Pony", "owner_user_id": "minor_gml",
                             "owner_name": "minor_gml", "from_user_id": "someone", "from_name": "Trainer", "item_name": "Thing",
                             "status": "open", "notice": {"outcome": "sent", "message_id": "m1", "recipient_rule": "guardian_copy"},
                             "audience_user_ids": ["guardian_gml", "minor_gml"], "version": 1, "purchase_url": None,
                             "created_at": "2026-10-28T10:00:00+00:00", "updated_at": "2026-10-28T10:00:00+00:00",
                             "create_request_id": "seed-" + rec_id, "create_fingerprint": "x", **extra})
    for root, rec_id in (("/api/tack-recommendations", "trec_gml"), ("/api/consumable-recommendations", "crec_" + "a" * 32)):
        assert client.post(f"{root}/{rec_id}/decision", headers=h("minor_gml"), json={"status": "bought"}).status_code == 403
        bought = client.post(f"{root}/{rec_id}/decision", headers=h("guardian_gml"), json={"status": "bought"})
        assert bought.status_code == 200, bought.text
    assert db.owner_tack_items.find_one({"owner_user_id": "minor_gml", "name": "Thing"})
    assert db.recurring_orders.find_one({"owner_user_id": "minor_gml", "item_name": "Thing"})


def test_a_guardian_whose_link_ended_after_the_message_cannot_answer_for_the_minor(client, db, on):
    rec_id = "crec_" + "b" * 32
    db.consumable_recommendations.insert_one({
        "id": rec_id, "barn_id": BARN, "horse_id": "h_gml", "horse_name": "Pony", "owner_user_id": "minor_gml",
        "owner_name": "minor_gml", "from_user_id": "someone", "from_name": "Trainer", "item_name": "Thing", "kind": "feed",
        "how_often": "Weekly", "status": "open", "recurring_order_id": None, "care_change_id": None, "purchase_url": None,
        "notice": {"outcome": "sent", "message_id": "m2", "recipient_rule": "guardian_copy"},
        "audience_user_ids": ["guardian_gml", "minor_gml"], "version": 1, "created_at": "2026-10-28T10:00:00+00:00",
        "updated_at": "2026-10-28T10:00:00+00:00", "create_request_id": "seed-" + rec_id, "create_fingerprint": "x"})
    # The message reached them while the link was active; the link has since ended.
    db.guardian_links.update_one({"id": "gl_gml"}, {"$set": {"status": "revoked"}})
    refused = client.post(f"/api/consumable-recommendations/{rec_id}/decision", headers=h("guardian_gml"), json={"status": "bought"})
    assert refused.status_code == 403
    assert db.consumable_recommendations.find_one({"id": rec_id})["status"] == "open"
    assert db.recurring_orders.count_documents({}) == 0
