"""FF-27-R006: referral codes and the retained-payment trigger
(core/provider_referrals.py), behind PROVIDER_FEATURES=referrals. Founder rows
A26 and B19. Real application, normal JWT, test DB; Finance's grant is
stubbed (it is tested in its own suite), retained_payment reads real ledger rows."""
from datetime import datetime, timedelta, timezone

import pytest

from core import privileged_session
from core import referral_credit
from core.auth import create_token

OLD_BARN, NEW_BARN, TR_BARN, VET_BARN = "rf-old", "rf-new", "acct_owner_rf-trainer", "rf-vet"
MGR_BARN, ELDER_BARN, FARR_BARN = "rf-mgr", "rf-elder-barn", "rf-farrier-home"
REFERRER, NEW_OWNER, TRAINER, VET = "rf-referrer", "rf-new-owner", "rf-trainer", "rf-vet"
STAFF, KID, MANAGER, ELDER, FARRIER = "rf-staff", "rf-kid", "rf-manager", "rf-elder", "rf-farrier"
ROLES = {REFERRER: ("barn_owner", OLD_BARN), NEW_OWNER: ("barn_owner", NEW_BARN), TRAINER: ("trainer", TR_BARN),
         VET: ("veterinarian", VET_BARN), STAFF: ("admin", OLD_BARN), KID: ("barn_owner", NEW_BARN),
         MANAGER: ("barn_manager", MGR_BARN), ELDER: ("barn_owner", ELDER_BARN), FARRIER: ("farrier", FARR_BARN)}
# Who opened each barn (barns.created_by); the trainer's account is their own private workspace.
FOUNDERS = {OLD_BARN: REFERRER, NEW_BARN: NEW_OWNER, VET_BARN: VET, MGR_BARN: MANAGER, ELDER_BARN: ELDER}


def ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "referrals")
    monkeypatch.setattr(privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(privileged_session, "touch_activity", lambda user, db=None: None)


@pytest.fixture
def grants(monkeypatch):
    calls = []

    async def grant(db, **kw):
        calls.append(kw)
        if kw["beneficiary_user_id"] in calls_state.get("raise_for", ()):
            raise RuntimeError("finance is down")
        return {"state": calls_state.get(kw["beneficiary_role"], "granted")}
    calls_state = {}
    monkeypatch.setattr(referral_credit, "grant", grant)
    return calls, calls_state


def h(uid, active=None):
    role, barn = ROLES[uid]
    return {"Authorization": "Bearer " + create_token(uid, role, barn), "X-Active-Barn": active or barn}


def seed(db, new_barn_age=3):
    for barn, age in ((OLD_BARN, 400), (NEW_BARN, new_barn_age), (TR_BARN, 5), (VET_BARN, 400), (MGR_BARN, 2),
                      (ELDER_BARN, 700), (FARR_BARN, 400)):
        db.barns.insert_one({"id": barn, "name": barn, "status": "active", "created_at": ago(age),
                             "created_by": FOUNDERS.get(barn)})
    for uid, (role, barn) in ROLES.items():
        row = {"id": uid, "barn_id": barn, "role": role, "full_name": uid.title(), "email": uid + "@example.invalid",
               "email_verified": True, "account_status": "active", "role_status": "active",
               "created_at": ago(5 if uid in (TRAINER, FARRIER) else 700)}
        if uid == TRAINER:
            row["workspace"] = "private"
        if uid == STAFF:
            row["platform_role"] = "platform_admin"
        if uid == KID:
            row["minor_status"] = "minor_13_to_17"
        db.users.insert_one(row)
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": barn, "barn_id": barn,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    return db


def code_of(client, uid=REFERRER):
    return client.get("/api/me/referral-code", headers=h(uid)).json()["code"]


def claim(client, uid, code):
    return client.post("/api/me/referral", headers=h(uid), json={"code": code})


def paid_for(db, account, days, disruption_days=None):
    db.subscriptions.insert_one({"id": f"sub-{account}", "barn_id": account, "status": "active"})
    db.subscription_payment_ledger.insert_one({"account_id": account, "kind": "paid", "at": ago(days),
                                               "source": "stripe", "refs": {}})
    if disruption_days is not None:
        db.subscription_payment_ledger.insert_one({"account_id": account, "kind": "refunded",
                                                   "at": ago(disruption_days), "source": "stripe", "refs": {}})


def run(client):
    return client.post("/api/admin/referrals/run", headers=h(STAFF)).json()


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert client.get("/api/me/referral-code", headers=h(REFERRER)).status_code == 404
    assert client.post("/api/me/referral", headers=h(NEW_OWNER), json={"code": "X"}).status_code == 404


def test_one_code_per_person_and_vets_and_minors_get_none(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    first = code_of(client)
    assert len(first) == 8 and code_of(client) == first
    assert client.get("/api/me/referral-code", headers=h(VET)).status_code == 403
    assert client.get("/api/me/referral-code", headers=h(KID)).status_code == 403


def test_a_new_barn_or_trainer_claims_once_and_never_for_themselves(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    code = code_of(client)
    made = claim(client, NEW_OWNER, code)
    assert made.status_code == 201 and made.json()["referred_kind"] == "barn"
    assert claim(client, NEW_OWNER, code).status_code == 409                    # once per account
    assert claim(client, TRAINER, code.lower()).json()["referred_kind"] == "trainer"
    assert claim(client, STAFF, code).status_code == 403                        # did not open the barn
    assert claim(client, KID, code).status_code == 403                          # nor did a member
    assert claim(client, VET, code).status_code == 403                          # a vet, excluded
    assert claim(client, MANAGER, code).json()["referred_kind"] == "barn"      # a founder is barn_manager
    assert claim(client, NEW_OWNER, "NOPE1234").status_code in (404, 409)
    row = db.referrals.find_one({"referred_account_id": NEW_BARN})
    assert row["referrer_user_id"] == REFERRER and row["status"] == "pending"
    assert db.users.find_one({"id": NEW_OWNER})["role"] == "barn_owner"        # no access or role change


def test_a_claim_is_within_thirty_days_of_opening(client, isolated_app_database, enabled):
    seed(isolated_app_database, new_barn_age=45)
    assert claim(client, NEW_OWNER, code_of(client)).status_code == 409


def test_a_vet_code_cannot_be_used(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    code = code_of(client)
    db.users.update_one({"id": REFERRER}, {"$set": {"role": "veterinarian"}})
    assert claim(client, NEW_OWNER, code).status_code == 409


def test_nothing_is_granted_before_sixty_retained_days(client, isolated_app_database, enabled, grants):
    db = seed(isolated_app_database)
    claim(client, NEW_OWNER, code_of(client))
    paid_for(db, NEW_BARN, days=30)
    assert run(client)["not_yet"] == 1 and grants[0] == []


def test_both_sides_are_granted_once_with_the_referred_kind(client, isolated_app_database, enabled, grants):
    db = seed(isolated_app_database)
    claim(client, NEW_OWNER, code_of(client))
    claim(client, TRAINER, code_of(client))
    paid_for(db, NEW_BARN, days=70)
    paid_for(db, TR_BARN, days=65)
    out = run(client)
    assert out["credited"] == 2
    calls = grants[0]
    assert sorted((c["beneficiary_role"], c["beneficiary_user_id"], c["referred_kind"]) for c in calls) == sorted([
        ("referrer", REFERRER, "barn"), ("referee", NEW_OWNER, "barn"),
        ("referrer", REFERRER, "trainer"), ("referee", TRAINER, "trainer")])
    assert run(client)["checked"] == 0 and len(grants[0]) == 4                  # nothing twice
    mine = client.get("/api/me/referrals", headers=h(REFERRER)).json()["items"]
    assert {i["status"] for i in mine} == {"credited"} and all("referred_user_id" not in i for i in mine)


def test_a_held_side_is_retried_and_only_it(client, isolated_app_database, enabled, grants):
    db = seed(isolated_app_database)
    claim(client, NEW_OWNER, code_of(client))
    paid_for(db, NEW_BARN, days=70)
    grants[1]["referee"] = "held_no_billing_source"
    assert run(client)["retry"] == 1
    grants[1]["referee"] = "granted"
    assert run(client)["credited"] == 1
    assert [c["beneficiary_role"] for c in grants[0]] == ["referrer", "referee", "referee"]


def test_a_refund_inside_the_window_restarts_the_clock(client, isolated_app_database, enabled, grants):
    db = seed(isolated_app_database)
    claim(client, NEW_OWNER, code_of(client))
    paid_for(db, NEW_BARN, days=80, disruption_days=10)
    assert run(client)["not_yet"] == 1 and grants[0] == []


def test_a_referrer_who_became_a_vet_voids_the_referral(client, isolated_app_database, enabled, grants):
    db = seed(isolated_app_database)
    claim(client, NEW_OWNER, code_of(client))
    paid_for(db, NEW_BARN, days=70)
    db.users.update_one({"id": REFERRER}, {"$set": {"role": "veterinarian"}})
    assert run(client)["void"] == 1 and grants[0] == []
    assert db.referrals.find_one({"referred_account_id": NEW_BARN})["status"] == "void"


def test_only_platform_staff_run_the_pass(client, isolated_app_database, enabled, grants):
    seed(isolated_app_database)
    assert client.post("/api/admin/referrals/run", headers=h(REFERRER)).status_code == 403


def test_nobody_refers_themselves_or_a_barn_they_belong_to(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    assert claim(client, NEW_OWNER, code_of(client, NEW_OWNER)).status_code == 409   # themselves
    member = code_of(client, STAFF)
    db.account_memberships.insert_one({"id": "m-staff-new", "user_id": STAFF, "account_id": NEW_BARN,
                                       "barn_id": NEW_BARN, "account_type": "facility", "role": "admin",
                                       "role_status": "active", "membership_status": "active"})
    assert claim(client, NEW_OWNER, member).status_code == 409                 # referrer works in the new barn
    assert db.referrals.count_documents({}) == 0


def test_the_active_barn_never_stands_in_for_the_founders_own_account(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.account_memberships.insert_one({"id": "m-elder-new", "user_id": ELDER, "account_id": NEW_BARN,
                                       "barn_id": NEW_BARN, "account_type": "facility", "role": "barn_owner",
                                       "role_status": "active", "membership_status": "active"})
    # A long-standing owner working in a new barn claims for their own (old) barn, which is out of the window.
    assert claim(client, ELDER, code_of(client)).status_code == 409
    got = client.post("/api/me/referral", headers=h(ELDER, active=NEW_BARN), json={"code": code_of(client)})
    assert got.status_code == 409 and db.referrals.count_documents({}) == 0


def test_a_trainer_claims_only_from_a_new_private_workspace(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    code = code_of(client)
    db.users.update_one({"id": TRAINER}, {"$set": {"workspace": "barn"}})
    assert claim(client, TRAINER, code).status_code == 403
    db.users.update_one({"id": TRAINER}, {"$set": {"workspace": "private", "created_at": ago(40)}})
    assert claim(client, TRAINER, code).status_code == 409


def test_one_failing_grant_never_stops_the_pass(client, isolated_app_database, enabled, grants):
    db = seed(isolated_app_database)
    claim(client, NEW_OWNER, code_of(client))
    claim(client, TRAINER, code_of(client))
    paid_for(db, NEW_BARN, days=70)
    paid_for(db, TR_BARN, days=65)
    grants[1]["raise_for"] = {NEW_OWNER}
    out = run(client)
    assert out["error"] == 1 and out["credited"] == 1
    stuck = db.referrals.find_one({"referred_account_id": NEW_BARN})
    assert stuck["status"] == "pending" and stuck.get("last_error_at")
    grants[1]["raise_for"] = set()
    assert run(client)["credited"] == 1


def test_each_side_sees_only_its_own_credit(client, isolated_app_database, enabled, grants):
    db = seed(isolated_app_database)
    claim(client, NEW_OWNER, code_of(client))
    paid_for(db, NEW_BARN, days=70)
    grants[1]["referee"] = "held_no_billing_source"
    run(client)
    theirs = client.get("/api/me/referrals", headers=h(REFERRER)).json()["items"]
    mine = client.get("/api/me/referrals", headers=h(NEW_OWNER)).json()["items"]
    assert [i["your_credit"] for i in theirs] == ["granted"] and "your_side" not in theirs[0]
    assert [i["your_credit"] for i in mine] == ["held_no_billing_source"]


def test_a_referral_that_never_qualifies_is_closed(client, isolated_app_database, enabled, grants):
    db = seed(isolated_app_database)
    claim(client, NEW_OWNER, code_of(client))
    db.referrals.update_one({"referred_account_id": NEW_BARN}, {"$set": {"created_at": ago(200)}})
    assert run(client)["expired"] == 1
    assert db.referrals.find_one({"referred_account_id": NEW_BARN})["void_reason"] == "never_qualified"


def test_until_a_credit_is_given_a_refund_still_holds_it_back(client, isolated_app_database, enabled, grants):
    db = seed(isolated_app_database)
    claim(client, NEW_OWNER, code_of(client))
    paid_for(db, NEW_BARN, days=70)
    grants[1].update({"referrer": "off", "referee": "off"})                 # Finance switched off: nothing final
    assert run(client)["retry"] == 1
    db.subscription_payment_ledger.insert_one({"account_id": NEW_BARN, "kind": "refunded", "at": ago(1),
                                               "source": "stripe", "refs": {}})
    grants[1].update({"referrer": "granted", "referee": "granted"})
    assert run(client)["not_yet"] == 1 and len(grants[0]) == 2               # no credit after the refund


def provider_account():
    from core.billing_workspace import personal_workspace_id
    return personal_workspace_id({"id": FARRIER, "role": "farrier", "barn_id": FARR_BARN})


def test_a_new_provider_claims_as_a_provider_and_both_sides_get_months(
        client, isolated_app_database, enabled, grants):
    db = seed(isolated_app_database)   # founder P1b: provider referrals, the same months, never cash
    made = claim(client, FARRIER, code_of(client))
    assert made.status_code == 201 and made.json()["referred_kind"] == "provider"
    row = db.referrals.find_one({"referred_user_id": FARRIER})
    assert row["referred_account_id"] == provider_account()      # where the provider's own plan is billed
    paid_for(db, provider_account(), days=70)
    assert run(client)["credited"] == 1
    assert sorted((c["beneficiary_role"], c["beneficiary_user_id"], c["referred_kind"]) for c in grants[0]) == [
        ("referee", FARRIER, "provider"), ("referrer", REFERRER, "provider")]


def test_a_provider_who_signed_up_long_ago_or_a_vet_cannot_claim(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    code = code_of(client)
    assert claim(client, VET, code).status_code == 403                          # vets stay excluded
    db.users.update_one({"id": FARRIER}, {"$set": {"created_at": ago(40)}})
    assert claim(client, FARRIER, code).status_code == 409


def test_a_vet_reaching_only_the_provider_path_is_still_excluded(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)   # a new vet with no barn of their own: the provider branch, then _excluded
    code = code_of(client)
    db.users.insert_one({"id": "rf-new-vet", "barn_id": FARR_BARN, "role": "service_provider",
                         "profile_type": "veterinarian_equine", "full_name": "New Vet", "email": "nv@example.invalid",
                         "email_verified": True, "account_status": "active", "role_status": "active",
                         "created_at": ago(3)})
    ROLES["rf-new-vet"] = ("service_provider", FARR_BARN)
    try:
        assert claim(client, "rf-new-vet", code).status_code == 403
    finally:
        ROLES.pop("rf-new-vet")
    assert db.referrals.count_documents({"referred_user_id": "rf-new-vet"}) == 0


def test_the_account_page_learns_what_to_offer_and_reading_it_makes_no_code(client, isolated_app_database, enabled):
    """frontend/src/components/ReferralCard.jsx reads these on page load."""
    db = seed(isolated_app_database)
    offers = lambda uid: {k: v for k, v in client.get("/api/me/referrals", headers=h(uid)).json().items()  # noqa: E731
                          if k != "items"}
    assert offers(NEW_OWNER) == {"can_refer": True, "can_claim": True}       # opened a barn three days ago
    assert offers(TRAINER) == {"can_refer": True, "can_claim": True}         # a new trainer's own workspace
    assert offers(FARRIER) == {"can_refer": True, "can_claim": True}         # a new non-vet provider
    assert offers(REFERRER) == {"can_refer": True, "can_claim": False}       # an old barn: past the claim window
    assert offers(ELDER) == {"can_refer": True, "can_claim": False}
    assert offers(VET) == {"can_refer": False, "can_claim": False}           # vets are excluded until the state check
    assert offers(KID) == {"can_refer": False, "can_claim": False}           # no codes for minors
    assert db.referral_codes.count_documents({}) == 0                        # the page made none
    code = client.get("/api/me/referral-code", headers=h(REFERRER)).json()["code"]
    assert client.post("/api/me/referral", headers=h(NEW_OWNER), json={"code": code.lower() + " "}).status_code == 201
    assert offers(NEW_OWNER) == {"can_refer": True, "can_claim": False}      # one referral per account
    [row] = client.get("/api/me/referrals", headers=h(REFERRER)).json()["items"]
    assert {"id", "referred_kind", "status", "your_credit", "you_are"} <= set(row)   # what the card reads
    assert "referred_user_id" not in row and "referred_account_id" not in row


def test_an_active_barn_role_never_lifts_a_persons_own_exclusion(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.update_one({"id": VET}, {"$set": {"provider_type": "veterinarian", "role": "service_provider"}})
    db.barns.insert_one({"id": "rf-second", "name": "Second", "status": "active", "created_at": ago(400),
                         "created_by": "someone-else"})
    db.account_memberships.insert_one({"id": "m-vet-2", "user_id": VET, "account_id": "rf-second", "barn_id": "rf-second",
                                       "account_type": "facility", "role": "horse_owner", "role_status": "active",
                                       "membership_status": "active"})
    as_owner = {"Authorization": "Bearer " + create_token(VET, "horse_owner", "rf-second"), "X-Active-Barn": "rf-second"}
    assert client.get("/api/me/referral-code", headers=as_owner).status_code == 403
    body = client.get("/api/me/referrals", headers=as_owner).json()
    assert body["can_refer"] is False and body["can_claim"] is False
    assert db.referral_codes.count_documents({}) == 0

