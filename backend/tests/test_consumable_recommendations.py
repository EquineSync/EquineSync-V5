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
                                                    "instructions": "One scoop in the evening feed; stop if loose stools.",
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
    assert bought.json()["care"] is None  # Care's switch is off here: nothing is written to the care plan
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


# ---- care instructions travel with the recommendation (founder B7-4, final, 28 Oct; Care's #738) ----

@pytest.fixture
def care_on(monkeypatch):
    from core import care_item_instructions as cip
    monkeypatch.setenv(cip.ENV, "1")


def care_row(db, rec_id):
    return db.care_item_instructions.find_one({"source.recommendation_id": rec_id})


def delivered(client, rec_id, user="owner_cr"):
    return client.post(f"{ROOT}/{rec_id}/delivered", headers=h(user))


def test_instructions_are_required_and_go_with_the_notice(client, db, on):
    assert rec(client, rid="crec-noinst-1", instructions=" ").status_code == 422
    row = rec(client).json()
    assert row["instructions"] == "One scoop in the evening feed; stop if loose stools."
    message = db.messages.find_one({"id": row["notice"]["message_id"]})
    assert "Care instructions: One scoop in the evening feed; stop if loose stools." in message["body"]
    assert row["care"] is None and db.care_item_instructions.count_documents({}) == 0  # Care off: nothing written there


def test_a_supplement_is_drafted_then_pending_then_in_effect_on_delivery(client, db, on, care_on):
    row = rec(client).json()
    assert row["care"]["state"] == "drafted" and care_row(db, row["id"])["instructions"].startswith("One scoop")
    assert delivered(client, row["id"]).status_code == 409  # not bought yet
    bought = client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_cr"), json={"status": "bought"}).json()
    assert bought["care"]["state"] == "pending_delivery" and bought["recurring_order_id"]
    done = delivered(client, row["id"])
    assert done.status_code == 200, done.text
    assert done.json()["care"]["state"] == "active" and done.json()["delivered_by"]["id"] == "owner_cr"
    assert care_row(db, row["id"])["state"] == "active"
    again = delivered(client, row["id"])
    assert again.json()["changed"] is False and db.audit_log.count_documents({"action": "consumable_recommendation.delivered"}) == 1
    assert delivered(client, row["id"], user="owner2_cr").status_code == 404  # not theirs


def test_a_medication_takes_effect_only_when_a_barn_lead_confirms(client, db, on, care_on):
    row = rec(client, rid="crec-med-0001", kind="medication", item_name="Ulcer paste").json()
    client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_cr"), json={"status": "bought"})
    reported = delivered(client, row["id"]).json()
    assert reported["care"]["state"] == "pending_delivery"
    assert reported["care"]["held_reason"] == "medication_awaits_lead_confirmation"  # nothing on the owner's word alone
    confirmed = delivered(client, row["id"], user="mgr_cr")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["care"]["state"] == "active" and confirmed.json()["lead_confirmed_by"]["id"] == "mgr_cr"
    assert db.audit_log.count_documents({"action": "care.item_instruction.medication_confirmed"}) == 1
    assert db.audit_log.count_documents({"action": "consumable_recommendation.medication_confirmed"}) == 1
    assert delivered(client, row["id"], user="mgr_cr").json()["changed"] is False


def test_not_needed_withdraws_the_drafted_instruction(client, db, on, care_on):
    row = rec(client).json()
    answered = client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_cr"), json={"status": "not_needed"}).json()
    assert answered["care"]["state"] == "withdrawn" and care_row(db, row["id"])["state"] == "withdrawn"


def test_events_missed_while_care_was_off_are_replayed_in_order(client, db, on, monkeypatch):
    row = rec(client).json()
    client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_cr"), json={"status": "bought"})
    assert db.care_item_instructions.count_documents({}) == 0
    from core import care_item_instructions as cip
    monkeypatch.setenv(cip.ENV, "1")
    [listed] = client.get(ROOT, headers=h("owner_cr")).json()
    assert listed["care"]["state"] == "pending_delivery"  # recommended, then purchased
    history = [e["event"] for e in care_row(db, row["id"])["history"]]
    assert history == ["recommended", "purchased"]
    assert care_row(db, row["id"])["recommended_by"]["user_id"] == "trainer_cr"  # replayed as the sender, not the reader


def test_a_care_failure_never_blocks_the_purchase(client, db, on, care_on, monkeypatch):
    from core import care_item_instructions as cip
    row = rec(client).json()
    real = cip.mark_purchased

    async def boom(*a, **k):
        raise RuntimeError("care is down")
    monkeypatch.setattr(cip, "mark_purchased", boom)
    bought = client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_cr"), json={"status": "bought"})
    assert bought.status_code == 200 and bought.json()["status"] == "bought" and bought.json()["recurring_order_id"]
    assert bought.json()["care"]["state"] == "drafted"
    monkeypatch.setattr(cip, "mark_purchased", real)
    [listed] = client.get(ROOT, headers=h("owner_cr")).json()
    assert listed["care"]["state"] == "pending_delivery"


def test_staff_see_a_horses_recommendations_and_confirm_delivery(client, db, on, care_on):
    row = rec(client).json()
    client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_cr"), json={"status": "bought"})
    listed = client.get(ROOT, params={"horse_id": "h_comet"}, headers=h("mgr_cr"))
    assert listed.status_code == 200 and [r["id"] for r in listed.json()] == [row["id"]]
    assert client.get(ROOT, params={"horse_id": "h_comet"}, headers=h("owner2_cr")).status_code == 403
    done = delivered(client, row["id"], user="mgr_cr")
    assert done.status_code == 200 and done.json()["care"]["state"] == "active" and done.json()["delivered_by"]["id"] == "mgr_cr"


