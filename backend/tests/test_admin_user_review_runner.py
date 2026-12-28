"""FF-42-R002 (2): the user approve, reject and request-info under the durable action runner, on a real MongoDB.

The Care and Safety ruling on #1672 (8136587341), with no switch. One request gets the outcome it got before; what
changes is crossing requests and resends, each of which now refuses a second write:

1. Two decisions that cross (approve and reject, in both orders): one lands and the other is refused with 409,
   leaving no role change of its own, no notice and no success audit row.
2. A request-info's guard includes ``role_status``: one planned over a pending account is refused once a decision
   lands meanwhile, and a decision that crosses a request-info still lands over the state it read.
3. The same identity sent again, after a lost answer or not, confirms the action, with no second write and no
   notice.
4. Both paths: the portal's editor command, whose receipt id is the action's identity, and the direct route with an
   ``Idempotency-Key``. A direct request without a key is refused with 428 before anything is written.
5. Suspend and reactivate behave as on main (their own suite is test_admin_user_runner_g6); a suspend does not
   refuse a decision that crosses it, and the reverse.

Every case goes through the assembled app; the crossing ones hold a request at an exact store call, as the G2, G4,
G5 and G6 suites do.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import admin_editor_commands, audit_policy  # noqa: E402
from core.editor_commands import COLLECTION as RECEIPTS  # noqa: E402
from test_admin_audit_p01e2 import _super_admin  # noqa: E402
from test_admin_user_runner_g6 import _lose_users_write  # noqa: E402
from test_admin_webhook_note_runner_g2 import _entered, _Hold, _install  # noqa: E402

ADAPTER = "admin_user_action_editor"
ACTIONS = {"approve": "admin.user.approve", "reject": "admin.user.reject", "request-info": "admin.user.request_info"}
ROUTES = list(ACTIONS)
DECIDED = {"approve": "active", "reject": "rejected"}
OTHER = {"approve": "reject", "reject": "approve"}


@pytest.fixture
def acct(client, isolated_app_database):
    db = isolated_app_database
    uid, barn, headers = _super_admin(db)
    tag = uuid.uuid4().hex[:12]
    target = f"ff42r2-user-{tag}"
    db.users.insert_one({"id": target, "email": f"ff42r2-{tag}@example.test", "role": "horse_owner",
                         "barn_id": barn, "role_status": "pending", "account_status": "active",
                         "full_name": "Review target", "created_at": "2026-12-01T00:00:00+00:00"})
    return SimpleNamespace(db=db, client=client, uid=uid, barn=barn, headers=headers, target=target, tag=tag)


def _key(name):
    return f"ff42r2-{name}-{uuid.uuid4().hex[:12]}"


def _path(acct, route):
    return f"/api/admin/portal/users/{acct.target}/{route}"


def _send(acct, route, key):
    return acct.client.post(_path(acct, route), json={},
                            headers={**acct.headers, **({claims.HEADER: key} if key else {})})


def _row(acct):
    return acct.db.users.find_one({"id": acct.target}, {"_id": 0})


def _claims(acct, action=None):
    query = {"resource_id": acct.target, **({"action": ACTIONS[action]} if action else {})}
    return list(acct.db[claims.COLLECTION].find(query).sort("created_at", 1))


def _audit_rows(acct, action=None):
    pattern = f"^{ACTIONS[action]}" if action else "^admin\\.user\\.(approve|reject|request_info)"
    return list(acct.db.audit_log.find({"action": {"$regex": pattern}, "resource_id": acct.target}))


def _successes(acct, action_id):
    return acct.db.audit_log.count_documents({"metadata.action_id": action_id, "outcome": "success"})


def _notices(acct):
    return acct.db.notifications.count_documents({"user_id": acct.target})


def _writes(route):
    """A hold on this route's users write: a decision sets role_status, a request-info sets info_requested_at."""
    def match(query, update, *rest):
        fields = update.get("$set") or {}
        if route == "request-info":
            return "info_requested_at" in fields
        return fields.get("role_status") == DECIDED[route]
    return _Hold("users", "update_one", match)


