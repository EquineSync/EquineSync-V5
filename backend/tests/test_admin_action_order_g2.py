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
from test_admin_action_claims_d07_p01e2 import ACTION, RID, RTYPE, USER, callbacks, direct_request  # noqa: E402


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


def _phases(env):
    return [(r["metadata"]["phase"], r["outcome"]) for r in env.audit.rows]


def test_a_retry_that_finds_a_later_action_writes_nothing_and_its_history_ends_in_refused(env):  # noqa: F811
    with pytest.raises(HTTPException):
        go(direct_run(env, "late-key-0001", effect=_lost, landed=_answers(False)))
    before = _phases(env)
    assert before[-1] == ("outcome", "uncertain")
    with pytest.raises(HTTPException) as closed:
        go(direct_run(env, "late-key-0001", landed=_answers(claims.Superseded)))
    assert closed.value.status_code == 409 and closed.value.detail["code"] == "admin_action_not_applied"
    claim = env.store.only()
    assert claim["state"] == claims.SUPERSEDED and claim["unresolved"] is None and not env.effects
    assert _phases(env) == before + [("resolution", "refused")]
    meta = env.audit.rows[-1]["metadata"]
    assert (meta["action_id"], meta["superseded"]) == (claim["action_id"], True)


def test_a_superseded_claim_whose_closing_row_is_refused_stays_unsettled_for_the_next_read(env):  # noqa: F811
    with pytest.raises(HTTPException):
        go(direct_run(env, "late-key-0004", effect=_lost, landed=_answers(False)))
    for refuse, state in ((True, claims.UNCERTAIN), (False, claims.SUPERSEDED)):
        env.audit.refuse = refuse
        with pytest.raises(HTTPException) as closed:
            go(direct_run(env, "late-key-0004", landed=_answers(claims.Superseded)))
        assert closed.value.detail["code"] == "admin_action_not_applied"
        assert env.store.only()["state"] == state and env.store.only()["lease"] is None
        assert bool(env.store.only()["unresolved"]) is refuse
    assert _phases(env).count(("resolution", "refused")) == 1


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


def test_a_settled_retry_whose_resolution_row_is_refused_is_not_answered_as_success(env, monkeypatch):  # noqa: F811
    async def landed_then_lost(attempt):
        env.effects.append(attempt.action_id)
        raise RuntimeError("synthetic: the write's answer was lost")

    with pytest.raises(HTTPException):
        go(direct_run(env, "settle-key-0001", effect=landed_then_lost))
    env.audit.refuse = True
    with pytest.raises(HTTPException) as held:
        go(direct_run(env, "settle-key-0001"))
    detail = held.value.detail
    assert held.value.status_code == 503 and detail["code"] == "admin_action_uncertain"
    assert (detail["audit_outcome"], detail["audit_outcome_recorded"]) == ("success", False)
    assert env.store.only()["state"] == claims.UNCERTAIN
    env.audit.refuse = False
    assert go(direct_run(env, "settle-key-0001"))["reconciled"] is True
    assert env.store.only()["state"] == claims.COMPLETED and len(env.effects) == 1


def test_an_unreadable_claim_never_says_nothing_was_applied(env):  # noqa: F811
    """The note may have landed under this key: the unreadable record is what would tell."""
    go(direct_run(env, "blind-key-0001"))
    env.store.read_fails = True
    with pytest.raises(HTTPException) as held:
        go(direct_run(env, "blind-key-0001"))
    detail = held.value.detail
    assert held.value.status_code == 503 and detail["code"] == "admin_action_store_unavailable"
    assert "may have been applied" in detail["message"] and "nothing was applied" not in detail["message"]
    assert len(env.effects) == 1


@pytest.mark.parametrize("fault", ["precondition_read", "plan_write", "takeover_read_back"])
def test_a_fault_before_the_effect_does_not_hold_the_key_until_the_lease_ends(env, fault):  # noqa: F811
    key = "early-key-0001"
    over = {}
    if fault == "precondition_read":
        async def broken():
            raise RuntimeError("synthetic: the record could not be read")
        over["prepare"] = broken
    elif fault == "plan_write":
        env.store.on_update = lambda query, update: "raise" if (update.get("$set") or {}).get("plan") else None
    else:  # the first attempt is refused and released; the retry takes the claim and cannot read it back
        async def refuses():
            raise HTTPException(409, "synthetic: not yet")
        with pytest.raises(HTTPException):
            go(direct_run(env, key, prepare=refuses))
        find, reads = env.store.find_one, []

        async def second_read_fails(query, projection=None):
            reads.append(1)
            if len(reads) == 2:
                raise RuntimeError("synthetic: the claim could not be read back")
            return await find(query, projection)
        env.store.find_one = second_read_fails
    with pytest.raises((HTTPException, RuntimeError)):
        go(direct_run(env, key, **over))
    claim = env.store.only()
    assert (claim["lease"], claim["lease_until"], claim["effect_started_at"]) == (None, None, None) and not env.effects
    env.store.on_update = None
    assert go(direct_run(env, key))["ok"] is True and len(env.effects) == 1


def test_an_overtaken_write_whose_refused_row_is_lost_still_ends_in_refused(env):  # noqa: F811
    """The write matched nothing because a later action landed, and the outcome row that says so
    was lost: the claim is not closed until a resolution row says it."""
    async def overtaken(attempt):
        env.audit.refuse = True  # from here on the audit store is down
        return False

    with pytest.raises(HTTPException) as closed:
        go(direct_run(env, "late-key-0005", effect=overtaken, landed=_answers(claims.Superseded)))
    assert closed.value.detail["code"] == "admin_action_not_applied"
    assert env.store.only()["state"] == claims.UNCERTAIN and env.store.only()["unresolved"]
    env.audit.refuse = False
    with pytest.raises(HTTPException) as again:
        go(direct_run(env, "late-key-0005", landed=_answers(claims.Superseded)))
    assert again.value.detail["code"] == "admin_action_not_applied"
    assert env.store.only()["state"] == claims.SUPERSEDED
    assert _phases(env)[-1] == ("resolution", "refused")


def test_an_empty_plan_is_a_stored_plan(env):  # noqa: F811
    async def nothing_to_plan():
        return {}

    with pytest.raises(HTTPException):
        go(direct_run(env, "empty-key-0001", prepare=nothing_to_plan, effect=_lost))
    assert env.store.only()["plan"] == {}
    assert go(direct_run(env, "empty-key-0001", prepare=nothing_to_plan))["ok"] is True


def test_sharing_an_order_group_settles_nothing_until_the_route_names_the_other_action(env):  # noqa: F811
    with pytest.raises(HTTPException):
        go(direct_run(env, "shared-key-0001", order_group="shared", effect=_lost, landed=_answers(True)))
    lost = dict(env.store.only())
    assert lost["state"] == claims.UNCERTAIN

    async def other(key, **over):
        return await claims.run(env.db, request=direct_request(key), user=USER, action="admin.portal.another.action",
                                resource_type=RTYPE, resource_id=RID, payload={}, **{
                                    **callbacks(env), "order_group": "shared", "landed": _answers(True), **over})
    go(other("shared-key-0002"))
    assert env.store.rows[lost["_id"]] == lost
    go(other("shared-key-0003", settles=(ACTION,)))
    assert env.store.rows[lost["_id"]]["state"] == claims.COMPLETED
    [row] = [r for r in env.audit.rows if r["metadata"]["phase"] == "resolution"]
    assert (row["action"], row["metadata"]["action_id"]) == (ACTION, lost["action_id"])
