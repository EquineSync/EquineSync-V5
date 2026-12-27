"""FF-36-R002 through the assembled Training API, plus one pure terms comparison."""
from copy import deepcopy
from datetime import datetime

import pytest

from core import training_events as te
from core.auth import create_token
from test_training_event_costs import BARN, ROOT, code, db, estimate, h, ok, on, set_items
from test_training_event_withdrawals import pin_active_page

ADA, OZ, TIA = "r_adult", "r_other", "r_teen"
START, END = "2026-12-04", "2026-12-05"
FLAG = "shared_expense_split"
LINE = "winter-show-hauling"
ALLOCATIONS = "training_event_shared_allocations"
# These are the existing expense, invoice, payment, credit and messaging stores.
DOWNSTREAM = (
    "expenses", "invoices", "payments", "payment_transactions", "payment_profiles",
    "barn_credit_wallets", "barn_credit_entries", "trainer_credit_wallets", "trainer_credit_entries",
    "messages", "group_messages", "notifications", "event_estimate_designations",
    "event_estimate_shares", "event_estimate_commands",
)
CASES = {
    "days": (
        {ADA: {"start_date": START, "end_date": END}, OZ: {"start_date": END, "end_date": END}},
        {ADA: 6667, OZ: 3334}, [OZ],
    ),
    "fixed": ({ADA: {"cents": 5500}, OZ: {"cents": 4501}}, {ADA: 5500, OZ: 4501}, []),
    "percentages": (
        {ADA: {"basis_points": 2500}, OZ: {"basis_points": 7500}},
        {ADA: 2500, OZ: 7501}, [OZ],
    ),
}


@pytest.fixture
def winter_show(client, db, on, monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", FLAG)
    event = ok(client.post(ROOT, headers=h(), json={
        "request_id": "split-show", "title": "Winter Show", "start_date": START, "end_date": END,
        "divisions": [{"name": "Open", "capacity": 2, "waitlist": True}, {"name": "Second"}],
    }))
    path = f"{ROOT}/{event['id']}"
    opened = ok(client.post(path + "/status", headers=h(), json={
        "request_id": "split-open", "version": event["version"], "status": "open",
    }))
    db.guardian_workflow_consents.insert_one({
        "id": "split-signup", "barn_id": BARN, "student_profile_id": "sp_teen_tc",
        "guardian_user_id": "guardian_tc", "workflow": "event_signup",
        "scope_reference": f"training_event:{event['id']}", "policy_version": "event-signup-v1",
        "status": "granted", "effective_at": "2026-01-01T00:00:00+00:00", "expires_at": None, "revoked_at": None,
    })
    # Oz enters first. Entry order never decides the remaining cent: the largest remainder does, then stable rider ID.
    for seq, (rider, horse, division) in enumerate(((OZ, None, 0), (ADA, "h1", 0), (ADA, "h2", 1), (TIA, "h3", 0))):
        ok(client.post(path + "/entries", headers=h(), json={
            "request_id": f"split-entry-{seq}", "intent": "enter", "rider_id": rider, "horse_id": horse,
            "division_id": opened["divisions"][division]["id"],
        }))
    roster = active_entries(db, event)
    assert sorted((row["rider_id"], row["state"]) for row in roster) == [
        (ADA, te.ENTERED), (ADA, te.ENTERED), (OZ, te.ENTERED), (TIA, te.WAITLISTED),
    ]
    ok(set_items(client, event, items=[{"kind": "hauling", "amount_cents": 10001, "basis": "shared"}]))
    return event


def active_entries(db, event):
    return list(db[te.ENTRIES].find({"barn_id": BARN, "event_id": event["id"], "active": True}))


def collection_rows(db, names):
    return {name: list(db[name].find({}).sort("_id", 1)) for name in names}


def database_rows(db):
    names = [name for name in db.list_collection_names() if not name.startswith("system.")]
    return {name: rows for name, rows in collection_rows(db, names).items() if rows}


def allocation_path(event):
    return f"{ROOT}/{event['id']}/shared-allocations"


def preview_body(method="days", *, inputs=None, prior=None):
    return {
        "line_id": LINE, "label": "Shared hauling", "currency": "USD", "total_cents": 10001,
        "method": method, "inputs": deepcopy(CASES[method][0] if inputs is None else inputs),
        "prior_allocation_id": prior,
    }


def preview(client, event, body):
    return ok(client.post(allocation_path(event) + "/preview", headers=h(), json=body))


def approval_body(body, shown, request_id):
    return {**body, "preview_version": shown["preview_version"], "request_id": request_id}


def approve(client, event, body):
    return client.post(allocation_path(event) + "/approve", headers=h(), json=body)


def reopen(client, event, receipt):
    return ok(client.get(f"{allocation_path(event)}/{receipt['id']}", headers=h()))


def assert_split(shown, body, cents, remainder, roster):
    assert {key: shown[key] for key in body} == body
    assert shown["rounding_rule"] == ("exact_cents" if body["method"] == "fixed" else "largest_remainder_then_rider_id")
    assert shown["remainder_recipients"] == remainder
    assert sum(row["cents"] for row in shown["rows"]) == shown["total_cents"] == sum(cents.values())
    assert len(shown["rows"]) == len(cents)
    assert {row["rider_id"]: row["cents"] for row in shown["rows"]} == cents
    for row in shown["rows"]:
        assert sorted((entry["id"], entry["version"]) for entry in row["entries"]) == sorted(
            (entry["id"], entry["version"]) for entry in roster
            if entry["state"] == te.ENTERED and entry["rider_id"] == row["rider_id"]
        )


def impact(client, event, entry=None):
    params = {"entry_id": entry["id"]} if entry else {}
    return ok(client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h(), params=params))


def withdraw(client, event, entry):
    shown = impact(client, event, entry)
    assert shown["affected"][0]["entry_id"] == entry["id"]
    return ok(client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/withdraw", headers=h(), json={
        "request_id": f"split-withdraw-{entry['id']}", "version": entry["version"], "reason": "Cannot attend",
        "preview_version": shown["preview_version"],
    }))


