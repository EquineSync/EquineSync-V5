"""Payment before access for a self-serve barn owner and trainer (founder's 21m; core/paywall_gate.py).

Founder: "we need to collect payment info before access is granted" (10 Nov 2026); "21m start at 78" (15 Nov 2026).
Promotion 78 also ends the sign-up review for barns and trainers, so without this a public sign-up in those roles
would reach the product with no card. The gate that covers self-serve horse owners covers them too, role by role,
when ``PAYWALL_GATE_ROLES`` names the role. With the setting empty nothing changes: tests/test_paywall_gate.py holds
that, and it runs with the setting unset.

The real app over a real MongoDB; synthetic people only. Helpers are the horse-owner gate's own.
"""
from __future__ import annotations

import uuid

import pytest

from core import barn_joining
from core import paywall_gate as gate
from core.auth import create_token, hash_pwd
from core.billing_workspace import personal_workspace_id
from test_paywall_gate import PRODUCT, _owner, _paid, _payment, _signup, _signup_response

BOTH = "barn_owner,trainer"
BARN_PLANS = ("starter_barn", "advanced_barn", "elite_barn")
TRAINER_PLANS = ("trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50")


def _switch(monkeypatch, value=BOTH):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    if value is None:
        monkeypatch.delenv(gate.ROLES_ENV, raising=False)
    else:
        monkeypatch.setenv(gate.ROLES_ENV, value)


def _barn_owner(**over):
    return _owner(**{"role": "barn_owner", "subscription_plan_code": "starter_barn", **over})


def _trainer(**over):
    return _owner(**{"role": "trainer", "subscription_plan_code": "trainer_no_lesson", **over})


# --- who the gate applies to (pure) -------------------------------------------------------------------------------

_WHO = [
    # Named in the setting: every plan of the role's own family.
    *[(f"barn_owner_{plan}", BOTH, _barn_owner(subscription_plan_code=plan), True) for plan in BARN_PLANS],
    *[(f"trainer_{plan}", BOTH, _trainer(subscription_plan_code=plan), True) for plan in TRAINER_PLANS],
    # Not named: as before.
    ("unset_barn_owner", None, _barn_owner(), False),
    ("unset_trainer", None, _trainer(), False),
    ("empty_barn_owner", "", _barn_owner(), False),
    ("only_barn_owner_trainer", "barn_owner", _trainer(), False),
    ("only_barn_owner_barn_owner", "barn_owner", _barn_owner(), True),
    ("only_trainer_barn_owner", "trainer", _barn_owner(), False),
    ("only_trainer_trainer", "trainer", _trainer(), True),
    # Read as a person would type it.
    ("typed_loosely_trainer", " Trainer , BARN_OWNER ", _trainer(), True),
    ("typed_loosely_barn_owner", " Trainer , BARN_OWNER ", _barn_owner(), True),
    # Other separators, quotes and a hyphen are forgiven: a setting that plainly names a role covers it.
    ("semicolon", "barn_owner;trainer", _trainer(), True),
    ("space", "barn_owner trainer", _barn_owner(), True),
    ("new_line", "barn_owner\ntrainer", _trainer(), True),
    ("quoted", '"barn_owner,trainer"', _barn_owner(), True),
    ("single_quoted", "'trainer'", _trainer(), True),
    ("hyphen", "barn-owner", _barn_owner(), True),
    # What names no role covers nobody (and is reported: see the readiness probe's test).
    ("everything", "all", _barn_owner(), False),
    ("star", "*", _trainer(), False),
    ("plural", "barn_owner,trainers", _trainer(), False),
    ("plural_keeps_the_other", "barn_owner,trainers", _barn_owner(), True),
    # A name the gate has no plans for covers nobody, and does not stop the names beside it.
    ("unknown_name_provider", "service_provider,trainer",
     _owner(role="service_provider", subscription_plan_code="service_provider_premium"), False),
    ("unknown_name_beside_trainer", "service_provider,trainer", _trainer(), True),
    ("unknown_name_alone", "everyone", _trainer(), False),
    # Horse owners are covered whatever the setting says, and only on their own plans.
    ("owner_with_setting", BOTH, _owner(), True),
    ("owner_empty_setting", "", _owner(), True),
    ("owner_on_a_barn_plan", BOTH, _owner(subscription_plan_code="starter_barn"), False),
    # The same never-gated cases as a horse owner's.
    ("barn_owner_free_plan", BOTH, _barn_owner(subscription_plan_code="free"), False),     # from before the setting
    ("barn_owner_trainer_plan", BOTH, _barn_owner(subscription_plan_code="trainer_no_lesson"), False),
    ("trainer_owner_plan", BOTH, _trainer(subscription_plan_code="individual_owner"), False),
    ("barn_owner_in_their_barn", BOTH, _barn_owner(barn_id="barn-they-created"), False),   # the barn's rules apply
    ("trainer_in_a_barn", BOTH, _trainer(barn_id="barn-that-invited-them"), False),
    ("trainer_invited", BOTH, _trainer(signup_source="invite"), False),
    ("barn_owner_legacy", BOTH, _barn_owner(signup_source=None), False),
    # An account a platform administrator set up with a free period (free-period slice 2) is read as a sign-up is, no
    # wider: covered for the same roles under the same setting (the lead on #1928, 7648678475, open point 1).
    ("barn_owner_set_up", BOTH, _barn_owner(signup_source="admin_setup"), True),
    ("trainer_set_up", BOTH, _trainer(signup_source="admin_setup"), True),
    ("barn_owner_set_up_role_not_named", "trainer", _barn_owner(signup_source="admin_setup"), False),
    ("trainer_set_up_role_not_named", "barn_owner", _trainer(signup_source="admin_setup"), False),
    ("trainer_set_up_setting_unset", None, _trainer(signup_source="admin_setup"), False),
    ("barn_owner_set_up_in_their_barn", BOTH,
     _barn_owner(signup_source="admin_setup", barn_id="barn-they-created"), False),
    ("trainer_source_misspelt", BOTH, _trainer(signup_source="admin-setup"), False),
    ("trainer_no_workspace", BOTH, _trainer(workspace=None), False),
    ("barn_owner_platform_staff", BOTH, _barn_owner(platform_role="billing_admin"), False),
    ("trainer_unknown_platform_role", BOTH, _trainer(platform_role="hacker"), True),       # no exemption
]


@pytest.mark.parametrize("switch,user,applies", [row[1:] for row in _WHO], ids=[row[0] for row in _WHO])
def test_the_setting_names_the_roles_the_gate_also_covers(switch, user, applies, monkeypatch):
    _switch(monkeypatch, switch)
    assert gate.applies_to(user) is applies


