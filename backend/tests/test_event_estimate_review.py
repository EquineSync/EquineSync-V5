"""FF-36-R001. In-process party nominations and versioned planning responses."""
from datetime import datetime, timezone
import re

import pytest
from fastapi import HTTPException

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


def nominate(client, db, show, rider, actor, name, email=None):
    path = nomination_path(show, rider)
    if email:
        assert ok(client.get(path + "/choices", headers=h(actor), params={"q": name}))["items"] == []
        choices = [ok(client.post(path + "/lookup", headers=h(actor), json={"email": email}))]
    else:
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
    body = {"request_id": f"accept-show-party-{pending['version']}", "version": pending["version"], "accept": True}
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
        assert set(snapshot) == {"estimate_version", "state", "lines", "total_cents", "shared_at", "responded_at"}
        assert isinstance(snapshot["estimate_version"], str) and snapshot["estimate_version"]
    return view


def response_body(version, snapshot, decision, request_id):
    return {"request_id": request_id, "designation_version": version,
            "estimate_version": snapshot["estimate_version"], "decision": decision}


def respond(client, db, path, actor, version, snapshot, decision, request_id):
    body = response_body(version, snapshot, decision, request_id)
    saved = post_with_retry(client, db, path, actor, body)
    stamp = datetime.fromisoformat(saved["responded_at"])
    assert stamp.utcoffset() is not None and stamp >= datetime.fromisoformat(snapshot["shared_at"])
    assert saved == {**snapshot, "state": decision, "responded_at": saved["responded_at"]}
    return saved


def assert_shared(snapshot, party):
    assert datetime.fromisoformat(snapshot["shared_at"]).utcoffset() is not None
    assert snapshot["state"] == "shared" and snapshot["responded_at"] is None
    assert snapshot["total_cents"] == party["total_cents"]
    assert snapshot["lines"] == public_lines(party)


def two_guardians(client, show, db, monkeypatch):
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


def test_guardian_review_survives_oz_withdrawing(client, show, db, monkeypatch):
    two_guardians(client, show, db, monkeypatch)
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
    stored = planning_records(db)
    view = read_review(client, path, "guardian_tc")
    assert read_review(client, path, "guardian_tc") == view
    assert planning_records(db) == stored
    assert view["history"] == [reviewed]
    second = view["current"]
    assert_shared(second, revised["parties"]["r_teen"])
    assert datetime.fromisoformat(second["shared_at"]) >= datetime.fromisoformat(reviewed["responded_at"])
    assert second["estimate_version"] != first["estimate_version"]
    stale = response_body(version, first, "declined", "reply-to-old-estimate")
    assert client.post(path, headers=h("guardian_tc"), json=stale).status_code == 409
    first_retry = response_body(version, first, "reviewed_for_planning", "review-first")
    assert client.post(path, headers=h("guardian_tc"), json=first_retry).status_code == 409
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


