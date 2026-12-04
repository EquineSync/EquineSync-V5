"""FF-36-R001. In-process party nominations and versioned planning responses."""
import pytest

from core.minor_safety import GUARDIAN_AUTHORITY_SCOPES, student_workflow_scope
from test_training_event_costs import (
    BARN, ITEMS, ROLES, ROOT, budget, db, estimate, event, h, ok, on, set_items,
)

ASSIGNMENTS = "/api/event-estimate-designations"
STUDENT = "/api/student-profiles/sp_teen_tc"


@pytest.fixture
def show(client, event, db, monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "estimate_review")
    ok(set_items(client, event))
    # Keep the original paying account and give Ada a separate, identity-linked
    # rider login, as issued by the student profile route.
    add_adult(db, monkeypatch, "ada_tc", "rider", "Ada")
    db.users.update_one({"id": "ada_tc"}, {"$set": {"student_profile_id": "sp_ada"}})
    db.student_profiles.insert_one({"id": "sp_ada", "barn_id": BARN, "linked_user_id": "ada_tc",
                                    "minor_status": "adult", "birthdate": "1985-02-04"})
    db.riders.update_one({"id": "r_adult"}, {"$set": {"student_profile_id": "sp_ada"}})
    db.users.update_one({"id": "guardian_tc"}, {"$set": {"full_name": "Lee", "minor_status": "adult",
                                                        "birthdate": "1990-04-02"}})
    return event


def add_adult(db, monkeypatch, uid, role, name):
    monkeypatch.setitem(ROLES, uid, role)
    db.users.insert_one({"id": uid, "role": role, "full_name": name, "barn_id": BARN,
                         "minor_status": "adult", "birthdate": "1985-02-04",
                         "account_status": "active", "role_status": "active",
                         "email": f"{uid}@example.test", "email_verified": True})


def nomination_path(show, rider):
    return f"{ROOT}/{show['id']}/estimate/{rider}/designations"


def planning_records(db):
    names = db.list_collection_names(filter={"name": {"$regex": "estimate|^training_event"}})
    return {name: list(db[name].find({}).sort("_id", 1)) for name in names}


def post_with_retry(client, db, path, actor, body):
    first = ok(client.post(path, headers=h(actor), json=body))
    committed = planning_records(db)
    assert ok(client.post(path, headers=h(actor), json=body)) == first
    assert planning_records(db) == committed
    return first


def nominate(client, db, show, rider, actor, name):
    path = nomination_path(show, rider)
    choices = ok(client.get(path + "/choices", headers=h(actor), params={"q": name}))["items"]
    choice, = choices
    assert choice["display_name"] == name
    assert set(choice) == {"choice_id", "display_name"}
    assert isinstance(choice["choice_id"], str) and choice["choice_id"]
    assert choice["choice_id"] not in ROLES and "@" not in choice["choice_id"]
    body = {"request_id": "nominate-show-party", "choice_id": choice["choice_id"]}
    row = post_with_retry(client, db, path, actor, body)
    assert row["status"] == "pending"
    return row


def accept(client, db, designation, actor, rider_name):
    # The nominee discovers the assignment with their own login, even when the
    # event detail and its costs tab are outside their ordinary permissions.
    listing = ok(client.get(ASSIGNMENTS, headers=h(actor)))
    assert set(listing) == {"items"}
    rows = listing["items"]
    pending, = rows
    assert pending["id"] == designation["id"] and pending["version"] == designation["version"]
    assert pending["event_title"] == "Show" and pending["rider_name"] == rider_name
    assert set(pending) == {"id", "version", "status", "event_title", "rider_name", "barn_name"}
    assert pending["status"] == "pending" and pending["barn_name"] == "TC Barn"
    path = f"{ASSIGNMENTS}/{pending['id']}"
    assert client.get(path + "/review", headers=h(actor)).status_code in {403, 404, 409}
    body = {"request_id": "accept-show-party", "version": pending["version"], "accept": True}
    accepted = post_with_retry(client, db, path + "/accept", actor, body)
    assert accepted["id"] == pending["id"] and accepted["status"] == "active"
    assert set(accepted) <= set(pending) | {"accepted_version"}
    for key in accepted.keys() & {"event_title", "rider_name", "barn_name"}:
        assert accepted[key] == pending[key]
    return path + "/review", accepted["version"]


def public_lines(party):
    # The method and its numerical inputs are shared. A horse's database ID
    # is used for computation and is not needed to display the estimate.
    return [{**line, "inputs": {k: v for k, v in line["inputs"].items() if k != "horse_id"}}
            for line in party["lines"]]


