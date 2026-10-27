"""FF-25-R004/R005 (FACILITY_FEATURES=tack_loans), QR-085 / TE-R05..R07:
lending needs the item owner's or a named custodian's permission, one active
loan per item, and a return recorded as its own fact. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_loan"
ROOT = "/api/tack-loans"
USERS = {"mgr_l": "barn_manager", "groom_l": "groom", "owner_l": "horse_owner", "rider_l": "rider",
         "trainer_l": "trainer"}


def h(user, barn=BARN):
    return {"Authorization": f"Bearer {create_token(user, USERS.get(user, 'rider'), barn)}", "Content-Type": "application/json"}


def iso(**delta):
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat()


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Loan Barn", "status": "active"})
    for uid, role in {**USERS, "far_l": "rider"}.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                             "barn_id": "barn_far" if uid == "far_l" else BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.equipment_items.insert_one({"id": "eq_bridle", "barn_id": BARN, "data": {"name": "Spare bridle", "condition": "good"}})
    db.equipment_items.insert_one({"id": "eq_saddle", "barn_id": BARN, "data": {"name": "Owner's saddle", "condition": "good"}})
    db.equipment_items.insert_one({"id": "eq_broken", "barn_id": BARN, "data": {"name": "Cracked tree", "condition": "repair"}})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "tack_loans")


def profile(client, item, user="mgr_l", version=0, **body):
    return client.put(f"{ROOT}/items/{item}", headers=h(user), json={"version": version, **body})


def lend(client, user="mgr_l", rid="loan-0001", item="eq_bridle", holder="rider_l", **body):
    return client.post(ROOT, headers=h(user), json={"request_id": rid, "item_id": item, "holder_user_id": holder, **body})


def give_back(client, loan_id, user="mgr_l", rid="ret-0001", **body):
    return client.post(f"{ROOT}/{loan_id}/return", headers=h(user),
                       json={"request_id": rid, "returned_at": iso(), "condition": "as_lent", **body})


def test_switch_off_hides_loans(client, db):
    off = {"enabled": False, "return_conditions": [], "unavailable": {}}
    assert client.get(f"{ROOT}/capabilities", headers=h("mgr_l")).json() == off
    assert lend(client).status_code == 404
    assert profile(client, "eq_bridle", loanable=True).status_code == 404


def test_a_role_alone_does_not_lend(client, db, on):
    # Not marked lendable: even management cannot lend it.
    assert lend(client).status_code == 403
    assert profile(client, "eq_bridle", user="groom_l", loanable=True).status_code == 403
    made = profile(client, "eq_bridle", loanable=True, custodian_user_ids=["groom_l"])
    assert made.status_code == 200, made.text
    assert made.json()["version"] == 1 and made.json()["custodians"] == [{"id": "groom_l", "name": "groom_l"}]
    # A trainer is neither the owner side nor a custodian.
    assert lend(client, user="trainer_l").status_code == 403
    # A named custodian may lend; stale settings are refused.
    assert profile(client, "eq_bridle", version=0, loanable=False).status_code == 409
    loan = lend(client, user="groom_l", use_location="Indoor arena", context="Lesson",
                expected_return_at=iso(hours=2))
    assert loan.status_code == 200, loan.text
    assert loan.json()["holder"] == {"id": "rider_l", "name": "rider_l"} and loan.json()["state"] == "out"


def test_client_owned_items_need_the_owner(client, db, on):
    rec = profile(client, "eq_saddle", ownership="client", owner_user_id="owner_l", loanable=True,
                  custodian_user_ids=["groom_l"])
    assert rec.status_code == 200, rec.text
    # Recording a client owner starts the item not lendable, with no custodians: the owner decides.
    assert rec.json()["loanable"] is False and rec.json()["custodians"] == []
    assert profile(client, "eq_saddle", version=1, loanable=True).status_code == 403  # management cannot
    assert lend(client, item="eq_saddle").status_code == 403
    mine = client.get(f"{ROOT}/items", headers=h("owner_l")).json()
    assert [i["item_id"] for i in mine] == ["eq_saddle"] and mine[0]["may_edit"] is True
    ok = profile(client, "eq_saddle", user="owner_l", version=1, loanable=True)
    assert ok.status_code == 200, ok.text
    assert lend(client, item="eq_saddle").status_code == 403  # still not management's to lend
    assert lend(client, user="owner_l", item="eq_saddle", rid="loan-own1").status_code == 200
    # The owner cannot hand ownership to someone else, and nobody changes owners mid-loan.
    assert profile(client, "eq_saddle", user="owner_l", version=2, owner_user_id="rider_l").status_code == 403
    assert profile(client, "eq_saddle", user="owner_l", version=2, ownership="barn").status_code == 409


def test_one_item_one_active_loan_and_restrictions(client, db, on):
    profile(client, "eq_bridle", loanable=True)
    profile(client, "eq_broken", loanable=True)
    first = lend(client)
    assert first.status_code == 200
    assert lend(client, rid="loan-0001").json()["id"] == first.json()["id"]  # same request replays
    assert lend(client, rid="loan-0001", holder="groom_l").status_code == 409  # reused id, different loan
    again = lend(client, rid="loan-0002", holder="groom_l")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "on_loan"
    assert lend(client, rid="loan-0003", item="eq_broken").json()["detail"]["code"] == "not_lendable_condition"
    assert lend(client, rid="loan-0004", holder="far_l").status_code == 422  # not a member here
    assert lend(client, rid="loan-0005", holder="mgr_l").status_code == 422  # not to yourself
    db.equipment_items.insert_one({"id": "eq_girth", "barn_id": BARN, "data": {"name": "Girth", "condition": "good"}})
    profile(client, "eq_girth", loanable=True)
    db.maintenance_issues.insert_one({"id": "mi_1", "barn_id": BARN, "target": {"kind": "equipment_item", "id": "eq_girth"},
                                      "service": {"restricted": True}})
    assert lend(client, rid="loan-0006", item="eq_girth").json()["detail"]["code"] == "out_of_service"
    # An item out on loan is not archived.
    assert client.delete("/api/feature-modules/equipment/records/eq_bridle", headers=h("mgr_l")).status_code == 409


def test_a_return_is_its_own_fact(client, db, on):
    profile(client, "eq_bridle", loanable=True, custodian_user_ids=["groom_l"])
    loan = lend(client, user="groom_l", expected_return_at=iso(hours=1)).json()
    # The holder cannot record their own return; another barn's member sees nothing.
    assert give_back(client, loan["id"], user="rider_l").status_code == 404
    assert give_back(client, loan["id"], user="trainer_l").status_code == 404
    assert give_back(client, loan["id"], returned_at=iso(hours=1)).status_code == 422  # not in the future
    when = iso()
    done = give_back(client, loan["id"], returned_at=when, condition="damaged", notes="Cheek piece torn")
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["state"] == "returned" and body["review_needed"] is True
    assert body["expected_return_at"] == loan["expected_return_at"]  # the expectation is kept apart
    assert body["return"]["condition"] == "damaged" and body["return"]["recorded_by"]["id"] == "mgr_l"
    # The item's own condition is untouched; replay returns the same, a second return is refused.
    assert db.equipment_items.find_one({"id": "eq_bridle"})["data"]["condition"] == "good"
    replay = give_back(client, loan["id"], returned_at=when, condition="damaged", notes="Cheek piece torn")
    assert replay.status_code == 200 and replay.json()["state"] == "returned"
    assert give_back(client, loan["id"], rid="ret-0002").json()["detail"]["code"] == "already_returned"
    # Now it can go out again.
    assert lend(client, rid="loan-0009").status_code == 200


def test_who_sees_which_loans(client, db, on):
    profile(client, "eq_bridle", loanable=True, custodian_user_ids=["groom_l"])
    lend(client)
    assert len(client.get(ROOT, headers=h("mgr_l")).json()) == 1
    held = client.get(ROOT, headers=h("rider_l")).json()  # the holder sees it but does not receive it back
    assert len(held) == 1 and held[0]["may_record_return"] is False
    assert client.get(ROOT, headers=h("groom_l")).json()[0]["may_record_return"] is True
    assert len(client.get(ROOT, headers=h("groom_l")).json()) == 1  # a custodian
    assert client.get(ROOT, headers=h("trainer_l")).json() == []
    assert client.get(f"{ROOT}/members", headers=h("trainer_l")).json() == []
    assert {m["id"] for m in client.get(f"{ROOT}/members", headers=h("groom_l")).json()} == set(USERS)
    assert client.get(f"{ROOT}/items", headers=h("trainer_l")).json() == []