def test_the_off_switch_turns_the_gate_off_for_every_role(monkeypatch):
    _switch(monkeypatch)
    monkeypatch.setenv(gate.DISABLE_ENV, "1")
    assert gate.applies_to(_barn_owner()) is False and gate.applies_to(_trainer()) is False
    assert gate.refuses_signup_tier("trainer", "free", None) is False
    assert gate.default_signup_tier("barn_owner", None) == "free"


# --- the real app ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("role,tier", [("barn_owner", "starter_barn"), ("trainer", "trainer_lesson_15")])
def test_a_self_serve_barn_owner_or_trainer_pays_before_access(client, isolated_app_database, monkeypatch, role, tier):
    _switch(monkeypatch)
    user, headers = _signup(client, role=role, tier=tier)
    refused = client.get(PRODUCT, headers=headers)
    assert refused.status_code == 402 and refused.json()["detail"] == gate.DETAIL
    assert client.post("/api/horses", json={"name": "Hay"}, headers=headers).status_code == 402
    me = client.get("/api/auth/me", headers=headers).json()
    assert me["payment_required"] is True and me["barn_plan_required"] is False     # a plan of their own, not a barn's
    # What they need to pay, and to leave, stays open.
    for path in ("/api/billing/plans", "/api/subscriptions/me", "/api/account/export"):
        assert client.get(path, headers=headers).status_code != 402, path
    # The plan chosen at sign-up is the one their own account awaits payment for, with the trial its Checkout
    # carries: the card is asked for there, and a trial counts as paid. (A trainer's Subscription page shows this as
    # the pay card; a barn owner's shows the barn plans to choose from, their workspace being the barn they manage.)
    mine = client.get("/api/subscriptions/me", params={"scope": "own"}, headers=headers).json()
    assert mine["subscription"] is None and mine["account"]["plan_awaiting_payment"] == tier
    assert mine["account"]["awaiting_trial_days"] == 14
    _paid(isolated_app_database, user, status="trialing", plan=tier)
    assert client.get(PRODUCT, headers=headers).status_code != 402
    assert client.get("/api/auth/me", headers=headers).json()["payment_required"] is False


def test_the_same_sign_ups_are_let_in_while_the_setting_does_not_name_them(client, isolated_app_database, monkeypatch):
    _switch(monkeypatch, "trainer")
    _, headers = _signup(client, role="barn_owner", tier="starter_barn")
    assert client.get(PRODUCT, headers=headers).status_code != 402
    assert client.get("/api/auth/me", headers=headers).json()["payment_required"] is False
    _, headers = _signup(client, role="trainer", tier="trainer_no_lesson")
    assert client.get(PRODUCT, headers=headers).status_code == 402


def test_an_unpaid_barn_owner_cannot_create_the_barn_and_a_paid_one_can(client, isolated_app_database, monkeypatch):
    """Creating a barn puts the person in that barn, where this gate no longer reads them: it must not be a way in."""
    _switch(monkeypatch)
    user, headers = _signup(client, role="barn_owner", tier="starter_barn")
    barn = {"name": "Escape Stables", "facility_type": "boarding"}
    made = client.post("/api/barn-access/create", json=barn, headers=headers)
    assert made.status_code == 402 and made.json()["detail"]["code"] == "payment_required", made.text
    assert isolated_app_database.users.find_one({"id": user["id"]})["barn_id"] == personal_workspace_id(user)
    _paid(isolated_app_database, user, status="trialing", plan="starter_barn")
    made = client.post("/api/barn-access/create", json={**barn, "name": "Paid Stables"}, headers=headers)
    assert made.status_code == 201, made.text
    assert client.get("/api/auth/me", headers=headers).json()["payment_required"] is False


def test_a_trial_that_ended_unpaid_is_refused_again(client, isolated_app_database, monkeypatch):
    _switch(monkeypatch)
    user, headers = _signup(client, role="trainer", tier="trainer_no_lesson")
    _paid(isolated_app_database, user, status="canceled", plan="trainer_no_lesson", pointer=False)
    assert client.get(PRODUCT, headers=headers).status_code == 402


# --- sign-up: a plan of the role's own family, never a free one ---------------------------------------------------

@pytest.mark.parametrize("role,tier", [
    ("trainer", "free"), ("trainer", "service_provider_free"), ("trainer", "starter_barn"),
    ("trainer", "individual_owner"), ("trainer", "trainer_provider"),
    ("barn_owner", "free"), ("barn_owner", "trainer_no_lesson"), ("barn_owner", "private_owner_plus"),
    ("barn_owner", "barn_facility"),
])
def test_a_covered_role_cannot_sign_up_on_a_free_or_another_roles_plan(client, isolated_app_database, monkeypatch,
                                                                       role, tier):
    _switch(monkeypatch)
    r = _signup_response(client, role=role, tier=tier)
    assert r.status_code == 422 and r.json()["detail"] == gate.signup_detail(role), r.text
    assert isolated_app_database.users.count_documents({"role": role}) == 0


@pytest.mark.parametrize("role,plans", [("barn_owner", BARN_PLANS), ("trainer", TRAINER_PLANS)])
def test_a_covered_role_signs_up_on_any_plan_of_its_own(client, isolated_app_database, monkeypatch, role, plans):
    _switch(monkeypatch)
    for tier in plans:
        user, _ = _signup(client, role=role, tier=tier)
        row = isolated_app_database.users.find_one({"id": user["id"]})
        assert (row["subscription_plan_code"], row["subscription_status"]) == (tier, "pending_payment")


@pytest.mark.parametrize("role,default", [("barn_owner", "starter_barn"), ("trainer", "trainer_no_lesson")])
def test_a_covered_role_that_names_no_plan_gets_the_pages_default_and_pays_before_access(
        client, isolated_app_database, monkeypatch, role, default):
    _switch(monkeypatch)
    user, headers = _signup(client, role=role, tier=None)
    row = isolated_app_database.users.find_one({"id": user["id"]})
    assert (row["subscription_plan_code"], row["subscription_status"]) == (default, "pending_payment")
    assert client.get(PRODUCT, headers=headers).status_code == 402


def test_sign_up_is_as_before_for_a_role_the_setting_does_not_name(client, isolated_app_database, monkeypatch):
    _switch(monkeypatch, None)
    for role in ("barn_owner", "trainer"):
        user, headers = _signup(client, role=role, tier=None)
        assert isolated_app_database.users.find_one({"id": user["id"]})["subscription_plan_code"] == "free"
        assert _signup_response(client, role=role, tier="free").status_code == 200
        assert client.get(PRODUCT, headers=headers).status_code != 402