def read_review(client, path, actor):
    view = ok(client.get(path, headers=h(actor)))
    assert set(view) == {"current", "history"}
    for snapshot in [view["current"], *view["history"]]:
        assert set(snapshot) == {"estimate_version", "state", "lines", "total_cents"}
        assert isinstance(snapshot["estimate_version"], str) and snapshot["estimate_version"]
    return view


def response_body(version, snapshot, decision, request_id):
    return {"request_id": request_id, "designation_version": version,
            "estimate_version": snapshot["estimate_version"], "decision": decision}


def respond(client, db, path, actor, version, snapshot, decision, request_id):
    body = response_body(version, snapshot, decision, request_id)
    saved = post_with_retry(client, db, path, actor, body)
    assert saved == {**snapshot, "state": decision}
    return saved


def assert_shared(snapshot, party):
    assert snapshot["state"] == "shared"
    assert snapshot["total_cents"] == party["total_cents"]
    assert snapshot["lines"] == public_lines(party)


def test_guardian_review_survives_oz_withdrawing(client, show, db, monkeypatch):
    # Lee has the guardian/payment facts as well as the original TC signup
    # consent. A second current guardian, Robin, nominates Lee for Tia.
    db.guardian_links.update_one({"id": "gl_tc"}, {"$set": {
        "authority_scopes": sorted(GUARDIAN_AUTHORITY_SCOPES), "consent_status": "granted", "version": 1}})
    # Oz's adult account has the same display name and no guardian link to Tia.
    db.users.update_one({"id": "other_tc"}, {"$set": {"full_name": "Lee", "minor_status": "adult"}})
    add_adult(db, monkeypatch, "robin_tc", "parent", "Robin")
    ok(client.post(STUDENT + "/guardian-links", headers=h(), json={"guardian_user_id": "robin_tc", "is_primary": False}))
    for uid, workflow, scope, policy in (
        ("robin_tc", "event_signup", f"training_event:{show['id']}", "event-signup-v1"),
        ("guardian_tc", "payment", student_workflow_scope("sp_teen_tc", "payment"), "billing-payment-v1"),
    ):
        ok(client.post(STUDENT + "/guardian-consents", headers=h(), json={
            "guardian_user_id": uid, "workflow": workflow, "scope_reference": scope, "policy_version": policy}))

    event_path = f"{ROOT}/{show['id']}"
    entries = ok(client.get(event_path, headers=h()))["entries"]
    original = estimate(client, show, "guardian_tc")
    assert original["parties"]["r_teen"]["total_cents"] == 29500
    row = nominate(client, db, show, "r_teen", "robin_tc", "Lee")
    path, version = accept(client, db, row, "guardian_tc", "Tia")
    view = read_review(client, path, "guardian_tc")
    assert view["history"] == []
    first = view["current"]
    assert_shared(first, original["parties"]["r_teen"])
    reviewed = respond(client, db, path, "guardian_tc", version, first, "reviewed_for_planning", "review-first")
    assert read_review(client, path, "guardian_tc") == {"current": reviewed, "history": [reviewed]}

    assert ok(client.get(event_path, headers=h()))["entries"] == entries
    oz, = [entry for entry in entries if entry["rider_id"] == "r_other"]
    ok(client.post(f"{event_path}/entries/{oz['id']}/withdraw", headers=h(), json={
        "request_id": "withdraw-oz", "version": oz["version"], "reason": "Schedule changed"}))
    revised = estimate(client, show, "guardian_tc")
    assert revised["version"] == original["version"]
    assert revised["parties"]["r_teen"]["total_cents"] == 34500
    view = read_review(client, path, "guardian_tc")
    assert view["history"] == [reviewed]
    second = view["current"]
    assert_shared(second, revised["parties"]["r_teen"])
    assert second["estimate_version"] != first["estimate_version"]
    stale = response_body(version, first, "declined", "reply-to-old-estimate")
    assert client.post(path, headers=h("guardian_tc"), json=stale).status_code == 409
    before_reply = ok(client.get(event_path, headers=h()))["entries"]
    declined = respond(client, db, path, "guardian_tc", version, second, "declined", "review-revision")
    final = read_review(client, path, "guardian_tc")
    assert final["current"] == declined and len(final["history"]) == 2
    assert reviewed in final["history"] and declined in final["history"]
    assert ok(client.get(event_path, headers=h()))["entries"] == before_reply
    for collection in ("invoices", "recurring_charges", "payments", "payment_transactions", "provider_invoices"):
        assert db[collection].count_documents({}) == 0

    ok(client.post(STUDENT + "/guardian-links/gl_tc/restrict", headers=h(),
                   json={"disputed": True, "reason": "Synthetic guardian review"}))
    assert client.get(path, headers=h("guardian_tc")).status_code in {403, 404, 409}
    replay = response_body(version, second, "declined", "review-revision")
    assert client.post(path, headers=h("guardian_tc"), json=replay).status_code in {403, 404, 409}