def test_accepted_assignment_retry_after_index_provisioning_failure(client, show, db, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import PyMongoError

    from core import event_estimate_reviews as reviews
    from core.student_contact_authority import SERIAL

    actor, rider = "ada_tc", "r_adult"
    pending = nominate(client, db, show, rider, actor, "Ada")
    displayed = estimate(client, show, actor)["parties"][rider]
    path = f"{ASSIGNMENTS}/{pending['id']}/accept"
    headers = h(actor)
    body = {"version": pending["version"], "accept": True, "request_id": "accept-for-planning"}

    def submit():
        return client.post(path, headers=headers, json=body)

    def committed_records():
        records = planning_records(db)
        for name in ("barns", "users", "account_memberships", "riders", "student_profiles"):
            records[name] = list(db[name].find({SERIAL: {"$exists": True}}).sort("_id", 1))
        records["accept_audit"] = list(db.audit_log.find({
            "resource_id": pending["id"], "action": "event_estimate.accept"}).sort("_id", 1))
        return records

    accepted = ok(submit())
    assert accepted == {**pending, "status": "active"}
    receipt, = db[reviews.COMMANDS].find({"designation": pending["id"], "operation": "accept"})
    assert (receipt["actor"], receipt["request"], receipt["version"], receipt["result"]) == (
        actor, body["request_id"], pending["version"], accepted)
    snapshot, = db[reviews.SHARES].find({"designation": pending["id"]})
    assert (snapshot["payer"], snapshot["version"]) == (actor, receipt["version"])
    assert_shared(snapshot, displayed)
    assert db[reviews.PARTIES].find_one({"_id": pending["id"]})["current"] == snapshot["estimate_version"]
    committed = committed_records()

    target = db[reviews.COMMANDS].full_name
    create_index = AsyncIOMotorCollection.create_index
    interrupted = []

    async def interrupt_once(collection, *args, **kwargs):
        if collection.full_name == target and not interrupted:
            interrupted.append(collection.full_name)
            raise PyMongoError("Synthetic command index provisioning interruption")
        return await create_index(collection, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorCollection, "create_index", interrupt_once)
        patch.setattr(client._transport, "raise_server_exceptions", False)
        failure = submit()
    assert interrupted == [target]
    assert committed_records() == committed
    assert ok(submit()) == receipt["result"]
    assert committed_records() == committed
    assert failure.status_code == 503
    assert failure.json()["detail"] == "Check the current assignment before retrying the same action."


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
    # Sam is a current adult member with no ordinary relationship to Ada.
    add_adult(db, monkeypatch, "sam_tc", "barn_owner", "Sam")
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
    row = nominate(client, db, show, "r_adult", "ada_tc", "Sam", email="sam_tc@example.test")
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


def test_exact_selection_follows_the_named_adults_current_inbox_and_barn(client, show, db, monkeypatch):
    add_adult(db, monkeypatch, "sam_tc", "horse_owner", "Sam")
    path = nomination_path(show, "r_adult")
    body = {"email": "sam_tc@example.test"}
    def lookup():
        return client.post(path + "/lookup", headers=h("ada_tc"), json=body)

    selection = ok(lookup())
    db.users.update_one({"id": "sam_tc"}, {"$set": {"email_verified": False}})
    assert lookup().status_code == 404
    assert client.post(path, headers=h("ada_tc"), json={
        "choice_id": selection["choice_id"], "request_id": "confirm-sam"}).status_code in {404, 409}
    db.users.update_one({"id": "sam_tc"}, {"$set": {"email_verified": True, "barn_id": "second_tc"}})
    assert lookup().status_code == 404
    db.account_memberships.insert_one({"id": "sam_member", "barn_id": BARN, "account_type": "facility",
        "membership_status": "active", "user_id": "sam_tc", "role": "horse_owner", "source": "invite"})
    fresh = ok(lookup())
    row = post_with_retry(client, db, path, "ada_tc", {"choice_id": fresh["choice_id"], "request_id": "name-current-sam"})
    assert row["status"] == "pending"
    db.account_memberships.update_one({"id": "sam_member"}, {"$set": {"membership_status": "revoked"}})
    assert ok(client.get(path + "/choices", headers=h("ada_tc")))["status"] == "unavailable"


def test_guardian_conflict_requires_individual_recovery_and_new_acceptance(client, show, db, monkeypatch):
    two_guardians(client, show, db, monkeypatch)
    ok(client.post(STUDENT + "/guardian-consents", headers=h(), json={
        "guardian_user_id": "robin_tc", "workflow": "payment",
        "scope_reference": student_workflow_scope("sp_teen_tc", "payment"), "policy_version": "billing-payment-v1"}))
    row = nominate(client, db, show, "r_teen", "robin_tc", "Lee")
    path, old_version = accept(client, db, row, "guardian_tc", "Tia")
    first = read_review(client, path, "guardian_tc")["current"]
    base = nomination_path(show, "r_teen")
    agree, = ok(client.get(base + "/choices", headers=h("guardian_tc"), params={"q": "Lee"}))["items"]
    same = post_with_retry(client, db, base, "guardian_tc", {
        "choice_id": agree["choice_id"], "request_id": "lee-also-names-lee"})
    assert same["status"] == "active" and same["version"] == old_version
    assert read_review(client, path, "guardian_tc")["current"] == first
    choice, = ok(client.get(base + "/choices", headers=h("guardian_tc"), params={"q": "Robin"}))["items"]
    competing = ok(client.post(base, headers=h("guardian_tc"), json={
        "choice_id": choice["choice_id"], "request_id": "lee-names-robin"}))
    assert competing["status"] == "disputed"
    assert client.get(path, headers=h("guardian_tc")).status_code in {404, 409}
    body = response_body(old_version, first, "declined", "reply-during-conflict")
    assert client.post(path, headers=h("guardian_tc"), json=body).status_code in {404, 409}
    remaining = ok(client.post(base + "/withdraw", headers=h("guardian_tc"), json={
        "version": competing["version"], "request_id": "withdraw-own-choice"}))
    assert remaining["status"] == "pending" and remaining["version"] != old_version
    path, new_version = accept(client, db, remaining, "guardian_tc", "Tia")
    assert new_version != old_version
    assert read_review(client, path, "guardian_tc")["history"] == []
    assert client.post(path, headers=h("guardian_tc"), json=body).status_code == 409
    ended = post_with_retry(client, db, path.removesuffix("/review") + "/end", "guardian_tc", {
        "version": new_version, "request_id": "lee-ends-designation"})
    assert ended["status"] == "ended"
    assert ok(client.get(ASSIGNMENTS, headers=h("guardian_tc")))["items"] == []
    subject, = ok(client.get(ASSIGNMENTS + "/subjects", headers=h("robin_tc")))["items"]
    assert subject["event_id"] == show["id"] and subject["rider_id"] == "r_teen"
    assert set(subject) == {"barn_name", "rider_name", "event_title", "event_id", "rider_id"}
    assert not ok(client.get(base + "/choices", headers=h("robin_tc")))["own_nomination"]


@pytest.fixture
def accepted_personal_review(client, show, db, monkeypatch):
    add_adult(db, monkeypatch, "sam_tc", "barn_owner", "Sam")
    row = nominate(client, db, show, "r_adult", "ada_tc", "Sam", email="sam_tc@example.test")
    path, version = accept(client, db, row, "sam_tc", "Ada")
    assert ok(client.get(ASSIGNMENTS + "/subjects", headers=h("sam_tc")))["items"] == []
    assert client.get(f"{ROOT}/{show['id']}", headers=h("sam_tc")).status_code == 403
    return row, path, version


def seed_estimate_roster(db, show, monkeypatch, *, overflow):
    from motor.motor_asyncio import AsyncIOMotorCollection

    from core import training_events as te

    scope = {"barn_id": BARN, "event_id": show["id"]}
    entries = db[te.ENTRIES]
    entered = list(entries.find({**scope, "state": te.ENTERED, "active": True}, {"_id": 0}))
    assert len(entered) == 4
    template = entered[0]

    def seed(index, state, *, active=True):
        key = f"roster-fixture-{index:04d}"
        return {
            **template, "id": key, "create_request_id": key, "rider_id": f"z-{key}",
            "horse_id": None, "horse_key": "", "active": active, "state": state,
            "waitlist_position": index + 1 if state == te.WAITLISTED else None,
            "waitlist_seq": index + 1 if state == te.WAITLISTED else None,
        }

    if not overflow:
        entries.delete_many({**scope, "state": te.ENTERED, "active": True})
    if overflow:
        entries.delete_many({**scope, "state": {"$ne": te.ENTERED}})
        padding = [seed(i, te.ENTERED) for i in range(5001 - len(entered))]
    else:
        padding = [seed(i, te.INTERESTED if i % 2 else te.WAITLISTED) for i in range(5000)]
    inactive = seed(5001, te.ENTERED, active=False)
    # Keep Ada within the independent, newest-first rider directory limit.
    db.riders.update_one({"barn_id": BARN, "id": "r_adult"}, {"$set": {"created_at": template["created_at"]}})
    db.riders.insert_many(
        {"id": row["rider_id"], "barn_id": BARN, "full_name": row["rider_id"], "minor_status": "adult"}
        for row in [*padding, inactive]
    )
    entries.insert_many([inactive, *padding])
    if not overflow:
        entries.insert_many(entered)

    original_find = AsyncIOMotorCollection.find

    def find_in_fixture_order(collection, *args, **kwargs):
        cursor = original_find(collection, *args, **kwargs)
        query = args[0] if args else kwargs.get("filter")
        # Both estimate readers leave ordering unspecified. Pin a valid
        # natural-order plan so different Mongo planners give the same prefix.
        if (collection.full_name == entries.full_name and query and query.get("active") is True
                and "rider_id" not in query and all(query.get(k) == v for k, v in scope.items())):
            return cursor.hint([("$natural", 1)])
        return cursor

    monkeypatch.setattr(AsyncIOMotorCollection, "find", find_in_fixture_order)


@pytest.mark.parametrize("audience", ["training", "designated-payer", "already-accepted-payer"])
def test_estimate_counts_only_active_entered_rows_before_limit(client, show, db, monkeypatch, audience):
    expected = estimate(client, show, "ada_tc")["parties"]["r_adult"]
    assert expected["total_cents"] == 34001
    assert [line["inputs"]["horse_id"] for line in expected["lines"] if line["basis"] == "per_horse"] == ["h1", "h2"]
    shared, = [line for line in expected["lines"] if line["basis"] == "shared"]
    assert shared["inputs"] == {"amount_cents": 30001, "parties": 3} and shared["cents"] == 10001
    if audience == "training":
        seed_estimate_roster(db, show, monkeypatch, overflow=False)
        shown = estimate(client, show, "ada_tc")
        assert shown["parties"].get("r_adult") == expected
        assert shown["nomination_parties"] == ["r_adult"]
        return

    add_adult(db, monkeypatch, "sam_tc", "barn_owner", "Sam")
    row = nominate(client, db, show, "r_adult", "ada_tc", "Sam", email="sam_tc@example.test")
    if audience == "designated-payer":
        seed_estimate_roster(db, show, monkeypatch, overflow=False)
    path, version = accept(client, db, row, "sam_tc", "Ada")
    if audience == "already-accepted-payer":
        before = read_review(client, path, "sam_tc")
        seed_estimate_roster(db, show, monkeypatch, overflow=False)
        assert read_review(client, path, "sam_tc") == before
    first = read_review(client, path, "sam_tc")["current"]
    assert_shared(first, expected)
    assert db.event_estimate_shares.find_one({"designation": row["id"]})["source_estimate_version"] == (
        estimate(client, show, "ada_tc")["estimate_version"])
    answer = respond(client, db, path, "sam_tc", version, first, "reviewed_for_planning", "mixed-roster-review")
    assert read_review(client, path, "sam_tc") == {"current": answer, "history": [answer]}


def test_estimates_keep_distinct_limits_for_actual_entered_overflow(client, show, db, monkeypatch):
    seed_estimate_roster(db, show, monkeypatch, overflow=True)
    shown = estimate(client, show, "ada_tc")["parties"]["r_adult"]
    shared, = [line for line in shown["lines"] if line["basis"] == "shared"]
    # Training still prices the first 5,000 entry rows. Two of those belong
    # to Ada, so the shared line divides across 4,999 distinct riders.
    assert shared["inputs"] == {"amount_cents": 30001, "parties": 4999}
    assert shared["cents"] == 7 and shown["total_cents"] == 24007

    row = nominate(client, db, show, "r_adult", "ada_tc", "Ada")
    path = f"{ASSIGNMENTS}/{row['id']}"
    before = planning_records(db)
    refused = client.post(path + "/accept", headers=h("ada_tc"), json={
        "request_id": "entered-overflow-accept", "version": row["version"], "accept": True})
    assert refused.status_code == 404
    assert refused.json()["detail"] == "Estimate review unavailable."
    assert db.event_estimate_shares.count_documents({"designation": row["id"]}) == 0
    assert planning_records(db) == before


def test_answered_party_estimate_records_have_no_horse_reference(client, show, db, accepted_personal_review):
    from core import event_estimate_reviews as reviews, training_events as te

    row, path, version = accepted_personal_review
    scope = {"barn_id": BARN, "event_id": show["id"], "rider_id": "r_adult"}
    entries = list(db[te.ENTRIES].find({**scope, "state": te.ENTERED, "active": True}))
    entered_horses = {entry["horse_id"] for entry in entries}
    assert entered_horses == {"h1", "h2"}
    source = estimate(client, show, "ada_tc")["parties"]["r_adult"]
    stalls = [line for line in source["lines"] if line["basis"] == "per_horse"]
    assert sorted((line["inputs"]["horse_id"], line["cents"]) for line in stalls) == [("h1", 4500), ("h2", 4500)]

    first = read_review(client, path, "sam_tc")["current"]
    answer = respond(client, db, path, "sam_tc", version, first, "reviewed_for_planning", "review-stall-estimate")
    designation, = db[reviews.PARTIES].find({})
    share, = db[reviews.SHARES].find({})
    receipts = list(db[reviews.COMMANDS].find({}))
    assert designation["_id"] == row["id"] == share["designation"]
    assert {k: designation[k] for k in scope} == scope
    assert set(designation["entry_ids"]) == {entry["id"] for entry in entries}
    assert designation["payer"] == share["payer"] == "sam_tc"
    assert designation["current"] == share["estimate_version"] == answer["estimate_version"]
    assert share["version"] == version and share["state"] == "reviewed_for_planning"
    assert share["responded_at"] == answer["responded_at"] and share["lines"] == public_lines(source)
    assert sorted(r["operation"] for r in receipts) == ["accept", "nominate", "respond"]
    for receipt in receipts:
        assert receipt["designation"] == row["id"] and receipt["resolved_payer"] == "sam_tc"
        assert re.fullmatch(r"[0-9a-f]{64}", receipt["payload"])
        if receipt["operation"] == "respond":
            assert receipt["estimate_version"] == share["estimate_version"]
        else:
            assert receipt["result"]["id"] == row["id"]

    horse_ids = set(db.horses.distinct("id", {"barn_id": BARN}))
    assert entered_horses <= horse_ids

    def check_references(value):
        if isinstance(value, dict):
            for key, child in value.items():
                assert not key.endswith(("horse_id", "horse_ids", "horse_key"))
                check_references(key)
                check_references(child)
        elif isinstance(value, list):
            for child in value:
                check_references(child)
        elif isinstance(value, str):
            # Check standalone ids and parts of composite keys or paths. Fee
            # methods such as "per horse" and opaque version digests are valid.
            assert horse_ids.isdisjoint(re.findall(r"[A-Za-z0-9]+", value))

    for document in (designation, share, *receipts):
        check_references(document)


@pytest.mark.parametrize("source,restore", [
    pytest.param("cost", False, id="common-cost-A-B"),
    pytest.param("cost", True, id="common-cost-A-B-A"),
    pytest.param("entry", False, id="withdrawal-A-B"),
    pytest.param("entry", True, id="withdrawal-and-entry-A-B-A"),
    pytest.param("budget", False, id="private-budget-only"),
])
def test_review_continuity_after_finance_reopens(client, show, db, monkeypatch, accepted_personal_review, source, restore):
    actor, rider = "sam_tc", "r_adult"
    row, path, version = accepted_personal_review
    active = ok(client.get(ASSIGNMENTS, headers=h(actor)))["items"]
    assert len(active) == 1 and active[0]["status"] == "active" and active[0]["version"] == version
    first = read_review(client, path, actor)["current"]
    original = respond(client, db, path, actor, version, first, "reviewed_for_planning", "before-closure")
    from core.event_estimate_reviews import PARTIES, SHARES
    accepted_at = db[PARTIES].find_one({"_id": row["id"]})["accepted_at"]
    saved = db[SHARES].find_one({"estimate_version": first["estimate_version"]})
    assert saved and saved["payer"] == actor and saved["version"] == version and saved["designation"] == row["id"]

    event_path = f"{ROOT}/{show['id']}"
    before = estimate(client, show, "ada_tc")
    monkeypatch.delenv("FINANCE_FEATURES")
    if source == "cost":
        raised = [{**ITEMS[0], "amount_cents": ITEMS[0]["amount_cents"] + 5000}, *ITEMS[1:]]
        ok(set_items(client, show, rid="raise-coaching", items=raised))
    elif source == "entry":
        oz, = [e for e in ok(client.get(event_path, headers=h()))["entries"] if e["rider_id"] == "r_other"]
        ok(client.post(f"{event_path}/entries/{oz['id']}/withdraw", headers=h(), json={
            "version": oz["version"], "request_id": "off-withdraw-oz", "reason": "Plans changed"}))
    else:
        ok(budget(client, show, "ada_tc", "off-budget", rider_id=rider, max_cents=61824))

    middle = estimate(client, show, "ada_tc")
    if source == "budget":
        assert middle["my_budgets"][rider]["max_cents"] == 61824
        assert middle["parties"] == before["parties"]
    else:
        assert middle["parties"][rider]["total_cents"] > first["total_cents"]
    if restore and source == "entry":
        ok(client.post(event_path + "/entries", headers=h(), json={"request_id": "off-reenter-oz",
            "intent": "enter", "rider_id": "r_other", "horse_id": None, "division_id": oz["division_id"]}))
    elif restore:
        ok(set_items(client, show, rid="restore-coaching", items=ITEMS))
    final = estimate(client, show, "ada_tc")
    if restore:
        assert final["parties"] == before["parties"]
    if source == "entry":
        assert final["version"] == before["version"]
    assert client.get(path, headers=h(actor)).status_code == 404
    assert db[SHARES].count_documents({"designation": row["id"]}) == 1
    monkeypatch.setenv("FINANCE_FEATURES", "estimate_review")
    reopened_at = datetime.now(timezone.utc)
    stored = planning_records(db)
    reopened = client.get(path, headers=h(actor))
    again = client.get(path, headers=h(actor))
    assert (again.status_code, again.json()) == (reopened.status_code, reopened.json())
    assert planning_records(db) == stored, "Opening the personal review must not share or rewrite a snapshot"
    assert ok(client.get(ASSIGNMENTS, headers=h(actor)))["items"] == active
    if source == "budget":
        assert ok(reopened) == {"current": original, "history": [original]}
        assert db[SHARES].find_one({"_id": saved["_id"]}) == saved
        return

    assert reopened.status_code in (200, 409)
    stale = reopened.json()
    new_decision = response_body(version, first, "declined", "attempt-on-retired-share")
    assert client.post(path, headers=h(actor), json=new_decision).status_code == 409
    assert stale.get("current") is None, "The earlier answered estimate is still being presented as current"
    assert stale.get("can_recover_current") is True, "The accepted payer has no actionable recovery on their personal review"
    assert ok(reopened) == {"current": None, "history": [original], "can_recover_current": True}
    replay = response_body(version, first, "reviewed_for_planning", "before-closure")
    assert client.post(path, headers=h(actor), json=replay).status_code == 409
    assert planning_records(db) == stored

    # Only the accepted payer's explicit personal action starts the new share.
    sharing_started = datetime.now(timezone.utc)
    recovered = post_with_retry(client, db, path + "/recover-current", actor, {
        "designation_version": version, "previous_estimate_version": first["estimate_version"],
        "request_id": "recover-current-share"})
    sharing_finished = datetime.now(timezone.utc)
    assert db[SHARES].count_documents({"designation": row["id"], "version": version, "payer": actor}) == 2
    stored_after_share = planning_records(db)
    view = read_review(client, path, actor)
    assert planning_records(db) == stored_after_share
    assert recovered == view
    fresh = view["current"]
    assert fresh["estimate_version"] != first["estimate_version"]
    assert_shared(fresh, final["parties"][rider])
    assert reopened_at <= sharing_started <= datetime.fromisoformat(fresh["shared_at"]) <= sharing_finished
    assert view["history"] == [original]
    declined = respond(client, db, path, actor, version, fresh, "declined", "after-reopening")
    assert read_review(client, path, actor) == {"current": declined, "history": [original, declined]}
    assert ok(client.get(ASSIGNMENTS, headers=h(actor)))["items"] == active
    assert db[PARTIES].find_one({"_id": row["id"]})["accepted_at"] == accepted_at
    assert db[SHARES].count_documents({"designation": row["id"], "version": version, "payer": actor}) == 2
    assert db[SHARES].find_one({"_id": saved["_id"]}) == saved


def test_unanswered_share_refuses_a_first_decision_after_off_period_round_trip(
        client, show, db, monkeypatch, accepted_personal_review):
    _, path, version = accepted_personal_review
    first = read_review(client, path, "sam_tc")["current"]
    assert first["state"] == "shared" and first["responded_at"] is None
    monkeypatch.delenv("FINANCE_FEATURES")
    raised = [{**ITEMS[0], "amount_cents": ITEMS[0]["amount_cents"] + 5000}, *ITEMS[1:]]
    higher = ok(set_items(client, show, rid="raise-unanswered", items=raised))
    restored = ok(set_items(client, show, rid="restore-unanswered", items=ITEMS))
    assert higher["parties"]["r_adult"]["total_cents"] > first["total_cents"]
    assert_shared(first, restored["parties"]["r_adult"])
    monkeypatch.setenv("FINANCE_FEATURES", "estimate_review")
    stored = planning_records(db)
    decision = response_body(version, first, "reviewed_for_planning", "late-first-decision")
    result = client.post(path, headers=h("sam_tc"), json=decision)
    assert result.status_code == 409, "A restored price cannot revive an unanswered, superseded share"
    assert planning_records(db) == stored


@pytest.mark.parametrize("source,field", [
    *(pytest.param("student", field, id="indirect-student-" + field) for field in
      ("linked_user_id", "user_id", "rider_user_id", "minor_user_id", "student_user_id", "birthdate")),
    *(pytest.param("rider", field, id="rider-" + field) for field in
      ("user_id", "rider_user_id", "minor_user_id", "student_user_id", "birthdate")),
    pytest.param("profile-linked-rider", "student_user_id", id="rider-reached-only-through-student"),
    pytest.param("control", None, id="unlinked-corroborating-student"),
    pytest.param("control", "no-rider", id="adult-without-rider"),
])
def test_adult_resolver_checks_each_corroborating_record(client, isolated_app_database, source, field):
    from core.db import db as app_store
    from core.event_estimate_authority import Authority

    db = isolated_app_database
    uid = "fixture-adult"
    db.barns.insert_one({"id": BARN, "name": "Fixture barn", "status": "active"})
    person = {"id": uid, "role": "parent", "barn_id": BARN, "birthdate": "1985-02-04"}
    student = {"id": "fixture-student", "barn_id": BARN, "birthdate": "1985-02-04", "minor_status": "adult"}
    rider = {"id": "fixture-rider", "barn_id": BARN, "student_profile_id": student["id"], "user_id": uid}
    if source == "control" and field is None:
        person.pop("birthdate")  # The unique, unlinked student supplies the positive age band.
    elif source != "control":
        record = student if source == "student" else rider
        if source == "profile-linked-rider":
            student["linked_user_id"] = uid
            del rider["user_id"]
        elif source == "rider" and field == "user_id":
            rider["rider_user_id"] = uid  # Keep the rider in the resolver's normal candidate set.
        record[field] = "1988-04-05" if field == "birthdate" else "inconsistent-fixture-value"
    db.users.insert_one(person)
    if field != "no-rider":
        db.riders.insert_one(rider)
        db.student_profiles.insert_one(student)
    resolve = Authority(app_store, BARN).adult
    if source == "control":
        found, _ = client.portal.call(resolve, uid)
        assert found["id"] == uid
    else:
        with pytest.raises(HTTPException) as refusal:
            client.portal.call(resolve, uid)
        assert refusal.value.status_code == 404


def supporting_student(db, *, direct):
    """The existing ordinary account has no age of its own. Only this student supplies it."""
    uid = "other_tc"
    sid = "sp_direct_support" if direct else "sp_rider_support"
    student = {"id": sid, "barn_id": BARN, "minor_status": "adult", "birthdate": "1985-02-04"}
    if direct:
        student["linked_user_id"] = uid
    else:
        db.riders.insert_one({"id": "r_support", "barn_id": BARN, "user_id": uid, "student_profile_id": sid})
    db.student_profiles.insert_one(student)
    return sid


def record_other_profile_owner(db, sid):
    # The account-side pointer is itself a claim, including before the
    # student has a linked_user_id. This fixture account never makes a request.
    db.users.insert_one({"id": "fixture-profile-owner", "barn_id": BARN, "role": "rider",
                         "role_status": "active", "account_status": "active", "student_profile_id": sid,
                         "birthdate": "1985-02-04", "minor_status": "adult", "email": "fixture-profile-owner@example.test"})


def resolve_supporting_adult(client):
    from core.db import db as app_store
    from core.event_estimate_authority import Authority

    # Each check models a new eligibility operation with its own source cache.
    return client.portal.call(Authority(app_store, BARN).adult, "other_tc")


@pytest.mark.parametrize("path,reciprocal,conflict", [
    pytest.param("direct", False, True, id="direct-other-owner"),
    pytest.param("indirect", False, True, id="rider-linked-other-owner"),
    pytest.param("direct", True, True, id="reciprocal-and-other-owner"),
    pytest.param("both", False, True, id="second-contributing-student-has-other-owner"),
    pytest.param("direct", True, False, id="unique-reciprocal-owner"),
])
def test_adult_resolver_checks_reverse_student_ownership(client, db, path, reciprocal, conflict):
    if path == "both":
        supporting_student(db, direct=True)
    sid = supporting_student(db, direct=path == "direct")
    if reciprocal:
        db.users.update_one({"id": "other_tc"}, {"$set": {"student_profile_id": sid}})
    person, _ = resolve_supporting_adult(client)
    assert person["id"] == "other_tc"
    if conflict:
        record_other_profile_owner(db, sid)
        with pytest.raises(HTTPException) as refusal:
            resolve_supporting_adult(client)
        assert refusal.value.status_code == 404


@pytest.mark.parametrize("operation", ["candidate-lookup", "pending-acceptance", "accepted-review"])
def test_personal_estimate_rechecks_supporting_student_owner(client, show, db, monkeypatch, operation):
    from core import event_estimate_reviews as reviews

    # Exercise the personal assignment with an empty estimate.
    ok(set_items(client, show, rid="empty-review-fixture", items=[]))
    sid = supporting_student(db, direct=False)
    path = nomination_path(show, "r_adult")
    address = {"email": "other_tc@example.test"}
    candidate = ok(client.post(path + "/lookup", headers=h("ada_tc"), json=address))
    assert set(candidate) == {"display_name", "choice_id"} and candidate["choice_id"]
    if operation != "candidate-lookup":
        row = ok(client.post(path, headers=h("ada_tc"), json={
            "request_id": "offer-planning-assignment", "choice_id": candidate["choice_id"]}))
        assert row["status"] == "pending"
        personal = f"{ASSIGNMENTS}/{row['id']}"
        if operation == "accepted-review":
            accept(client, db, row, "other_tc", "Ada")
            assert client.get(personal + "/review", headers=h("other_tc")).status_code == 200

    record_other_profile_owner(db, sid)
    # Stop on an unfixed resolver, before sending any negative API request.
    with pytest.raises(HTTPException) as refusal:
        resolve_supporting_adult(client)
    assert refusal.value.status_code == 404

    # Also stop at the route's authority boundary if a fresh API check would
    # disagree with preflight. An assertion here aborts the transaction.
    adult = reviews.Authority.adult
    candidate_refusals = []

    async def observe_candidate(authority, uid):
        if uid != "other_tc":
            return await adult(authority, uid)
        try:
            await adult(authority, uid)
        except HTTPException as exc:
            candidate_refusals.append(exc.status_code)
            raise
        pytest.fail("The conflicting profile passed the route's candidate validation")

    monkeypatch.setattr(reviews.Authority, "adult", observe_candidate)
    if operation == "candidate-lookup":
        result = client.post(path + "/lookup", headers=h("ada_tc"), json=address)
    elif operation == "pending-acceptance":
        result = client.post(personal + "/accept", headers=h("other_tc"), json={
            "request_id": "accept-planning-assignment", "version": row["version"], "accept": True})
    else:
        result = client.get(personal + "/review", headers=h("other_tc"))
    assert result.status_code == 404
    assert set(candidate_refusals) == {404}
    scope = {"barn_id": BARN, "event_id": show["id"], "rider_id": "r_adult"}
    assert db[reviews.SHARES].count_documents(scope) == 0
    if operation == "pending-acceptance":
        assert db[reviews.PARTIES].count_documents({**scope, "status": "pending", "version": row["version"]}) == 1


@pytest.mark.parametrize("names", [("Lee", "Lee"), (" Lee  Ray ", "lee ray"), ("", "   ")],
                         ids=["same-name", "normalized-name", "privacy-fallback"])
def test_guardian_choices_withhold_indistinguishable_payers(client, show, db, monkeypatch, names):
    two_guardians(client, show, db, monkeypatch)
    # Robin can nominate but is not one of the two paying guardians.
    add_adult(db, monkeypatch, "pat_tc", "parent", "Pat")
    ok(client.post(STUDENT + "/guardian-links", headers=h(), json={"guardian_user_id": "pat_tc", "is_primary": False}))
    ok(client.post(STUDENT + "/guardian-consents", headers=h(), json={"guardian_user_id": "pat_tc",
        "workflow": "payment", "scope_reference": student_workflow_scope("sp_teen_tc", "payment"),
        "policy_version": "billing-payment-v1"}))
    path = nomination_path(show, "r_teen") + "/choices"
    def choices():
        return ok(client.get(path, headers=h("robin_tc")))
    assert sorted(c["display_name"] for c in choices()["items"] if c["choice_id"]) == ["Lee", "Pat"]
    for uid, name in zip(("guardian_tc", "pat_tc"), names):
        db.users.update_one({"id": uid}, {"$set": {"full_name": name}})
    offered = choices()
    assert offered["can_address"] is False
    assert not [c for c in offered["items"] if c.get("choice_id") and c.get("disabled") is not True], (
        "Neither paying guardian has a distinguishing label that Robin is allowed to use")
    assert not any(value in str(offered) for value in ("@", "guardian_tc", "pat_tc", "sp_teen_tc"))


@pytest.mark.parametrize("audience", ["nominator", "nominee"])
def test_same_title_parties_project_their_own_event_date(client, show, db, monkeypatch, audience):
    first_date, next_date = "2027-03-06", "2027-03-20"
    ok(client.patch(f"{ROOT}/{show['id']}", headers=h(), json={
        "version": show["version"], "request_id": "date-first-show", "start_date": first_date}))
    other = ok(client.post(ROOT, headers=h(), json={"request_id": "second-show", "title": "Show",
        "start_date": next_date, "notes": "Staff setup note", "divisions": [{"name": "A"}]}))
    other_path = f"{ROOT}/{other['id']}"
    ok(client.post(other_path + "/status", headers=h(), json={
        "request_id": "open-second-show", "version": other["version"], "status": "open"}))
    ok(client.post(other_path + "/entries", headers=h(), json={
        "request_id": "enter-second-show", "rider_id": "r_adult", "division_id": other["divisions"][0]["id"], "intent": "enter"}))
    if audience == "nominee":
        add_adult(db, monkeypatch, "sam_tc", "barn_owner", "Sam")
    expected = {}
    for index, (event, date) in enumerate(((show, first_date), (other, next_date))):
        if audience == "nominator":
            expected[event["id"]] = date
        else:
            path = nomination_path(event, "r_adult")
            choice = ok(client.post(path + "/lookup", headers=h("ada_tc"), json={"email": "sam_tc@example.test"}))
            designation = ok(client.post(path, headers=h("ada_tc"), json={
                "choice_id": choice["choice_id"], "request_id": f"offer-dated-show-{index}"}))
            expected[designation["id"]] = date
    if audience == "nominator":
        # The existing account payer sees their ordinary estimate, and has no nomination subject.
        assert "r_adult" in estimate(client, show, "adult_tc")["parties"]
        assert ok(client.get(ASSIGNMENTS + "/subjects", headers=h("adult_tc")))["items"] == []
        rows = ok(client.get(ASSIGNMENTS + "/subjects", headers=h("ada_tc")))["items"]
        key = "event_id"
    else:
        rows = ok(client.get(ASSIGNMENTS, headers=h("sam_tc")))["items"]
        key = "id"
        assert all(r["status"] == "pending" for r in rows)
    assert len(rows) == 2 and {r[key] for r in rows} == set(expected)
    for r in rows:
        assert (r["barn_name"], r["event_title"], r["rider_name"]) == ("TC Barn", "Show", "Ada")
        assert not ({"notes", "location", "parties", "lines", "total_cents", "budgets", "email", "entries"} & r.keys())
        assert "Staff setup note" not in str(r)
        assert r["start_date"] == expected[r[key]]
        other_date = next_date if expected[r[key]] == first_date else first_date
        assert other_date not in str(r)


def test_a_guardian_goes_on_choosing_the_payer_for_a_rider_who_is_18_until_she_takes_over_the_billing(
        client, show, db, monkeypatch):
    from datetime import date
    two_guardians(client, show, db, monkeypatch)
    db.student_profiles.update_one({"id": "sp_teen_tc"}, {"$set": {"minor_status": "adult",
                                                                  "birthdate": f"{date.today().year - 19}-01-01"}})
    db.users.update_one({"id": "teen_tc"}, {"$set": {"full_name": "Tia"}})
    path = nomination_path(show, "r_teen")
    names = lambda actor, q: [c["display_name"] for c in ok(client.get(path + "/choices", headers=h(actor), params={"q": q}))["items"]]
    assert names("robin_tc", "Lee") == ["Lee"]  # Oz shares the name but is no guardian of Tia's
    assert nominate(client, db, show, "r_teen", "robin_tc", "Lee")["status"] == "pending"
    pays = lambda payer: db.billing_responsibilities.insert_one({
        "id": f"br_{payer}", "barn_id": BARN, "payer_user_id": payer, "rider_id": "r_teen", "student_profile_id": None,
        "horse_id": None, "status": "active", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01",
        "effective_through": None})
    pays("teen_tc")  # her own login accepts paying for herself
    assert client.get(path + "/choices", headers=h("robin_tc"), params={"q": "Lee"}).status_code == 404
    assert names("teen_tc", "") == ["Tia"]  # she decides for herself; Lee, who pays nothing, is no longer listed
    pays("robin_tc")  # a guardian who still pays part keeps their place; one who pays nothing does not
    assert names("robin_tc", "Lee") == [] and names("robin_tc", "Robin") == ["Robin"]
