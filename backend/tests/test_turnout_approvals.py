"""C72 slice b (FACILITY_FEATURES=turnout_plans,trainer_authority). Founder, 3 Nov 2026: a trainer's turnout change
needs the horse owner's approval, or the facility's under the owner's standing care authority; the facility changes
directly only under that authority, and the owner is notified; standing authority is per horse; requests are one horse
at a time. Lead rulings: requests change the horse record's turnout fields (turnout_group, stall, turnout_schedule);
turnout_schedule is day or night; C73's default is one line. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_tap"
ROOT = "/api/trainer-authority"
USERS = {"owner_o": "horse_owner", "mgr_m": "barn_manager", "trainer_t": "trainer", "trainer_u": "trainer",
         "groom_g": "groom", "parent_p": "parent"}
PASTURE = "/api/feature-modules/pasture-schedule"


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Approvals Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(),
                             "role": role, "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_one({"id": "h_ace", "barn_id": BARN, "name": "Ace", "owner_id": "owner_o", "turnout_group": "geldings"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")


def edit(client, user, **fields):
    return client.patch("/api/horses/h_ace", headers=h(user), json=fields)


def ask(client, user="trainer_t", field="turnout_schedule", value="night", **extra):
    return client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=h(user), json={"field": field, "value": value, **extra})


def decide(client, req, user="owner_o", decision="approve", **extra):
    return client.post(f"{ROOT}/turnout-requests/{req['id']}/decide", headers=h(user),
                       json={"decision": decision, "version": req["version"], **extra})


def notices(db, user, kind):
    return db.notifications.count_documents({"user_id": user, "event_type": kind})


def grant_trainer(client):
    assert client.post(f"{ROOT}/horses/h_ace/grants", headers=h("owner_o"),
                       json={"trainer_user_id": "trainer_t", "kind": "care_changes"}).status_code == 200


def test_with_only_turnout_plans_on_the_barn_plans_as_before(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    assert client.get(f"{ROOT}/horses/h_ace/facility-care", headers=h("owner_o")).status_code == 404
    assert edit(client, "mgr_m", turnout_group="mares").json()["turnout_group"] == "mares"
    assert db.notifications.count_documents({"category": "turnout"}) == 0


def test_with_the_switches_off_nothing_new_runs(client, db):
    assert client.get(f"{ROOT}/horses/h_ace/facility-care", headers=h("owner_o")).status_code == 404
    assert ask(client).status_code == 404
    assert edit(client, "mgr_m", turnout_schedule="day").json()["turnout_schedule"] == "day"


def test_turnout_schedule_is_day_or_night(client, db, on):
    assert edit(client, "mgr_m", turnout_schedule="noon").status_code == 422
    assert edit(client, "mgr_m", turnout_schedule="night").json()["turnout_schedule"] == "night"
    made = client.post("/api/horses", headers=h("mgr_m"), json={"name": "Pip", "turnout_schedule": "dusk"})
    assert made.status_code == 422


def test_the_facility_changes_directly_under_standing_authority_and_the_owner_hears(client, db, on):
    out = edit(client, "mgr_m", turnout_group="mares")
    assert out.status_code == 200 and out.json()["turnout_group"] == "mares"          # C73 default: granted
    assert notices(db, "owner_o", "turnout.changed_by_facility") == 1
    view = client.get(f"{ROOT}/horses/h_ace/facility-care", headers=h("owner_o")).json()
    assert (view["granted"], view["by_default"]) == (True, True)


@pytest.mark.parametrize("field,value", [("turnout_schedule", "night"), ("turnout_group", "mares"), ("stall", "B4")])
def test_trainers_and_owners_never_change_turnout_directly(client, db, on, field, value):
    grant_trainer(client)
    for user in ("trainer_t", "owner_o"):
        refused = edit(client, user, **{field: value})
        assert refused.status_code == 403 and refused.json()["detail"]["code"] == "turnout_request_required"
    db.horses.update_one({"id": "h_ace"}, {"$set": {"owner_id": "trainer_t"}})          # a trainer who owns the horse
    assert edit(client, "trainer_t", **{field: value}).json()["detail"]["code"] == "turnout_request_required"


def test_an_owner_asks_the_barn_about_turnout_times_but_not_location(client, db, on):
    """Founder ~10:03Z: "owner's can send requests for changes in turnout times, but cannot change turnout location"."""
    for field, value in (("turnout_group", "mares"), ("stall", "B4")):
        refused = ask(client, user="owner_o", field=field, value=value)
        assert refused.status_code == 403 and refused.json()["detail"]["code"] == "turnout_location_is_the_barns"
    req = ask(client, user="owner_o").json()
    assert req["owner_side_request"] is True and notices(db, "mgr_m", "turnout.request") == 1
    assert decide(client, req, user="owner_o").status_code == 403                       # not their own request
    client.put(f"{ROOT}/horses/h_ace/facility-care", headers=h("owner_o"), json={"granted": False, "version": 0})
    assert decide(client, req, user="mgr_m").json()["state"] == "approved"              # the barn's call regardless
    assert db.horses.find_one({"id": "h_ace"})["turnout_schedule"] == "night"
    assert notices(db, "owner_o", "turnout.request_approved") == 1
    assert notices(db, "owner_o", "turnout.changed_by_facility") == 0


def test_a_trainer_who_owns_the_horse_asks_the_barn(client, db, on):
    db.horses.update_one({"id": "h_ace"}, {"$set": {"owner_id": "trainer_t"}})
    req = ask(client, field="turnout_group", value="mares").json()
    assert req["owner_side_request"] is True
    assert decide(client, req, user="trainer_t").status_code == 403
    assert decide(client, req, user="mgr_m").json()["state"] == "approved"


def test_a_trainers_request_is_approved_by_the_owner_and_applied(client, db, on):
    grant_trainer(client)
    req = ask(client).json()
    assert (req["state"], req["base"], req["value"]) == ("pending", None, "night")
    assert notices(db, "owner_o", "turnout.request") == 1
    out = decide(client, req).json()
    assert out["state"] == "approved" and db.horses.find_one({"id": "h_ace"})["turnout_schedule"] == "night"
    assert notices(db, "trainer_t", "turnout.request_approved") == 1
    assert decide(client, req).json()["detail"]["code"] == "request_decided"


def test_the_facility_may_approve_under_authority_and_the_owner_hears(client, db, on):
    grant_trainer(client)
    req = ask(client).json()
    assert decide(client, req, user="mgr_m").json()["state"] == "approved"
    assert notices(db, "owner_o", "turnout.changed_by_facility") == 1


def test_decline_needs_a_reason_and_withdraw_is_the_requesters(client, db, on):
    grant_trainer(client)
    req = ask(client).json()
    assert decide(client, req, decision="decline").status_code == 422
    out = decide(client, req, decision="decline", reason="Night turnout is full this month").json()
    assert out["state"] == "declined" and notices(db, "trainer_t", "turnout.request_declined") == 1
    other = ask(client, value="day").json()
    assert client.post(f"{ROOT}/turnout-requests/{other['id']}/withdraw", headers=h("owner_o"),
                       json={"version": 1}).status_code == 403
    assert client.post(f"{ROOT}/turnout-requests/{other['id']}/withdraw", headers=h("trainer_t"),
                       json={"version": 1}).json()["state"] == "withdrawn"


def test_a_stale_request_or_a_lapsed_requester_is_not_applied(client, db, on):
    grant_trainer(client)
    req = ask(client, field="turnout_group", value="mares").json()
    db.horses.update_one({"id": "h_ace"}, {"$set": {"turnout_group": "show horses"}})   # changed meanwhile
    assert decide(client, req, user="owner_o").status_code == 403                       # location is not the owner's
    assert decide(client, req, user="mgr_m").json()["detail"]["code"] == "turnout_changed"
    req = client.get(f"{ROOT}/horses/h_ace/turnout-requests", headers=h("owner_o")).json()["requests"][0]
    assert (req["state"], req["decided_by_user_id"]) == ("pending", None)                # still open to decide
    assert db.horses.find_one({"id": "h_ace"})["turnout_group"] == "show horses"
    db.horses.update_one({"id": "h_ace"}, {"$set": {"turnout_group": "geldings"}})
    grants = client.get(f"{ROOT}/horses/h_ace/grants", headers=h("owner_o")).json()["grants"]
    client.post(f"{ROOT}/grants/{grants[0]['id']}/revoke", headers=h("owner_o"))
    assert decide(client, req, user="mgr_m").json()["detail"]["code"] == "request_lapsed"
    assert db.turnout_change_requests.find_one({"id": req["id"]})["state"] == "lapsed"


def test_who_may_ask_and_what_a_request_carries(client, db, on):
    assert ask(client).status_code == 403                                               # a trainer with no grounds
    grant_trainer(client)
    assert ask(client, field="feed_plan").status_code == 422
    assert ask(client, field="turnout_schedule", value="noon").status_code == 422
    assert ask(client, field="turnout_group", value="geldings").status_code == 422      # already so
    assert ask(client, user="groom_g").status_code == 403
    first = ask(client, request_id="req-00000001").json()
    again = ask(client, request_id="req-00000001").json()
    assert again["replayed"] is True and again["id"] == first["id"]
    assert ask(client, value="day", request_id="req-00000001").json()["detail"]["code"] == "request_id_reused"
    mine = client.get(f"{ROOT}/horses/h_ace/turnout-requests", headers=h("trainer_u")).json()["requests"]
    assert mine == []                                                                    # another trainer sees none


def test_a_minors_own_account_cannot_set_the_facilitys_authority(client, db, on, monkeypatch):
    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": "owner_o", "guardian_user_ids": ["parent_p"]}] if "owner_o" in list(user_ids) else []
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    assert client.put(f"{ROOT}/horses/h_ace/facility-care", headers=h("owner_o"),
                      json={"granted": False, "version": 0}).status_code == 403
    edit(client, "mgr_m", turnout_group="mares")
    assert notices(db, "parent_p", "turnout.changed_by_facility") == 1                   # the guardian hears, not the minor
    assert notices(db, "owner_o", "turnout.changed_by_facility") == 0


def test_with_approvals_on_the_care_ledger_is_no_way_around_the_owner(client, db, on):
    grant_trainer(client)
    r = client.patch("/api/horse-ledger/h_ace/care-profile", headers=h("trainer_t"),
                     json={"turnout": {"turnout_group": "Mares"}})
    assert r.status_code == 403 and r.json()["detail"] == "Insufficient role for Care Ledger edit."


def test_a_guardian_acts_for_a_minor_owner_and_the_minor_does_not(client, db, on, monkeypatch):
    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": "owner_o", "guardian_user_ids": ["parent_p"]}] if "owner_o" in list(user_ids) else []
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    from core import care_item_instructions as ci
    real = ci.speaks_for_horse

    async def guardian(db_, user, horse, barn_id):
        return user.get("id") == "parent_p" or await real(db_, user, horse, barn_id)
    monkeypatch.setattr(ci, "speaks_for_horse", guardian)
    grant = client.post(f"{ROOT}/horses/h_ace/grants", headers=h("parent_p"),
                        json={"trainer_user_id": "trainer_t", "kind": "care_changes"})
    assert grant.status_code == 200
    req = ask(client).json()
    assert decide(client, req, user="owner_o").status_code == 403                       # the minor's own account
    set_ = client.put(f"{ROOT}/horses/h_ace/facility-care", headers=h("parent_p"), json={"granted": False, "version": 0})
    assert set_.status_code == 200
    assert decide(client, req, user="parent_p").json()["state"] == "approved"


def test_a_payer_linked_to_a_minors_owner_record_hears_nothing(client, db, on, monkeypatch):
    db.owners.insert_one({"id": "own_rec", "barn_id": BARN, "user_id": "owner_o", "account_user_id": "parent_p"})
    db.horses.update_one({"id": "h_ace"}, {"$set": {"owner_id": "own_rec"}})
    db.users.insert_one({"id": "guard_q", "email": "guard_q@example.test", "full_name": "Guard Q", "role": "parent",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})

    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": "owner_o", "guardian_user_ids": ["guard_q"]}] if "owner_o" in list(user_ids) else []
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    edit(client, "mgr_m", turnout_group="mares")
    assert notices(db, "guard_q", "turnout.changed_by_facility") == 1
    assert notices(db, "parent_p", "turnout.changed_by_facility") == 0


def test_requests_stay_in_their_barn_and_bad_bodies_are_refused(client, db, on):
    db.users.insert_one({"id": "mgr_x", "email": "mgr_x@example.test", "full_name": "Mgr X", "role": "barn_manager",
                         "barn_id": "barn_x", "email_verified": True, "account_status": "active", "role_status": "active"})
    grant_trainer(client)
    req = ask(client, request_id="req-00000009").json()
    other = {"Authorization": f"Bearer {create_token('mgr_x', 'barn_manager', 'barn_x')}"}
    assert client.post(f"{ROOT}/turnout-requests/{req['id']}/decide", headers=other,
                       json={"decision": "approve", "version": 1}).status_code == 404
    assert decide(client, req, decision="decline", reason=["no"]).status_code == 422
    assert ask(client, target=["horse"]).status_code == 422
    assert ask(client, field="turnout_group", value="   ").json()["value"] is None        # blank asks to clear it
    assert decide(client, req).json()["state"] == "approved"
    again = ask(client, request_id="req-00000009").json()                                 # a retry after approval
    assert again["replayed"] is True and again["state"] == "approved"


def test_an_account_link_on_an_adults_owner_record_is_told(client, db, on):
    db.owners.insert_one({"id": "own_adult", "barn_id": BARN, "user_id": "owner_o", "account_user_id": "parent_p"})
    db.horses.update_one({"id": "h_ace"}, {"$set": {"owner_id": "own_adult"}})
    edit(client, "mgr_m", turnout_group="mares")
    assert notices(db, "parent_p", "turnout.changed_by_facility") == 1
    assert notices(db, "owner_o", "turnout.changed_by_facility") == 1


def _two_owner_records(db, monkeypatch, *, payer_on_minor, payer_on_adult, minor_accounts):
    """h_ace co-owned through a minor's record (owner_o) and an adult's (trainer_u stands in as the adult)."""
    db.owners.insert_many([
        {"id": "rec_minor", "barn_id": BARN, "user_id": "owner_o", **({"account_user_id": payer_on_minor} if payer_on_minor else {})},
        {"id": "rec_adult", "barn_id": BARN, "user_id": "trainer_u", **({"account_user_id": payer_on_adult} if payer_on_adult else {})}])
    db.horses.update_one({"id": "h_ace"}, {"$set": {"owner_id": "rec_minor", "secondary_owner_ids": ["rec_adult"]}})
    db.users.insert_one({"id": "guard_q", "email": "guard_q@example.test", "full_name": "Guard Q", "role": "parent",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})

    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": m, "guardian_user_ids": [g]} for m, g in minor_accounts.items() if m in list(user_ids)]
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)


def test_a_payer_on_both_a_minors_and_an_adults_record_is_told(client, db, on, monkeypatch):
    _two_owner_records(db, monkeypatch, payer_on_minor="parent_p", payer_on_adult="parent_p",
                       minor_accounts={"owner_o": "guard_q"})
    edit(client, "mgr_m", turnout_group="mares")
    assert [notices(db, u, "turnout.changed_by_facility") for u in ("parent_p", "guard_q", "trainer_u", "owner_o")] == [1, 1, 1, 0]


def test_a_minor_account_link_is_told_through_their_guardian_only_where_it_counts(client, db, on, monkeypatch):
    _two_owner_records(db, monkeypatch, payer_on_minor="groom_g", payer_on_adult="parent_p",
                       minor_accounts={"owner_o": "guard_q", "parent_p": "mgr_m", "groom_g": "trainer_t"})
    edit(client, "mgr_m", turnout_group="mares")
    told = {u: notices(db, u, "turnout.changed_by_facility") for u in ("parent_p", "mgr_m", "groom_g", "trainer_t")}
    assert told == {"parent_p": 0, "mgr_m": 1, "groom_g": 0, "trainer_t": 0}   # minor link on an adult record: guardian


# --- what the request UI reads (C72 follow-up a) ---

def test_the_horse_panel_says_what_each_person_may_ask_and_do(client, db, on):
    panel = lambda u: client.get(f"{ROOT}/horses/h_ace/turnout", headers=h(u))
    assert client.get(f"{ROOT}/capabilities", headers=h("owner_o")).json()["turnout_requests"] is True
    owner = panel("owner_o").json()
    assert [f["field"] for f in owner["may_ask"]] == ["turnout_schedule"]
    assert owner["can_set_authority"] is True and owner["authority"]["granted"] is True
    assert owner["turnout"]["turnout_group"] == "geldings"
    assert panel("groom_g").status_code == 403 and panel("trainer_t").status_code == 403   # no grounds yet
    grant_trainer(client)
    trainer = panel("trainer_t").json()
    assert [f["field"] for f in trainer["may_ask"]] == ["turnout_group", "stall", "turnout_schedule"]
    assert trainer["authority"] is None and trainer["can_set_authority"] is False
    req = ask(client).json()
    rows = lambda u: {r["id"]: r for r in panel(u).json()["requests"]}
    assert (rows("trainer_t")[req["id"]]["can_withdraw"], rows("trainer_t")[req["id"]]["can_decide"]) == (True, False)
    assert rows("owner_o")[req["id"]]["can_decide"] is True and rows("owner_o")[req["id"]]["field_label"] == "Turnout time"
    manager = panel("mgr_m").json()
    assert manager["can_set_authority"] is False and manager["authority"]["granted"] is True
    assert manager["requests"][0]["can_decide"] is True                                  # under standing authority


def test_the_inbox_lists_what_to_decide_and_ones_own_pending(client, db, on):
    grant_trainer(client)
    trainers = ask(client).json()
    owners = ask(client, user="owner_o", value="day", request_id="req-00000077").json()
    box = lambda u: client.get(f"{ROOT}/turnout-requests", headers=h(u)).json()
    assert [r["id"] for r in box("owner_o")["to_decide"]] == [trainers["id"]]
    assert [r["id"] for r in box("owner_o")["mine"]] == [owners["id"]]
    assert sorted(r["id"] for r in box("mgr_m")["to_decide"]) == sorted([trainers["id"], owners["id"]])
    trainer_box = box("trainer_t")
    assert (trainer_box["to_decide"], [r["id"] for r in trainer_box["mine"]]) == ([], [trainers["id"]])
    assert box("groom_g")["to_decide"] == [] and box("groom_g")["mine"] == []
    decide(client, trainers)
    assert box("owner_o")["to_decide"] == []


def test_turnout_notices_open_the_right_page(client, db, on):
    grant_trainer(client)
    req = ask(client).json()
    assert db.notifications.find_one({"user_id": "owner_o", "event_type": "turnout.request"})["link"] == "/turnout-requests"
    decide(client, req)
    assert db.notifications.find_one({"user_id": "trainer_t", "event_type": "turnout.request_approved"})["link"] == "/horses/h_ace"
    edit(client, "mgr_m", turnout_group="mares")
    assert db.notifications.find_one({"user_id": "owner_o", "event_type": "turnout.changed_by_facility"})["link"] == "/horses/h_ace"


# --- founder via the lead, 11:33Z: "Turnout is the barn or trainer's decision." ---

def test_without_standing_authority_the_barn_still_sets_location_but_asks_about_time(client, db, on):
    set_ = client.put(f"{ROOT}/horses/h_ace/facility-care", headers=h("owner_o"), json={"granted": False, "version": 0})
    assert set_.status_code == 200 and set_.json()["granted"] is False
    refused = edit(client, "mgr_m", turnout_schedule="night")
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "owner_approval_required"
    assert notices(db, "owner_o", "turnout.changed_by_facility") == 0                    # a refused write tells no one
    out = edit(client, "mgr_m", turnout_group="mares", stall="C2")
    assert out.status_code == 200 and out.json()["turnout_group"] == "mares"
    told = db.notifications.find_one({"user_id": "owner_o", "event_type": "turnout.changed_by_facility"})
    assert "care authority" not in told["summary"]                                      # location needs none
    req = ask(client, user="mgr_m").json()                                              # time: the owner decides
    assert decide(client, req, user="mgr_m").status_code == 403
    assert decide(client, req).json()["state"] == "approved"


def test_c73_default_is_one_flag(client, db, on, monkeypatch):
    from core import turnout_approvals
    monkeypatch.setattr(turnout_approvals, "EXISTING_HORSES_START_GRANTED", False)
    assert edit(client, "mgr_m", turnout_schedule="night").json()["detail"]["code"] == "owner_approval_required"
    assert edit(client, "mgr_m", turnout_group="mares").status_code == 200


def test_a_trainers_location_request_goes_to_the_barn_only(client, db, on):
    grant_trainer(client)
    req = ask(client, field="turnout_group", value="mares").json()
    assert notices(db, "mgr_m", "turnout.request") == 1 and notices(db, "owner_o", "turnout.request") == 0
    assert decide(client, req, user="owner_o").status_code == 403
    box = client.get(f"{ROOT}/turnout-requests", headers=h("owner_o")).json()
    assert box["to_decide"] == []
    client.put(f"{ROOT}/horses/h_ace/facility-care", headers=h("owner_o"), json={"granted": False, "version": 0})
    assert decide(client, req, user="mgr_m").json()["state"] == "approved"              # authority is not needed
    assert db.horses.find_one({"id": "h_ace"})["turnout_group"] == "mares"


def test_off_a_shared_facility_a_trainer_with_grounds_sets_location_directly(client, db, on):
    db.users.delete_one({"id": "mgr_m"})                                                 # no barn management but the trainer
    grant_trainer(client)
    out = edit(client, "trainer_t", turnout_group="mares")
    assert out.status_code == 200 and out.json()["turnout_group"] == "mares"
    assert notices(db, "owner_o", "turnout.changed_by_facility") == 1
    assert edit(client, "trainer_t", turnout_schedule="night").json()["detail"]["code"] == "turnout_request_required"
    assert ask(client, field="stall", value="C2").json()["detail"]["code"] == "turnout_change_directly"
    panel = client.get(f"{ROOT}/horses/h_ace/turnout", headers=h("trainer_t")).json()
    assert [f["field"] for f in panel["may_ask"]] == ["turnout_schedule"]
    assert edit(client, "trainer_u", turnout_group="geldings").json()["detail"]["code"] == "turnout_request_required"  # no grounds
    plan = {"data": {"pasture": "North", "horse_names": "Ace", "status": "planned"}}
    assert client.post(f"{PASTURE}/records", headers=h("trainer_t"), json=plan).status_code == 200
    mixed = {"data": {"pasture": "South", "horse_names": "Ace, Visiting mare", "status": "planned"}}
    assert client.post(f"{PASTURE}/records", headers=h("trainer_t"), json=mixed).json()["detail"]["code"] == "turnout_request_required"


def test_pasture_blocks_are_the_barns_and_the_owner_hears(client, db, on):
    client.put(f"{ROOT}/horses/h_ace/facility-care", headers=h("owner_o"), json={"granted": False, "version": 0})
    body = {"data": {"pasture": "North", "horse_names": "Ace, Visiting mare", "status": "planned"}}
    assert client.post(f"{PASTURE}/records", headers=h("mgr_m"), json=body).status_code == 200
    assert notices(db, "owner_o", "turnout.changed_by_facility") == 1
    grant_trainer(client)                                                                # shared facility: trainers ask
    only_ace = {"data": {"pasture": "North", "horse_names": "Ace", "status": "planned"}}  # every name known: not the cause
    refused = client.post(f"{PASTURE}/records", headers=h("trainer_t"), json=only_ace)
    assert refused.json()["detail"]["code"] == "turnout_request_required"
    assert client.post(f"{PASTURE}/records", headers=h("owner_o"), json=only_ace).status_code == 403  # staff-only module


def test_the_inbox_leaves_out_archived_horses_and_other_trainers(client, db, on):
    db.horses.insert_one({"id": "h_bo", "barn_id": BARN, "name": "Bo", "owner_id": "owner_o"})
    grant_trainer(client)
    assert client.post(f"{ROOT}/horses/h_bo/grants", headers=h("owner_o"),
                       json={"trainer_user_id": "trainer_u", "kind": "care_changes"}).status_code == 200
    req = ask(client).json()
    box = lambda u: client.get(f"{ROOT}/turnout-requests", headers=h(u)).json()
    assert [r["id"] for r in box("trainer_t")["mine"]] == [req["id"]]
    assert box("trainer_u") == {"to_decide": [], "mine": [], "truncated": False}
    assert [r["id"] for r in box("owner_o")["to_decide"]] == [req["id"]]                # before archiving
    db.horses.update_one({"id": "h_ace"}, {"$set": {"archived_at": "2026-11-03T00:00:00+00:00"}})
    assert box("owner_o")["to_decide"] == [] and [r["id"] for r in box("trainer_t")["mine"]] == [req["id"]]


def test_a_minors_own_account_is_not_offered_the_authority_switch(client, db, on, monkeypatch):
    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": "owner_o", "guardian_user_ids": ["parent_p"]}] if "owner_o" in list(user_ids) else []
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    assert client.get(f"{ROOT}/horses/h_ace/turnout", headers=h("owner_o")).json()["can_set_authority"] is False


def test_a_change_to_location_and_time_together_follows_the_time_rule(client, db, on):
    out = edit(client, "mgr_m", turnout_group="mares", turnout_schedule="night")
    assert out.status_code == 200
    told = db.notifications.find_one({"user_id": "owner_o", "event_type": "turnout.changed_by_facility"})
    assert "Turnout time changes are made under the care authority" in told["summary"]
    client.put(f"{ROOT}/horses/h_ace/facility-care", headers=h("owner_o"), json={"granted": False, "version": 0})
    both = edit(client, "mgr_m", turnout_group="geldings", turnout_schedule="day")
    assert both.json()["detail"]["code"] == "owner_approval_required"


def test_barn_management_does_not_ask_for_location(client, db, on):
    assert ask(client, user="mgr_m", field="stall", value="C2").json()["detail"]["code"] == "turnout_change_directly"
    panel = client.get(f"{ROOT}/horses/h_ace/turnout", headers=h("mgr_m")).json()
    assert [f["field"] for f in panel["may_ask"]] == ["turnout_schedule"]


def test_who_counts_as_other_barn_management(client, db, on):
    grant_trainer(client)
    db.users.update_one({"id": "mgr_m"}, {"$set": {"account_status": "suspended"}})     # a suspended manager: no one
    assert edit(client, "trainer_t", turnout_group="mares").status_code == 200
    db.users.insert_one({"id": "mgr_x", "email": "mgr_x@example.test", "full_name": "Mgr X", "role": "groom",
                         "barn_id": "barn_x", "email_verified": True, "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"user_id": "mgr_x", "barn_id": BARN, "account_id": BARN, "role": "barn_manager",
                                       "membership_status": "active", "account_type": "facility", "source": "invite"})
    assert edit(client, "trainer_t", turnout_group="geldings").json()["detail"]["code"] == "turnout_request_required"


def test_a_legacy_manager_with_no_barn_id_manages_the_primary_barn(client, db):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import turnout_approvals
    base = {"role": "barn_manager", "email_verified": True, "account_status": "active", "role_status": "active"}
    db.users.insert_many([{"id": "mgr_missing", **base}, {"id": "mgr_empty", "barn_id": "", **base},
                          {"id": "mgr_null", "barn_id": None, **base}, {"id": "mgr_elsewhere", "barn_id": "barn_x", **base}])

    async def run():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await turnout_approvals.management_ids(motor[db.name], "primary")
        finally:
            motor.close()
    ids = asyncio.run(run())
    assert {"mgr_missing", "mgr_empty", "mgr_null"} <= set(ids) and "mgr_elsewhere" not in ids


def test_the_inbox_asks_each_horse_its_own_owner(client, db, on):
    db.users.insert_one({"id": "owner_b", "email": "owner_b@example.test", "full_name": "Owner B", "role": "horse_owner",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_bo", "barn_id": BARN, "name": "Bo", "owner_id": "owner_b"})
    grant_trainer(client)
    owner_b = {"Authorization": f"Bearer {create_token('owner_b', 'horse_owner', BARN)}"}
    assert client.post(f"{ROOT}/horses/h_bo/grants", headers=owner_b,
                       json={"trainer_user_id": "trainer_t", "kind": "care_changes"}).status_code == 200
    ace = ask(client).json()
    bo = client.post(f"{ROOT}/horses/h_bo/turnout-requests", headers=h("trainer_t"),
                     json={"field": "turnout_schedule", "value": "night"}).json()
    box = client.get(f"{ROOT}/turnout-requests", headers=h("owner_o")).json()
    assert [r["id"] for r in box["to_decide"]] == [ace["id"]] and bo["id"] not in [r["id"] for r in box["to_decide"]]


def test_a_target_declares_its_location_fields():
    from core import turnout_approvals
    with pytest.raises(ValueError):
        turnout_approvals.register_target("bad", fields=("a",), location_fields=("b",), clean=None, read=None, apply=None)
    assert turnout_approvals.is_location("horse", "stall") and not turnout_approvals.is_location("horse", "turnout_schedule")



def test_another_target_s_location_follows_its_own_declaration(client, db, on, monkeypatch):
    """A target whose location field is not named like the horse's: decisions follow its declaration, not names."""
    from core import turnout_approvals as tap

    async def read(db_, barn_id, horse, field):
        return (horse.get("ledger") or {}).get(field)

    async def apply(db_, barn_id, horse, field, base, value):
        done = await db_.horses.update_one({"id": horse["id"], f"ledger.{field}": base}, {"$set": {f"ledger.{field}": value}})
        return bool(done.matched_count)
    monkeypatch.setattr(tap, "TARGETS", dict(tap.TARGETS))
    tap.register_target("ledger_test", fields=("paddock", "grazing"), location_fields=("paddock",),
                        clean=lambda f, v: v, read=read, apply=apply)
    want = lambda user, field, value: client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=h(user),
                                                  json={"target": "ledger_test", "field": field, "value": value})
    assert want("owner_o", "paddock", "Hill").json()["detail"]["code"] == "turnout_location_is_the_barns"
    assert want("mgr_m", "paddock", "Hill").json()["detail"]["code"] == "turnout_change_directly"
    grant_trainer(client)
    loc = want("trainer_t", "paddock", "Hill").json()
    assert notices(db, "owner_o", "turnout.request") == 0 and notices(db, "mgr_m", "turnout.request") == 1
    assert decide(client, loc).status_code == 403                                       # the owner: never location
    assert decide(client, loc, user="mgr_m").json()["state"] == "approved"
    told = db.notifications.find_one({"user_id": "owner_o", "event_type": "turnout.changed_by_facility"})
    assert "care authority" not in told["summary"]
    assert db.horses.find_one({"id": "h_ace"})["ledger"]["paddock"] == "Hill"
    time_ = want("trainer_t", "grazing", "4h").json()                                   # not location: the owner decides
    assert decide(client, time_).json()["state"] == "approved"


