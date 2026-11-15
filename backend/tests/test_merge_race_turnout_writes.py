"""FF-06-R005, the two windows #1441 left open (CodeRabbit on #1441; HLC on #1440): a merge committing between a
turnout writer's merged check and its write.

- Approving a request for the Care Ledger's paddock writes ``horse_care_profiles``, a different document from the horse.
- Asking for a change inserts a request row.

Each now runs in one transaction that also makes a real, conditional write on the horse
(``lifecycle_state != merged``), the same condition the merge writes under. So the two conflict:

- A merge that committed before the transaction leaves the guard matching nothing.
- A merge that commits after the transaction's snapshot makes the guard a write conflict. with_transaction retries,
  and the retry matches nothing.

Either way the answer is #1400's 409 horse_merged, and nothing is written. Real application, normal JWT, test DB. The
merge is the same stand-in #1441's tests use (the merged state set on the horse), placed inside each window."""
from __future__ import annotations

import pytest

from test_merged_profile_refuses_care_writers import (ROOT, TO_KEPT_ASK, TO_KEPT_DECIDE, ask, merge_ace, th,
                                                      turnout)  # noqa: F401  (turnout is a fixture)


def _merge_after_the_check(monkeypatch, db):
    """The first merged check passes, then the merge commits: the window between check and write."""
    from core import horse_scope
    real = horse_scope.refuse_merged
    calls = []

    async def check_then_merge(mdb, user, horse, then):
        calls.append(horse["id"])
        await real(mdb, user, horse, then=then)
        if len(calls) == 1:
            merge_ace(db)
    monkeypatch.setattr(horse_scope, "refuse_merged", check_then_merge)
    return calls


def _merge_inside_the_transaction(monkeypatch, db):
    """The merge commits after the writer's transaction has read or written something (its snapshot is taken), and
    before the guard writes the horse. The guard is then a write conflict, and only with_transaction's retry sees the
    merge. Returns the guard's results, one per attempt."""
    from core import horse_scope
    real = horse_scope.hold_unmerged
    results = []

    async def merge_then_guard(mdb, horse_id, *, session):
        if not results:
            merge_ace(db)
        try:
            matched = await real(mdb, horse_id, session=session)
        except Exception as error:   # the write conflict: with_transaction retries the whole callback
            results.append(type(error).__name__)
            raise
        results.append(matched)
        return matched
    monkeypatch.setattr(horse_scope, "hold_unmerged", merge_then_guard)
    return results


def _approve(client, req, user="mgr_m"):
    return client.post(f"{ROOT}/turnout-requests/{req['id']}/decide", headers=th(user),
                       json={"decision": "approve", "version": req["version"]})


def _nothing_applied(db, req):
    assert db.horse_care_profiles.find_one({"horse_id": "h_ace"})["turnout"]["pasture_paddock_assignment"] == "North"
    assert db.horse_ledger_audit.count_documents({"action": "turnout_request_applied"}) == 0
    assert db.care_instruction_changes.count_documents({"horse_id": "h_ace"}) == 0
    row = db.turnout_change_requests.find_one({"id": req["id"]})
    assert row["state"] == "pending"   # reopened, so it can still be declined
    assert db.notifications.count_documents({"event_type": {"$in": [
        "turnout.request_approved", "turnout.changed_by_facility"]}}) == 0   # nobody is told it was approved


# ---------------- approving a Care Ledger paddock ----------------

def test_a_merge_between_the_check_and_the_ledger_write_leaves_the_paddock_unchanged(client, turnout, monkeypatch):
    asked = ask(client)
    assert asked.status_code == 200, asked.text
    req = asked.json()
    calls = _merge_after_the_check(monkeypatch, turnout)
    got = _approve(client, req)
    assert got.status_code == 409, got.text
    assert got.json()["detail"] == {"code": "horse_merged", "message": TO_KEPT_DECIDE}
    assert len(calls) == 2   # decide()'s check, then the answer after the write matched nothing
    _nothing_applied(turnout, req)


def test_a_merge_inside_the_ledger_transaction_is_caught_by_the_retry(client, turnout, monkeypatch):
    asked = ask(client)
    assert asked.status_code == 200, asked.text
    req = asked.json()
    results = _merge_inside_the_transaction(monkeypatch, turnout)
    got = _approve(client, req)
    assert got.status_code == 409, got.text
    assert got.json()["detail"] == {"code": "horse_merged", "message": TO_KEPT_DECIDE}
    assert results == ["OperationFailure", False]   # the first attempt conflicted; the retry saw the merge
    _nothing_applied(turnout, req)


def test_approving_on_a_horse_that_is_not_merged_still_writes_the_paddock(client, turnout):
    asked = ask(client)
    assert asked.status_code == 200, asked.text
    req = asked.json()
    before = turnout.horses.find_one({"id": "h_ace"}, {"_id": 0})
    got = _approve(client, req)
    assert got.status_code == 200, got.text
    assert turnout.horse_care_profiles.find_one({"horse_id": "h_ace"})["turnout"]["pasture_paddock_assignment"] == "East"
    assert turnout.horse_ledger_audit.count_documents({"action": "turnout_request_applied"}) == 1
    after = turnout.horses.find_one({"id": "h_ace"}, {"_id": 0})
    rest = lambda horse: {k: v for k, v in horse.items() if k != "updated_at"}
    assert rest(after) == rest(before) and after["updated_at"] > before["updated_at"]   # the guard touches updated_at only