def test_the_sign_up_rules_role_by_role(monkeypatch):
    _switch(monkeypatch)
    for role, plans, default in (("barn_owner", BARN_PLANS, "starter_barn"),
                                 ("trainer", TRAINER_PLANS, "trainer_no_lesson")):
        assert all(gate.refuses_signup_tier(role, plan, None) is False for plan in plans)
        assert gate.refuses_signup_tier(role, "free", None) is True
        assert gate.refuses_signup_tier(role, " FREE ", None) is True
        assert gate.default_signup_tier(role, None) == default
        assert default in plans
    # A horse owner's rules are untouched, a limited trial included.
    assert gate.refuses_signup_tier("horse_owner", "free", "limited_trial_prospective_owner") is False
    assert gate.default_signup_tier("horse_owner", "limited_trial_prospective_owner") == "free"
    assert gate.default_signup_tier("horse_owner", None) == gate.DEFAULT_OWNER_PLAN
    # Roles the gate has no plans for.
    for role in ("rider", "parent", "service_provider"):
        assert gate.refuses_signup_tier(role, "free", None) is False and gate.default_signup_tier(role, None) == "free"
    _switch(monkeypatch, None)
    assert gate.refuses_signup_tier("trainer", "free", None) is False
    assert gate.default_signup_tier("barn_owner", None) == "free"


def test_the_refusal_names_the_kind_of_plan_to_choose():
    """One code for the app; the sentence says which plans, and promises no trial (an earlier plan means none)."""
    assert gate.signup_detail("horse_owner") == gate.SIGNUP_DETAIL
    assert gate.signup_detail("barn_owner") == {
        "code": "plan_required", "message": "Choose a barn plan to create your account."}
    assert gate.signup_detail(" Trainer ") == {
        "code": "plan_required", "message": "Choose a trainer plan to create your account."}
    assert gate.signup_detail("rider") == gate.SIGNUP_DETAIL and gate.signup_detail(None) == gate.SIGNUP_DETAIL
    for role in ("horse_owner", "barn_owner", "trainer"):
        assert "trial" not in gate.signup_detail(role)["message"].lower()


# --- checkout: paying stays open, the free plan is not a way round ------------------------------------------------

@pytest.mark.parametrize("role,tier", [("barn_owner", "starter_barn"), ("trainer", "trainer_no_lesson")])
def test_checkout_never_finalizes_free_for_a_covered_role(client, isolated_app_database, monkeypatch, role, tier):
    _switch(monkeypatch)
    user, headers = _signup(client, role=role, tier=tier)
    body = {"billing_cycle": "monthly", "origin_url": "http://localhost:3000"}
    paid = client.post("/api/subscriptions/checkout", headers=headers, json={**body, "plan_tier_code": tier})
    assert paid.status_code not in (402, 403, 422), paid.text   # no Stripe here; paying for their plan is not refused
    free = client.post("/api/subscriptions/checkout", headers=headers, json={**body, "plan_tier_code": "free"})
    assert free.status_code == 422 and free.json()["detail"] == gate.signup_detail(role), free.text
    assert isolated_app_database.subscriptions.count_documents({"barn_id": personal_workspace_id(user)}) == 0
    assert client.get("/api/auth/me", headers=headers).json()["payment_required"] is True


@pytest.mark.parametrize("tier", ["individual_owner", "private_owner_plus", "trainer_no_lesson", "trainer_lesson_50",
                                  "service_provider_premium"])
def test_checkout_sells_a_covered_barn_owner_no_plan_of_another_family(client, isolated_app_database, monkeypatch, tier):
    """A barn owner holds the barn's management permission, which lets them start any paid plan; any paid plan in
    force counts as paid. The $14.99 owner plan would have opened the product and barn creation (independent review,
    15 Nov 2026)."""
    _switch(monkeypatch)
    user, headers = _signup(client, role="barn_owner", tier="starter_barn")
    body = {"billing_cycle": "monthly", "origin_url": "http://localhost:3000", "plan_tier_code": tier}
    refused = client.post("/api/subscriptions/checkout", headers=headers, json=body)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == {"code": "plan_required",
                                        "message": "Choose a barn plan to start using EquineSync."}
    # A tier nobody sells is still told so, not told to choose a barn plan.
    unknown = client.post("/api/subscriptions/checkout", headers=headers, json={**body, "plan_tier_code": "platinum"})
    assert unknown.status_code == 400, unknown.text
    assert isolated_app_database.subscriptions.count_documents({"barn_id": personal_workspace_id(user)}) == 0
    # The same press is not refused this way while the setting does not name the role.
    _switch(monkeypatch, None)
    assert client.post("/api/subscriptions/checkout", headers=headers, json=body).status_code != 422


def test_which_plans_checkout_refuses_an_account_the_gate_covers(monkeypatch):
    _switch(monkeypatch)
    for user, family in ((_barn_owner(), BARN_PLANS), (_trainer(), TRAINER_PLANS),
                         (_owner(), ("individual_owner", "private_owner_plus"))):
        for tier in (*BARN_PLANS, *TRAINER_PLANS, "individual_owner", "private_owner_plus", "service_provider_premium"):
            assert gate.checkout_refuses_tier(user, tier) is (tier not in family), (user["role"], tier)
        assert gate.checkout_refuses_tier(user, f" {family[0].upper()} ") is False
    # An account the gate does not cover is refused nothing here: in a barn, invited, or with the setting unset.
    assert gate.checkout_refuses_tier(_barn_owner(barn_id="barn-they-created"), "individual_owner") is False
    assert gate.checkout_refuses_tier(_trainer(signup_source="invite"), "starter_barn") is False
    assert gate.checkout_refuses_tier(None, "starter_barn") is False
    _switch(monkeypatch, None)
    assert gate.checkout_refuses_tier(_barn_owner(), "individual_owner") is False
    assert gate.checkout_detail("trainer")["message"] == "Choose a trainer plan to start using EquineSync."
    assert gate.checkout_detail("horse_owner")["message"] == "Choose an owner plan to start using EquineSync."


def test_what_the_gate_covers_is_read_back_with_any_name_it_did_not_recognise(client, monkeypatch):
    """A mistyped role name covers nobody and nothing else says so. The keyless readiness probe reports the roles
    covered and the names in the setting that have no plans (those shaped like a role name, ten at most, and a count
    of the rest), so the setting can be read back after a build."""
    _switch(monkeypatch, "barn_owner, trainers; Service-Provider horse_owner")
    told = {"off": False, "roles": ["barn_owner", "horse_owner"], "unrecognised": ["service_provider", "trainers"],
            "unrecognised_not_shown": 0}
    assert gate.snapshot() == told
    assert client.get("/api/health/ready").json()["payment_before_access"] == told
    assert "payment_before_access" not in client.get("/api/health").json()
    _switch(monkeypatch, BOTH)
    assert gate.snapshot() == {"off": False, "roles": ["barn_owner", "horse_owner", "trainer"], "unrecognised": [],
                               "unrecognised_not_shown": 0}
    _switch(monkeypatch, None)
    assert gate.snapshot() == {"off": False, "roles": ["horse_owner"], "unrecognised": [], "unrecognised_not_shown": 0}
    monkeypatch.setenv(gate.ROLES_ENV, "trainer,nobody")
    monkeypatch.setenv(gate.DISABLE_ENV, "1")
    assert gate.snapshot() == {"off": True, "roles": [], "unrecognised": ["nobody"], "unrecognised_not_shown": 0}