def test_a_request_for_an_unregistered_target_is_decided_by_no_one(client, db, on):
    grant_trainer(client)
    req = ask(client).json()
    db.turnout_change_requests.update_one({"id": req["id"]}, {"$set": {"target": "gone"}})
    assert decide(client, req).status_code == 403
    assert client.get(f"{ROOT}/turnout-requests", headers=h("owner_o")).json()["to_decide"] == []


# --- C73: each owner told once (founder via the lead, 3 Nov 11:33Z) ---

def _age_markers(db):
    db.facility_care_authority_notices.update_many({}, {"$set": {"checked_at": "2026-01-01T00:00:00+00:00"}})


def _sweep(db, **kw):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import turnout_approvals

    async def run():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await turnout_approvals.c73_notice_sweep(motor[db.name], **kw)
        finally:
            motor.close()
    return asyncio.run(run())


def test_c73_notice_waits_for_the_switches(client, db):
    assert _sweep(db) == {"told": 0, "no_owner": 0, "failed": 0}
    assert db.notifications.count_documents({"event_type": "turnout.facility_authority_default"}) == 0


def test_c73_each_owner_is_told_once_where_they_have_not_chosen(client, db, on):
    db.horses.insert_many([{"id": "h_bo", "barn_id": BARN, "name": "Bo", "owner_id": "owner_o"},
                           {"id": "h_old", "barn_id": BARN, "name": "Old", "owner_id": "owner_o",
                            "archived_at": "2026-11-01T00:00:00+00:00"},
                           {"id": "h_dup", "barn_id": BARN, "name": "Ace", "owner_id": "owner_o", "lifecycle_state": "merged"}])
    client.put(f"{ROOT}/horses/h_bo/facility-care", headers=h("owner_o"), json={"granted": True, "version": 0})  # chose
    assert _sweep(db)["told"] == 1
    told = list(db.notifications.find({"event_type": "turnout.facility_authority_default"}))
    assert [(n["user_id"], n["link"]) for n in told] == [("owner_o", "/horses/h_ace")]
    assert "change this on the horse's page" in told[0]["summary"]
    assert _sweep(db)["told"] == 0                                                     # once
    assert db.notifications.count_documents({"event_type": "turnout.facility_authority_default"}) == 1