def test_a_horse_with_no_ledger_yet_gets_one_and_a_merge_still_stops_it(client, turnout, monkeypatch):
    turnout.horse_care_profiles.delete_many({})   # no ledger at all: the request's base is none
    asked = ask(client)
    assert asked.status_code == 200, asked.text
    req = asked.json()
    results = _merge_inside_the_transaction(monkeypatch, turnout)
    got = _approve(client, req)
    assert got.status_code == 409, got.text
    assert got.json()["detail"] == {"code": "horse_merged", "message": TO_KEPT_DECIDE}
    assert results == ["OperationFailure", False]
    assert turnout.horse_care_profiles.count_documents({"horse_id": "h_ace"}) == 0   # the insert was rolled back


# ---------------- asking for a change ----------------

def test_a_merge_between_the_check_and_the_insert_leaves_no_request(client, turnout, monkeypatch):
    calls = _merge_after_the_check(monkeypatch, turnout)
    got = ask(client)
    assert got.status_code == 409, got.text
    assert got.json()["detail"] == {"code": "horse_merged", "message": TO_KEPT_ASK}
    assert len(calls) == 2
    assert turnout.turnout_change_requests.count_documents({}) == 0
    assert turnout.notifications.count_documents({"event_type": "turnout.request"}) == 0


def test_a_merge_inside_the_ask_transaction_is_caught_by_the_retry(client, turnout, monkeypatch):
    results = _merge_inside_the_transaction(monkeypatch, turnout)
    got = ask(client)
    assert got.status_code == 409, got.text
    assert got.json()["detail"] == {"code": "horse_merged", "message": TO_KEPT_ASK}
    assert results == ["OperationFailure", False]
    assert turnout.turnout_change_requests.count_documents({}) == 0   # the first attempt's insert was rolled back
    assert turnout.notifications.count_documents({"event_type": "turnout.request"}) == 0


def test_the_same_request_arriving_twice_at_once_still_answers_with_the_one_stored(client, turnout, monkeypatch):
    """A retry racing its first try: the lookup misses, the other copy is stored, and the insert hits the unique
    request id inside the transaction, which aborts. The answer is the stored request, replayed; only one exists, and
    the horse is not touched by the aborted guard."""
    from core import horse_scope
    real = horse_scope.refuse_merged
    body = {"target": "care_ledger", "field": "pasture_paddock_assignment", "value": "East", "request_id": "twice-at-once"}
    stored = {}

    async def the_other_copy_lands_first(mdb, user, horse, then):   # after the lookup missed, before the insert
        await real(mdb, user, horse, then=then)
        if not stored:
            stored["row"] = {"id": "tcr_other", "barn_id": "barn_mtr", "horse_id": "h_ace", "horse_name": "Ace",
                             "target": "care_ledger", "field": "pasture_paddock_assignment", "value": "East",
                             "base": "North", "state": "pending", "version": 1, "requested_by_user_id": "trainer_t",
                             "requested_by_name": "Trainer T", "requested_at": "2026-11-15T09:00:00+00:00",
                             "decided_by_user_id": None, "decided_at": None, "reason": None,
                             "owner_side_request": False, "request_id": "twice-at-once"}
            turnout.turnout_change_requests.insert_one(dict(stored["row"]))
    monkeypatch.setattr(horse_scope, "refuse_merged", the_other_copy_lands_first)
    got = client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=th("trainer_t"), json=body)
    assert got.status_code == 200, got.text
    assert got.json()["id"] == "tcr_other" and got.json()["replayed"] is True
    assert turnout.turnout_change_requests.count_documents({}) == 1
    assert "updated_at" not in turnout.horses.find_one({"id": "h_ace"})


def test_asking_on_a_horse_that_is_not_merged_still_stores_the_request(client, turnout):
    before = turnout.horses.find_one({"id": "h_ace"}, {"_id": 0})
    got = ask(client)
    assert got.status_code == 200, got.text
    assert turnout.turnout_change_requests.count_documents({"id": got.json()["id"], "state": "pending"}) == 1
    after = turnout.horses.find_one({"id": "h_ace"}, {"_id": 0})
    assert {k: v for k, v in after.items() if k != "updated_at"} == before


@pytest.mark.parametrize("field,value", [("turnout_schedule", "night")])
def test_the_horse_target_keeps_its_own_conditional_write(client, turnout, monkeypatch, field, value):
    """The horse's own turnout fields were already safe (#1441: the condition is in the write). Asking for one goes
    through the same transaction as any other request."""
    results = _merge_inside_the_transaction(monkeypatch, turnout)
    got = client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=th("trainer_t"), json={"field": field, "value": value})
    assert got.status_code == 409, got.text
    assert got.json()["detail"] == {"code": "horse_merged", "message": TO_KEPT_ASK}
    assert results == ["OperationFailure", False]
    assert turnout.turnout_change_requests.count_documents({}) == 0
