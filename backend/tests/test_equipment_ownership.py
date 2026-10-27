"""Founder B7 (FACILITY_FEATURES=equipment_owner): one equipment record per item,
owned by whoever owns the item; loans and setups link to it. Until the founder
decides how a client gives permission, recording a client owner is refused.
Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_own"
ROOT = "/api/equipment-ownership"
LOANS = "/api/tack-loans"
USERS = {"mgr_o": "barn_manager", "groom_o": "groom", "owner_o": "horse_owner", "rider_o": "rider"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Owner Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.equipment_items.insert_one({"id": "eq_bridle", "barn_id": BARN, "data": {"name": "Spare bridle", "condition": "good"}})
    db.equipment_items.insert_one({"id": "eq_saddle", "barn_id": BARN, "data": {"name": "Owner's saddle", "condition": "good"}})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "owner_user_id": "owner_o"})
    return db


def features(monkeypatch, value):
    monkeypatch.setenv("FACILITY_FEATURES", value)


def owner(client, item, user="mgr_o", **body):
    return client.put(f"{ROOT}/items/{item}", headers=h(user), json=body)


def settings(client, item, user="mgr_o", version=0, **body):
    return client.put(f"{LOANS}/items/{item}", headers=h(user), json={"version": version, **body})


def test_switch_off_hides_ownership(client, db, monkeypatch):
    features(monkeypatch, "tack_loans")
    caps = client.get(f"{ROOT}/capabilities", headers=h("mgr_o")).json()
    assert caps == {"enabled": False, "may_set": False, "kinds": [], "unavailable": {}}
    assert client.get(f"{ROOT}/items/eq_bridle", headers=h("mgr_o")).status_code == 404
    assert owner(client, "eq_bridle", kind="barn", version=0).status_code == 404
    # Loans behave as before: the client owner is kept in the loan settings.
    rec = settings(client, "eq_saddle", ownership="client", owner_user_id="owner_o")
    assert rec.status_code == 200 and rec.json()["ownership"] == "client"


def test_the_owner_is_on_the_record_and_a_client_owner_waits_for_the_founder(client, db, monkeypatch):
    features(monkeypatch, "equipment_owner")
    caps = client.get(f"{ROOT}/capabilities", headers=h("mgr_o")).json()
    assert caps["enabled"] is True and caps["kinds"] == ["barn"] and "client_ownership" in caps["unavailable"]
    view = client.get(f"{ROOT}/items/eq_saddle", headers=h("groom_o")).json()
    assert view["kind"] == "barn" and view["owner"] is None and view["version"] == 0 and view["label"] == "Barn property"
    refused = owner(client, "eq_saddle", kind="client", version=0, owner_user_id="owner_o")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "client_ownership_undecided"
    assert owner(client, "eq_saddle", user="groom_o", kind="barn", version=0).status_code == 403
    assert owner(client, "eq_saddle", kind="nobody", version=0).status_code == 422
    made = owner(client, "eq_saddle", kind="barn", version=0)
    assert made.status_code == 200, made.text
    assert made.json()["version"] == 1 and made.json()["history"][-1]["kind"] == "barn"
    assert owner(client, "eq_saddle", kind="barn", version=0).json()["detail"]["code"] == "ownership_changed"
    assert owner(client, "eq_saddle", kind="barn", version=1).json()["version"] == 1  # nothing new to record
    assert client.get(f"{ROOT}/unresolved", headers=h("mgr_o")).json() == []
    assert db.equipment_items.find_one({"id": "eq_saddle"})["ownership"]["kind"] == "barn"


def test_an_equipment_edit_cannot_write_the_owner(client, db, monkeypatch):
    features(monkeypatch, "equipment_owner")
    edit = client.patch("/api/feature-modules/equipment/records/eq_bridle", headers=h("mgr_o"),
                        json={"data": {"name": "Spare bridle", "ownership": {"kind": "client", "owner": {"id": "owner_o"}}}})
    assert edit.status_code == 200, edit.text
    row = db.equipment_items.find_one({"id": "eq_bridle"})
    assert "ownership" not in row  # only the fenced route writes the top-level owner
    assert client.get(f"{ROOT}/items/eq_bridle", headers=h("mgr_o")).json()["kind"] == "barn"


def test_loan_settings_take_the_owner_from_the_record(client, db, monkeypatch):
    features(monkeypatch, "tack_loans,equipment_owner")
    moved = settings(client, "eq_saddle", ownership="client", owner_user_id="owner_o")
    assert moved.status_code == 409 and moved.json()["detail"]["code"] == "ownership_on_record"
    ok = settings(client, "eq_bridle", loanable=True, custodian_user_ids=["groom_o"])
    assert ok.status_code == 200, ok.text
    assert ok.json()["ownership"] == "barn" and ok.json()["owner"] is None
    loan = client.post(LOANS, headers=h("groom_o"), json={"request_id": "loan-own-1", "item_id": "eq_bridle",
                                                           "holder_user_id": "rider_o"})
    assert loan.status_code == 200, loan.text
    # Rename the record: the loan list shows its current name and owner; the loan keeps what it recorded.
    db.equipment_items.update_one({"id": "eq_bridle"}, {"$set": {"data.name": "Rolled leather bridle"}})
    listed = [l for l in client.get(LOANS, headers=h("mgr_o")).json() if l["item_id"] == "eq_bridle"][0]
    assert listed["item_name"] == "Rolled leather bridle"
    assert listed["item"] == {"name": "Rolled leather bridle", "owner_kind": "barn", "owner_label": "Barn property",
                              "archived": False}
    assert db.tack_loans.find_one({"item_id": "eq_bridle"})["item_name"] == "Spare bridle"


def test_a_client_claim_only_in_loan_settings_fails_closed(client, db, monkeypatch):
    # Recorded while only tack_loans was on, lent by the client's custodian, then equipment_owner is switched on.
    features(monkeypatch, "tack_loans")
    assert settings(client, "eq_saddle", ownership="client", owner_user_id="owner_o").status_code == 200
    assert settings(client, "eq_saddle", user="owner_o", version=1, loanable=True, custodian_user_ids=["groom_o"]).status_code == 200
    loan = client.post(LOANS, headers=h("groom_o"), json={"request_id": "loan-own-2", "item_id": "eq_saddle",
                                                           "holder_user_id": "rider_o"}).json()
    features(monkeypatch, "tack_loans,equipment_owner")
    row = [i for i in client.get(f"{LOANS}/items", headers=h("mgr_o")).json() if i["item_id"] == "eq_saddle"][0]
    # Still shown as the client's; the barn has no say and nobody lends it.
    assert row["ownership"] == "client" and row["owner"]["id"] == "owner_o" and row["ownership_unresolved"] is True
    assert row["may_lend"] is False and row["may_edit"] is False
    assert row["lend_blocked"] == "its owner is not recorded on the item"
    taken = settings(client, "eq_saddle", version=3, loanable=True)
    assert taken.status_code == 409 and taken.json()["detail"]["code"] == "ownership_unresolved"
    # The record cannot be set to barn property over the claim; the claim is listed.
    barn = owner(client, "eq_saddle", kind="barn", version=0)
    assert barn.status_code == 409 and barn.json()["detail"]["code"] == "ownership_unresolved"
    assert "ownership" not in db.equipment_items.find_one({"id": "eq_saddle"})
    assert client.get(f"{ROOT}/unresolved", headers=h("groom_o")).json() == [{"item_id": "eq_saddle", "claimed_owner_name": "owner_o"}]
    # The loan still comes back: not to management, but to a custodian, and the client is told.
    back = lambda user, rid: client.post(f"{LOANS}/{loan['id']}/return", headers=h(user), json={
        "request_id": rid, "returned_at": loan["checked_out_at"], "condition": "as_lent"})
    assert back("mgr_o", "ret-own-1").status_code == 404
    seen = {l["id"]: l for l in client.get(LOANS, headers=h("owner_o")).json()}[loan["id"]]
    assert seen["may_record_return"] is True  # the claimed client may take it back too
    done = back("groom_o", "ret-own-2")
    assert done.status_code == 200, done.text
    assert db.notifications.find_one({"user_id": "owner_o", "event_type": "tack_loan.returned"})
    # The client the settings name may correct the return; management may not.
    fix = lambda user, rid: client.post(f"{LOANS}/{loan['id']}/corrections", headers=h(user), json={
        "request_id": rid, "version": done.json()["version"], "condition": "damaged", "reason": "Flap scuffed"})
    assert fix("mgr_o", "fix-own-1").status_code == 404  # no say over it: not shown
    listed = {l["id"]: l for l in client.get(LOANS, headers=h("owner_o")).json()}[loan["id"]]
    assert listed["may_correct"] is True and listed["may_review"] is False
    fixed = fix("owner_o", "fix-own-2")
    assert fixed.status_code == 200 and fixed.json()["review_needed"] is True
    # Correcting back to "as lent" does not clear the review: that stays the owner side's decision.
    undo = client.post(f"{LOANS}/{loan['id']}/corrections", headers=h("owner_o"), json={
        "request_id": "fix-own-3", "version": fixed.json()["version"], "condition": "as_lent", "reason": "Scuff was old"})
    assert undo.status_code == 200 and undo.json()["review_needed"] is True
    # Nobody lends it, the claimed client included.
    assert client.post(LOANS, headers=h("owner_o"), json={"request_id": "loan-own-4", "item_id": "eq_saddle",
                                                           "holder_user_id": "rider_o"}).status_code == 403
    # The client still sees it.
    mine = client.get(f"{LOANS}/items", headers=h("owner_o")).json()
    assert [i["item_id"] for i in mine] == ["eq_saddle"] and mine[0]["ownership_unresolved"] is True


def test_setups_show_the_linked_records_current_name_and_owner(client, db, monkeypatch):
    features(monkeypatch, "tack_setups,equipment_owner")
    made = client.post("/api/tack-setups", headers=h("owner_o"), json={
        "request_id": "setup-own-1", "horse_id": "h_comet", "name": "Hacking", "activity": "hacking",
        "items": [{"label": "My saddle", "equipment_item_id": "eq_saddle"}, {"label": "Half pad"}]})
    assert made.status_code == 200, made.text
    db.equipment_items.update_one({"id": "eq_saddle"}, {"$set": {"data.name": "Close-contact saddle"}})
    listed = client.get("/api/tack-setups", params={"horse_id": "h_comet"}, headers=h("owner_o")).json()[0]
    linked, plain = listed["items"]
    assert linked["label"] == "My saddle" and linked["equipment"]["name"] == "Close-contact saddle"
    assert linked["equipment"]["owner_label"] == "Barn property"
    assert "equipment" not in plain