def test_c73_a_minor_owners_guardian_is_told(client, db, on, monkeypatch):
    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": "owner_o", "guardian_user_ids": ["parent_p"]}] if "owner_o" in list(user_ids) else []
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    _sweep(db)
    assert notices(db, "parent_p", "turnout.facility_authority_default") == 1
    assert notices(db, "owner_o", "turnout.facility_authority_default") == 0


def test_c73_nothing_is_said_when_the_default_is_not_granted(client, db, on, monkeypatch):
    from core import turnout_approvals
    monkeypatch.setattr(turnout_approvals, "EXISTING_HORSES_START_GRANTED", False)
    assert _sweep(db)["told"] == 0


def test_c73_a_horse_with_no_one_to_tell_waits_for_an_owner(client, db, on):
    db.horses.update_one({"id": "h_ace"}, {"$unset": {"owner_id": ""}})
    assert _sweep(db) == {"told": 0, "no_owner": 1, "failed": 0}
    db.horses.update_one({"id": "h_ace"}, {"$set": {"owner_id": "owner_o"}})
    _age_markers(db)
    assert _sweep(db)["told"] == 1


def test_c73_a_person_linked_through_an_owner_record_is_told_on_the_next_look(client, db, on):
    db.owners.insert_one({"id": "own_rec", "barn_id": BARN})                           # no user linked yet
    db.horses.update_one({"id": "h_ace"}, {"$set": {"owner_id": "own_rec"}})
    assert _sweep(db)["no_owner"] == 1
    db.owners.update_one({"id": "own_rec"}, {"$set": {"user_id": "owner_o"}})          # the horse's fields unchanged
    _age_markers(db)
    assert _sweep(db)["told"] == 1 and notices(db, "owner_o", "turnout.facility_authority_default") == 1