def test_tc_winter_show_previews_all_methods_with_exact_cents_and_no_writes(client, db, winter_show):
    roster = active_entries(db, winter_show)
    ordinary = estimate(client, winter_show)
    assert set(ordinary["parties"]) == {ADA, OZ}
    before = database_rows(db)

    for method, (inputs, cents, recipients) in CASES.items():
        body = preview_body(method)
        shown = preview(client, winter_show, body)
        assert isinstance(shown["preview_version"], str) and shown["preview_version"]
        assert_split(shown, body, cents, recipients, roster)
        # A different client render/input order must not change the calculation or preview identity.
        reversed_body = preview_body(method, inputs=dict(reversed(list(inputs.items()))))
        again = preview(client, winter_show, reversed_body)
        assert_split(again, body, cents, recipients, roster)
        assert again["preview_version"] == shown["preview_version"]

    zero = preview_body("percentages", inputs={ADA: {"basis_points": 0}, OZ: {"basis_points": 10000}})
    assert_split(preview(client, winter_show, zero), zero, {ADA: 0, OZ: 10001}, [], roster)
    # Two civil dates, including both endpoints, yield a 2:1 ratio even for a one-day visit.
    assert estimate(client, winter_show) == ordinary
    assert database_rows(db) == before

    db.riders.update_one({"barn_id": BARN, "id": ADA}, {"$set": {"full_name": "Zoe"}})
    db.riders.update_one({"barn_id": BARN, "id": OZ}, {"$set": {"full_name": "Aaron"}})
    visible = ok(client.get(f"{ROOT}/{winter_show['id']}", headers=h()))
    assert {row["rider_id"]: row["rider_name"] for row in visible["entries"] if row["state"] == te.ENTERED} == {
        ADA: "Zoe", OZ: "Aaron",
    }
    before = database_rows(db)
    body = preview_body()
    assert_split(preview(client, winter_show, body), body, CASES["days"][1], CASES["days"][2], roster)
    assert database_rows(db) == before

    # Put a zero-weight rider first while two positive parties leave a cent.
    # This catches a rounder that distributes to all rider IDs, including zero. With largest remainder the cent goes to
    # Oz (remainder 6667 of 10000) ahead of curious (3333); floor-then-rider-ID would have given it to curious.
    curious = "r_curious"
    ok(client.post(f"{ROOT}/{winter_show['id']}/entries", headers=h(), json={
        "request_id": "split-zero-weight-control", "intent": "enter", "rider_id": curious,
        "horse_id": "h4", "division_id": winter_show["divisions"][1]["id"],
    }))
    body = preview_body("percentages", inputs={
        ADA: {"basis_points": 0}, OZ: {"basis_points": 6667}, curious: {"basis_points": 3333},
    })
    before = database_rows(db)
    assert_split(preview(client, winter_show, body), body, {ADA: 0, curious: 3333, OZ: 6668},
                 [OZ], active_entries(db, winter_show))
    assert database_rows(db) == before



@pytest.mark.parametrize("weights,cents,recipients", [
    # Largest remainder, not rider ID: r_b's 6000 beats r_a's 3000 (floor-then-rider-ID gave the cent to r_a).
    ({"r_c": 7000, "r_a": 1000, "r_b": 2000}, {"r_a": 0, "r_b": 1, "r_c": 2}, ["r_b"]),
    # Two cents left: r_c (6668) first, then r_a and r_b tie at 6666 and stable rider ID takes r_a, whatever the input
    # order (floor-then-rider-ID gave them to r_a and r_b).
    ({"r_c": 3334, "r_b": 3333, "r_a": 3333}, {"r_a": 1, "r_b": 0, "r_c": 1}, ["r_a", "r_c"]),
    # A tie alone: stable rider ID. A zero weight never gets a cent.
    ({"r_c": 5000, "r_b": 5000, "r_a": 0}, {"r_a": 0, "r_b": 1, "r_c": 0}, ["r_b"]),
])
def test_ff36_r002_left_cents_go_to_the_largest_remainders_then_stable_rider_id(weights, cents, recipients):
    from core.training_shared_allocations import calculate

    total = sum(cents.values())
    body = {"line_id": LINE, "label": "Shared hauling", "currency": "USD", "total_cents": total, "method": "percentages",
            "inputs": {rid: {"basis_points": value} for rid, value in weights.items()}}
    got = calculate(body, {"start_date": START, "end_date": END}, [{"rider_id": rid} for rid in weights])
    assert {row["rider_id"]: row["cents"] for row in got["rows"]} == cents
    assert got["remainder_recipients"] == recipients
    assert got["rounding_rule"] == "largest_remainder_then_rider_id"

def test_tc_approval_retry_impact_and_withdrawals_preserve_v1_then_link_v2(client, db, winter_show):
    roster = active_entries(db, winter_show)
    ordinary = estimate(client, winter_show)
    before = collection_rows(db, DOWNSTREAM)
    assert impact(client, winter_show)["downstream"]["shared_costs"] == "not_recorded_in_equinesync"

    body = preview_body()
    command = approval_body(body, preview(client, winter_show, body), "split-approve-v1")
    alternative = preview_body("fixed")
    mismatched_retry = approval_body(alternative, preview(client, winter_show, alternative), command["request_id"])
    assert mismatched_retry["preview_version"] != command["preview_version"]
    receipt = ok(approve(client, winter_show, command))
    assert receipt["version"] == 1 and receipt["event_id"] == winter_show["id"]
    assert receipt["approved_by_user_id"] == "trainer_tc" and receipt["request_id"] == command["request_id"]
    stamp = datetime.fromisoformat(receipt["approved_at"])
    assert stamp.utcoffset() is not None
    assert_split(receipt, body, CASES["days"][1], CASES["days"][2], roster)
    stored_v1 = db[ALLOCATIONS].find_one({"barn_id": BARN, "event_id": winter_show["id"], "id": receipt["id"]})
    assert stored_v1 is not None and stored_v1["version"] == 1
    for key in ("line_id", "method", "total_cents", "inputs", "rows", "rounding_rule",
                "remainder_recipients", "approved_by_user_id", "approved_at", "request_id"):
        assert stored_v1[key] == receipt[key]
    committed = database_rows(db)
    assert reopen(client, winter_show, receipt) == {"receipt": receipt, "withdrawals": []}
    assert ok(approve(client, winter_show, command)) == receipt
    refused = approve(client, winter_show, mismatched_retry)
    assert refused.status_code == 409 and code(refused) == "request_id_reused"
    assert reopen(client, winter_show, receipt) == {"receipt": receipt, "withdrawals": []}
    assert database_rows(db) == committed
    estimate_after_approval = estimate(client, winter_show)
    assert {key: estimate_after_approval[key] for key in ordinary if key != "shared_allocations"} == {
        key: value for key, value in ordinary.items() if key != "shared_allocations"
    }
    assert {"id": receipt["id"], "version": 1, "label": body["label"]} in estimate_after_approval["shared_allocations"]

    ada = next(row for row in roster if row["rider_id"] == ADA)
    oz = next(row for row in roster if row["rider_id"] == OZ)
    shown_impact = impact(client, winter_show, oz)
    assert shown_impact["downstream"]["shared_costs"] != "not_recorded_in_equinesync"
    assert (receipt["id"], 1) in {
        (item["allocation_id"], item["version"]) for item in shown_impact["shared_allocations"]
    }
    withdraw(client, winter_show, ada)
    assert reopen(client, winter_show, receipt) == {"receipt": receipt, "withdrawals": []}
    assert sum(row["rider_id"] == ADA and row["state"] == te.ENTERED for row in active_entries(db, winter_show)) == 1
    withdraw(client, winter_show, oz)
    source = db[te.ENTRIES].find_one({"id": oz["id"], "event_id": winter_show["id"], "barn_id": BARN})
    assert source["state"] == te.WITHDRAWN and not source["active"]

    withdrawn = database_rows(db)
    view = reopen(client, winter_show, receipt)
    assert database_rows(db) == withdrawn
    assert view["receipt"] == receipt
    disposition, = view["withdrawals"]
    assert {key: disposition[key] for key in ("rider_id", "approved_cents", "status", "entry_id", "entry_version")} == {
        "rider_id": OZ, "approved_cents": CASES["days"][1][OZ], "status": "unresolved", "entry_id": oz["id"],
        "entry_version": source["version"],
    }
    # The fixture has a real signup consent. It does not cover the hauling line.
    assert disposition.get("accepted_term") is None
    assert estimate(client, winter_show)["parties"][ADA]["total_cents"] == 10001

    revised = preview_body("fixed", inputs={ADA: {"cents": 10001}}, prior=receipt["id"])
    v2 = ok(approve(client, winter_show, approval_body(
        revised, preview(client, winter_show, revised), "split-approve-v2")))
    assert v2["version"] == 2 and v2["id"] != receipt["id"] and v2["line_id"] == receipt["line_id"]
    assert_split(v2, revised, {ADA: 10001}, [], active_entries(db, winter_show))
    after = database_rows(db)
    assert reopen(client, winter_show, v2) == {"receipt": v2, "withdrawals": []}
    assert reopen(client, winter_show, receipt) == view
    assert ok(approve(client, winter_show, command)) == receipt
    assert database_rows(db) == after
    assert db[ALLOCATIONS].find_one({"_id": stored_v1["_id"]}) == stored_v1
    assert db[ALLOCATIONS].count_documents({"barn_id": BARN, "event_id": winter_show["id"], "line_id": LINE}) == 2
    assert collection_rows(db, DOWNSTREAM) == before


