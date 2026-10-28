"""Founder B7 phase 2 (FACILITY_FEATURES=tack_recommendations,owner_tack): a horse's
trainer sees its owners' tack and recommends tack with an outside purchase link; the
notice goes through Communications' minor-safe message path; the owner marks it
bought (it joins their tack list) or not needed. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_tr"
ROOT = "/api/tack-recommendations"
USERS = {"trainer_tr": "trainer", "trainer2_tr": "trainer", "groom_tr": "groom", "mgr_tr": "barn_manager",
         "owner_tr": "horse_owner", "minor_tr": "horse_owner"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Rec Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "minor" if uid == "minor_tr" else "adult"})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "owner_user_id": "owner_tr", "trainer_user_id": "trainer_tr"})
    db.horses.insert_one({"id": "h_pip", "barn_id": BARN, "name": "Pip", "owner_user_id": "minor_tr", "trainer_user_id": "trainer_tr"})
    db.owner_tack_items.insert_one({"id": "otk_saddle", "owner_user_id": "owner_tr", "name": "Jump saddle", "category": "saddle",
                                    "condition": "good", "notes": "Private fit notes", "version": 1})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "owner_tack,tack_recommendations")


def rec(client, user="trainer_tr", rid="rec-000001", **body):
    return client.post(ROOT, headers=h(user), json={"request_id": rid, "horse_id": "h_comet", "owner_user_id": "owner_tr",
                                                    "item_name": "Half pad", "category": "pad", "note": "For the new saddle",
                                                    "purchase_url": "https://www.shop.example.com/pads/42?size=full&utm_source=x&tag=aff-20",
                                                    **body})


def test_switch_off_hides_recommendations(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "owner_tack")
    assert client.get(f"{ROOT}/capabilities", headers=h("trainer_tr")).json()["enabled"] is False
    assert client.get(f"{ROOT}/client-tack", params={"horse_id": "h_comet"}, headers=h("trainer_tr")).status_code == 404
    assert rec(client).status_code == 404


def test_the_horses_trainer_sees_its_owners_tack_but_not_their_notes(client, db, on):
    seen = client.get(f"{ROOT}/client-tack", params={"horse_id": "h_comet"}, headers=h("trainer_tr"))
    assert seen.status_code == 200, seen.text
    [owner] = seen.json()["owners"]
    assert owner["user_id"] == "owner_tr" and [i["name"] for i in owner["items"]] == ["Jump saddle"]
    assert "notes" not in owner["items"][0] and "Private fit notes" not in seen.text
    for who in ("trainer2_tr", "groom_tr", "owner_tr"):  # not this horse's trainer, staff without say, the owner
        assert client.get(f"{ROOT}/client-tack", params={"horse_id": "h_comet"}, headers=h(who)).status_code == 403, who
    assert client.get(f"{ROOT}/client-tack", params={"horse_id": "h_comet"}, headers=h("mgr_tr")).status_code == 200


def test_a_recommendation_reaches_the_owner_through_the_message_path_with_a_clean_link(client, db, on):
    made = rec(client)
    assert made.status_code == 200, made.text
    row = made.json()
    assert row["purchase_url"] == "https://www.shop.example.com/pads/42?size=full"  # tracking and affiliate tags removed
    assert row["purchase_site"] == "shop.example.com" and row["status"] == "open"
    assert row["notice"]["outcome"] == "sent" and row["notice"]["message_id"]
    message = db.messages.find_one({"id": row["notice"]["message_id"]})
    assert message["facility_recommendation_id"] == row["id"] and "owner_tr" in (message.get("participant_user_ids") or [message.get("to_user_id")])
    assert "Outside site (shop.example.com): https://www.shop.example.com/pads/42?size=full" in message["body"]
    assert rec(client).json()["id"] == row["id"] and db.messages.count_documents({"facility_recommendation_id": row["id"]}) == 1
    assert rec(client, item_name="Something else").status_code == 409  # same request id, different recommendation
    assert [r["id"] for r in client.get(ROOT, headers=h("owner_tr")).json()] == [row["id"]]
    assert [r["id"] for r in client.get(ROOT, params={"sent": True}, headers=h("trainer_tr")).json()] == [row["id"]]


@pytest.mark.parametrize("url", ["http://shop.example.com/pad", "https://user:pw@shop.example.com/pad", "javascript:alert(1)",
                                 "https://shop.example.com/a b", "https://localhost/pad", "https://shop.example.com/" + "x" * 500])
def test_only_a_plain_https_shop_link_is_accepted(client, db, on, url):
    assert rec(client, rid="rec-bad-01", purchase_url=url).status_code == 422


def test_bought_adds_the_item_to_the_owners_tack_once(client, db, on):
    row = rec(client).json()
    assert client.post(f"{ROOT}/{row['id']}/decision", headers=h("trainer_tr"), json={"status": "bought"}).status_code == 404
    bought = client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_tr"), json={"status": "bought"})
    assert bought.status_code == 200, bought.text
    item_id = bought.json()["owner_tack_item_id"]
    item = db.owner_tack_items.find_one({"id": item_id})
    assert item["owner_user_id"] == "owner_tr" and item["name"] == "Half pad" and item["category"] == "pad"
    again = client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_tr"), json={"status": "bought"})
    assert again.json()["owner_tack_item_id"] == item_id and db.owner_tack_items.count_documents({"name": "Half pad"}) == 1
    assert client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_tr"), json={"status": "not_needed"}).status_code == 409


def test_a_minor_without_a_verified_guardian_is_never_reached(client, db, on):
    seen = client.get(f"{ROOT}/client-tack", params={"horse_id": "h_pip"}, headers=h("trainer_tr")).json()
    assert seen["owners"] == [] and seen["owners_not_shown"] == 1  # counted, never named
    refused = rec(client, rid="rec-minor-1", horse_id="h_pip", owner_user_id="minor_tr")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "no_eligible_contact"
    assert db.tack_recommendations.count_documents({}) == 0 and db.messages.count_documents({}) == 0