def test_c73_a_sweep_tells_at_most_its_limit(client, db, on):
    db.horses.insert_many([{"id": f"h_{i}", "barn_id": BARN, "name": f"H{i}", "owner_id": "owner_o"} for i in range(3)])
    assert _sweep(db, limit=2)["told"] == 2
    assert _sweep(db, limit=2)["told"] == 2                                            # the rest, next time
    assert db.facility_care_authority_notices.count_documents({}) == 4



def test_c73_a_new_owner_is_told_and_those_told_are_not_again(client, db, on):
    assert _sweep(db)["told"] == 1
    db.horses.update_one({"id": "h_ace"}, {"$set": {"secondary_owner_ids": ["parent_p"]}})   # a co-owner added
    assert _sweep(db)["told"] == 0                                                     # within the day: not yet looked at
    _age_markers(db)
    assert _sweep(db)["told"] == 1
    assert notices(db, "parent_p", "turnout.facility_authority_default") == 1
    assert notices(db, "owner_o", "turnout.facility_authority_default") == 1
    assert _sweep(db)["told"] == 0                                                     # nobody new


def test_c73_an_unchanged_horse_is_passed_over_without_lookups(client, db, on, monkeypatch):
    from core import turnout_approvals
    assert _sweep(db)["told"] == 1
    calls = []
    real = turnout_approvals.owner_side_recipients

    async def counted(*a, **k):
        calls.append(a)
        return await real(*a, **k)
    monkeypatch.setattr(turnout_approvals, "owner_side_recipients", counted)
    assert _sweep(db)["told"] == 0 and calls == []