def test_self_nomination_and_common_cost_edit(client, show, db):
    row = nominate(client, db, show, "r_adult", "ada_tc", "Ada")
    path, version = accept(client, db, row, "ada_tc", "Ada")
    first = read_review(client, path, "ada_tc")["current"]
    assert_shared(first, estimate(client, show, "ada_tc")["parties"]["r_adult"])
    reviewed = respond(client, db, path, "ada_tc", version, first, "reviewed_for_planning", "ada-review")
    ok(budget(client, show, "ada_tc", "ada-private-limit", rider_id="r_adult", max_cents=61824))
    assert read_review(client, path, "ada_tc") == {"current": reviewed, "history": [reviewed]}
    # A changed shared line matters even when the total stays the same.
    changed = [{**ITEMS[0], "label": "Show coaching"}, *ITEMS[1:]]
    after = ok(set_items(client, show, rid="edit-common-lines", items=changed))
    view = read_review(client, path, "ada_tc")
    assert view["history"] == [reviewed]
    assert_shared(view["current"], after["parties"]["r_adult"])
    assert view["current"]["total_cents"] == first["total_cents"]
    assert view["current"]["estimate_version"] != first["estimate_version"]


def test_nominated_adult_has_a_private_assignment_entry_point(client, show, db, monkeypatch):
    # A current adult facility member who owns Ada's show mount, with no
    # training:read permission and no rider-account or guardian link to Ada.
    add_adult(db, monkeypatch, "sam_tc", "barn_owner", "Sam")
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "sam_tc"}})
    db.users.update_one({"id": "teen_tc"}, {"$set": {"full_name": "Sam", "minor_status": "minor_13_to_17",
                                                      "student_profile_id": "sp_teen_tc"}})
    ok(budget(client, show, "ada_tc", "ada-budget", rider_id="r_adult", max_cents=61824))
    ok(budget(client, show, "guardian_tc", "tia-budget", rider_id="r_teen", max_cents=71938))
    event_path = f"{ROOT}/{show['id']}"
    assert client.get(event_path, headers=h("sam_tc")).status_code == 403
    readers = ("trainer_tc", "ada_tc", "adult_tc", "guardian_tc", "teen_tc", "other_tc")
    before = {uid: estimate(client, show, uid) for uid in readers}
    assert before["ada_tc"]["my_budgets"]["r_adult"]["max_cents"] == 61824
    assert before["guardian_tc"]["my_budgets"]["r_teen"]["max_cents"] == 71938
    assert before["teen_tc"]["parties"] == {}
    row = nominate(client, db, show, "r_adult", "ada_tc", "Sam")
    # Ada can see her nomination. Only Sam's own acceptance can complete it.
    pending_path = f"{ASSIGNMENTS}/{row['id']}/accept"
    behalf = {"request_id": "ada-confirmation", "version": row["version"], "accept": True}
    assert client.post(pending_path, headers=h("ada_tc"), json=behalf).status_code in {403, 404, 409}
    path, version = accept(client, db, row, "sam_tc", "Ada")
    view = read_review(client, path, "sam_tc")
    assert view["history"] == []
    first = view["current"]
    assert_shared(first, before["ada_tc"]["parties"]["r_adult"])
    declined = respond(client, db, path, "sam_tc", version, first, "declined", "sam-declines")
    assert read_review(client, path, "sam_tc") == {"current": declined, "history": [declined]}
    assert client.get(event_path + "/estimate", headers=h("sam_tc")).status_code == 403
    assert {uid: estimate(client, show, uid) for uid in readers} == before

    # An already accepted assignment and an otherwise valid response also
    # follow the dedicated Finance switch when it is turned off.
    monkeypatch.delenv("FINANCE_FEATURES")
    assert client.get(path, headers=h("sam_tc")).status_code == 404
    body = response_body(version, first, "declined", "sam-declines")
    assert client.post(path, headers=h("sam_tc"), json=body).status_code == 404


def test_finance_switch_defaults_off_with_events_on(client, show, monkeypatch):
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    path = nomination_path(show, "r_adult")
    assert client.get(path + "/choices", headers=h("ada_tc"), params={"q": "Ada"}).status_code == 404
    assert client.get(ASSIGNMENTS, headers=h("ada_tc")).status_code == 404
    assert list(estimate(client, show, "ada_tc")["parties"]) == ["r_adult"]
    assert estimate(client, show, "teen_tc")["parties"] == {}