def test_checkout_still_finalizes_free_for_a_role_the_setting_does_not_name(client, isolated_app_database, monkeypatch):
    _switch(monkeypatch, None)
    user, headers = _signup(client, role="trainer", tier="trainer_no_lesson")
    free = client.post("/api/subscriptions/checkout", headers=headers,
                       json={"billing_cycle": "monthly", "origin_url": "http://localhost:3000", "plan_tier_code": "free"})
    assert free.status_code == 200 and free.json()["url"] is None, free.text


# --- a barn made by sign-up, once it exists (lead's rulings, 15 Nov 2026) -----------------------------------------
# A barn with no plan in force is restricted by nothing else (the facility gate stops a disabled barn and one in
# dunning; plan limits only warn), so "payment before access" would end in free use: start a trial, create the barn,
# cancel before the first charge. One rule, read from the barn: made by self-serve sign-up, as a barn owner or a
# horse owner, it needs a barn plan in force or once paid for. While it has none, its management is refused, its
# creator included while they manage it. Staff and members are not read, a demoted creator among them. A horse owner, who could create a barn on the owner plan, can no longer
# create one; a barn they made before is read like any other.

def _in_a_barn(**over):
    """Someone standing in a barn as its manager, who created it as a barn owner."""
    base = {"id": "u-creator", "role": "barn_manager", "signup_source": "marketplace", "workspace": "barn",
            "created_barn_as_role": "barn_owner", "barn_id": "barn-they-created"}
    base.update(over)
    return base


_COULD_BE_REFUSED = [
    ("creator_and_manager", BOTH, _in_a_barn(), True),
    ("only_barn_owner_named", "barn_owner", _in_a_barn(), True),
    ("a_manager_who_created_nothing", BOTH, _in_a_barn(created_barn_as_role=None, signup_source="invite"), True),
    ("an_admin", BOTH, _in_a_barn(role="admin", created_barn_as_role=None), True),
    # An account made by accepting an invite has no workspace on its row (routes/invites.py).
    ("a_manager_invited_as_a_new_account", BOTH,
     {"id": "u-invited", "role": "barn_manager", "barn_id": "barn-they-created", "via_invite_id": "inv_1"}, True),
    ("a_creator_demoted_to_staff", BOTH, _in_a_barn(role="groom"), False),         # staff, like any other
    ("created_as_a_horse_owner", BOTH, _in_a_barn(created_barn_as_role="horse_owner"), True),
    ("created_as_a_trainer", BOTH, _in_a_barn(created_barn_as_role="trainer"), True),     # the barn's read says no
    ("setting_unset", None, _in_a_barn(), False),
    ("only_trainer_named", "trainer", _in_a_barn(), False),
    ("staff_who_created_nothing", BOTH, _in_a_barn(role="groom", created_barn_as_role=None), False),
    ("a_member_who_created_nothing", BOTH, _in_a_barn(role="horse_owner", created_barn_as_role=None), False),
    ("in_their_own_workspace", BOTH, _in_a_barn(workspace="private"), False),
    ("standing_in_their_own_account", BOTH, _in_a_barn(barn_id=personal_workspace_id({"id": "u-creator"})), False),
    ("platform_staff", BOTH, _in_a_barn(platform_role="billing_admin"), False),
    ("no_barn", BOTH, _in_a_barn(barn_id=None), False),
    ("nobody", BOTH, None, False),
]


@pytest.mark.parametrize("source,role,covered", [
    ("marketplace", "barn_owner", True), ("admin_setup", "barn_owner", True), ("admin_setup", "horse_owner", True),
    ("admin_setup", "trainer", False), ("invite", "barn_owner", False), (None, "barn_owner", False),
    ("admin-setup", "barn_owner", False)])
def test_a_barn_its_creator_was_set_up_for_is_covered_as_a_sign_ups_is(source, role, covered):
    """The barn rule's creator: a public sign-up, or an account a platform administrator set up (free-period slice 2),
    who made it as a barn owner or a horse owner."""
    assert gate._covered_creator({"signup_source": source, "created_barn_as_role": role}) is covered


@pytest.mark.parametrize("switch,user,could", [row[1:] for row in _COULD_BE_REFUSED],
                         ids=[row[0] for row in _COULD_BE_REFUSED])
def test_who_the_barn_rule_reads_at_all(switch, user, could, monkeypatch):
    """The pure half: for everyone else nothing is read. Whether this barn is covered is the barn's to say."""
    _switch(monkeypatch, switch)
    assert gate.barn_rule_may_apply(user) is could
    if user:
        assert gate.applies_to(user) is False          # never both: this person is in a barn


def test_the_off_switch_turns_the_barn_rule_off(monkeypatch):
    _switch(monkeypatch)
    monkeypatch.setenv(gate.DISABLE_ENV, "1")
    assert gate.barn_rule_may_apply(_in_a_barn()) is False


def test_platform_staff_are_exempt_by_one_check_shared_by_both_rules():
    """The exemption is reviewed where it is written (tests/test_privileged_session_p01d.py counts it per file): the
    barn rule calls the same check as the self-serve rule, it does not write a second one."""
    import inspect
    source = inspect.getsource(gate)
    assert source.count("not in PLATFORM_ROLES") == 1
    assert source.count("return _not_platform_staff(user)") == 2


def _created_barn(client, db, monkeypatch, role="barn_owner", tier="starter_barn", named=BOTH):
    """A public sign-up who paid (a trial counts) and created their barn, through the real routes, while the setting
    names ``named``. It names both roles once the barn exists."""
    _switch(monkeypatch, named)
    user, headers = _signup(client, role=role, tier=tier)
    _paid(db, user, status="trialing", plan=tier)
    # As the checkout webhook stores a plan: with its buyer, which is how the move to the barn knows whose it is.
    db.subscriptions.update_many({"barn_id": personal_workspace_id(user)}, {"$set": {"owner_user_id": user["id"]}})
    made = client.post("/api/barn-access/create", json={"name": "Oak Hill", "facility_type": "boarding"}, headers=headers)
    assert made.status_code == 201, made.text
    _switch(monkeypatch)
    return user, headers, made.json()["barn"]["id"]