def test_a_replay_acts_in_the_records_barn_and_the_role_at_the_time(client, db, on, monkeypatch):
    row = rec(client).json()
    client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_cr"), json={"status": "bought"})
    # The trainer's own account now says another home barn and role (a second-barn member, or a later change).
    db.users.update_one({"id": "trainer_cr"}, {"$set": {"barn_id": "barn_cr_home", "role": "horse_owner"}})
    from core import care_item_instructions as cip
    monkeypatch.setenv(cip.ENV, "1")
    [listed] = client.get(ROOT, headers=h("owner_cr")).json()
    assert listed["care"]["state"] == "pending_delivery"  # recommended as the trainer in this barn, then purchased
    assert care_row(db, row["id"])["recommended_by"]["role"] == "trainer"


def test_a_medication_report_replayed_after_a_promotion_still_waits_for_a_lead(client, db, on, monkeypatch):
    db.tasks.insert_one({"id": "task_med", "barn_id": BARN, "status": "due", "linked_horse_ids": ["h_comet"],
                         "assignee_user_id": "groom_cr", "title": "Evening meds"})
    row = rec(client, rid="crec-med-0002", kind="medication", item_name="Ulcer paste").json()
    client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_cr"), json={"status": "bought"})
    assert delivered(client, row["id"], user="groom_cr").status_code == 200  # Care off: the fact is recorded
    db.users.update_one({"id": "groom_cr"}, {"$set": {"role": "barn_manager"}})  # promoted later
    from core import care_item_instructions as cip
    monkeypatch.setenv(cip.ENV, "1")
    [listed] = client.get(ROOT, headers=h("owner_cr")).json()
    assert listed["care"]["state"] == "pending_delivery"
    assert listed["care"]["held_reason"] == "medication_awaits_lead_confirmation"  # replayed as the groom it was


def test_a_lead_who_reported_the_delivery_does_not_confirm_it_twice(client, db, on, care_on):
    row = rec(client, rid="crec-med-0003", kind="medication", item_name="Ulcer paste").json()
    client.post(f"{ROOT}/{row['id']}/decision", headers=h("owner_cr"), json={"status": "bought"})
    first = delivered(client, row["id"], user="mgr_cr").json()
    assert first["care"]["state"] == "active" and first["changed"] is True
    again = delivered(client, row["id"], user="mgr_cr").json()
    assert again["changed"] is False and again["lead_confirmed_by"] is None
    assert db.audit_log.count_documents({"action": "consumable_recommendation.medication_confirmed"}) == 0
    audits = list(db.audit_log.find({"action": "care.item_instruction.medication_confirmed"}))
    assert len(audits) == 1 and audits[0].get("barn_id") == BARN


def test_an_owner_who_is_staff_elsewhere_never_replays_as_a_lead_here(client, db, on, monkeypatch):
    # Dana trains in another barn (her home) and owns a horse here; she reports a medication's delivery
    # while signed in to her own barn, with Care off. The replay must not treat her as a lead in this barn.
    db.barns.insert_one({"id": "barn_cr_a", "name": "Dana's barn", "status": "active"})
    db.users.insert_one({"id": "dana_cr", "email": "dana_cr@example.test", "full_name": "Dana", "role": "trainer",
                         "barn_id": "barn_cr_a", "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    db.horses.insert_one({"id": "h_dana", "barn_id": BARN, "name": "Bree", "owner_user_id": "dana_cr"})
    rec_id = "crec_" + "d" * 32
    db.consumable_recommendations.insert_one({
        "id": rec_id, "barn_id": BARN, "horse_id": "h_dana", "horse_name": "Bree", "owner_user_id": "dana_cr",
        "owner_name": "Dana", "from_user_id": "mgr_cr", "from_name": "mgr_cr", "from_role": "barn_manager",
        "item_name": "Ulcer paste", "kind": "medication", "how_often": "Daily", "instructions": "One tube daily.",
        "note": None, "purchase_url": None, "purchase_site": None, "status": "bought", "recurring_order_id": None,
        "decided_by": {"id": "dana_cr", "name": "Dana", "role": None},
        "notice": {"outcome": "sent", "message_id": "m_dana", "recipient_rule": "direct"},
        "audience_user_ids": ["dana_cr"], "delivered_at": None, "delivered_by": None, "lead_confirmed_by": None,
        "care": None, "care_events": {}, "version": 2, "created_at": "2026-10-29T10:00:00+00:00",
        "updated_at": "2026-10-29T10:00:00+00:00", "create_request_id": "seed-dana", "create_fingerprint": "x"})
    dana = {"Authorization": f"Bearer {create_token('dana_cr', 'trainer', 'barn_cr_a')}", "Content-Type": "application/json"}
    reported = client.post(f"{ROOT}/{rec_id}/delivered", headers=dana)
    assert reported.status_code == 200, reported.text
    assert reported.json()["delivered_by"]["role"] is None  # her role there is not a role here
    assert "barn_cr_a" not in reported.text  # nor is which other barn she was in
    from core import care_item_instructions as cip
    monkeypatch.setenv(cip.ENV, "1")
    [listed] = client.get(ROOT, headers=dana).json()
    assert listed["care"]["state"] == "pending_delivery"
    assert listed["care"]["held_reason"] == "medication_awaits_lead_confirmation"  # still waits for a lead here