def test_named_withdrawal_beyond_active_page_reviews_complete_queue_and_saved_split(client, db, winter_show, monkeypatch):
    event = winter_show
    path = f"{ROOT}/{event['id']}"
    scope = {"barn_id": BARN, "event_id": event["id"]}
    entries = db[te.ENTRIES]
    target, = [row for row in active_entries(db, event) if row["rider_id"] == OZ]
    body = preview_body()
    approval = approval_body(body, preview(client, event, body), "split-off-page-approval")
    receipt = ok(approve(client, event, approval))
    assert {row["rider_id"]: row["cents"] for row in receipt["rows"]} == CASES["days"][1]
    template = entries.find_one({**scope, "id": target["id"]}, {"_id": 0})

    def row(key, state, division_id, **extra):
        return {**template, "id": key, "create_request_id": key, "rider_id": key, "state": state,
                "division_id": division_id, "entered_at": None, "entered_revision": None, **extra}

    second = event["divisions"][1]["id"]
    requested_states = (te.WAITLISTED, te.INTERESTED, te.REQUESTED, te.AWAITING_TRAINER)
    tail = [row(f"zz-queue-{state}", state, target["division_id"]) for state in requested_states]
    tail[0].update(waitlist_position=2, waitlist_seq=100)
    controls = [
        row("zz-foreign-event", te.WAITLISTED, target["division_id"], event_id="split-foreign-event"),
        row("zz-foreign-barn", te.REQUESTED, target["division_id"], barn_id="split-foreign-barn"),
        row("zz-inactive", te.WITHDRAWN, target["division_id"], active=False, withdrawn_from_state=te.INTERESTED),
    ]
    entries.insert_many([
        *(row(f"aa-queue-{i:04d}", te.INTERESTED, second) for i in range(5000)),
        *tail, *controls,
    ])
    old_page = pin_active_page(db, scope, monkeypatch, order="id")
    first_page = old_page()
    assert len(first_page) == 5000
    off_page = {target["id"], *(row["id"] for row in tail)}
    assert off_page.isdisjoint(first_page)
    assert entries.count_documents({**scope, "active": True, "id": {"$in": list(off_page)}}) == len(off_page)
    assert entries.count_documents({**scope, "active": True, "division_id": target["division_id"],
                                    "state": {"$in": list(requested_states)}}) == 5

    for missing in [*(r["id"] for r in controls), "tee-does-not-exist"]:
        assert client.get(path + "/withdrawal-preview", headers=h(), params={"entry_id": missing}).status_code == 404
    # The capped roster UI already sends this unbound form of the command.
    direct = {"request_id": "split-unbound-withdrawal", "reason": "Cannot attend", "version": 1}
    direct_path = path + "/entries/" + first_page[0] + "/withdraw"
    ok(client.post(direct_path, headers=h(), json=direct))
    direct_record = entries.find_one({**scope, "id": first_page[0]})
    assert (direct_record["state"], direct_record["active"], direct_record["version"]) == (te.WITHDRAWN, False, 2)
    ok(client.post(direct_path, headers=h(), json=direct))
    assert entries.find_one({**scope, "id": first_page[0]}) == direct_record
    # Replace the padding row so the exact target remains outside the tested page.
    entries.insert_one(row("aa-replacement", te.INTERESTED, second))
    assert off_page.isdisjoint(old_page())

    downstream = collection_rows(db, DOWNSTREAM)
    before = database_rows(db)
    shown = impact(client, event, target)
    assert [(r["entry_id"], r["version"], r["state"]) for r in shown["affected"]] == [
        (target["id"], target["version"], te.ENTERED),
    ]
    assert shown["scope"] == "entry" and shown["places_freed"] == 1
    assert shown["waitlist"] == [{"division": "Open", "places_freed": 1, "waiting": 2,
                                 "other_requests": 3, "admitted_automatically": 0}]
    assert shown["shared_allocations"] == [{"allocation_id": receipt["id"], "version": 1, "label": body["label"]}]
    assert shown["shared_allocation_approved_cents"] == {receipt["id"]: CASES["days"][1][OZ]}
    assert database_rows(db) == before

    live_waiter = tail[0]
    ok(client.post(path + "/entries/" + live_waiter["id"] + "/withdraw", headers=h(), json={
        "request_id": "split-off-page-queue-change", "reason": "No longer waiting", "version": live_waiter["version"],
    }))
    unchanged = database_rows(db)
    target_path = path + "/entries/" + target["id"] + "/withdraw"
    command = {"request_id": "split-off-page-confirm", "version": target["version"], "reason": "Cannot attend",
               "preview_version": shown["preview_version"]}
    stale = client.post(target_path, headers=h(), json=command)
    assert stale.status_code == 409 and code(stale) == "preview_changed"
    assert database_rows(db) == unchanged
    fresh = impact(client, event, target)
    assert fresh["preview_version"] != shown["preview_version"]
    assert fresh["waitlist"] == [{**shown["waitlist"][0], "waiting": 1}]
    assert fresh["shared_allocations"] == shown["shared_allocations"]
    assert fresh["shared_allocation_approved_cents"] == shown["shared_allocation_approved_cents"]

    # Replacing an interested row leaves the counts unchanged and still changes the reviewed source.
    old_interest = tail[1]
    ok(client.post(path + "/entries/" + old_interest["id"] + "/withdraw", headers=h(), json={
        "request_id": "split-off-page-remove-interest", "reason": "No longer interested", "version": old_interest["version"],
    }))
    ok(client.post(path + "/entries", headers=h(), json={
        "request_id": "split-off-page-new-interest", "intent": "interest", "rider_id": "r_curious",
        "division_id": target["division_id"],
    }))
    unchanged = database_rows(db)
    command["preview_version"] = fresh["preview_version"]
    stale = client.post(target_path, headers=h(), json=command)
    assert stale.status_code == 409 and code(stale) == "preview_changed"
    assert database_rows(db) == unchanged
    updated = impact(client, event, target)
    assert updated["preview_version"] != fresh["preview_version"] and updated["waitlist"] == fresh["waitlist"]
    command["preview_version"] = updated["preview_version"]
    ok(client.post(target_path, headers=h(), json=command))
    exited = entries.find_one({**scope, "id": target["id"]})
    assert (exited["state"], exited["active"], exited["version"]) == (te.WITHDRAWN, False, target["version"] + 1)
    view = reopen(client, event, receipt)
    assert view["receipt"] == receipt
    assert view["withdrawals"] == [{"rider_id": OZ, "entry_id": target["id"], "entry_version": exited["version"],
                                   "withdrawn_at": exited["updated_at"], "approved_cents": CASES["days"][1][OZ],
                                   "status": "unresolved", "accepted_term": None}]
    committed = database_rows(db)
    ok(client.post(target_path, headers=h(), json=command))
    replayed = database_rows(db)
    prior_audit = committed.pop("audit_log", [])
    replay_audit = replayed.pop("audit_log", [])
    assert replayed == committed
    assert replay_audit[:len(prior_audit)] == prior_audit
    audit_delta = replay_audit[len(prior_audit):]
    expected_audit = {
        "action": "training_event.entry_withdrawn",
        "barn_id": BARN,
        "actor_user_id": "trainer_tc",
        "actor_role": "trainer",
        "resource_type": "training_event",
        "resource_id": event["id"],
        "outcome": "success",
        "status_code": 200,
        "metadata": {"entry_id": target["id"]},
    }
    assert [{key: row[key] for key in expected_audit} for row in audit_delta] == [expected_audit]

    # Approval replay preserves the full database, including the withdrawal audit.
    replayed["audit_log"] = replay_audit
    assert ok(approve(client, event, approval)) == receipt
    assert database_rows(db) == replayed
    assert collection_rows(db, DOWNSTREAM) == downstream
    assert entries.count_documents({**scope, "active": True, "state": te.WAITLISTED}) == 1


