"""C72 (lead, 3 Nov; founder 11:33Z "Turnout is the barn or trainer's decision"): with
FACILITY_FEATURES=turnout_plans,trainer_authority, a new horse's stall and turnout group are set by barn management or
by a trainer where no one else manages the barn, never by the owner side. Turnout time may be set by whoever adds the
horse. With the switches off nothing changes. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_nhl"
USERS = {"owner_o": "horse_owner", "owner_q": "horse_owner", "mgr_m": "barn_manager", "trainer_t": "trainer"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "New Horse Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(),
                             "role": role, "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")


def add(client, user, **fields):
    body = {"name": "Pip", **({"owner_id": "owner_o"} if USERS[user] != "horse_owner" else {}), **fields}
    return client.post("/api/horses", headers=h(user), json=body)


def caps(client, user):
    return client.get("/api/trainer-authority/capabilities", headers=h(user)).json()


def test_with_the_switches_off_an_owner_still_sets_location(client, db):
    out = add(client, "owner_o", stall="B4", turnout_group="Geldings")
    assert out.status_code == 200 and out.json()["stall"] == "B4"
    assert caps(client, "owner_o")["sets_location"] is True


def test_an_owner_adds_a_horse_without_location_but_may_set_its_turnout_time(client, db, on):
    refused = add(client, "owner_o", stall="B4")
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "turnout_location_is_the_barns"
    assert refused.json()["detail"]["fields"] == ["stall"]
    assert db.horses.count_documents({}) == 0
    out = add(client, "owner_q", turnout_schedule="night", stall="", turnout_group=None)
    assert out.status_code == 200 and out.json()["turnout_schedule"] == "night"
    assert caps(client, "owner_o")["sets_location"] is False


def test_barn_management_sets_a_new_horses_location(client, db, on):
    out = add(client, "mgr_m", stall="B4", turnout_group="Geldings")
    assert out.status_code == 200 and (out.json()["stall"], out.json()["turnout_group"]) == ("B4", "Geldings")
    assert caps(client, "mgr_m")["sets_location"] is True


def test_a_trainer_sets_location_only_where_no_one_else_manages_the_barn(client, db, on):
    assert add(client, "trainer_t", turnout_group="Geldings").json()["detail"]["code"] == "turnout_location_is_the_barns"
    assert caps(client, "trainer_t")["sets_location"] is False
    db.users.delete_one({"id": "mgr_m"})
    assert add(client, "trainer_t", turnout_group="Geldings").status_code == 200
    assert caps(client, "trainer_t")["sets_location"] is True


# --- refused before any receipt is claimed (Quick Add, onboarding command) ---

def test_quick_add_is_refused_before_its_receipt_so_the_input_is_released(client, db, on):
    out = client.post("/api/horses", headers={**h("owner_o"), "X-Editor-Request-ID": "req-abcdef12"},
                      json={"name": "Pip", "stall": "B4"})
    assert out.status_code == 403 and out.json()["code"] == "quick_add_rejected"
    assert db.quick_add_command_receipts.count_documents({}) == 0 and db.horses.count_documents({}) == 0


def test_the_onboarding_command_is_refused_before_its_receipt(client, db, on):
    body = {"request_id": "request-0001", "base_version": "new", "data": {"name": "Pip", "stall": "B4"}}
    out = client.post("/api/onboarding/commands/horses", headers=h("owner_o"), json=body)
    assert out.status_code == 403 and out.json()["detail"]["code"] == "onboarding_command_rejected"
    assert "stall and turnout group" in out.json()["detail"]["message"]
    assert db.onboarding_command_receipts.count_documents({}) == 0
    body.update(request_id="request-0002", data={"name": "Pip"})
    assert client.post("/api/onboarding/commands/horses", headers=h("owner_o"), json=body).json()["state"] == "completed"


def test_a_csv_row_with_location_is_an_error_for_someone_who_may_not_set_it():
    from core.onboarding_import_kinds import ImportContext, _build_horse
    ctx = ImportContext(user={"id": "owner_o"}, barn_id=BARN, settings={"new_id": lambda: "h_new"},
                        lookups={"owner_candidates": {}, "turnout": {"sets_location": False}})
    refused = _build_horse({"name": "Pip", "stall": "B4"}, ctx)
    assert refused.status == "error" and "stall and turnout group" in refused.messages[0]
    assert _build_horse({"name": "Pip", "stall": "  "}, ctx).status != "error"
    ctx.lookups["turnout"] = {"sets_location": True}
    assert _build_horse({"name": "Bo", "stall": "B4"}, ctx).status != "error"


# --- C73: the owner answers at onboarding (lead, 3 Nov) ---

AUTH = "/api/trainer-authority/horses/{}/facility-care"


def test_an_owner_who_says_yes_or_no_has_it_recorded(client, db, on):
    yes = add(client, "owner_o", facility_care_authority=True).json()
    no = add(client, "owner_q", facility_care_authority="false").json()
    assert "facility_care_authority" not in yes
    for horse, owner, granted in ((yes, "owner_o", True), (no, "owner_q", False)):
        view = client.get(AUTH.format(horse["id"]), headers=h(owner)).json()
        assert (view["granted"], view["by_default"]) == (granted, False)
    assert caps(client, "owner_o")["chooses_authority"] is True


def test_no_answer_leaves_the_default_for_the_one_time_notice(client, db, on):
    horse = add(client, "owner_o").json()
    view = client.get(AUTH.format(horse["id"]), headers=h("owner_o")).json()
    assert (view["granted"], view["by_default"]) == (True, True)
    assert db.horse_facility_care_authority.count_documents({}) == 0


def test_barn_management_cannot_answer_for_the_owner(client, db, on):
    out = add(client, "mgr_m", facility_care_authority=True)
    assert out.status_code == 403 and out.json()["detail"]["code"] == "owner_decides_authority"
    assert db.horses.count_documents({}) == 0 and caps(client, "mgr_m")["chooses_authority"] is False


def test_a_minors_own_account_does_not_answer(client, db, on, monkeypatch):
    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": "owner_o", "guardian_user_ids": []}] if "owner_o" in list(user_ids) else []
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    assert add(client, "owner_o", facility_care_authority=True).json()["detail"]["code"] == "owner_decides_authority"
    assert caps(client, "owner_o")["chooses_authority"] is False


def test_with_the_switches_off_the_answer_is_ignored(client, db):
    horse = add(client, "owner_o", facility_care_authority=True)
    assert horse.status_code == 200 and "facility_care_authority" not in horse.json()
    assert db.horse_facility_care_authority.count_documents({}) == 0


def test_quick_add_carries_the_answer_and_a_bad_answer_is_rejected_before_the_receipt(client, db, on):
    quick = lambda rid, body: client.post("/api/horses", headers={**h("owner_o"), "X-Editor-Request-ID": rid}, json=body)
    bad = quick("req-bad00001", {"name": "Pip", "facility_care_authority": "maybe"})
    assert bad.status_code == 422 and bad.json()["code"] == "quick_add_rejected"
    made = quick("req-good0001", {"name": "Pip", "facility_care_authority": "false"})
    assert made.status_code == 200
    assert db.horse_facility_care_authority.find_one({})["granted"] is False


def test_a_retry_of_a_quick_add_that_already_succeeded_replays_even_if_the_rule_changed(client, db, monkeypatch):
    body = {"name": "Pip", "stall": "B4"}
    first = client.post("/api/horses", headers={**h("owner_o"), "X-Editor-Request-ID": "req-retry001"}, json=body)
    assert first.status_code == 200                                                     # switches off: allowed
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")
    again = client.post("/api/horses", headers={**h("owner_o"), "X-Editor-Request-ID": "req-retry001"}, json=body)
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"]        # the original, not a refusal


def test_the_onboarding_command_records_the_owners_answer(client, db, on):
    body = {"request_id": "request-0009", "base_version": "new", "data": {"name": "Pip", "facility_care_authority": "true"}}
    assert client.post("/api/onboarding/commands/horses", headers=h("owner_o"), json=body).json()["state"] == "completed"
    assert db.horse_facility_care_authority.find_one({})["granted"] is True


def test_the_answer_is_written_before_the_horse(client, db, on, monkeypatch):
    from core import turnout_approvals

    async def broken(*a, **k):
        raise RuntimeError("authority store down")
    monkeypatch.setattr(turnout_approvals, "record_new_horse_authority", broken)
    with pytest.raises(RuntimeError):
        add(client, "owner_o", facility_care_authority=False)
    assert db.horses.count_documents({}) == 0                                           # no horse without its answer


def test_an_owner_who_answered_at_onboarding_is_not_sent_the_c73_notice(client, db, on):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import turnout_approvals
    answered = add(client, "owner_o", facility_care_authority=True).json()
    silent = add(client, "owner_q").json()

    async def sweep():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await turnout_approvals.c73_notice_sweep(motor[db.name])
        finally:
            motor.close()
    asyncio.run(sweep())
    told = {n["link"] for n in db.notifications.find({"event_type": "turnout.facility_authority_default"})}
    assert told == {f"/horses/{silent['id']}"} and f"/horses/{answered['id']}" not in told


def test_a_reused_request_id_with_a_different_body_writes_nothing(client, db, on):
    quick = lambda body: client.post("/api/horses", headers={**h("owner_o"), "X-Editor-Request-ID": "req-reuse001"}, json=body)
    assert quick({"name": "Pip"}).status_code == 200
    other = quick({"name": "Pip", "stall": "B4", "facility_care_authority": False})
    assert other.status_code == 409 and other.json()["detail"]["code"] == "quick_add_mismatch"
    assert db.horses.count_documents({}) == 1 and db.horse_facility_care_authority.count_documents({}) == 0