def _overlap(acct, scenario):
    async def run():
        transport = httpx.ASGITransport(app=acct.client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
            def send(route, key):
                return asyncio.ensure_future(api.post(_path(acct, route), json={},
                                                      headers={**acct.headers, claims.HEADER: key}))
            return await scenario(send)
    return acct.client.portal.call(run)


def _hold_then(acct, monkeypatch, first, then):
    """Send ``first`` and hold it at its write; land ``then`` meanwhile; release ``first``. Both answers."""
    async def scenario(send):
        hold = _writes(first)
        _install(monkeypatch, [hold])
        task = send(first, _key("first"))
        await _entered(hold, task)
        landed = await send(then, _key("then"))
        hold.go.set()
        return await task, landed
    return _overlap(acct, scenario)


# ---------------------------------------------------------------------------
# 1. Two decisions that cross

@pytest.mark.parametrize("first", ["approve", "reject"])
def test_of_two_crossing_decisions_one_lands_and_the_other_is_refused_with_nothing_of_its_own(acct, monkeypatch,
                                                                                            first):
    late, landed = _hold_then(acct, monkeypatch, first, OTHER[first])
    assert landed.status_code == 200, landed.text
    # Approve and reject share one order group: the later landing refuses the earlier plan.
    assert late.status_code == 409 and late.json()["detail"]["code"] == "admin_action_not_applied", late.text
    row = _row(acct)
    assert row["role_status"] == DECIDED[OTHER[first]]  # the refused decision changed no role
    assert row["review_decided_by"] == acct.uid
    assert _successes(acct, late.json()["detail"]["action_id"]) == 0
    assert _successes(acct, landed.json()["audit_action_id"]) == 1
    assert _notices(acct) == 0


@pytest.mark.parametrize("route", ["approve", "reject"])
def test_a_decision_planned_over_a_status_that_has_since_changed_is_refused(acct, monkeypatch, route):
    """Something outside the runner moves role_status between the plan and the write: the write's guard on the
    status it read refuses it."""
    async def scenario(send):
        hold = _writes(route)
        _install(monkeypatch, [hold])
        task = send(route, _key("moved"))
        await _entered(hold, task)
        acct.db.users.update_one({"id": acct.target}, {"$set": {"role_status": "needs_information"}})
        hold.go.set()
        return await task

    r = _overlap(acct, scenario)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "admin_action_target_changed", r.text
    assert _row(acct)["role_status"] == "needs_information" and _notices(acct) == 0


@pytest.mark.parametrize("first", ["approve", "reject"])
def test_an_older_decision_is_refused_even_when_the_status_it_read_is_back(acct, monkeypatch, first):
    """The other decision lands, then something outside the runner puts the account back to pending: the status
    guard alone would let the older decision land, so only the shared order stops it."""
    async def scenario(send):
        hold = _writes(first)
        _install(monkeypatch, [hold])
        task = send(first, _key("old"))
        await _entered(hold, task)
        landed = await send(OTHER[first], _key("new"))
        acct.db.users.update_one({"id": acct.target}, {"$set": {"role_status": "pending"}})
        hold.go.set()
        return await task, landed

    late, landed = _overlap(acct, scenario)
    assert landed.status_code == 200, landed.text
    assert late.status_code == 409 and late.json()["detail"]["code"] == "admin_action_not_applied", late.text
    assert _row(acct)["role_status"] == "pending"
    assert _successes(acct, late.json()["detail"]["action_id"]) == 0


@pytest.mark.parametrize("first", ["approve", "reject"])
def test_a_decision_sent_after_the_other_landed_reads_the_new_status_as_on_main(acct, first):
    """Not crossing: the second decision reads the first one's status and changes it, as on main. Only requests
    that read the same pending account refuse each other."""
    assert _send(acct, first, _key("one")).status_code == 200
    second = _send(acct, OTHER[first], _key("two"))
    assert second.status_code == 200, second.text
    assert _row(acct)["role_status"] == DECIDED[OTHER[first]]


# ---------------------------------------------------------------------------
# 2. Request-info's guard includes role_status

@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_a_request_info_is_refused_once_a_decision_lands_meanwhile(acct, monkeypatch, decision):
    late, landed = _hold_then(acct, monkeypatch, "request-info", decision)
    assert landed.status_code == 200, landed.text
    # Its write is filtered on the role_status it read, so a decision landing meanwhile refuses it.
    assert late.status_code == 409 and late.json()["detail"]["code"] == "admin_action_target_changed", late.text
    assert _successes(acct, late.json()["detail"]["action_id"]) == 0
    row = _row(acct)
    assert row["role_status"] == DECIDED[decision] and "info_requested_at" not in row
    assert _notices(acct) == 0


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_a_decision_that_crosses_a_request_info_lands_over_the_state_it_read(acct, monkeypatch, decision):
    """A request-info changes no role_status, so the decision it crosses still finds the account it read."""
    late, landed = _hold_then(acct, monkeypatch, decision, "request-info")
    assert landed.status_code == 200, landed.text
    assert late.status_code == 200, late.text
    row = _row(acct)
    assert row["role_status"] == DECIDED[decision] and row["info_requested_by"] == acct.uid


# ---------------------------------------------------------------------------
# 3. The same identity sent again confirms

@pytest.mark.parametrize("route", ROUTES)
def test_a_resend_under_the_same_key_confirms_with_no_second_write_or_notice(acct, route):
    key = _key("again")
    first = _send(acct, route, key)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["idempotency_key"] == key and body["audit_outcome_recorded"] is True
    landed, notices = _row(acct), _notices(acct)
    again = _send(acct, route, key)
    assert again.status_code == 200 and again.json().get("replayed") is True, again.text
    assert again.json()["audit_action_id"] == body["audit_action_id"]
    assert _row(acct) == landed  # nothing is written again, the time included
    [claim] = _claims(acct, route)
    assert (claim["action"], claim["resource_type"], claim["state"]) == (ACTIONS[route], "user", claims.COMPLETED)
    assert acct.db.audit_log.count_documents({"action": ACTIONS[route] + ".intent"}) == 1
    assert _notices(acct) == notices  # the confirm sends nothing


@pytest.mark.parametrize("route", ROUTES)
def test_a_resend_after_a_lost_answer_confirms_the_first_outcome_with_no_second_write_or_notice(acct, monkeypatch,
                                                                                                route):
    """The write lands and its answer is lost: the action is uncertain, and the same key sent again settles it."""
    key = _key("lost")
    with monkeypatch.context() as once:
        state = _lose_users_write(once)
        lost = _send(acct, route, key)
    assert state["armed"] is False, "the write was not reached"
    assert lost.status_code == 503, lost.text
    detail = lost.json()["detail"]
    assert (detail["code"], detail["idempotency_key"]) == ("admin_action_uncertain", key) and detail["action_id"]
    landed, notices = _row(acct), _notices(acct)
    settled = _send(acct, route, key)
    assert settled.status_code == 200 and settled.json().get("reconciled") is True, settled.text
    assert settled.json().get("audit_action_id") == detail["action_id"]
    assert _row(acct) == landed  # nothing is written again, the time included
    assert _notices(acct) == notices == 0
    assert acct.db.audit_log.count_documents({"action": ACTIONS[route] + ".intent"}) == 1
    assert _successes(acct, detail["action_id"]) == 1


@pytest.mark.parametrize("route", ROUTES)
def test_one_request_gets_the_outcome_it_got_before(acct, route):
    r = _send(acct, route, _key("plain"))
    assert r.status_code == 200, r.text
    row = _row(acct)
    if route == "request-info":
        assert row["role_status"] == "pending" and row["info_requested_by"] == acct.uid
    else:
        assert row["role_status"] == DECIDED[route] and row["review_decided_by"] == acct.uid
    assert r.json()["id"] == acct.target and r.json()["role_status"] == row["role_status"]
    assert _notices(acct) == 0  # as on main, none of the three sends a notice


@pytest.mark.parametrize("route", ["approve", "reject"])
def test_a_decision_already_made_answers_as_before_and_leaves_no_action(acct, route):
    acct.db.users.update_one({"id": acct.target}, {"$set": {"role_status": DECIDED[route]}})
    before = _row(acct)
    r = _send(acct, route, _key("noop"))
    assert r.status_code == 200 and r.json().get("_noop") is True, r.text
    assert _row(acct) == before and _audit_rows(acct) == []


def test_an_approve_into_a_barn_that_does_not_exist_is_refused_before_anything_is_written(acct):
    before = _row(acct)
    r = acct.client.post(_path(acct, "approve"), json={"barn_id": "no-such-barn"},
                         headers={**acct.headers, claims.HEADER: _key("barn")})
    assert (r.status_code, r.json()["detail"]) == (404, "Barn not found."), r.text
    assert _row(acct) == before and _audit_rows(acct) == []


# ---------------------------------------------------------------------------
# 4. Both paths

@pytest.mark.parametrize("route", ROUTES)
def test_a_direct_request_without_a_key_is_refused_before_anything_is_written(acct, route):
    before = _row(acct)
    r = _send(acct, route, None)
    assert r.status_code == 428 and r.json()["detail"]["code"] == "admin_action_key_required", r.text
    assert _row(acct) == before and _claims(acct) == [] and _audit_rows(acct) == []


def _envelope(acct, route, request_id):
    base = acct.client.get(f"/api/editor-sources/{ADAPTER}", headers=acct.headers,
                           params={"subject_id": acct.target})
    assert base.status_code == 200, base.text
    return {"request_id": request_id, "base_version": base.json()["source_version"], "data": {},
            "context": {"subject_id": acct.target, "source_version": "everyday-editor:v1", "record_id": route}}


@pytest.mark.parametrize("route", ROUTES)
def test_the_portal_command_is_one_action_under_its_receipts_id(acct, route):
    envelope = _envelope(acct, route, _key("alias"))
    r = acct.client.post(f"/api/editor-commands/{ADAPTER}/{route}", headers=acct.headers, json=envelope)
    assert r.status_code == 200 and r.json()["state"] == "completed", r.text
    [claim] = _claims(acct, route)
    assert (claim["action"], claim["resource_type"], claim["state"]) == (ACTIONS[route], "user", claims.COMPLETED)
    receipt = acct.db[RECEIPTS].find_one({"request_id": envelope["request_id"], "adapter": ADAPTER})
    assert claim["proof_key"] == receipt["_id"]
    landed = _row(acct)
    again = acct.client.post(f"/api/editor-commands/{ADAPTER}/{route}", headers=acct.headers, json=envelope)
    assert again.status_code == 200 and again.json() == r.json(), again.text
    assert _row(acct) == landed and len(_claims(acct, route)) == 1
    assert acct.db.audit_log.count_documents({"action": ACTIONS[route] + ".intent"}) == 1


def test_the_three_commands_are_aliases_with_the_approved_tables_class():
    for route, action in ACTIONS.items():
        assert admin_editor_commands.ALIAS_MAP.get((ADAPTER, route)) == (action, "user")
    subtype = {"approve": "access_change", "reject": "access_change", "request-info": "administrative_mutation"}
    for route in ROUTES:
        for key in (("POST", f"/api/admin/portal/users/{{user_id}}/{route}"),
                    ("POST", f"/api/editor-commands/{ADAPTER}/{route}")):
            assert audit_policy.ACTION_CLASS.get(key) == subtype[route] and key in audit_policy.FAIL_CLOSED_ACTIONS, key
            assert key not in audit_policy.UNRESOLVED, key


# ---------------------------------------------------------------------------
# 5. Suspend and reactivate as on main

@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_a_suspend_and_a_decision_that_cross_both_land(acct, monkeypatch, decision):
    """They write different fields and keep their own order groups, so neither refuses the other."""
    late, landed = _hold_then(acct, monkeypatch, decision, "suspend")
    assert landed.status_code == 200 and late.status_code == 200, (landed.text, late.text)
    row = _row(acct)
    assert (row["role_status"], row["account_status"]) == (DECIDED[decision], "suspended")