@pytest.mark.parametrize("history", ["still-entered", "recorded-exit"])
def test_legacy_cancelled_event_reads_only_supported_withdrawal_evidence(client, db, winter_show, history):
    event = winter_show
    scope = {"barn_id": BARN, "event_id": event["id"]}
    entries = db[te.ENTRIES]
    target, = [row for row in active_entries(db, event) if row["rider_id"] == OZ]
    body = preview_body()
    receipt = ok(approve(client, event, approval_body(body, preview(client, event, body), "split-legacy-approval")))
    if history == "recorded-exit":
        shown = impact(client, event)
        ok(client.post(f"{ROOT}/{event['id']}/cancel", headers=h(), json={
            "request_id": "split-legacy-cancel", "preview_version": shown["preview_version"], "reason": "Show cancelled",
        }))
    else:
        # Historical inconsistent fixture. Only the event has a recorded cancellation.
        db[te.EVENTS].update_one({"barn_id": BARN, "id": event["id"]}, {"$set": {"status": te.CANCELLED}})
    entries.update_many(scope, {"$unset": {"entered_at": "", "entered_revision": "", "withdrawn_revision": ""}})
    stored = entries.find_one({**scope, "id": target["id"]})
    assert db[te.EVENTS].find_one({"barn_id": BARN, "id": event["id"]})["status"] == te.CANCELLED
    before = database_rows(db)
    read = reopen(client, event, receipt)
    assert read["receipt"] == receipt
    approved, = [row for row in read["receipt"]["rows"] if row["rider_id"] == OZ]
    assert approved["cents"] == CASES["days"][1][OZ] and approved["entries"] == [{"id": target["id"], "version": target["version"]}]
    oz_withdrawals = [row for row in read["withdrawals"] if row["rider_id"] == OZ]
    if history == "still-entered":
        assert stored["active"] and stored["state"] == te.ENTERED
        assert oz_withdrawals == []
        assert OZ in read.get("unavailable_entry_history", [])
    else:
        assert stored["state"] == te.WITHDRAWN and stored["withdrawn_from_state"] == te.ENTERED
        assert oz_withdrawals == [{"rider_id": OZ, "entry_id": target["id"], "entry_version": stored["version"],
                                  "withdrawn_at": stored["updated_at"], "approved_cents": CASES["days"][1][OZ],
                                  "status": "unresolved", "accepted_term": None}]
        assert OZ not in read.get("unavailable_entry_history", [])
    assert database_rows(db) == before