def _plan_ends_unpaid(db, barn_id):
    """As the webhooks leave a trial cancelled before its first charge: the row ended, the barn's pointer cleared."""
    assert db.subscriptions.update_many({"barn_id": barn_id}, {"$set": {"status": "canceled"}}).modified_count == 1
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": None}})


def _joins(db, barn_id, role):
    """Another account in the barn, with the fields accepting an invite as a NEW account writes (routes/invites.py):
    no ``workspace`` and no sign-up source. test_a_second_manager_who_accepts_the_creators_invite_is_refused_too
    takes a real invite through the routes."""
    uid = f"u_{uuid.uuid4().hex[:10]}"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": f"Barn {role}", "role": role,
                         "barn_id": barn_id, "password_hash": hash_pwd("securepass1"), "via_invite_id": f"inv_{uid}"})
    return {"Authorization": f"Bearer {create_token(uid, role, barn_id)}"}


READ_WITHOUT_THE_FACILITY_GATE = "/api/dashboard/summary"   # behind core.tenancy's second gate only (test_paywall_read_gate)


def _refused(client, headers):
    """Refused by the gate at both of its places in core.tenancy (a router behind the facility gate; a read on a
    router mounted without it), nothing can be recorded, and the app is told."""
    behind, without = client.get(PRODUCT, headers=headers), client.get(READ_WITHOUT_THE_FACILITY_GATE, headers=headers)
    return (behind.status_code == 402 and behind.json()["detail"] == gate.DETAIL
            and without.status_code == 402 and without.json()["detail"] == gate.DETAIL
            and client.post("/api/horses", json={"name": "Hay"}, headers=headers).status_code == 402
            and _me(client, headers) == (True, True))


def _me(client, headers):
    """What the app is told: (payment required, and it is the barn that needs a plan)."""
    me = client.get("/api/auth/me", headers=headers).json()
    return me["payment_required"], me["barn_plan_required"]


def _let_in(client, headers):
    return (client.get(PRODUCT, headers=headers).status_code != 402
            and client.get(READ_WITHOUT_THE_FACILITY_GATE, headers=headers).status_code != 402
            and _me(client, headers) == (False, False))