def test_c73_a_notice_not_written_is_tried_again(client, db, on, monkeypatch):
    from core import turnout_approvals
    real = turnout_approvals._notify

    async def lost(db_, user_ids, **k):
        return []
    monkeypatch.setattr(turnout_approvals, "_notify", lost)
    first = _sweep(db)
    assert (first["failed"], first["told"]) == (1, 0)
    monkeypatch.setattr(turnout_approvals, "_notify", real)
    assert _sweep(db)["told"] == 1 and notices(db, "owner_o", "turnout.facility_authority_default") == 1


def test_c73_one_bad_horse_does_not_stop_the_sweep(client, db, on):
    db.horses.insert_many([{"id": "h_0bad", "barn_id": BARN, "name": "Bad", "owner_id": {"odd": "shape"}},
                           {"id": "h_zed", "barn_id": BARN, "name": "Zed", "owner_id": "owner_o"}])
    out = _sweep(db)
    assert out["failed"] == 1 and out["told"] == 2                                   # Ace and Zed still told


def test_c73_horses_past_the_first_batch_are_told(client, db, on):
    db.horses.insert_many([{"id": f"h_b{i:03d}", "barn_id": BARN, "name": f"B{i}", "owner_id": "owner_o"} for i in range(205)])
    assert _sweep(db)["told"] == 206


