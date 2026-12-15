"""G2: the runner's order and confirmed-completion rules on the in-process claim store.

The same rules run against a real MongoDB in test_admin_webhook_note_runner_g2.py;
these are the faults a request cannot produce on its own.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from test_admin_action_claims_d07_p01e2 import direct_run, env, go  # noqa: E402,F401  (env is a fixture)


def _answers(value):
    async def answer(attempt):
        if isinstance(value, type):
            raise value()
        return value
    return answer


async def _lost(attempt):
    raise RuntimeError("synthetic: the write's answer was lost")


def test_a_claims_time_always_has_its_microseconds_so_text_order_is_time_order():
    whole = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
    assert claims._iso(whole) == "2026-12-15T12:00:00.000000+00:00"
    times = [whole.replace(microsecond=m) for m in (0, 1, 10, 999999)]
    assert sorted(map(claims._iso, reversed(times))) == [claims._iso(t) for t in times]


def test_the_group_is_the_actions_name_without_dots_and_is_stored_on_the_claim(env):  # noqa: F811
    go(direct_run(env, "group-key-0001"))
    assert env.store.only()["order_group"] == "admin_portal_support_status_change"
    attempt = claims.Attempt(env.store.only(), "group-key-0001", same_input=True)
    claim = env.store.only()
    assert attempt.order == f"{claim['created_at']}|{claim['_id']}"
    assert attempt.absent() == {
        f"{claims.PROOF_FIELD}.{claim['proof_key']}": {"$exists": False},
        f"{claims.PROOF_FIELD}.order_admin_portal_support_status_change": {"$not": {"$gte": attempt.order}}}


@pytest.mark.parametrize("name", ["record.status", "", "Record", "a" * 65])
def test_a_group_that_cannot_name_one_field_is_refused_before_anything_is_stored(env, name):  # noqa: F811
    with pytest.raises(ValueError):
        go(direct_run(env, "group-key-0002", order_group=name))
    assert env.store.writes == [] and env.audit.rows == [] and not env.effects


def test_a_write_that_matched_nothing_with_an_unreadable_proof_is_uncertain_never_not_applied(env):  # noqa: F811
    with pytest.raises(HTTPException) as held:
        go(direct_run(env, "unread-key-0001", effect=_answers(False), landed=_answers(None)))
    assert held.value.status_code == 503 and held.value.detail["code"] == "admin_action_uncertain"
    assert env.store.only()["state"] == claims.UNCERTAIN and env.store.only()["unresolved"]
    assert [r["outcome"] for r in env.audit.rows if r["metadata"]["phase"] == "outcome"] == ["uncertain"]


def test_a_retry_that_finds_a_later_action_is_closed_without_a_write_or_a_new_intent(env):  # noqa: F811
    with pytest.raises(HTTPException):
        go(direct_run(env, "late-key-0001", effect=_lost, landed=_answers(False)))
    rows = len(env.audit.rows)
    with pytest.raises(HTTPException) as closed:
        go(direct_run(env, "late-key-0001", landed=_answers(claims.Superseded)))
    assert closed.value.status_code == 409 and closed.value.detail["code"] == "admin_action_not_applied"
    assert env.store.only()["state"] == claims.SUPERSEDED and env.store.only()["unresolved"] is None
    assert len(env.audit.rows) == rows and not env.effects


def test_a_retry_refused_by_its_precondition_still_learns_that_a_later_action_landed(env):  # noqa: F811
    with pytest.raises(HTTPException):
        go(direct_run(env, "late-key-0002", effect=_lost, landed=_answers(False)))
    reads = []

    async def landed(attempt):
        reads.append(1)
        if len(reads) == 1:
            return False  # the later action lands between the two reads
        raise claims.Superseded()

    async def refuses():
        raise HTTPException(409, "synthetic: the record has moved on")

    with pytest.raises(HTTPException) as closed:
        go(direct_run(env, "late-key-0002", prepare=refuses, landed=landed))
    assert closed.value.detail["code"] == "admin_action_not_applied" and len(reads) == 2
    assert env.store.only()["state"] == claims.SUPERSEDED


def test_a_close_that_is_lost_changes_no_answer_and_is_made_by_the_next_request(env):  # noqa: F811
    with pytest.raises(HTTPException):
        go(direct_run(env, "late-key-0003", effect=_lost, landed=_answers(False)))
    env.store.on_update = lambda query, update: (
        "raise" if (update.get("$set") or {}).get("state") == claims.SUPERSEDED else None)
    for state in (claims.RUNNING, claims.SUPERSEDED):
        with pytest.raises(HTTPException) as closed:
            go(direct_run(env, "late-key-0003", landed=_answers(claims.Superseded)))
        assert closed.value.detail["code"] == "admin_action_not_applied"
        assert env.store.only()["state"] == state
        env.store.on_update = None
        if state == claims.RUNNING:  # the holder is gone; its lease ends
            env.store.only()["lease_until"] = "2000-01-01T00:00:00.000000+00:00"


def test_a_completion_read_back_under_another_action_id_is_not_this_ones_success(env):  # noqa: F811
    find = env.store.find_one

    async def other_id(query, projection=None):
        row = await find(query, projection)
        return {**row, "state": claims.COMPLETED, "action_id": "another"} if row and env.effects else row

    env.store.find_one = other_id
    env.store.on_update = lambda query, update: (
        "raise" if (update.get("$set") or {}).get("state") == claims.COMPLETED else None)
    with pytest.raises(HTTPException) as held:
        go(direct_run(env, "other-key-0001"))
    assert held.value.status_code == 503 and held.value.detail["audit_outcome"] == "success"
