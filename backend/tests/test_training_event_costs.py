"""FF-17-R006: separate cost estimates with their method; private adult budgets.

Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from core import training_events as te
from core import training_event_costs as tc
from core.auth import create_token

BARN = "barn_tc"
ROOT = "/api/training-events"
ROLES = {"trainer_tc": "trainer", "adult_tc": "horse_owner", "guardian_tc": "parent", "teen_tc": "rider", "other_tc": "horse_owner"}


def h(user="trainer_tc"):
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], BARN)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    return response.json()["detail"]["code"]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "events")


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "TC Barn", "status": "active"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active"})
    d.student_profiles.insert_one({"id": "sp_teen_tc", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": "teen_tc"})
    d.guardian_links.insert_one({"id": "gl_tc", "barn_id": BARN, "student_profile_id": "sp_teen_tc", "guardian_user_id": "guardian_tc",
                                 "status": "active", "authority_scopes": ["EVENT_SIGNUP"]})
    d.riders.insert_many([
        {"id": "r_adult", "barn_id": BARN, "full_name": "Ada", "minor_status": "adult", "account_user_id": "adult_tc"},
        {"id": "r_teen", "barn_id": BARN, "full_name": "Tia", "student_profile_id": "sp_teen_tc"},
        {"id": "r_other", "barn_id": BARN, "full_name": "Oz", "minor_status": "adult", "account_user_id": "other_tc"},
        {"id": "r_curious", "barn_id": BARN, "full_name": "Cu", "minor_status": "adult"},
    ])
    d.horses.insert_many([{"id": f"h{n}", "barn_id": BARN, "name": f"Horse {n}"} for n in (1, 2, 3, 4)])
    return d


@pytest.fixture
def event(client, db, on):
    made = ok(client.post(ROOT, headers=h(), json={"request_id": "tc-event", "title": "Show", "divisions": [{"name": "A"}, {"name": "B"}]}))
    opened = ok(client.post(f"{ROOT}/{made['id']}/status", headers=h(), json={"request_id": "tc-open", "version": made["version"], "status": "open"}))
    db.guardian_workflow_consents.insert_one({"id": "gc_tc", "barn_id": BARN, "student_profile_id": "sp_teen_tc", "guardian_user_id": "guardian_tc",
                                              "workflow": "event_signup", "scope_reference": f"training_event:{opened['id']}",
                                              "policy_version": "event-signup-v1", "status": "granted",
                                              "effective_at": "2026-01-01T00:00:00+00:00", "expires_at": None, "revoked_at": None})
    for rid, rider, horse, div, intent in (("tc-e1", "r_adult", "h1", 0, "enter"), ("tc-e2", "r_adult", "h2", 1, "enter"),
                                           ("tc-e3", "r_teen", "h3", 0, "enter"), ("tc-e4", "r_other", None, 0, "enter"),
                                           ("tc-e5", "r_curious", "h4", 0, "interest")):
        ok(client.post(f"{ROOT}/{opened['id']}/entries", headers=h(), json={
            "request_id": f"{rid}-req", "intent": intent, "rider_id": rider, "horse_id": horse, "division_id": opened["divisions"][div]["id"]}))
    return opened


ITEMS = [{"kind": "coaching", "amount_cents": 15000, "basis": "per_rider"},
         {"kind": "stalls", "label": "Stall per night", "amount_cents": 4500, "basis": "per_horse"},
         {"kind": "hauling", "amount_cents": 30001, "basis": "shared"}]


def estimate(client, event, user="trainer_tc"):
    return ok(client.get(f"{ROOT}/{event['id']}/estimate", headers=h(user)))


def set_items(client, event, rid="tc-items", items=ITEMS, version=None):
    version = estimate(client, event)["version"] if version is None else version
    return client.put(f"{ROOT}/{event['id']}/estimate", headers=h(), json={"request_id": rid, "version": version, "items": items})


def budget(client, event, user, rid, **body):
    version = estimate(client, event, user)["version"]
    return client.put(f"{ROOT}/{event['id']}/budget", headers=h(user), json={"request_id": rid, "version": version, **body})


def test_each_party_gets_separate_lines_with_the_method_shown(client, event):
    view = ok(set_items(client, event))
    assert view["label"].startswith("Estimate only") and view["version"] == 1
    parties = view["parties"]
    assert sorted(parties) == ["r_adult", "r_other", "r_teen"]  # interest holds no place and is not estimated
    adult = {line["kind"]: line for line in parties["r_adult"]["lines"]}
    assert adult["coaching"]["cents"] == 15000 and adult["coaching"]["method"] == "150.00 per rider"
    stalls = [line for line in parties["r_adult"]["lines"] if line["kind"] == "stalls"]
    assert [line["cents"] for line in stalls] == [4500, 4500] and stalls[0]["inputs"]["riders_sharing"] == 1
    assert "stalls" not in {line["kind"] for line in parties["r_other"]["lines"]}  # no horse, no stall
    shares = sorted(p_["cents"] for party in parties.values() for p_ in party["lines"] if p_["kind"] == "hauling")
    assert shares == [10000, 10000, 10001] and sum(shares) == 30001
    assert "remaining cent" in adult["hauling"]["method"] and adult["hauling"]["inputs"] == {"amount_cents": 30001, "parties": 3}
    assert parties["r_adult"]["total_cents"] == 15000 + 9000 + adult["hauling"]["cents"]


def test_adults_see_their_own_estimate_and_a_minors_own_login_sees_no_money(client, event):
    ok(set_items(client, event))
    adult = estimate(client, event, "adult_tc")
    assert list(adult["parties"]) == ["r_adult"] and "items" not in adult and "shared_budgets" not in adult
    guardian = estimate(client, event, "guardian_tc")
    assert list(guardian["parties"]) == ["r_teen"]
    teen = estimate(client, event, "teen_tc")
    assert teen["parties"] == {} and teen["my_budgets"] == {} and "cents" not in str(teen)
    other = estimate(client, event, "other_tc")
    assert list(other["parties"]) == ["r_other"] and "r_adult" not in str(other)


def _keyed_values(value, key=""):
    if isinstance(value, dict):
        for k, inner in value.items():
            yield from _keyed_values(inner, str(k))
    elif isinstance(value, (list, tuple)):
        for inner in value:
            yield from _keyed_values(inner, key)
    else:
        yield key, value


def _all_values(value):
    if isinstance(value, dict):
        for inner in value.values():
            yield from _all_values(inner)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            yield from _all_values(inner)
    else:
        yield value


def _trainer_of(db, rider_id, trainer="trainer_tc"):
    db.riders.update_one({"id": rider_id}, {"$set": {"trainer_id": trainer}})


def test_a_budget_is_private_unless_the_adult_shares_it(client, db, event):
    _trainer_of(db, "r_adult")
    ok(budget(client, event, "adult_tc", "tc-b-1", rider_id="r_adult", max_cents=80000))
    assert estimate(client, event)["shared_budgets"] == {}
    assert estimate(client, event, "adult_tc")["my_budgets"]["r_adult"]["max_cents"] == 80000
    # Checked as a value, not a substring: the estimate carries a hex event id
    # and version hash, whose random digits can contain "80000".
    other = estimate(client, event, "other_tc")
    assert other["my_budgets"] == {} and not other.get("shared_budgets")
    numbers = [v for v in _all_values(other) if isinstance(v, (int, float)) and not isinstance(v, bool)]
    assert 80000 not in numbers and 800 not in numbers  # in cents or in dollars
    text = [v for k, v in _keyed_values(other) if isinstance(v, str) and k not in {"event_id", "estimate_version"}]
    assert not [t for t in text if "80000" in t or "800.00" in t or "$800" in t]
    ok(budget(client, event, "adult_tc", "tc-b-2", rider_id="r_adult", max_cents=80000, share_with_trainer=True))
    assert estimate(client, event)["shared_budgets"] == {"r_adult": 80000}
    ok(budget(client, event, "adult_tc", "tc-b-3", rider_id="r_adult", max_cents=None))
    assert estimate(client, event)["shared_budgets"] == {} and estimate(client, event, "adult_tc")["my_budgets"] == {}


def test_setting_a_limit_leaves_every_share_as_it_was(client, db, event):
    # FF-36-R006 C3: a spending limit is the family's ceiling, never an input to the split. Set below the adult's own
    # share and shared with their trainer, it changes no one's lines or totals.
    _trainer_of(db, "r_adult")
    ok(set_items(client, event))

    def shares():
        return {rid: (party["lines"], party["total_cents"]) for rid, party in estimate(client, event)["parties"].items()}
    before = shares()
    ok(budget(client, event, "adult_tc", "tc-limit-1", rider_id="r_adult", max_cents=20000, share_with_trainer=True))
    assert (before["r_adult"][1] > 20000 and estimate(client, event)["shared_budgets"] == {"r_adult": 20000}
            and shares() == before)


@pytest.mark.parametrize("user,rider", [("teen_tc", "r_teen"), ("other_tc", "r_adult"), ("adult_tc", "r_teen"), ("trainer_tc", "r_adult")])
def test_only_the_riders_adult_sets_their_budget(client, event, user, rider):
    response = budget(client, event, user, f"tc-nb-{user}", rider_id=rider, max_cents=1000)
    assert response.status_code == 404


def test_the_guardian_sets_a_minors_budget(client, db, event):
    _trainer_of(db, "r_teen")
    ok(budget(client, event, "guardian_tc", "tc-gb-1", rider_id="r_teen", max_cents=50000, share_with_trainer=True))
    assert estimate(client, event)["shared_budgets"] == {"r_teen": 50000}
    assert estimate(client, event, "teen_tc")["my_budgets"] == {}


def test_a_guardian_keeps_the_estimate_and_budget_past_18_until_the_rider_takes_over_the_billing(client, db, event):
    db.student_profiles.update_one({"id": "sp_teen_tc"}, {"$set": {"minor_status": "adult"}})
    assert list(estimate(client, event, "guardian_tc")["parties"]) == ["r_teen"]
    ok(budget(client, event, "guardian_tc", "tc-18-1", rider_id="r_teen", max_cents=50000))
    teen = estimate(client, event, "teen_tc")
    assert teen["parties"] == {} and teen["my_budgets"] == {}
    assert budget(client, event, "teen_tc", "tc-18-2", rider_id="r_teen", max_cents=1000).status_code == 404

    db.riders.update_one({"id": "r_teen"}, {"$set": {"account_user_id": "teen_tc"}})  # staff set it: nothing is accepted
    assert estimate(client, event, "teen_tc")["parties"] == {} and list(estimate(client, event, "guardian_tc")["parties"]) == ["r_teen"]

    db.billing_responsibilities.insert_one({
        "id": "br_tc", "barn_id": BARN, "payer_user_id": "teen_tc", "rider_id": "r_teen", "status": "active", "version": 1,
        "accepted_version": 1, "effective_from": "2026-01-01", "effective_through": None})
    assert list(estimate(client, event, "teen_tc")["parties"]) == ["r_teen"]
    ok(budget(client, event, "teen_tc", "tc-18-3", rider_id="r_teen", max_cents=40000))
    guardian = estimate(client, event, "guardian_tc")
    assert guardian["parties"] == {} and guardian["my_budgets"] == {}
    assert budget(client, event, "guardian_tc", "tc-18-4", rider_id="r_teen", max_cents=1000).status_code == 404


def test_when_who_pays_cannot_be_read_an_adult_riders_guardian_is_refused_the_estimate_and_the_budget(client, db, event, monkeypatch):
    from pymongo.errors import AutoReconnect
    from core import rider_billing
    db.student_profiles.update_one({"id": "sp_teen_tc"}, {"$set": {"minor_status": "adult"}})
    version, before = estimate(client, event, "guardian_tc")["version"], list(db[tc.COSTS].find({}))

    async def unreadable(*args, **kwargs):
        raise AutoReconnect("synthetic outage")
    monkeypatch.setattr(rider_billing, "accepted_payers", unreadable)
    answers = [client.get(f"{ROOT}/{event['id']}/estimate", headers=h("guardian_tc")),
               client.put(f"{ROOT}/{event['id']}/budget", headers=h("guardian_tc"),
                          json={"request_id": "tc-18-out", "version": version, "rider_id": "r_teen", "max_cents": 1000})]
    assert [(r.status_code, r.json().get("detail")) for r in answers] == [(503, rider_billing.UNREADABLE)] * 2
    assert list(db[tc.COSTS].find({})) == before


@pytest.mark.parametrize("items", [[{"kind": "fuel", "amount_cents": 1, "basis": "shared"}], [{"kind": "coaching", "amount_cents": 1.5, "basis": "per_rider"}],
                                   [{"kind": "coaching", "amount_cents": -1, "basis": "per_rider"}], [{"kind": "coaching", "amount_cents": 1, "basis": "per_trip"}],
                                   [{"kind": "coaching", "amount_cents": True, "basis": "per_rider"}], "not a list"])
def test_estimate_lines_are_validated(client, event, items):
    assert set_items(client, event, rid="tc-bad", items=items).status_code == 422


def test_estimates_are_versioned_and_idempotent(client, event):
    first = ok(set_items(client, event, rid="tc-idem", version=0))
    again = ok(set_items(client, event, rid="tc-idem", version=0))
    assert first["version"] == again["version"] == 1
    reused = set_items(client, event, rid="tc-idem", items=[], version=0)
    assert reused.status_code == 409 and code(reused) == "request_id_reused"
    stale = set_items(client, event, rid="tc-stale", items=[], version=0)
    assert stale.status_code == 409 and code(stale) == "estimate_changed"


def test_participants_cannot_set_lines_and_drafts_are_hidden(client, db, event):
    response = client.put(f"{ROOT}/{event['id']}/estimate", headers=h("adult_tc"), json={"request_id": "tc-p", "version": 0, "items": []})
    assert response.status_code == 403
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"status": "draft"}})
    assert client.get(f"{ROOT}/{event['id']}/estimate", headers=h("adult_tc")).status_code == 404


def test_a_cancelled_event_takes_no_new_estimate(client, db, event):
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"status": "cancelled"}})
    refused = set_items(client, event)
    assert refused.status_code == 409 and code(refused) == "event_cancelled"
    assert db[tc.COSTS].count_documents({}) == 0



def test_a_horse_ridden_by_two_riders_is_split_not_double_counted(client, db, event):
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h(), json={
        "request_id": "tc-share-horse", "intent": "enter", "rider_id": "r_other", "horse_id": "h1", "division_id": event["divisions"][1]["id"]}))
    view = ok(set_items(client, event, rid="tc-share-items", items=[{"kind": "stalls", "amount_cents": 4501, "basis": "per_horse"}]))
    h1_lines = [line for party in view["parties"].values() for line in party["lines"] if line["inputs"].get("horse_id") == "h1"]
    assert sorted(line["cents"] for line in h1_lines) == [2250, 2251] and sum(line["cents"] for line in h1_lines) == 4501
    assert all("shared equally by 2 riders" in line["method"] for line in h1_lines)


def test_the_estimate_version_moves_when_entries_change_the_figures(client, event):
    ok(set_items(client, event))
    before = estimate(client, event)
    leaving = next(e for e in ok(client.get(f"{ROOT}/{event['id']}", headers=h()))["entries"] if e["rider_id"] == "r_other")
    ok(client.post(f"{ROOT}/{event['id']}/entries/{leaving['id']}/withdraw", headers=h(),
                   json={"request_id": "tc-leave", "version": leaving["version"], "reason": "Out"}))
    after = estimate(client, event)
    assert after["version"] == before["version"] and after["estimate_version"] != before["estimate_version"]
    assert after["parties"]["r_adult"]["total_cents"] != before["parties"]["r_adult"]["total_cents"]


def test_a_budget_update_must_say_the_amount(client, db, event):
    _trainer_of(db, "r_adult")
    ok(budget(client, event, "adult_tc", "tc-amt-1", rider_id="r_adult", max_cents=70000, share_with_trainer=True))
    refused = budget(client, event, "adult_tc", "tc-amt-2", rider_id="r_adult", share_with_trainer=False)
    assert refused.status_code == 422
    assert estimate(client, event)["shared_budgets"] == {"r_adult": 70000}
    ok(budget(client, event, "adult_tc", "tc-amt-3", rider_id="r_adult", max_cents=70000, share_with_trainer=False))
    assert estimate(client, event)["shared_budgets"] == {} and estimate(client, event, "adult_tc")["my_budgets"]["r_adult"]["max_cents"] == 70000
    assert "set_by_user_id" not in str(estimate(client, event, "adult_tc"))


def test_no_parties_means_no_estimate_lines(client, db, event):
    db[te.ENTRIES].update_many({"event_id": event["id"]}, {"$set": {"state": "interested"}})
    assert ok(set_items(client, event, rid="tc-none"))["parties"] == {}


# FF-36-R006 (lead, 9 Dec): a shared limit is seen only by the rider's own trainer (training_event_costs.
# trainers_who_see: the rider's trainer_id, or an active trainer-client link with an account the rider names, kept to
# current members of the rider's barn whose role there is trainer).
STAFF = {"trainer2_tc": "trainer", "manager_tc": "barn_manager", "admin_tc": "admin"}


def _staff(db):
    for uid, role in STAFF.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})


def _staff_read(client, event, uid):
    headers = {"Authorization": f"Bearer {create_token(uid, STAFF[uid], BARN)}"}
    return ok(client.get(f"{ROOT}/{event['id']}/estimate", headers=headers))


def test_a_shared_limit_reaches_only_the_riders_own_trainer(client, db, event):
    _staff(db)
    _trainer_of(db, "r_adult")
    ok(budget(client, event, "adult_tc", "tc-own-1", rider_id="r_adult", max_cents=61000, share_with_trainer=True))
    assert estimate(client, event)["shared_budgets"] == {"r_adult": 61000}
    for uid in STAFF:  # another trainer here, the barn manager and an administrator
        assert _staff_read(client, event, uid)["shared_budgets"] == {}, uid
    # The other half of the rule: a trainer with an active trainer-client link with the rider's account.
    db.trainer_client_links.insert_one({"id": "tcl_tc", "barn_id": BARN, "trainer_user_id": "trainer2_tc",
                                        "client_user_id": "adult_tc", "live": True, "state": "active"})
    assert _staff_read(client, event, "trainer2_tc")["shared_budgets"] == {"r_adult": 61000}
    db.trainer_client_links.update_one({"id": "tcl_tc"}, {"$set": {"state": "ended", "live": False}})
    assert _staff_read(client, event, "trainer2_tc")["shared_budgets"] == {}
    db.riders.update_one({"id": "r_adult"}, {"$set": {"trainer_id": "manager_tc"}})  # a manager named as trainer still sees none
    assert _staff_read(client, event, "manager_tc")["shared_budgets"] == {}


def test_a_limit_not_shared_is_never_returned_to_the_riders_trainer(client, db, event):
    _trainer_of(db, "r_adult")
    ok(budget(client, event, "adult_tc", "tc-unshared-1", rider_id="r_adult", max_cents=52000))
    view = estimate(client, event)
    assert view["shared_budgets"] == {} and "my_budgets" not in view
    assert 52000 not in [v for v in _all_values(view) if isinstance(v, int) and not isinstance(v, bool)]


def test_a_rider_with_no_trainer_is_offered_no_share_and_a_new_share_is_refused(client, db, event):
    assert estimate(client, event, "adult_tc")["trainer_linked"] == []
    refused = budget(client, event, "adult_tc", "tc-none-1", rider_id="r_adult", max_cents=1000, share_with_trainer=True)
    assert refused.status_code == 409 and code(refused) == "no_rider_trainer"
    assert estimate(client, event, "adult_tc")["my_budgets"] == {}
    ok(budget(client, event, "adult_tc", "tc-none-2", rider_id="r_adult", max_cents=1000))  # unshared is fine
    _trainer_of(db, "r_adult")
    assert estimate(client, event, "adult_tc")["trainer_linked"] == ["r_adult"]
    assert estimate(client, event, "guardian_tc")["trainer_linked"] == []  # only the reader's own riders are answered


def test_a_named_trainer_who_is_not_a_current_trainer_here_counts_as_no_trainer(client, db, event):
    # B39 review: the offer to share asks what the staff read asks (training_event_costs.trainers_who_see).
    _staff(db)
    _trainer_of(db, "r_adult", "manager_tc")
    assert estimate(client, event, "adult_tc")["trainer_linked"] == []
    refused = budget(client, event, "adult_tc", "tc-gone-1", rider_id="r_adult", max_cents=1000, share_with_trainer=True)
    assert refused.status_code == 409 and code(refused) == "no_rider_trainer"
    _trainer_of(db, "r_adult")
    ok(budget(client, event, "adult_tc", "tc-gone-2", rider_id="r_adult", max_cents=1000, share_with_trainer=True))
    db.users.update_one({"id": "trainer_tc"}, {"$set": {"disabled": True}})  # the trainer's account ended
    view = estimate(client, event, "adult_tc")
    assert view["trainer_linked"] == []                                 # the screen says no trainer sees it now
    assert view["my_budgets"]["r_adult"]["share_with_trainer"] is True   # the family's choice is kept


def test_a_share_already_made_stays_until_the_family_stops_it(client, db, event):
    _trainer_of(db, "r_adult")
    ok(budget(client, event, "adult_tc", "tc-keep-1", rider_id="r_adult", max_cents=1000, share_with_trainer=True))
    db.riders.update_one({"id": "r_adult"}, {"$unset": {"trainer_id": ""}})
    ok(budget(client, event, "adult_tc", "tc-keep-2", rider_id="r_adult", max_cents=2000, share_with_trainer=True))
    assert estimate(client, event, "adult_tc")["my_budgets"]["r_adult"]["share_with_trainer"] is True
    assert estimate(client, event)["shared_budgets"] == {}  # no one is the rider's trainer now
    ok(budget(client, event, "adult_tc", "tc-keep-3", rider_id="r_adult", max_cents=2000, share_with_trainer=False))
    again = budget(client, event, "adult_tc", "tc-keep-4", rider_id="r_adult", max_cents=2000, share_with_trainer=True)
    assert again.status_code == 409 and code(again) == "no_rider_trainer"


def test_with_the_switch_off_the_estimate_and_the_limit_answer_404(client, db, event, monkeypatch):
    _trainer_of(db, "r_adult")
    monkeypatch.delenv("TRAINING_FEATURES", raising=False)
    assert client.get(f"{ROOT}/{event['id']}/estimate", headers=h()).status_code == 404
    assert client.get(f"{ROOT}/{event['id']}/estimate", headers=h("adult_tc")).status_code == 404
    assert client.put(f"{ROOT}/{event['id']}/budget", headers=h("adult_tc"), json={
        "request_id": "tc-off-1", "version": 0, "rider_id": "r_adult", "max_cents": 1, "share_with_trainer": True}).status_code == 404


# FF-17-R006 (issue 1764, item 3): a family's limit has its own version, one count per rider, apart from the lines'.

def limit(client, event, user, rid, rider_id, *, limit_version, **body):
    version = estimate(client, event, user)["version"]
    return client.put(f"{ROOT}/{event['id']}/budget", headers=h(user), json={
        "request_id": rid, "version": version, "limit_version": limit_version, "rider_id": rider_id, **body})


def test_a_familys_limit_leaves_the_trainers_open_estimate_saveable(client, event):
    ok(set_items(client, event))
    open_view = estimate(client, event)
    ok(limit(client, event, "adult_tc", "tc-lv-1", "r_adult", limit_version=0, max_cents=40000))
    after = estimate(client, event)
    assert (after["version"], after["estimate_version"]) == (open_view["version"], open_view["estimate_version"])
    saved = ok(set_items(client, event, rid="tc-lv-items", items=ITEMS[:1], version=open_view["version"]))
    assert saved["version"] == open_view["version"] + 1
    assert estimate(client, event, "adult_tc")["my_budgets"]["r_adult"]["max_cents"] == 40000


def test_two_families_save_their_limits_from_the_same_read(client, event):
    ok(set_items(client, event))
    read = {user: estimate(client, event, user)["version"] for user in ("adult_tc", "guardian_tc")}
    for user, rider, cents in (("adult_tc", "r_adult", 40000), ("guardian_tc", "r_teen", 25000)):
        ok(client.put(f"{ROOT}/{event['id']}/budget", headers=h(user), json={
            "request_id": f"tc-two-{user}", "version": read[user], "limit_version": 0, "rider_id": rider, "max_cents": cents}))
    adult, guardian = estimate(client, event, "adult_tc"), estimate(client, event, "guardian_tc")
    assert adult["my_budgets"]["r_adult"]["max_cents"] == 40000 and adult["limit_versions"] == {"r_adult": 1}
    assert guardian["my_budgets"]["r_teen"]["max_cents"] == 25000 and guardian["limit_versions"] == {"r_teen": 1}


def test_a_limit_write_keeps_another_familys_limit_saved_at_the_same_moment(client, db, event, monkeypatch):
    ok(set_items(client, event))
    payers = tc.adult_payer_riders

    async def meanwhile(db_, user, event_id):
        # Another family saves its limit after this write has read the record, before it stores. Once: the answer asks
        # who pays again, and saving there too would put back a limit this write had lost.
        monkeypatch.setattr(tc, "adult_payer_riders", payers)
        db[tc.COSTS].update_one({"event_id": event["id"]}, {
            "$set": {"budgets.r_adult": {"max_cents": 40000, "share_with_trainer": False, "set_by_user_id": "adult_tc", "at": "2026-12-24T00:00:00+00:00"}},
            "$inc": {"budget_versions.r_adult": 1}})
        return await payers(db_, user, event_id)

    version = estimate(client, event, "guardian_tc")["version"]
    monkeypatch.setattr(tc, "adult_payer_riders", meanwhile)
    ok(client.put(f"{ROOT}/{event['id']}/budget", headers=h("guardian_tc"), json={
        "request_id": "tc-race", "version": version, "limit_version": 0, "rider_id": "r_teen", "max_cents": 25000}))
    stored = db[tc.COSTS].find_one({"event_id": event["id"]})
    assert {rid: b["max_cents"] for rid, b in stored["budgets"].items()} == {"r_adult": 40000, "r_teen": 25000}


@pytest.mark.parametrize("moment,older", [("first", False), ("later", False), ("later", True), ("lines", True)])
def test_a_limit_is_refused_when_what_it_read_changes_before_it_is_stored(client, db, event, monkeypatch, moment, older):
    ok(set_items(client, event))
    if moment != "first":
        ok(limit(client, event, "guardian_tc", "tc-at-1", "r_teen", limit_version=0, max_cents=30000))
    view, payers = estimate(client, event, "guardian_tc"), tc.adult_payer_riders
    change = {"$inc": {"version": 1}} if moment == "lines" else {
        "$set": {"budgets.r_teen": {"max_cents": 20000, "share_with_trainer": False, "set_by_user_id": "guardian2_tc", "at": "2026-12-24T00:00:00+00:00"}},
        "$inc": {"budget_versions.r_teen": 1}}

    async def meanwhile(db_, user, event_id):
        monkeypatch.setattr(tc, "adult_payer_riders", payers)
        db[tc.COSTS].update_one({"event_id": event["id"]}, change)
        return await payers(db_, user, event_id)

    monkeypatch.setattr(tc, "adult_payer_riders", meanwhile)
    refused = client.put(f"{ROOT}/{event['id']}/budget", headers=h("guardian_tc"), json={
        "request_id": "tc-at-2", "version": view["version"], "rider_id": "r_teen", "max_cents": 10000,
        **({} if older else {"limit_version": view["limit_versions"]["r_teen"]})})
    assert refused.status_code == 409 and code(refused) == ("estimate_changed" if older else "limit_changed")
    assert db[tc.COSTS].find_one({"event_id": event["id"]})["budgets"]["r_teen"]["max_cents"] == (30000 if moment == "lines" else 20000)


def test_a_removed_limit_keeps_its_count_so_an_older_screen_cannot_put_it_back(client, event):
    ok(limit(client, event, "adult_tc", "tc-rm-1", "r_adult", limit_version=0, max_cents=40000))
    ok(limit(client, event, "adult_tc", "tc-rm-2", "r_adult", limit_version=1, max_cents=None))
    view = estimate(client, event, "adult_tc")
    assert view["my_budgets"] == {} and view["limit_versions"] == {"r_adult": 2}
    stale = limit(client, event, "adult_tc", "tc-rm-3", "r_adult", limit_version=1, max_cents=30000)
    assert stale.status_code == 409 and code(stale) == "limit_changed"
    assert estimate(client, event, "adult_tc")["my_budgets"] == {}
    ok(limit(client, event, "adult_tc", "tc-rm-4", "r_adult", limit_version=2, max_cents=30000))
    assert estimate(client, event, "adult_tc")["my_budgets"]["r_adult"]["max_cents"] == 30000


def test_the_same_limit_request_twice_is_one_change(client, event):
    body = {"request_id": "tc-twice", "version": 0, "limit_version": 0, "rider_id": "r_adult", "max_cents": 40000}
    put = lambda json: client.put(f"{ROOT}/{event['id']}/budget", headers=h("adult_tc"), json=json)
    first, again = ok(put(body)), ok(put(body))
    assert first["limit_versions"] == again["limit_versions"] == {"r_adult": 1}
    reused = put({**body, "max_cents": 1})
    assert reused.status_code == 409 and code(reused) == "request_id_reused"


@pytest.mark.parametrize("review", ["", "estimate_review"], ids=["plain", "transaction"])  # with it on, lines are written in one
def test_a_limit_saved_before_any_lines_leaves_the_first_lines_write_at_version_0(client, db, event, monkeypatch, review):
    monkeypatch.setenv("FINANCE_FEATURES", review)
    assert db[tc.COSTS].count_documents({}) == 0
    ok(limit(client, event, "adult_tc", "tc-first", "r_adult", limit_version=0, max_cents=40000))
    stored = db[tc.COSTS].find_one({"event_id": event["id"]})
    assert stored["version"] == 0 and stored["items"] == [] and stored["budget_versions"] == {"r_adult": 1}
    assert estimate(client, event)["version"] == 0
    assert ok(set_items(client, event, version=0))["version"] == 1
    kept = estimate(client, event, "adult_tc")["my_budgets"]
    assert {rid: b["max_cents"] for rid, b in kept.items()} == {"r_adult": 40000}


def test_once_an_estimate_is_shared_only_the_fenced_write_changes_its_lines_and_a_limit_still_saves(client, db, event, monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")  # so the lines take the write outside the fence
    ok(set_items(client, event))
    db[tc.COSTS].update_one({"event_id": event["id"]}, {"$set": {"estimate_review_tracked": True}})
    refused = set_items(client, event, rid="tc-tracked", items=ITEMS[:1])
    assert refused.status_code == 409 and code(refused) == "estimate_changed"
    ok(limit(client, event, "adult_tc", "tc-tracked-limit", "r_adult", limit_version=0, max_cents=40000))


@pytest.mark.parametrize("rider", ["r.dotted", "r$dollar"])
def test_a_rider_id_that_would_be_a_path_in_the_record_takes_no_limit(client, db, event, rider):
    db.riders.insert_one({"id": rider, "barn_id": BARN, "full_name": "Dot", "minor_status": "adult", "account_user_id": "adult_tc"})
    assert rider in estimate(client, event, "adult_tc")["limit_versions"]
    refused = limit(client, event, "adult_tc", "tc-dot", rider, limit_version=0, max_cents=40000)
    assert refused.status_code == 404 and db[tc.COSTS].count_documents({}) == 0


def test_a_record_from_before_limits_had_their_own_count(client, db, event):
    ok(set_items(client, event))
    db[tc.COSTS].update_one({"event_id": event["id"]}, {"$set": {"version": 5, "budgets": {"r_adult": {
        "max_cents": 100, "share_with_trainer": False, "set_by_user_id": "adult_tc", "at": "2026-12-01T00:00:00+00:00"}}}})
    view = estimate(client, event, "adult_tc")
    assert view["version"] == 5 and view["limit_versions"] == {"r_adult": 0} and view["my_budgets"]["r_adult"]["max_cents"] == 100
    ok(limit(client, event, "adult_tc", "tc-legacy", "r_adult", limit_version=0, max_cents=200))
    assert estimate(client, event)["version"] == 5
    assert ok(set_items(client, event, rid="tc-legacy-items", version=5))["version"] == 6


def test_an_older_screen_without_the_limit_count_still_saves_and_moves_only_the_limit(client, event):
    ok(set_items(client, event))
    before = estimate(client, event)
    ok(budget(client, event, "adult_tc", "tc-old-1", rider_id="r_adult", max_cents=40000))
    assert estimate(client, event)["version"] == before["version"]
    assert estimate(client, event, "adult_tc")["limit_versions"] == {"r_adult": 1}
    stale = client.put(f"{ROOT}/{event['id']}/budget", headers=h("adult_tc"), json={
        "request_id": "tc-old-2", "version": before["version"] - 1, "rider_id": "r_adult", "max_cents": 1})
    assert stale.status_code == 409 and code(stale) == "estimate_changed"


def _older_put(client, event, headers, rid, version, rider_id, max_cents):
    # What an older screen sends: the one version its read carried, and no limit_version.
    return client.put(f"{ROOT}/{event['id']}/budget", headers=headers, json={
        "request_id": rid, "version": version, "rider_id": rider_id, "max_cents": max_cents})


@pytest.mark.parametrize("cents", [40000, None])
def test_two_guardians_on_older_screens_cannot_save_over_each_other(client, db, event, cents):
    db.users.insert_one({"id": "guardian2_tc", "email": "guardian2_tc@example.test", "full_name": "guardian2_tc", "role": "parent",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.guardian_links.insert_one({"id": "gl2_tc", "barn_id": BARN, "student_profile_id": "sp_teen_tc", "guardian_user_id": "guardian2_tc",
                                  "status": "active", "authority_scopes": ["EVENT_SIGNUP"]})
    second = {"Authorization": f"Bearer {create_token('guardian2_tc', 'parent', BARN)}"}

    def read():
        return ok(client.get(f"{ROOT}/{event['id']}/estimate", headers=second))
    ok(budget(client, event, "guardian_tc", "tc-2g-1", rider_id="r_teen", max_cents=30000))
    opened = read()
    assert opened["my_budgets"]["r_teen"]["max_cents"] == 30000
    ok(budget(client, event, "guardian_tc", "tc-2g-2", rider_id="r_teen", max_cents=cents))  # changed, or removed
    before = db[tc.COSTS].find_one({"event_id": event["id"]})
    stale = _older_put(client, event, second, "tc-2g-3", opened["version"], "r_teen", 10000)
    assert stale.status_code == 409 and code(stale) == "estimate_changed"
    assert db[tc.COSTS].find_one({"event_id": event["id"]}) == before
    saved = ok(_older_put(client, event, second, "tc-2g-4", read()["version"], "r_teen", 10000))
    assert saved["my_budgets"]["r_teen"]["max_cents"] == 10000


def test_an_older_screens_limit_is_stale_after_the_lines_change_and_not_after_another_familys_limit(client, event):
    ok(set_items(client, event))
    opened = estimate(client, event, "guardian_tc")["version"]
    ok(budget(client, event, "adult_tc", "tc-of-1", rider_id="r_adult", max_cents=40000))
    assert estimate(client, event, "guardian_tc")["version"] == opened
    ok(_older_put(client, event, h("guardian_tc"), "tc-of-2", opened, "r_teen", 25000))
    opened = estimate(client, event, "guardian_tc")["version"]
    ok(set_items(client, event, rid="tc-of-items", items=ITEMS[:1]))
    stale = _older_put(client, event, h("guardian_tc"), "tc-of-3", opened, "r_teen", 1)
    assert stale.status_code == 409 and code(stale) == "estimate_changed"


@pytest.mark.parametrize("sent", [{"limit_version": 0}, {"limit_version": 1}, {}])
def test_another_familys_rider_is_not_found_whatever_version_is_sent(client, event, sent):
    # r_adult's family has set a limit and r_other's has not: the answer is the same, so it doesn't say which.
    ok(limit(client, event, "adult_tc", "tc-nf-1", "r_adult", limit_version=0, max_cents=40000))
    answers = [client.put(f"{ROOT}/{event['id']}/budget", headers=h("guardian_tc"), json={
        "request_id": f"tc-nf-{rider}", "version": 7, "rider_id": rider, "max_cents": 1, **sent}) for rider in ("r_adult", "r_other")]
    assert [(r.status_code, r.json().get("detail")) for r in answers] == [(404, "Rider not found")] * 2


@pytest.mark.parametrize("value", ["1", True, -1, 1.0, None])
def test_a_limit_version_is_a_whole_number(client, event, value):
    response = client.put(f"{ROOT}/{event['id']}/budget", headers=h("adult_tc"), json={
        "request_id": "tc-lv-bad", "version": 0, "limit_version": value, "rider_id": "r_adult", "max_cents": 1})
    assert response.status_code == 422


def test_the_staff_read_carries_no_limit_counts(client, event):
    ok(limit(client, event, "adult_tc", "tc-staff", "r_adult", limit_version=0, max_cents=40000))
    view = estimate(client, event)
    assert "limit_versions" not in view and "adult_riders" not in view


# Item 4: the family read says which of its riders are adults, so the screen can say who shares a limit.

def test_the_family_read_says_which_of_its_riders_are_adults(client, event):
    assert estimate(client, event, "adult_tc")["adult_riders"] == ["r_adult"]
    assert estimate(client, event, "guardian_tc")["adult_riders"] == []
    assert estimate(client, event, "teen_tc")["adult_riders"] == []


def test_past_18_the_limit_and_its_count_stay_with_the_guardian_until_the_rider_takes_over_the_billing(client, db, event):
    ok(limit(client, event, "guardian_tc", "tc-18l-1", "r_teen", limit_version=0, max_cents=50000))
    db.student_profiles.update_one({"id": "sp_teen_tc"}, {"$set": {"minor_status": "adult"}})
    guardian = estimate(client, event, "guardian_tc")
    assert (guardian["adult_riders"], guardian["limit_versions"]) == (["r_teen"], {"r_teen": 1})
    ok(limit(client, event, "guardian_tc", "tc-18l-2", "r_teen", limit_version=1, max_cents=45000))
    teen = estimate(client, event, "teen_tc")
    assert (teen["adult_riders"], teen["limit_versions"], teen["my_budgets"]) == ([], {}, {})
    assert limit(client, event, "teen_tc", "tc-18l-3", "r_teen", limit_version=2, max_cents=1).status_code == 404

    db.riders.update_one({"id": "r_teen"}, {"$set": {"account_user_id": "teen_tc"}})
    db.billing_responsibilities.insert_one({
        "id": "br_tc", "barn_id": BARN, "payer_user_id": "teen_tc", "rider_id": "r_teen", "status": "active", "version": 1,
        "accepted_version": 1, "effective_from": "2026-01-01", "effective_through": None})
    teen = estimate(client, event, "teen_tc")
    assert (teen["adult_riders"], teen["limit_versions"]) == (["r_teen"], {"r_teen": 2}) and teen["my_budgets"]["r_teen"]["max_cents"] == 45000
    ok(limit(client, event, "teen_tc", "tc-18l-4", "r_teen", limit_version=2, max_cents=40000))
    guardian = estimate(client, event, "guardian_tc")
    assert (guardian["adult_riders"], guardian["limit_versions"], guardian["my_budgets"]) == ([], {}, {})
    assert limit(client, event, "guardian_tc", "tc-18l-5", "r_teen", limit_version=3, max_cents=1).status_code == 404