def test_c73_a_miss_on_a_horse_looked_at_before_is_retried_next_sweep(client, db, on, monkeypatch):
    from core import turnout_approvals
    db.horses.update_one({"id": "h_ace"}, {"$unset": {"owner_id": ""}})
    _sweep(db)                                                                          # looked at: no one to tell
    db.horses.update_one({"id": "h_ace"}, {"$set": {"owner_id": "owner_o"}})
    _age_markers(db)
    real = turnout_approvals._notify

    async def lost(db_, user_ids, **k):
        return []
    monkeypatch.setattr(turnout_approvals, "_notify", lost)
    assert _sweep(db)["failed"] == 1
    monkeypatch.setattr(turnout_approvals, "_notify", real)
    assert _sweep(db)["told"] == 1                                                      # not held back for a day


def test_c73_the_limit_bounds_horses_looked_at(client, db, on):
    db.horses.insert_many([{"id": f"h_n{i}", "barn_id": BARN, "name": f"N{i}"} for i in range(3)])  # no one to tell
    out = _sweep(db, limit=2)
    assert out["told"] + out["no_owner"] == 2


def test_c73_failing_horses_cannot_starve_the_rest(client, db, on):
    db.horses.insert_many([{"id": f"h_0bad{i}", "barn_id": BARN, "name": "Bad", "owner_id": {"odd": i}} for i in range(3)]
                          + [{"id": "h_zed", "barn_id": BARN, "name": "Zed", "owner_id": "owner_o"}])
    for _ in range(3):                                                                  # each bad horse costs one look,
        _sweep(db, limit=2)                                                             # then waits behind the rest
    assert notices(db, "owner_o", "turnout.facility_authority_default") == 2              # Ace and Zed
    assert _sweep(db, limit=2)["failed"] == 2                                           # still retried, last
    assert db.facility_care_authority_notices.count_documents({"failed_at": {"$exists": True}}) == 3


def test_c73_retries_rotate_so_a_recovered_horse_is_reached(client, db, on):
    db.horses.insert_many([{"id": f"h_0bad{i}", "barn_id": BARN, "name": "Bad", "owner_id": {"odd": i}} for i in range(2)]
                          + [{"id": "h_0fix", "barn_id": BARN, "name": "Fix", "owner_id": {"odd": "x"}}])
    for _ in range(3):
        _sweep(db, limit=2)                                                             # all three have failed
    db.horses.update_one({"id": "h_0fix"}, {"$set": {"owner_id": "owner_o"}})            # this one recovers
    for _ in range(3):
        _sweep(db, limit=1)                                                             # one retry slot per sweep
    assert notices(db, "owner_o", "turnout.facility_authority_default") == 2            # Ace and the recovered horse