@pytest.mark.parametrize("journey", ["continuous", "final-exit", "leave-and-return", "waitlist-only"])
def test_approved_withdrawal_facts_follow_actual_event_participation(client, db, winter_show, journey):
    show = winter_show
    scope = {"barn_id": BARN, "event_id": show["id"]}
    roster = active_entries(db, show)
    original, = [row for row in roster if row["rider_id"] == OZ]
    body = preview_body()
    receipt = ok(approve(client, show, approval_body(body, preview(client, show, body), "split-withdrawal-history")))
    assert_split(receipt, body, CASES["days"][1], CASES["days"][2], roster)
    stored = db[ALLOCATIONS].find_one({**scope, "id": receipt["id"]})
    downstream = collection_rows(db, DOWNSTREAM)
    ref = {"allocation_id": receipt["id"], "version": 1, "label": body["label"]}

    def enter_oz(event, division, request_id, *, horse=None):
        ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h(), json={
            "request_id": request_id, "intent": "enter", "rider_id": OZ, "horse_id": horse,
            "division_id": event["divisions"][division]["id"],
        }))
        return db[te.ENTRIES].find_one({
            "barn_id": BARN, "event_id": event["id"], "create_request_id": request_id, "rider_id": OZ,
        })

    def source_fact(entry):
        row = db[te.ENTRIES].find_one({**scope, "id": entry["id"]})
        assert (row["active"], row["state"], row["withdrawn_from_state"], row["version"]) == (
            False, te.WITHDRAWN, te.ENTERED, entry["version"] + 1,
        )
        assert datetime.fromisoformat(row["updated_at"]).utcoffset() is not None
        return {"rider_id": OZ, "entry_id": row["id"], "entry_version": row["version"], "withdrawn_at": row["updated_at"]}

    def disposition(fact):
        return {**fact, "approved_cents": CASES["days"][1][OZ], "status": "unresolved", "accepted_term": None}

    if journey in {"continuous", "final-exit"}:
        later = enter_oz(show, 1, "split-next-division")
        assert (later["state"], later["active"]) == (te.ENTERED, True)
    elif journey == "waitlist-only":
        # Different pair, but the first division is full. A waitlisted rider
        # has no entered place here even if they hold one at another event.
        waiting = enter_oz(show, 0, "split-only-waiting", horse="h4")
        assert (waiting["state"], waiting["active"]) == (te.WAITLISTED, True)
        other = ok(client.post(ROOT, headers=h(), json={
            "request_id": "split-other-show", "title": "Other show", "start_date": START, "end_date": END,
            "divisions": [{"name": "Open"}],
        }))
        other = ok(client.post(f"{ROOT}/{other['id']}/status", headers=h(), json={
            "request_id": "split-other-show-open", "version": other["version"], "status": "open",
        }))
        assert enter_oz(other, 0, "split-enter-other-show")["state"] == te.ENTERED
        other_body = {**preview_body("fixed", inputs={OZ: {"cents": 10001}}), "label": "Other hauling"}
        other_receipt = ok(approve(client, other, approval_body(
            other_body, preview(client, other, other_body), "split-other-show-approve")))
        assert other_receipt["id"] != receipt["id"]
        assert client.get(f"{allocation_path(other)}/{receipt['id']}", headers=h()).status_code == 404

    original_impact = impact(client, show, original)
    assert original_impact["shared_allocations"] == [ref]
    assert original_impact["downstream"]["shared_costs"] == "approved_allocations"
    assert [{key: row[key] for key in ("entry_id", "state")} for row in original_impact["affected"]] == [
        {"entry_id": original["id"], "state": te.ENTERED},
    ]
    withdraw(client, show, original)
    first = source_fact(original)

    if journey == "continuous":
        view = reopen(client, show, receipt)
        assert view["receipt"] == receipt
        assert [(row["id"], row["state"]) for row in active_entries(db, show) if row["rider_id"] == OZ] == [
            (later["id"], te.ENTERED),
        ]
        assert view["withdrawals"] == []
        assert [{key: row.get(key) for key in first} for row in view.get("contributing_entry_withdrawals", [])] == [first]
    elif journey == "final-exit":
        final_impact = impact(client, show, later)
        assert [row["entry_id"] for row in final_impact["affected"]] == [later["id"]]
        withdraw(client, show, later)
        final = source_fact(later)
        assert datetime.fromisoformat(final["withdrawn_at"]) > datetime.fromisoformat(first["withdrawn_at"])
        view = reopen(client, show, receipt)
        assert {
            "receipt": view["receipt"], "withdrawals": view["withdrawals"],
            "impact": final_impact.get("shared_allocations", []), "impact_status": final_impact["downstream"]["shared_costs"],
        } == {
            "receipt": receipt, "withdrawals": [disposition(final)],
            "impact": [ref], "impact_status": "approved_allocations",
        }
    elif journey == "leave-and-return":
        departed = reopen(client, show, receipt)
        assert departed["receipt"] == receipt and departed["withdrawals"] == [disposition(first)]
        later = enter_oz(show, 1, "split-return-after-leaving")
        assert (later["state"], later["active"]) == (te.ENTERED, True)
        assert later["id"] != first["entry_id"]
        assert OZ in estimate(client, show)["parties"]
        returned = reopen(client, show, receipt)
        assert returned["receipt"] == receipt and returned["withdrawals"] == departed["withdrawals"]
    else:
        assert [(row["id"], row["state"]) for row in active_entries(db, show) if row["rider_id"] == OZ] == [
            (waiting["id"], te.WAITLISTED),
        ]
        view = reopen(client, show, receipt)
        assert view["receipt"] == receipt and view["withdrawals"] == [disposition(first)]
        assert reopen(client, other, other_receipt) == {"receipt": other_receipt, "withdrawals": []}
        assert impact(client, other)["shared_allocations"] == [
            {"allocation_id": other_receipt["id"], "version": 1, "label": "Other hauling"},
        ]

    assert db[ALLOCATIONS].find_one({**scope, "id": receipt["id"]}) == stored
    for row in roster:
        if row["rider_id"] != OZ:
            assert db[te.ENTRIES].find_one({**scope, "id": row["id"]}) == row
    assert collection_rows(db, DOWNSTREAM) == downstream


@pytest.mark.parametrize("change", ["dates", "partial-roster", "competing-approval"])
def test_stale_shared_allocation_cannot_approve(client, db, winter_show, change):
    body = preview_body()
    displayed = preview(client, winter_show, body)
    command = approval_body(body, displayed, "split-losing-approval")
    if change == "dates":
        event = ok(client.get(f"{ROOT}/{winter_show['id']}", headers=h()))
        updated = ok(client.patch(f"{ROOT}/{winter_show['id']}", headers=h(), json={
            "request_id": "split-date-change", "version": event["version"], "end_date": "2026-12-06",
        }))
        assert updated["end_date"] != event["end_date"]
    elif change == "partial-roster":
        # Same rider IDs and cents, different contributing entry IDs/versions.
        ada = next(row for row in active_entries(db, winter_show) if row["rider_id"] == ADA)
        withdraw(client, winter_show, ada)
    else:
        competing = preview_body("fixed")
        alternative = preview(client, winter_show, competing)
        winner = ok(approve(client, winter_show, approval_body(competing, alternative, "split-winning-approval")))
        assert winner["version"] == 1 and winner["line_id"] == body["line_id"]
    assert displayed["preview_version"]
    before = database_rows(db)
    assert approve(client, winter_show, command).status_code == 409
    assert database_rows(db) == before