def test_a_barn_that_has_never_paid_refuses_its_management_the_creator_included(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    user, headers, barn_id = _created_barn(client, db, monkeypatch)
    plan = db.subscriptions.find_one({"barn_id": barn_id})
    assert plan["status"] == "trialing" and plan["plan_tier_code"] == "starter_barn"      # the plan went to the barn
    second_manager, groom = _joins(db, barn_id, "barn_manager"), _joins(db, barn_id, "groom")
    assert _let_in(client, headers) and _let_in(client, second_manager) and _let_in(client, groom)

    _plan_ends_unpaid(db, barn_id)
    assert _refused(client, headers)
    # Handing the barn to a second manager opens nothing: the rule reads the barn, not only its creator.
    assert _refused(client, second_manager)
    assert _refused(client, _joins(db, barn_id, "admin"))
    # What they need to pay, and to leave, stays open.
    for path in ("/api/billing/plans", "/api/subscriptions/me", "/api/account/export"):
        assert client.get(path, headers=headers).status_code != 402, path
        assert client.get(path, headers=second_manager).status_code != 402, path
    # The barn's staff and members are not read by this rule.
    assert _let_in(client, groom) and _let_in(client, _joins(db, barn_id, "horse_owner"))
    # A creator who is demoted is staff there like any other, and staff are not read (founder, 15 Nov 2026,
    # 21m-members: "managers only"). They can no longer manage the barn or change its plan.
    db.users.update_one({"id": user["id"]}, {"$set": {"role": "groom"}})
    assert _let_in(client, headers)
    db.users.update_one({"id": user["id"]}, {"$set": {"role": "barn_manager"}})
    assert _refused(client, headers)

    # A barn plan in force again (a trial counts) lets them all back in.
    db.subscriptions.insert_one({"id": "sub_back", "barn_id": barn_id, "status": "trialing",
                                 "plan_tier_code": "advanced_barn", "stripe_subscription_id": "sub_stripe_back"})
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": "sub_back"}})
    assert _let_in(client, headers) and _let_in(client, second_manager)


def test_a_second_manager_who_accepts_the_creators_invite_is_refused_too(client, isolated_app_database, monkeypatch):
    """The way a co-manager really arrives: the creator invites an address during the trial, and that person accepts
    as a new account. Their row has no ``workspace``; the rule missed them, and the barn was used free through them
    (independent review, 15 Nov 2026)."""
    from urllib.parse import parse_qs, urlparse
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = isolated_app_database
    _, headers, barn_id = _created_barn(client, db, monkeypatch)
    email = f"partner_{uuid.uuid4().hex[:8]}@example.com"
    invite = client.post("/api/invites", headers=headers, json={"email": email, "role": "barn_manager", "full_name": "Partner"})
    assert invite.status_code in (200, 201), invite.text
    token = parse_qs(urlparse(invite.json()["dev_accept_url"]).query)["token"][0]
    accepted = client.post("/api/invites/accept", json={"token": token, "password": "securepass1", "full_name": "Partner"})
    assert accepted.status_code == 200, accepted.text
    partner = {"Authorization": f"Bearer {accepted.json()['token']}"}
    row = db.users.find_one({"email": email})
    assert (row["role"], row["barn_id"]) == ("barn_manager", barn_id) and "workspace" not in row
    assert _let_in(client, partner)
    _plan_ends_unpaid(db, barn_id)
    assert _refused(client, headers) and _refused(client, partner)


def test_a_horse_owner_cannot_create_a_barn_while_barn_owners_are_named(client, isolated_app_database, monkeypatch):
    """A horse owner may create a barn (core.barn_joining.CREATOR_ROLES). On the owner plan the barn would cost the
    price of an owner plan, or nothing once its trial was cancelled; and creating it moves their home to the barn
    for good, away from the workspace their owner plan is for. So the route and the editor command refuse, with
    words of their own, before anything is written, and the screen is told not to offer it."""
    db = isolated_app_database
    _switch(monkeypatch)
    barn = {"name": "Owner's Stables", "facility_type": "boarding"}
    for paid in (False, True):                     # the same answer whether or not they have paid: paying changes nothing
        user, headers = _signup(client)
        if paid:
            _paid(db, user)
        access = client.get("/api/barn-access", headers=headers).json()
        assert access["can_create_barn"] is False
        assert access["cannot_create_barn_note"] == gate.HORSE_OWNER_BARN_DETAIL["message"]
        # Since 21n (#1526) a barn's invitation is the only way in: nobody asks to join, and the page is told so.
        assert (access["can_request_to_join"], access["join_by_invitation_note"]) == (
            False, barn_joining.JOIN_BY_INVITATION)
        made = client.post("/api/barn-access/create", json=barn, headers=headers)
        assert made.status_code == 403 and made.json()["detail"] == gate.HORSE_OWNER_BARN_DETAIL, made.text
        # The editor's create-a-facility command: the same refusal, before a receipt is written.
        source = client.get("/api/editor-sources/care_editor_barn_create", params={"subject_id": user["id"]}, headers=headers)
        assert source.status_code == 200, source.text
        body = {"request_id": f"create-{paid}", "context": {"subject_id": user["id"], "record_id": None,
                                                           "source_version": "everyday-editor:v1"},
                "base_version": source.json()["source_version"], "data": barn}
        command = client.post("/api/editor-commands/care_editor_barn_create/create", json=body, headers=headers)
        assert command.status_code == 403, command.text
        # The refusal's own code, as the route answers it, not the editor's general one (lead, 16 Nov 2026).
        assert command.json()["detail"] == gate.HORSE_OWNER_BARN_DETAIL
        assert db.registered_editor_command_receipts.count_documents({"actor_id": user["id"]}) == 0
        assert db.barns.count_documents({"created_by": user["id"]}) == 0
        row = db.users.find_one({"id": user["id"]})
        assert (row["workspace"], row["barn_id"], row.get("pending_barn_create_id")) == (
            "private", personal_workspace_id(user), None)
    assert gate.HORSE_OWNER_BARN_DETAIL == {
        "code": "horse_owner_cannot_create_barn",
        "message": "A horse owner account can't create a barn. To run a barn too, contact support@equine-sync.com."}


@pytest.mark.parametrize("refused_at", [2, 3], ids=["by the route", "by create_own_barn's last word"])
def test_a_barn_creation_refused_after_the_claim_releases_its_receipt(client, isolated_app_database, monkeypatch, refused_at):
    """The lead's reviewer on #1539 (after 78). After the editor has claimed the receipt the command runs the route
    (routes/barn_joining.create_barn), which asks who may create a barn again, and then ``create_own_barn``, which
    asks a last time. If the answer changed since the check before the claim, either refusal left the receipt
    pending for good: the page listed a creation "awaiting confirmation" that never comes. Both are raised before
    the first write, so each is a witness that nothing was made: the receipt is released as not applied, with the
    refusal's words."""
    db = isolated_app_database
    _switch(monkeypatch)
    user, headers = _signup(client)
    _paid(db, user)
    source = client.get("/api/editor-sources/care_editor_barn_create", params={"subject_id": user["id"]}, headers=headers)
    assert source.status_code == 200, source.text
    body = {"request_id": "create-after-claim", "context": {"subject_id": user["id"], "record_id": None,
                                                            "source_version": "everyday-editor:v1"},
            "base_version": source.json()["source_version"], "data": {"name": "Owner's Stables", "facility_type": "boarding"}}
    asked = []

    def allowed_then_refused(_user):
        """The check before the claim passes (ask 1); the route asks again (2), then create_own_barn (3)."""
        asked.append(1)
        return None if len(asked) < refused_at else dict(gate.HORSE_OWNER_BARN_DETAIL)
    monkeypatch.setattr(gate, "barn_creation_refusal", allowed_then_refused)
    command = client.post("/api/editor-commands/care_editor_barn_create/create", json=body, headers=headers)
    assert len(asked) == refused_at
    assert command.status_code == 200, command.text
    told = command.json()
    assert (told["state"], told["rejection_code"], told["requires_source_review"]) == (
        "rejected", "module_action_not_applied", True), told
    assert told["message"] == gate.HORSE_OWNER_BARN_DETAIL["message"]
    [receipt] = list(db.registered_editor_command_receipts.find({"actor_id": user["id"]}))
    assert receipt["state"] == "rejected"                    # not pending: nothing waits for a confirmation
    assert db.barns.count_documents({"created_by": user["id"]}) == 0
    row = db.users.find_one({"id": user["id"]})
    assert (row["workspace"], row["barn_id"], row.get("pending_barn_create_id")) == (
        "private", personal_workspace_id(user), None)


def test_any_other_refusal_after_the_claim_is_left_for_the_receipt_check(client, isolated_app_database, monkeypatch):
    """Only the two cannot-create refusals are a witness that nothing was made. Any other refusal raised after the
    claim is passed on as it is and its receipt stays pending, as before: the editor does not guess."""
    db = isolated_app_database
    _switch(monkeypatch)
    user, headers = _signup(client)
    _paid(db, user)
    source = client.get("/api/editor-sources/care_editor_barn_create", params={"subject_id": user["id"]}, headers=headers)
    body = {"request_id": "create-other-refusal", "context": {"subject_id": user["id"], "record_id": None,
                                                              "source_version": "everyday-editor:v1"},
            "base_version": source.json()["source_version"], "data": {"name": "Owner's Stables", "facility_type": "boarding"}}
    other = {"code": "some_other_refusal", "message": "Refused for another reason."}
    asked = []

    def allowed_once_then_refused_otherwise(_user):
        asked.append(1)
        return None if len(asked) == 1 else dict(other)
    monkeypatch.setattr(gate, "barn_creation_refusal", allowed_once_then_refused_otherwise)
    command = client.post("/api/editor-commands/care_editor_barn_create/create", json=body, headers=headers)
    assert len(asked) == 2                                   # the check before the claim, then the route's
    assert command.status_code == 403 and command.json()["detail"] == other, command.text
    [receipt] = list(db.registered_editor_command_receipts.find({"actor_id": user["id"]}))
    assert receipt["state"] == "pending"
    assert db.barns.count_documents({"created_by": user["id"]}) == 0


def test_a_plan_that_lapses_after_the_claim_releases_the_receipt_too(client, isolated_app_database, monkeypatch):
    """The lead's review of #1553. The route asks a second thing after the claim: whether the account has paid
    (routes/barn_joining.create_barn; 402 ``payment_required``, core/paywall_gate.DETAIL), before any write. A plan
    that lapsed between the check before the claim and that one was refused as it should be, but the refusal was
    passed on as it was and the receipt stayed pending for good: the page went on saying a creation was awaiting
    confirmation and not to create another facility. It is a witness that nothing was made, like the two
    cannot-create refusals: the receipt is released as not applied, with the refusal's words. (The test above uses a
    refusal no route raises; this is the server's own 402.)"""
    db = isolated_app_database
    _switch(monkeypatch)
    user, headers = _signup(client, role="barn_owner", tier="starter_barn")      # an account that may create a barn
    _paid(db, user, status="trialing", plan="starter_barn")
    source = client.get("/api/editor-sources/care_editor_barn_create", params={"subject_id": user["id"]}, headers=headers)
    assert source.status_code == 200, source.text
    body = {"request_id": "create-plan-lapsed", "context": {"subject_id": user["id"], "record_id": None,
                                                            "source_version": "everyday-editor:v1"},
            "base_version": source.json()["source_version"], "data": {"name": "Owner's Stables", "facility_type": "boarding"}}
    asked = []

    async def paid_until_the_claim(_db, _user):
        """Paid at every check before the claim; lapsed from the moment the receipt exists."""
        lapsed = db.registered_editor_command_receipts.count_documents({"actor_id": user["id"]}) > 0
        asked.append(lapsed)
        return lapsed
    monkeypatch.setattr(gate, "payment_required", paid_until_the_claim)
    command = client.post("/api/editor-commands/care_editor_barn_create/create", json=body, headers=headers)
    assert asked and asked[0] is False and asked[-1] is True       # asked before the claim, and again after it
    assert command.status_code == 200, command.text
    told = command.json()
    assert (told["state"], told["rejection_code"], told["requires_source_review"]) == (
        "rejected", "module_action_not_applied", True), told
    assert told["message"] == gate.DETAIL["message"]
    [receipt] = list(db.registered_editor_command_receipts.find({"actor_id": user["id"]}))
    assert receipt["state"] == "rejected"                    # not pending: nothing waits for a confirmation
    assert db.barns.count_documents({"created_by": user["id"]}) == 0
    row = db.users.find_one({"id": user["id"]})
    assert (row["workspace"], row["barn_id"], row.get("pending_barn_create_id")) == (
        "private", personal_workspace_id(user), None)


def test_a_trainer_cannot_create_a_barn_while_barn_owners_are_named(client, isolated_app_database, monkeypatch):
    """Until the founder answers the trainer-fee questions: the trainer plan is the trainer's and never moves to a
    barn, and creating a barn moves their home to it for good. The route and the editor command refuse, in words of
    their own, before anything is written."""
    db = isolated_app_database
    _switch(monkeypatch)
    barn = {"name": "Trainer's Yard", "facility_type": "training"}
    for paid in (False, True):
        user, headers = _signup(client, role="trainer", tier="trainer_no_lesson")
        if paid:
            _paid(db, user, status="trialing", plan="trainer_no_lesson")
        access = client.get("/api/barn-access", headers=headers).json()
        assert access["can_create_barn"] is False
        assert access["cannot_create_barn_note"] == gate.TRAINER_BARN_DETAIL["message"]
        made = client.post("/api/barn-access/create", json=barn, headers=headers)
        assert made.status_code == 403 and made.json()["detail"] == gate.TRAINER_BARN_DETAIL, made.text
        source = client.get("/api/editor-sources/care_editor_barn_create", params={"subject_id": user["id"]}, headers=headers)
        assert source.status_code == 200, source.text
        body = {"request_id": f"create-{paid}", "context": {"subject_id": user["id"], "record_id": None,
                                                           "source_version": "everyday-editor:v1"},
                "base_version": source.json()["source_version"], "data": barn}
        command = client.post("/api/editor-commands/care_editor_barn_create/create", json=body, headers=headers)
        assert command.status_code == 403, command.text
        assert command.json()["detail"] == gate.TRAINER_BARN_DETAIL
        assert db.registered_editor_command_receipts.count_documents({"actor_id": user["id"]}) == 0
        assert db.barns.count_documents({"created_by": user["id"]}) == 0
    assert gate.TRAINER_BARN_DETAIL == {
        "code": "trainer_cannot_create_barn",
        "message": "A trainer account can't create a barn. To run a barn too, contact support@equine-sync.com."}


def test_who_may_create_a_barn_is_otherwise_unchanged(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    barn = {"name": "Oak Hill", "facility_type": "boarding"}
    # A barn owner, with the setting naming both: offered the card, and (once paid) they create it.
    _switch(monkeypatch)
    user, headers = _signup(client, role="barn_owner", tier="starter_barn")
    access = client.get("/api/barn-access", headers=headers).json()
    assert access["can_create_barn"] is True and access["cannot_create_barn_note"] is None
    assert gate.barn_creation_refusal({"id": user["id"], "role": "barn_owner", "workspace": "private"}) is None
    _paid(db, user, status="trialing", plan="starter_barn")
    assert client.post("/api/barn-access/create", json=barn, headers=headers).status_code == 201
    # A horse owner and a trainer while the setting does not name barn owners: as before.
    for switch in (None, "trainer"):
        for role, tier in (("horse_owner", "individual_owner"), ("trainer", "trainer_no_lesson")):
            _switch(monkeypatch, switch)
            user, headers = _signup(client, role=role, tier=tier)
            access = client.get("/api/barn-access", headers=headers).json()
            assert access["can_create_barn"] is True and access["cannot_create_barn_note"] is None, (switch, role)
            _paid(db, user, status="trialing", plan=tier)
            assert client.post("/api/barn-access/create", json=barn, headers=headers).status_code == 201, (switch, role)
    # The pure answer: only a horse owner or a trainer, only in their own workspace, only while the rule is on.
    _switch(monkeypatch)
    private = {"id": "u", "role": " Horse_Owner ", "workspace": "private"}
    assert gate.barn_creation_refusal(private) == gate.HORSE_OWNER_BARN_DETAIL
    assert gate.barn_creation_refusal({**private, "role": "trainer"}) == gate.TRAINER_BARN_DETAIL
    assert gate.barn_creation_refusal({**private, "role": "rider"}) is None
    assert gate.barn_creation_refusal(None) is None
    # Already in a barn (or an account from before workspaces): creation says so itself, as it always did.
    assert gate.barn_creation_refusal({**private, "workspace": "barn"}) is None
    assert gate.barn_creation_refusal({**private, "workspace": None}) is None
    monkeypatch.setenv(gate.DISABLE_ENV, "1")
    assert gate.barn_creation_refusal(private) is None and gate.barn_rule_on() is False


def test_a_barn_a_horse_owner_already_made_needs_a_barn_plan(client, isolated_app_database, monkeypatch):
    """Made before the setting named barn owners, on the owner plan. That plan is the owner's: it did not move to the
    barn and is not a barn's plan. Lead's ruling on the production count (15 Nov 2026): the barn rule reads a barn a
    horse owner made as it reads a barn owner's."""
    db = isolated_app_database
    _switch(monkeypatch, "trainer")
    user, headers = _signup(client)
    _paid(db, user)
    made = client.post("/api/barn-access/create", json={"name": "Earlier Stables", "facility_type": "boarding"}, headers=headers)
    assert made.status_code == 201, made.text
    barn_id = made.json()["barn"]["id"]
    manager = _joins(db, barn_id, "barn_manager")
    assert db.users.find_one({"id": user["id"]})["created_barn_as_role"] == "horse_owner"
    assert db.subscriptions.count_documents({"barn_id": barn_id}) == 0                    # the owner plan did not move
    assert db.subscriptions.count_documents({"barn_id": personal_workspace_id(user), "status": "trialing"}) == 1
    assert _let_in(client, headers) and _let_in(client, manager)       # barn owners not named: nobody in a barn is read
    _switch(monkeypatch)
    assert _refused(client, headers) and _refused(client, manager)     # the owner plan on their own account is not a barn plan
    assert _let_in(client, _joins(db, barn_id, "groom"))
    db.subscriptions.insert_one({"id": "sub_barn", "barn_id": barn_id, "status": "trialing",
                                 "plan_tier_code": "starter_barn", "stripe_subscription_id": "sub_stripe_barn"})
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": "sub_barn"}})
    assert _let_in(client, headers) and _let_in(client, manager)


def test_a_barn_that_once_paid_is_left_to_the_dunning_rules(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _, headers, barn_id = _created_barn(client, db, monkeypatch)
    _plan_ends_unpaid(db, barn_id)
    assert _refused(client, headers)
    _payment(db, barn_id, "in_kept")                    # money was collected for this barn and kept
    assert _let_in(client, headers)


def test_the_barn_rule_reads_only_a_barn_made_by_sign_up_and_only_while_barn_owners_are_named(
        client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    user, headers, barn_id = _created_barn(client, db, monkeypatch)
    manager = _joins(db, barn_id, "barn_manager")
    _plan_ends_unpaid(db, barn_id)
    assert _refused(client, headers) and _refused(client, manager)
    _switch(monkeypatch, "trainer")                     # barn owners not named: nobody in a barn is read
    assert _let_in(client, headers) and _let_in(client, manager)
    _switch(monkeypatch)
    # A barn that was not made by sign-up (an older barn, one EquineSync set up): its management is not read.
    db.barns.insert_one({"id": "barn_set_up_for_them", "name": "Elsewhere", "created_by": user["id"]})
    db.users.update_one({"id": user["id"]}, {"$set": {"barn_id": "barn_set_up_for_them"}})
    assert _let_in(client, headers)
    # Nor a manager there whose row says nothing of a workspace (an account from before workspaces, or by invite).
    assert _let_in(client, _joins(db, "barn_set_up_for_them", "barn_manager"))
    db.users.update_one({"id": user["id"]}, {"$set": {"barn_id": barn_id}})
    assert _refused(client, headers)
    # A creator who was not a public sign-up, or whose row is gone: the barn is not covered, for anyone in it.
    db.users.update_one({"id": user["id"]}, {"$set": {"signup_source": "invite"}})
    assert _let_in(client, headers) and _let_in(client, manager)
    db.users.update_one({"id": user["id"]}, {"$set": {"signup_source": "marketplace"}})
    assert _refused(client, manager)
    db.barns.update_one({"id": barn_id}, {"$set": {"created_by": "u_no_such_account"}})
    assert _let_in(client, manager)


def test_a_barn_plan_the_move_left_on_the_creators_own_account_still_counts(client, isolated_app_database, monkeypatch):
    """The move can leave a plan where it was bought (core/barn_plan.py; support is alerted). Its buyer is paying for
    a barn plan, and nobody in the barn is refused over where it is filed. Once that plan ends unpaid, they are."""
    db = isolated_app_database
    _switch(monkeypatch)
    user, headers = _signup(client, role="barn_owner", tier="starter_barn")
    _paid(db, user, status="trialing", plan="starter_barn")           # no buyer on the row: the move leaves it
    workspace = personal_workspace_id(user)
    made = client.post("/api/barn-access/create", json={"name": "Oak Hill", "facility_type": "boarding"}, headers=headers)
    assert made.status_code == 201, made.text
    barn_id = made.json()["barn"]["id"]
    manager = _joins(db, barn_id, "barn_manager")
    assert db.subscriptions.count_documents({"barn_id": barn_id}) == 0
    assert db.subscriptions.count_documents({"barn_id": workspace, "status": "trialing"}) == 1
    assert _let_in(client, headers) and _let_in(client, manager)
    # A plan of another family on their own account is not a barn plan.
    db.subscriptions.update_many({"barn_id": workspace}, {"$set": {"plan_tier_code": "individual_owner"}})
    assert _refused(client, headers) and _refused(client, manager)
    db.subscriptions.update_many({"barn_id": workspace}, {"$set": {"plan_tier_code": "starter_barn"}})
    assert _let_in(client, headers)
    for ended in ("canceled", "past_due"):
        db.subscriptions.update_many({"barn_id": workspace}, {"$set": {"status": ended}})
        assert _refused(client, headers), ended
    # Past due after money was collected for it and kept is a paying customer who fell behind: the dunning rules'
    # matter, as everywhere else, not this gate's. An ended plan is ended whatever was once paid.
    _payment(db, workspace, "in_left_kept")
    assert _let_in(client, headers) and _let_in(client, manager)
    db.subscriptions.update_many({"barn_id": workspace}, {"$set": {"status": "canceled"}})
    assert _refused(client, headers)


def test_a_barn_a_trainer_created_is_not_read(client, isolated_app_database, monkeypatch):
    """A barn a trainer made before the setting named barn owners has no barn plan, and is not read until the
    founder answers the trainer-fee questions. (While it names them, a trainer can no longer create one.)"""
    db = isolated_app_database
    _, headers, barn_id = _created_barn(client, db, monkeypatch, role="trainer", tier="trainer_no_lesson", named="trainer")
    assert db.subscriptions.count_documents({"barn_id": barn_id}) == 0
    assert _let_in(client, headers) and _let_in(client, _joins(db, barn_id, "barn_manager"))


def test_the_readiness_probe_lists_only_what_looks_like_a_role_name(monkeypatch):
    """The lead's independent review of #1533. GET /api/health/ready needs no sign-in, and it reads back every name
    in the setting the gate has no plans for. A secret pasted into the wrong setting would have been published.
    Only a token shaped like a role name is listed, ten at most, with a count of everything not shown."""
    names = [f"role_{chr(97 + i)}" for i in range(12)]
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    monkeypatch.setenv(gate.ROLES_ENV, "barn_owner, sk_live_51Hx9AbCdEf, trainers, whsec_1234, https://example.com/x, "
                       + "a" * 41 + ", " + ", ".join(names))
    told = gate.snapshot()
    assert told["roles"] == ["barn_owner", "horse_owner"]
    assert told["unrecognised"] == sorted(names + ["trainers"])[:10]
    # Not shown: the two keys, the address, the 41-letter token, and the three names beyond the ten.
    assert told["unrecognised_not_shown"] == 7
    for part in ("sk_live", "whsec", "example.com", "51hx9", "a" * 41):
        assert part not in str(told).lower()
