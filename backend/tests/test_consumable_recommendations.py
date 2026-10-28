"""Founder B7 phase 4 (FACILITY_FEATURES=consumable_recommendations): a horse's trainer
or the barn's staff recommend a recurring supplement, medication or specialized feed
to its owners through Communications' minor-safe message path; bought puts it on the
owner's own Recurring orders list. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_cr"
ROOT = "/api/consumable-recommendations"
ORDERS = "/api/recurring-orders"
USERS = {"trainer_cr": "trainer", "trainer2_cr": "trainer", "groom_cr": "groom", "mgr_cr": "barn_manager",
         "owner_cr": "horse_owner", "owner2_cr": "horse_owner", "minor_cr": "horse_owner"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Supply Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "minor" if uid == "minor_cr" else "adult"})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "owner_user_id": "owner_cr", "trainer_user_id": "trainer_cr"})
    db.horses.insert_one({"id": "h_pip", "barn_id": BARN, "name": "Pip", "owner_user_id": "minor_cr", "trainer_user_id": "trainer_cr"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "consumable_recommendations")


def rec(client, user="trainer_cr", rid="crec-000001", **body):
    return client.post(ROOT, headers=h(user), json={"request_id": rid, "horse_id": "h_comet", "owner_user_id": "owner_cr",
                                                    "item_name": "Joint supplement", "kind": "supplement",
                                                    "how_often": "One scoop daily, about a tub a month",
                                                    "purchase_url": "https://www.feedstore.example.com/joint?size=5lb&utm_source=x",
                                                    **body})


def order(client, user="owner_cr", rid="order-000001", **body):
    return client.post(ORDERS, headers=h(user), json={"request_id": rid, "horse_id": "h_comet", "item_name": "Senior feed",
                                                      "kind": "feed", "how_often": "Two bags a month", **body})


def test_switch_off_hides_consumable_recommendations(client, db):
    caps = client.get(f"{ROOT}/capabilities", headers=h("trainer_cr")).json()
    assert caps["enabled"] is False and caps["may_advise"] is False
    assert rec(client).status_code == 404
    assert client.get(ORDERS, headers=h("owner_cr")).status_code == 404
    assert order(client).status_code == 404


def test_the_trainer_or_barn_staff_recommend_and_the_owner_is_told_through_the_message_path(client, db, on):
    made = rec(client)
    assert made.status_code == 200, made.text
    row = made.json()
    assert row["purchase_url"] == "https://www.feedstore.example.com/joint?size=5lb"  # tracking removed
    assert row["kind"] == "supplement" and row["status"] == "open" and row["notice"]["outcome"] == "sent"
    message = db.messages.find_one({"id": row["notice"]["message_id"]})
    assert message["facility_recommendation_id"] == row["id"]
    assert "Joint supplement (supplement, One scoop daily, about a tub a month) for Comet" in message["body"]
    assert "Recurring orders" in message["body"] and message["subject"] == "Supplies recommendation for Comet"
    assert rec(client).json()["id"] == row["id"] and db.messages.count_documents({"facility_recommendation_id": row["id"]}) == 1
    assert rec(client, item_name="Something else").status_code == 409  # same request id, different recommendation
    # Staff caring for the horse may recommend too; a groom without it, a trainer without it, and the owner may not.
    assert rec(client, user="groom_cr", rid="crec-groom-0").status_code == 403
    db.tasks.insert_one({"id": "task_feed", "barn_id": BARN, "status": "due", "linked_horse_ids": ["h_comet"],
                         "assignee_user_id": "groom_cr", "title": "Evening feed"})
    groom = rec(client, user="groom_cr", rid="crec-groom-1", kind="medication", item_name="Ulcer paste")
    assert groom.status_code == 200, groom.text
    assert rec(client, user="trainer2_cr", rid="crec-other-1").status_code == 403
    assert rec(client, user="owner_cr", rid="crec-owner-1").status_code == 403
    assert {r["item_name"] for r in client.get(ROOT, headers=h("owner_cr")).json()} == {"Joint supplement", "Ulcer paste"}
    assert [r["id"] for r in client.get(ROOT, params={"sent": True}, headers=h("trainer_cr")).json()] == [row["id"]]
    assert client.get(ROOT, headers=h("owner2_cr")).json() == []  # nobody else's


@pytest.mark.parametrize("change", [{"kind": "tack"}, {"kind": None}, {"how_often": " "}, {"item_name": ""},
                                    {"purchase_url": "http://feedstore.example.com/joint"}])
def test_a_recommendation_needs_a_kind_how_often_and_a_plain_https_link(client, db, on, change):
    assert rec(client, rid="crec-bad-01", **change).status_code == 422


def test_bought_adds_it_to_the_owners_recurring_orders_once(client, db, on):
    row = rec(client).json()
    assert client.post(f"{ROOT}/{row['id']}/decision", headers=h("trainer_cr"), json={"status": "bought"}).status_code == 404
    bought = client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_cr"), json={"status": "bought"})
    assert bought.status_code == 200, bought.text
    order_id = bought.json()["recurring_order_id"]
    assert bought.json()["care_change_id"] is None  # the care-instruction proposal waits for Care's entry point
    # Someone the notice did not reach cannot answer it, before or after.
    assert client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner2_cr"), json={"status": "not_needed"}).status_code == 404
    [mine] = client.get(ORDERS, headers=h("owner_cr")).json()
    assert mine["id"] == order_id and mine["item_name"] == "Joint supplement" and mine["kind"] == "supplement"
    assert mine["horse_id"] == "h_comet" and mine["how_often"] == "One scoop daily, about a tub a month"
    assert mine["source_recommendation_id"] == row["id"] and mine["purchase_site"] == "feedstore.example.com"
    again = client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_cr"), json={"status": "bought"})
    assert again.json()["recurring_order_id"] == order_id and db.recurring_orders.count_documents({}) == 1
    assert client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_cr"), json={"status": "not_needed"}).status_code == 409
    assert db.audit_log.count_documents({"action": "consumable_recommendation.bought"}) == 1


def test_a_minor_without_a_verified_guardian_is_never_reached(client, db, on):
    seen = client.get(f"{ROOT}/owners", params={"horse_id": "h_pip"}, headers=h("trainer_cr")).json()
    assert seen["owners"] == [] and seen["owners_not_shown"] == 1  # counted, never named
    adult = client.get(f"{ROOT}/owners", params={"horse_id": "h_comet"}, headers=h("mgr_cr")).json()
    assert adult["owners"] == [{"user_id": "owner_cr", "name": "owner_cr"}] and adult["owners_not_shown"] == 0
    assert client.get(f"{ROOT}/owners", params={"horse_id": "h_comet"}, headers=h("owner2_cr")).status_code == 403
    refused = rec(client, rid="crec-minor-1", horse_id="h_pip", owner_user_id="minor_cr")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "no_eligible_contact"
    assert db.consumable_recommendations.count_documents({}) == 0 and db.messages.count_documents({}) == 0


def test_recurring_orders_are_the_owners_own_and_go_with_them(client, db, on):
    made = order(client)
    assert made.status_code == 200, made.text
    item = made.json()
    assert item["horse_name"] == "Comet" and item["version"] == 1 and item["source_recommendation_id"] is None
    assert order(client).json()["id"] == item["id"]  # a resend adds nothing
    assert order(client, item_name="Different").status_code == 409
    assert order(client, rid="order-000002", horse_id="h_pip").status_code == 422  # not their horse
    assert order(client, rid="order-000003", kind="saddle").status_code == 422
    for who in ("groom_cr", "mgr_cr", "trainer_cr", "owner2_cr"):  # nobody else reads or changes it
        assert client.get(ORDERS, headers=h(who)).json() == [], who
        assert client.patch(f"{ORDERS}/{item['id']}", headers=h(who), json={"version": 1, "how_often": "x"}).status_code == 404
    assert client.patch(f"{ORDERS}/{item['id']}", headers=h("owner_cr"), json={"version": 5, "how_often": "Weekly"}).status_code == 409
    changed = client.patch(f"{ORDERS}/{item['id']}", headers=h("owner_cr"), json={"version": 1, "how_often": "Weekly"})
    assert changed.status_code == 200 and changed.json()["how_often"] == "Weekly" and changed.json()["version"] == 2
    # The owner moves barns: the list is stored by owner, so it is still theirs and the old barn reads nothing.
    db.barns.insert_one({"id": "barn_cr_elsewhere", "name": "Next Barn", "status": "active"})
    db.users.update_one({"id": "owner_cr"}, {"$set": {"barn_id": "barn_cr_elsewhere"}})
    moved = {"Authorization": f"Bearer {create_token('owner_cr', 'horse_owner', 'barn_cr_elsewhere')}",
             "Content-Type": "application/json"}
    assert [o["id"] for o in client.get(ORDERS, headers=moved).json()] == [item["id"]]  # signed in at the new barn
    assert client.get(ORDERS, headers=h("mgr_cr")).json() == []
    gone = client.post(f"{ORDERS}/{item['id']}/archive", headers=moved, json={"version": 2})
    assert gone.status_code == 200 and client.get(ORDERS, headers=h("owner_cr")).json() == []


def test_a_bought_answer_is_kept_when_adding_the_order_fails_and_the_next_look_adds_it(client, db, on, monkeypatch):
    from core import consumable_recommendations as cr
    row = rec(client).json()
    real = cr._create_order

    async def boom(*a, **k):
        raise RuntimeError("database hiccup")
    monkeypatch.setattr(cr, "_create_order", boom)
    answered = client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_cr"), json={"status": "bought"})
    assert answered.status_code == 200 and answered.json()["status"] == "bought" and answered.json()["recurring_order_id"] is None
    monkeypatch.setattr(cr, "_create_order", real)
    listed = client.get(ROOT, headers=h("owner_cr")).json()[0]
    assert listed["recurring_order_id"] and db.recurring_orders.count_documents({}) == 1


def test_a_removed_custodian_cannot_recommend_for_the_horse(client, db, on):
    db.horses.update_one({"id": "h_comet"}, {"$set": {"removed_custodian_user_ids": ["mgr_cr"]}})
    assert rec(client, user="mgr_cr", rid="crec-removed-1").status_code == 404