def test_complete_5000_entry_preview_refuses_approval_after_5001st_entry(client, db, winter_show, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection, AsyncIOMotorCursor
    from server import db as app_db

    scope = {"barn_id": BARN, "event_id": winter_show["id"]}
    entries = db[te.ENTRIES]
    entered = {**scope, "active": True, "state": te.ENTERED}
    assert entries.count_documents(entered) == 3
    template = entries.find_one({**entered, "rider_id": ADA}, {"_id": 0})

    def row(index, rider_id):
        key = f"split-cap-{index:04d}"
        return {**template, "id": key, "create_request_id": key, "rider_id": rider_id,
                "horse_id": key, "horse_key": key}

    # Keep the real waitlisted Tia row ahead of the bulk inserts. The two
    # estimate readers have no sort, so select a valid, reproducible DB order.
    assert entries.count_documents({**scope, "active": True, "state": te.WAITLISTED, "rider_id": TIA}) == 1
    entries.insert_many([row(i, ADA) for i in range(4997)])
    original_find = AsyncIOMotorCollection.find

    def find_in_fixture_order(collection, *args, **kwargs):
        cursor = original_find(collection, *args, **kwargs)
        query = args[0] if args else kwargs.get("filter")
        if (collection.full_name == entries.full_name and query and query.get("active") is True
                and all(query.get(key) == value for key, value in scope.items())):
            return cursor.hint([("$natural", 1)])
        return cursor

    monkeypatch.setattr(AsyncIOMotorCollection, "find", find_in_fixture_order)
    body = preview_body()
    roster = list(entries.find(entered))
    assert len(roster) == 5000
    before = database_rows(db)
    shown = preview(client, winter_show, body)
    assert_split(shown, body, CASES["days"][1], CASES["days"][2], roster)
    ordinary = estimate(client, winter_show)
    assert {rid: party["total_cents"] for rid, party in ordinary["parties"].items()} == {ADA: 5001, OZ: 5000}
    assert {party["rider_id"]: party["entry_ids"] for party in ordinary["shared_allocation_parties"]} == {
        party["rider_id"]: sorted(entry["id"] for entry in party["entries"]) for party in shown["rows"]
    }
    assert database_rows(db) == before

    later = row(4997, "r_curious")
    entries.insert_one(later)
    assert entries.count_documents(entered) == 5001
    assert entries.count_documents({**entered, "id": later["id"], "rider_id": "r_curious"}) == 1
    before = database_rows(db)
    command = approval_body(body, shown, "split-cap-stale-approval")
    rejected = approve(client, winter_show, command)
    assert rejected.status_code == 409 and code(rejected) == "roster_too_large"
    # A fresh caller supplying the new rider still cannot preview a partial roster.
    fresh = preview_body(inputs={**body["inputs"], "r_curious": {"start_date": END, "end_date": END}})
    rejected = client.post(allocation_path(winter_show) + "/preview", headers=h(), json=fresh)
    assert rejected.status_code == 409 and code(rejected) == "roster_too_large"
    capped = estimate(client, winter_show)
    assert capped["parties"] == ordinary["parties"]
    assert capped["estimate_version"] == ordinary["estimate_version"]
    assert capped["shared_allocation_parties"] is None and capped["shared_allocations"] == []
    assert db[ALLOCATIONS].count_documents(scope) == 0
    assert database_rows(db) == before

    # Withdraw Oz only after Mongo has returned the initial estimate roster.
    # The old second query can now see the smaller roster and wrongly enable
    # the editor with Oz still present and the last rider missing.
    fetched = []
    matched = []
    find = AsyncIOMotorCollection.find
    to_list = AsyncIOMotorCursor.to_list
    oz = entries.find_one({**entered, "rider_id": OZ})
    trainer = db.users.find_one({"id": "trainer_tc"}, {"_id": 0})

    def watch_estimate_roster(collection, *args, **kwargs):
        cursor = find(collection, *args, **kwargs)
        query = args[0] if args else kwargs.get("filter")
        if collection.full_name == entries.full_name and query == entered:
            matched.append(cursor)
        return cursor

    async def withdraw_after_fetch(cursor, *args, **kwargs):
        rows = await to_list(cursor, *args, **kwargs)
        if any(cursor is match for match in matched):
            fetched.append([row.get("id") for row in rows])
            if len(fetched) == 1:
                await te.withdraw_entry(app_db, trainer, winter_show["id"], oz["id"], {
                    "request_id": "split-cap-withdraw-oz", "reason": "Cannot attend", "version": oz["version"],
                })
        return rows

    with monkeypatch.context() as between_reads:
        between_reads.setattr(AsyncIOMotorCollection, "find", watch_estimate_roster)
        between_reads.setattr(AsyncIOMotorCursor, "to_list", withdraw_after_fetch)
        raced = estimate(client, winter_show)
    assert set(fetched[0][:5000]) == {entry["id"] for entry in roster}
    assert fetched[0][5000:] in ([], [later["id"]])
    exited = entries.find_one({**scope, "id": oz["id"]})
    assert (exited["active"], exited["state"], exited["version"]) == (False, te.WITHDRAWN, oz["version"] + 1)
    assert entries.count_documents(entered) == 5000

    after_withdrawal = database_rows(db)
    current = estimate(client, winter_show)
    assert current["can_preview_shared_allocation"] is True
    assert {rid: party["total_cents"] for rid, party in current["parties"].items()} == {ADA: 5001, "r_curious": 5000}
    assert {party["rider_id"]: party["entry_ids"] for party in current["shared_allocation_parties"]} == {
        ADA: sorted(entry["id"] for entry in roster if entry["rider_id"] == ADA),
        "r_curious": [later["id"]],
    }
    assert current["estimate_version"] != raced["estimate_version"]
    assert database_rows(db) == after_withdrawal
    assert raced["version"] == ordinary["version"]
    assert raced["parties"] == ordinary["parties"] and raced["estimate_version"] == ordinary["estimate_version"]
    assert raced["shared_allocation_parties"] is None
    assert len(fetched) == 1


def test_invalid_shared_allocation_inputs_and_forged_terms_never_approve(client, db, winter_show):
    valid = preview_body()
    shown = preview(client, winter_show, valid)
    before = database_rows(db)
    invalid = [
        preview_body(inputs={ADA: CASES["days"][0][ADA]}),
        preview_body(inputs={**CASES["days"][0], TIA: {"start_date": START, "end_date": END}}),
        preview_body(inputs={**CASES["days"][0], OZ: {"start_date": END, "end_date": START}}),
        preview_body(inputs={**CASES["days"][0], OZ: {"start_date": START, "end_date": "2026-12-06"}}),
        preview_body("fixed", inputs={ADA: {"cents": -1}, OZ: {"cents": 10002}}),
        preview_body("fixed", inputs={ADA: {"cents": 5500}, OZ: {"cents": 4500}}),
        preview_body("percentages", inputs={ADA: {"basis_points": -1}, OZ: {"basis_points": 10001}}),
        preview_body("percentages", inputs={ADA: {"basis_points": 0}, OZ: {"basis_points": 0}}),
        preview_body("percentages", inputs={ADA: {"basis_points": 2500}, OZ: {"basis_points": 7499}}),
        {**valid, "accepted_term": {"disposition": "retained", "version": 1}},
    ]
    for index, body in enumerate(invalid):
        assert client.post(allocation_path(winter_show) + "/preview", headers=h(), json=body).status_code == 422
        command = approval_body(body, shown, f"split-invalid-{index}")
        assert approve(client, winter_show, command).status_code in {409, 422}
    # A different, valid split also cannot be saved with the displayed days fingerprint.
    changed = approval_body(preview_body("fixed"), shown, "split-changed-method")
    assert approve(client, winter_show, changed).status_code == 409
    assert database_rows(db) == before


def test_shared_allocation_is_scoped_to_event_authority_and_both_switches(client, db, winter_show, monkeypatch):
    event_path = f"{ROOT}/{winter_show['id']}"
    path = allocation_path(winter_show)
    ordinary = estimate(client, winter_show, "adult_tc")
    assert set(ordinary["parties"]) == {ADA}
    assert estimate(client, winter_show).get("can_preview_shared_allocation") is True
    assert not ordinary.get("can_preview_shared_allocation")

    body = preview_body()
    shown = preview(client, winter_show, body)
    command = approval_body(body, shown, "split-gates")
    receipt = ok(approve(client, winter_show, command))
    read = f"{path}/{receipt['id']}"
    db.barns.insert_one({"id": "split_other_barn", "name": "Other barn", "status": "active"})
    db.users.insert_one({"id": "outside_trainer", "barn_id": "split_other_barn", "role": "trainer",
                         "email": "outside_trainer@example.test", "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    outside = {"Authorization": f"Bearer {create_token('outside_trainer', 'trainer', 'split_other_barn')}"}
    assert client.get(event_path, headers=outside).status_code == 404

    def assert_denied(headers, allowed):
        assert client.post(path + "/preview", headers=headers, json=body).status_code in allowed
        assert client.post(path + "/approve", headers=headers, json=command).status_code in allowed
        assert client.get(read, headers=headers).status_code in allowed

    before = database_rows(db)
    assert_denied(h("adult_tc"), {403, 404})
    assert_denied(outside, {404})
    assert client.get(f"{event_path}/withdrawal-preview", headers=outside).status_code == 404
    monkeypatch.setenv("FINANCE_FEATURES", "estimate_review")
    assert not estimate(client, winter_show).get("can_preview_shared_allocation")
    assert_denied(h(), {404})
    assert impact(client, winter_show)["downstream"]["shared_costs"] == "not_recorded_in_equinesync"
    monkeypatch.setenv("FINANCE_FEATURES", FLAG)
    with monkeypatch.context() as disabled:
        disabled.delenv("TRAINING_FEATURES")
        assert_denied(h(), {404})
        assert client.get(event_path, headers=h()).status_code == 404
    assert database_rows(db) == before

    # Existing permission checks can emit a denial audit outside the R002 read/write comparison.
    assert client.get(f"{event_path}/withdrawal-preview", headers=h("adult_tc")).status_code == 403
    assert client.get("/api/feature-modules/expenses", headers=h()).status_code == 403


@pytest.fixture
def guest_trainer(db):
    guest_id, home_barn = "split_guest_trainer", "split_guest_home"
    db.barns.insert_one({"id": home_barn, "name": "Guest home barn", "status": "active"})
    db.users.insert_one({
        "id": guest_id, "email": "split_guest_trainer@example.test", "full_name": "Guest Trainer",
        "role": "barn_manager", "barn_id": home_barn, "email_verified": True,
        "account_status": "active", "role_status": "active",
    })
    db.account_memberships.insert_one({
        "id": "split_guest_membership", "compatibility_key": f"invite:{BARN}:{guest_id}:trainer",
        "user_id": guest_id, "source": "invite", "account_type": "facility", "account_id": BARN,
        "barn_id": BARN, "role": "trainer", "membership_status": "active", "role_status": "active",
        "is_primary": False,
    })
    home = {"Authorization": f"Bearer {create_token(guest_id, 'barn_manager', home_barn)}"}
    active = {**home, "X-Active-Barn": BARN}
    return guest_id, home_barn, home, active


def test_same_barn_manager_can_edit_training_but_only_trainer_can_use_shared_allocations(client, db, winter_show, guest_trainer):
    manager_id = "split_tc_manager"
    db.users.insert_one({
        "id": manager_id, "email": "split_tc_manager@example.test", "full_name": "TC Manager", "barn_id": BARN,
        "role": "barn_manager", "email_verified": True, "account_status": "active", "role_status": "active",
    })
    manager = {"Authorization": f"Bearer {create_token(manager_id, 'barn_manager', BARN)}"}
    event_path = f"{ROOT}/{winter_show['id']}"
    event = ok(client.get(event_path, headers=manager))
    assert event["can_manage"] is True
    changed = ok(client.patch(event_path, headers=manager, json={
        "request_id": "split-manager-ordinary-edit", "version": event["version"], "notes": "Ordinary event update",
    }))
    assert changed["version"] == event["version"] + 1
    assert ok(client.get(event_path + "/withdrawal-preview", headers=manager))["scope"] == "event"
    assert not ok(client.get(event_path + "/estimate", headers=manager)).get("can_preview_shared_allocation")

    _, home_barn, home, active = guest_trainer
    home_actor = ok(client.get("/api/auth/me", headers=home))
    active_actor = ok(client.get("/api/auth/me", headers=active))
    assert (home_actor["barn_id"], home_actor["role"]) == (home_barn, "barn_manager")
    assert (active_actor["barn_id"], active_actor["role"]) == (BARN, "trainer")
    assert client.get(event_path, headers=home).status_code == 404
    active_event = ok(client.get(event_path, headers=active))
    assert (active_event["id"], active_event["can_manage"]) == (winter_show["id"], True)

    assert estimate(client, winter_show).get("can_preview_shared_allocation") is True
    assert ok(client.get(event_path + "/estimate", headers=active)).get("can_preview_shared_allocation") is True

    path = allocation_path(winter_show)
    body = preview_body()
    guest_preview = ok(client.post(path + "/preview", headers=active, json=body))
    assert_split(guest_preview, body, CASES["days"][1], CASES["days"][2], active_entries(db, winter_show))
    shown = preview(client, winter_show, body)
    command = approval_body(body, shown, "split-trainer-only")
    receipt = ok(approve(client, winter_show, command))
    assert receipt["approved_by_user_id"] == "trainer_tc"
    assert reopen(client, winter_show, receipt)["receipt"] == receipt
    assert ok(client.get(f"{path}/{receipt['id']}", headers=active))["receipt"] == receipt
    before = database_rows(db)
    assert client.post(path + "/preview", headers=manager, json=body).status_code in {403, 404}
    assert client.post(path + "/approve", headers=manager, json=command).status_code in {403, 404}
    assert client.get(f"{path}/{receipt['id']}", headers=manager).status_code in {403, 404}
    assert database_rows(db) == before


@pytest.mark.parametrize("target", ["entry", "event"])
def test_impact_membership_store_failure_is_retryable(client, db, winter_show, guest_trainer, monkeypatch, target):
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import AutoReconnect

    guest_id, _, home, active = guest_trainer
    oz, = [entry for entry in active_entries(db, winter_show) if entry["rider_id"] == OZ]
    path = f"{ROOT}/{winter_show['id']}/withdrawal-preview"
    params = {"entry_id": oz["id"]} if target == "entry" else {}
    body = preview_body()
    receipt = ok(approve(client, winter_show, approval_body(
        body, preview(client, winter_show, body), "split-impact-membership-approval")))
    find = AsyncIOMotorCollection.find
    failures = []
    private_error = "synthetic strict membership storage interruption"

    def fail_membership_snapshot(collection, *args, **kwargs):
        # Ordinary authentication uses the same collection without the allocation snapshot session.
        query = (args[0] if args else kwargs.get("filter")) or {}
        if (collection.full_name == db.account_memberships.full_name
                and query == {"user_id": guest_id, "membership_status": "active", "account_type": "facility"}
                and kwargs.get("session") is not None):
            failures.append(query)
            raise AutoReconnect(private_error)
        return find(collection, *args, **kwargs)

    before = database_rows(db)
    with monkeypatch.context() as outage:
        outage.setattr(AsyncIOMotorCollection, "find", fail_membership_snapshot)
        outage.setattr(client._transport, "raise_server_exceptions", False)
        actor = ok(client.get("/api/auth/me", headers=active))
        assert (actor["barn_id"], actor["role"]) == (BARN, "trainer")
        failed = client.get(path, headers=active, params=params)
        assert failures

        outage.delenv("FINANCE_FEATURES")
        count = len(failures)
        ordinary = ok(client.get(path, headers=active, params=params))
        assert ordinary["scope"] == target and ordinary["preview_version"]
        assert ordinary["downstream"]["shared_costs"] == "not_recorded_in_equinesync"
        assert "shared_allocations" not in ordinary and "shared_allocation_approved_cents" not in ordinary
        assert len(failures) == count

    recovered = ok(client.get(path, headers=active, params=params))
    assert recovered["scope"] == target and recovered["preview_version"]
    assert recovered["shared_allocations"] == [
        {"allocation_id": receipt["id"], "version": 1, "label": receipt["label"]},
    ]
    if target == "entry":
        assert recovered["shared_allocation_approved_cents"] == {receipt["id"]: CASES["days"][1][OZ]}
    assert database_rows(db) == before
    # Capability refusal can log an audit. Keep it outside the read-only snapshot.
    assert client.get(path, headers=home, params=params).status_code == 404
    assert client.get(path, headers=h("adult_tc"), params=params).status_code == 403

    assert failed.status_code == 503, failed.text
    public = failed.json()
    assert set(public) == {"detail"}
    detail = public["detail"]
    if isinstance(detail, dict):
        assert set(detail) <= {"code", "message"}
        detail = detail["message"]
    assert "retry" in detail.lower()
    assert private_error not in failed.text and receipt["id"] not in failed.text


def test_switch_off_preserves_ordinary_training_estimate_and_withdrawal_preview(client, db, winter_show, monkeypatch):
    monkeypatch.delenv("FINANCE_FEATURES")
    ordinary = estimate(client, winter_show)
    assert not ordinary.get("can_preview_shared_allocation") and not ordinary.get("shared_allocations")
    assert {rider: row["total_cents"] for rider, row in ordinary["parties"].items()} == {ADA: 5001, OZ: 5000}
    oz = next(row for row in active_entries(db, winter_show) if row["rider_id"] == OZ)
    shown = impact(client, winter_show, oz)
    assert [row["entry_id"] for row in shown["affected"]] == [oz["id"]]
    assert shown["downstream"]["shared_costs"] == "not_recorded_in_equinesync"
    assert not shown.get("shared_allocations")
    assert client.post(allocation_path(winter_show) + "/preview", headers=h(), json=preview_body()).status_code == 404


@pytest.fixture
def synthetic_terms():
    scope = {"barn_id": BARN, "event_id": "winter", "line_id": LINE, "rider_id": OZ, "allocation_version": 1}
    withdrawn_at = "2026-12-05T16:00:00+00:00"
    evidence = {**scope, "id": "accepted-hauling-oz-v1", "term_version": 3, "accepted_by_user_id": "other_tc",
                "accepted_at": "2026-12-04T16:00:00+00:00", "content_digest": "synthetic-immutable-hauling-term",
                "status": "accepted", "disposition": "retained"}
    return scope, withdrawn_at, evidence


def test_synthetic_accepted_term_matches_only_its_exact_line_party_version_and_time(synthetic_terms):
    # Imported at test execution so this pre-feature checkpoint remains collectable.
    # The comparison takes server-supplied evidence. No endpoint accepts this record.
    from core.training_shared_allocations import matching_withdrawal_term

    scope, withdrawn_at, evidence = synthetic_terms
    for outcome in ("retained", "released"):
        accepted = {**evidence, "disposition": outcome}
        assert matching_withdrawal_term(scope, withdrawn_at=withdrawn_at, evidence=accepted) == accepted
    for mismatch in (
        None, {"barn_id": "another"}, {"event_id": "another"}, {"line_id": "duty-work-fee"}, {"rider_id": ADA},
        {"allocation_version": 2}, {"accepted_at": withdrawn_at}, {"accepted_at": "2026-12-05T11:00:00-05:00"},
        {"accepted_at": "2026-12-05T17:00:00+00:00"},
        {"status": "outdated"}, {"status": "disputed"},
    ):
        row = None if mismatch is None else {**evidence, **mismatch}
        assert matching_withdrawal_term(scope, withdrawn_at=withdrawn_at, evidence=row) is None


@pytest.mark.parametrize("outcome", ["retained", "released"])
def test_synthetic_qualified_term_readback_keeps_original_split(synthetic_terms, outcome):
    # Use the same pure readback projection as the scoped GET. The evidence
    # belongs to this fixture only and is never submitted to the application.
    from core.training_shared_allocations import allocation_readback

    scope, withdrawn_at, evidence = synthetic_terms
    term = {**evidence, "disposition": outcome}
    receipt = {
        **preview_body(), "id": "winter-v1", "barn_id": BARN, "event_id": scope["event_id"], "version": 1,
        "approved_at": "2026-12-04T12:00:00+00:00", "approved_by_user_id": "trainer_tc",
        "rounding_rule": "floor_then_rider_id", "remainder_recipients": [ADA],
        "rows": [
            {"rider_id": ADA, "cents": 6668, "entries": [{"id": "ada-1", "version": 1}, {"id": "ada-2", "version": 1}]},
            {"rider_id": OZ, "cents": 3333, "entries": [{"id": "oz-1", "version": 1}]},
        ],
    }
    withdrawal = {"rider_id": OZ, "entry_id": "oz-1", "entry_version": 2, "withdrawn_at": withdrawn_at}
    original, supplied = deepcopy(receipt), deepcopy(term)

    readback = allocation_readback(receipt, [withdrawal], accepted_terms=(term,))

    assert {row["rider_id"]: row["cents"] for row in readback["receipt"]["rows"]} == {ADA: 6668, OZ: 3333}
    assert readback["receipt"]["version"] == 1 and readback["receipt"]["total_cents"] == 10001
    row, = readback["withdrawals"]
    assert (row["rider_id"], row["approved_cents"], row["status"]) == (OZ, 3333, outcome)
    assert {key: row["accepted_term"][key] for key in ("id", "term_version", "accepted_at")} == {
        key: supplied[key] for key in ("id", "term_version", "accepted_at")
    }
    assert receipt == original and term == supplied
    for invalid in ({**term, "accepted_at": withdrawn_at}, {**term, "line_id": "other-expense"}):
        unresolved = allocation_readback(receipt, [withdrawal], accepted_terms=(invalid,))
        assert unresolved["receipt"] == original
        assert unresolved["withdrawals"] == [
            {**withdrawal, "status": "unresolved", "approved_cents": 3333, "accepted_term": None},
        ]

    rival = {**term, "id": "competing-term", "content_digest": "synthetic-competing-term",
             "disposition": "released" if outcome == "retained" else "retained"}
    for competing in (rival, {**rival, "status": "disputed"}):
        for evidence_rows in ((term, competing), (competing, term)):
            unresolved = allocation_readback(receipt, [withdrawal], accepted_terms=evidence_rows)
            assert unresolved["receipt"] == original
            assert unresolved["withdrawals"] == [
                {**withdrawal, "status": "unresolved", "approved_cents": 3333, "accepted_term": None},
            ], evidence_rows

    for field, distinct in (("barn_id", "other-barn"), ("event_id", "other-event"), ("line_id", "other-line"),
                            ("rider_id", ADA), ("allocation_version", 2)):
        qualified = allocation_readback(receipt, [withdrawal], accepted_terms=({**rival, field: distinct}, term))
        assert qualified["receipt"] == original
        assert qualified["withdrawals"] == readback["withdrawals"], field
    assert receipt == original and term == supplied
