"""G5: the three facility writes under the durable action runner, on a real MongoDB.

The edit, the disable and the re-enable store their audit intent before the write,
carry an Idempotency-Key, and take effect once. The edit keeps the changed field
names on the action record, never their values. The disable and the re-enable land
only over the status their intent read, and they share one order group, so an older
one that arrives after a newer one landed is refused. Every case goes through the
assembled app; the overlapping ones hold a request at an exact store call, as the G2
and G4 suites do.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import AutoReconnect

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import admin_editor_commands, editor_commands  # noqa: E402
from core.editor_commands import COLLECTION as RECEIPTS  # noqa: E402
from routes.admin_portal._helpers import _FACILITY_DISABLE_REASON_CATEGORIES  # noqa: E402
from test_admin_audit_p01e2 import _super_admin  # noqa: E402
from test_admin_webhook_note_runner_g2 import _entered, _Hold, _install  # noqa: E402

ACTIONS = {"edit": "admin.facility.updated", "disable": "admin.facility.disabled",
           "reenable": "admin.facility.reenabled"}
ROUTES = list(ACTIONS)
REASONS = sorted(_FACILITY_DISABLE_REASON_CATEGORIES)
DETAIL = "G5-PRIVATE-DETAIL"
EMAIL = "g5-private-contact@example.test"
NOTE = "G5-PRIVATE-NOTE"


@pytest.fixture
def fac(client, isolated_app_database):
    db = isolated_app_database
    uid, _own, headers = _super_admin(db)
    tag = uuid.uuid4().hex[:12]
    barn = f"g5-barn-{tag}"
    db.barns.insert_one({"id": barn, "name": "G5 barn", "status": "active", "contact_email": "before@example.test",
                         "updated_at": "2026-12-01T00:00:00+00:00"})
    return SimpleNamespace(
        db=db, client=client, uid=uid, headers=headers, barn=barn, tag=tag,
        url=f"/api/admin/portal/facilities/{barn}",
        # two different requests for each route (the re-enable takes no body)
        bodies={"edit": ({"name": "G5 first", "notes": NOTE}, {"name": "G5 second", "notes": "other"}),
                "disable": ({"reason_category": REASONS[0], "reason_details": DETAIL},
                            {"reason_category": REASONS[-1]}),
                "reenable": ({}, {})})


def _key(name):
    return f"g5-{name}-{uuid.uuid4().hex[:12]}"


def _path(fac, route):
    return fac.url + ("" if route == "edit" else "/" + route)


def _method(route):
    return "PATCH" if route == "edit" else "POST"


def _send(fac, route, key, body, headers=None):
    return fac.client.request(_method(route), _path(fac, route), json=body,
                              headers={**(headers or fac.headers), **({claims.HEADER: key} if key else {})})


def _row(fac):
    return fac.db.barns.find_one({"id": fac.barn}, {"_id": 0})


def _ready(fac, route):
    """The state each route acts on: the re-enable needs a disabled facility."""
    if route == "reenable":
        fac.db.barns.update_one({"id": fac.barn}, {"$set": {"status": "disabled", "disabled_reason": REASONS[0]}})


def _claims(fac):
    return list(fac.db[claims.COLLECTION].find({"resource_id": fac.barn}).sort("created_at", 1))


def _audit(fac, action_id, phase):
    return list(fac.db.audit_log.find({"metadata.action_id": action_id, "metadata.phase": phase}))


def _facility_rows(fac):
    return fac.db.audit_log.count_documents({"action": {"$regex": "^admin\\.facility\\."}})


def _writes(status=None, name=None):
    """A hold on the barns write that sets this status, or this name."""
    def match(query, update, *rest):
        values = update.get("$set") or {}
        return values.get("status") == status if status else values.get("name") == name
    return _Hold("barns", "update_one", match)


def _overlap(fac, scenario):
    async def run():
        transport = httpx.ASGITransport(app=fac.client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
            def send(route, key, body):
                return asyncio.ensure_future(
                    api.request(_method(route), _path(fac, route), headers={**fac.headers, claims.HEADER: key},
                                json=body))
            return await scenario(send)
    return fac.client.portal.call(run)


# ---------------------------------------------------------------------------
# One write, its evidence, and what is refused

@pytest.mark.parametrize("route", ROUTES)
def test_a_facility_write_without_a_key_is_refused_before_anything_is_written(fac, route):
    _ready(fac, route)
    before = _row(fac)
    r = _send(fac, route, None, fac.bodies[route][0])
    assert r.status_code == 428 and r.json()["detail"]["code"] == "admin_action_key_required", r.text
    assert _row(fac) == before and _claims(fac) == [] and _facility_rows(fac) == 0


@pytest.mark.parametrize("route", ROUTES)
def test_a_facility_write_is_saved_once_and_its_key_answers_the_same_again(fac, route):
    _ready(fac, route)
    body = fac.bodies[route][0]
    key = _key("once")
    first = _send(fac, route, key, body)
    assert first.status_code == 200, first.text
    assert first.json()["audit_outcome_recorded"] is True and first.json()["idempotency_key"] == key
    saved = _row(fac)
    again = _send(fac, route, key, body)
    assert again.status_code == 200 and again.json()["replayed"] is True, again.text
    if route == "edit":
        assert again.json()["barn"] == first.json()["barn"] and first.json()["barn"]["name"] == "G5 first"
    else:
        assert {k: again.json()[k] for k in ("ok", "barn_id", "status")} == \
            {k: first.json()[k] for k in ("ok", "barn_id", "status")} == \
            {"ok": True, "barn_id": fac.barn, "status": "disabled" if route == "disable" else "active"}
    assert _row(fac) == saved and len(_claims(fac)) == 1
    [intent] = _audit(fac, first.json()["audit_action_id"], "intent")
    [outcome] = _audit(fac, first.json()["audit_action_id"], "outcome")
    assert (intent["action"], outcome["action"]) == (ACTIONS[route] + ".intent", ACTIONS[route])
    assert (intent["resource_type"], intent["resource_id"]) == ("facility", fac.barn)
    assert outcome["outcome"] == "success"


def test_the_same_key_with_other_values_for_the_same_fields_is_refused_and_writes_nothing(fac):
    """The claim keeps the field names only; its fingerprint is what binds a retry to its values."""
    key = _key("values")
    assert _send(fac, "edit", key, {"name": "G5 first", "contact_email": EMAIL}).status_code == 200
    saved = _row(fac)
    other = _send(fac, "edit", key, {"name": "G5 other", "contact_email": "other@example.test"})
    assert other.status_code == 409 and other.json()["detail"]["code"] == "admin_action_mismatch", other.text
    assert _row(fac) == saved and (saved["name"], saved["contact_email"]) == ("G5 first", EMAIL)
    [claim] = _claims(fac)
    assert claim["plan"]["intent"]["changed_fields"] == ["contact_email", "name"]


def test_a_disable_with_another_reason_under_the_same_key_is_refused_and_writes_nothing(fac):
    key = _key("reason")
    first, other = fac.bodies["disable"]
    assert _send(fac, "disable", key, first).status_code == 200
    saved = _row(fac)
    r = _send(fac, "disable", key, other)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "admin_action_mismatch", r.text
    assert _row(fac) == saved and saved["disabled_reason"] == REASONS[0]


def test_the_audit_rows_and_the_facility_say_what_each_write_did(fac):
    edit = _send(fac, "edit", _key("e"), {"name": "G5 renamed", "contact_email": EMAIL, "notes": NOTE}).json()
    row = _row(fac)
    assert (row["name"], row["contact_email"], row["notes"]) == ("G5 renamed", EMAIL, NOTE)
    disable = _send(fac, "disable", _key("d"), fac.bodies["disable"][0]).json()
    row = _row(fac)
    assert (row["status"], row["disabled_reason"], row["disabled_reason_details"], row["disabled_by"]) == (
        "disabled", REASONS[0], DETAIL, fac.uid)
    assert row["disabled_at"] == row["updated_at"]
    reenable = _send(fac, "reenable", _key("r"), {}).json()
    row = _row(fac)
    assert (row["status"], row["disabled_reason"], row["disabled_reason_details"], row["reenabled_by"]) == (
        "active", "", "", fac.uid)
    assert row["disabled_at"] < row["reenabled_at"] == row["updated_at"]  # the disable's history is kept
    facts = {"barn_id": fac.barn, "actor_role": "super_admin"}
    for phase in ("intent", "outcome"):
        [e], [d], [r] = (_audit(fac, x["audit_action_id"], phase) for x in (edit, disable, reenable))
        assert {k: e["metadata"][k] for k in ("barn_id", "actor_role", "changed_fields")} == {
            **facts, "changed_fields": ["contact_email", "name", "notes"]}
        assert {k: d["metadata"][k] for k in ("barn_id", "actor_role", "reason_category", "reason_provided")} == {
            **facts, "reason_category": REASONS[0], "reason_provided": True}
        assert {k: r["metadata"][k] for k in ("barn_id", "actor_role")} == facts
    [d_out] = _audit(fac, disable["audit_action_id"], "outcome")
    assert d_out["metadata"]["after_status"] == "disabled"


def test_no_changed_value_or_reason_detail_reaches_the_action_record_or_the_audit_rows(fac):
    answers = [_send(fac, "edit", _key("quiet"), {"contact_email": EMAIL, "notes": NOTE}),
               _send(fac, "disable", _key("quiet"), fac.bodies["disable"][0]),
               _send(fac, "reenable", _key("quiet"), {})]
    assert [r.status_code for r in answers] == [200, 200, 200], [r.text for r in answers]
    assert len(_claims(fac)) == 3
    for kept in (str(list(fac.db.audit_log.find({}))), str(_claims(fac))):
        for private in (EMAIL, NOTE, DETAIL):
            assert private not in kept, private
    # The re-enable clears the details from the facility; the disable had written them there.
    assert _row(fac)["disabled_reason_details"] == "" and _row(fac)["contact_email"] == EMAIL
    assert claims.PROOF_FIELD not in "".join(r.text for r in answers)


@pytest.mark.parametrize("route,status,words", [
    ("disable", "disabled", "Facility already disabled."),
    ("disable", "Disabled", "Facility already disabled."),
    ("reenable", "active", "Facility is not disabled."),
])
def test_a_status_the_action_cannot_change_answers_as_before_and_leaves_no_action(fac, route, status, words):
    fac.db.barns.update_one({"id": fac.barn}, {"$set": {"status": status}})
    before = _row(fac)
    r = _send(fac, route, _key("same"), fac.bodies[route][0])
    assert r.status_code == 409 and r.json()["detail"] == words, r.text
    assert _row(fac) == before and _facility_rows(fac) == 0
    assert fac.db[claims.COLLECTION].count_documents({"resource_id": fac.barn, "state": {"$ne": claims.OPEN}}) == 0


@pytest.mark.parametrize("route,status,after", [
    ("reenable", "Disabled", "active"),  # the check reads any case; the write lands over the exact value read
    ("disable", None, "disabled"),       # a facility with no status yet
    ("disable", "missing", "disabled"),
])
def test_a_status_written_in_another_shape_still_takes_the_change(fac, route, status, after):
    if status == "missing":
        fac.db.barns.update_one({"id": fac.barn}, {"$unset": {"status": ""}})
    else:
        fac.db.barns.update_one({"id": fac.barn}, {"$set": {"status": status}})
    r = _send(fac, route, _key("shape"), fac.bodies[route][0])
    assert r.status_code == 200, r.text
    assert _row(fac)["status"] == after


@pytest.mark.parametrize("status", [None, "missing"])
def test_the_disable_command_takes_a_facility_with_no_status(fac, status):
    if status == "missing":
        fac.db.barns.update_one({"id": fac.barn}, {"$unset": {"status": ""}})
    else:
        fac.db.barns.update_one({"id": fac.barn}, {"$set": {"status": None}})
    adapter, record, data = COMMANDS["disable"]
    envelope = _envelope(fac, adapter, record, data, _key("alias-null"))
    r = fac.client.post(f"/api/editor-commands/{adapter}/disable", headers=fac.headers, json=envelope)
    assert r.status_code == 200 and r.json()["state"] == "completed", r.text
    assert _row(fac)["status"] == "disabled"


@pytest.mark.parametrize("route", ROUTES)
def test_a_missing_facility_is_not_found_and_leaves_no_action(fac, route):
    r = fac.client.request(_method(route), _path(fac, route).replace(fac.barn, "g5-no-such-barn"),
                           json=fac.bodies[route][0], headers={**fac.headers, claims.HEADER: _key("gone")})
    assert r.status_code == 404 and r.json()["detail"] == "Facility not found.", r.text
    assert _facility_rows(fac) == 0
    assert fac.db[claims.COLLECTION].count_documents({"resource_id": "g5-no-such-barn",
                                                      "state": {"$ne": claims.OPEN}}) == 0


# ---------------------------------------------------------------------------
# A lost answer, and a write planned over a status that has since changed

@pytest.mark.parametrize("route", ROUTES)
def test_a_landed_write_whose_answer_was_lost_is_uncertain_then_settled_and_not_made_twice(fac, monkeypatch, route):
    _ready(fac, route)
    body, key = fac.bodies[route][0], _key("lost")
    original, state = AsyncIOMotorCollection.update_one, {"armed": True}

    async def lose(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        if state["armed"] and self.name == "barns":
            state["armed"] = False
            raise AutoReconnect("synthetic: the answer was lost")
        return result

    with monkeypatch.context() as once:
        once.setattr(AsyncIOMotorCollection, "update_one", lose)
        lost = _send(fac, route, key, body)
    assert state["armed"] is False, "the write was not reached"
    assert lost.status_code == 503, lost.text
    detail = lost.json()["detail"]
    assert (detail["code"], detail["idempotency_key"], detail["audit_outcome"]) == (
        "admin_action_uncertain", key, "uncertain") and detail["action_id"]
    landed = _row(fac)
    assert landed["status"] == ("disabled" if route == "disable" else "active")
    if route == "edit":
        assert landed["name"] == "G5 first"
    settled = _send(fac, route, key, body)
    assert settled.status_code == 200 and settled.json()["reconciled"] is True, settled.text
    assert _row(fac) == landed  # nothing is written again, the time included
    aid = settled.json()["audit_action_id"]
    assert aid == detail["action_id"]
    assert [r["outcome"] for r in _audit(fac, aid, "outcome") + _audit(fac, aid, "resolution")] == [
        "uncertain", "success"]
    assert _audit(fac, aid, "outcome")[0]["metadata"]["external_started_at"]  # the write was started
    assert fac.db.audit_log.count_documents({"action": ACTIONS[route] + ".intent"}) == 1


@pytest.mark.parametrize("route,moved", [("disable", "past_due"), ("reenable", "active")])
def test_a_status_change_planned_over_a_status_that_has_since_changed_is_refused(fac, monkeypatch, route, moved):
    """Something outside the runner moves the status between the plan and the write."""
    _ready(fac, route)

    async def scenario(send):
        hold = _writes(status="disabled" if route == "disable" else "active")
        _install(monkeypatch, [hold])
        task = send(route, _key("moved"), fac.bodies[route][0])
        await _entered(hold, task)
        fac.db.barns.update_one({"id": fac.barn}, {"$set": {"status": moved}})
        hold.go.set()
        return await task

    r = _overlap(fac, scenario)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "admin_action_target_changed", r.text
    assert _row(fac)["status"] == moved


# ---------------------------------------------------------------------------
# Two keys on one facility

@pytest.mark.parametrize("older", ["reenable", "disable"])
def test_an_older_status_change_that_arrives_after_newer_ones_landed_is_not_applied(fac, monkeypatch, older):
    """The newer pair puts back the status the older change was planned over, so only the order stops it:
    for a re-enable whose intent read "disabled", a newer re-enable and disable land first."""
    _ready(fac, older)
    start = _row(fac)["status"]
    newer = ["disable", "reenable"] if older == "disable" else ["reenable", "disable"]

    async def scenario(send):
        hold = _writes(status="disabled" if older == "disable" else "active")
        _install(monkeypatch, [hold])
        task = send(older, _key("old"), fac.bodies[older][0])
        await _entered(hold, task)
        landed = [await send(route, _key("new"), fac.bodies[route][1]) for route in newer]
        hold.go.set()
        return await task, landed

    late, landed = _overlap(fac, scenario)
    assert [r.status_code for r in landed] == [200, 200], [r.text for r in landed]
    assert late.status_code == 409 and late.json()["detail"]["code"] == "admin_action_not_applied", late.text
    assert _row(fac)["status"] == start


@pytest.mark.parametrize("older,outside", [("disable", "disabled"), ("reenable", "active")])
def test_an_older_status_change_is_refused_by_the_other_actions_newer_landing_alone(fac, monkeypatch, older, outside):
    """Disable and re-enable share one order group. Here the only runner write that lands meanwhile is the
    other action's (the status is first moved outside the runner, so that action can run), and it puts back
    the status the older change was planned over: nothing but the shared order stops the older change."""
    _ready(fac, older)
    start = _row(fac)["status"]
    other = "reenable" if older == "disable" else "disable"

    async def scenario(send):
        hold = _writes(status="disabled" if older == "disable" else "active")
        _install(monkeypatch, [hold])
        task = send(older, _key("old"), fac.bodies[older][0])
        await _entered(hold, task)
        fac.db.barns.update_one({"id": fac.barn}, {"$set": {"status": outside}})
        landed = await send(other, _key("new"), fac.bodies[other][1])
        hold.go.set()
        return await task, landed

    late, landed = _overlap(fac, scenario)
    assert landed.status_code == 200, landed.text
    assert _row(fac)["status"] == start  # the other action put back the status the older one read
    assert late.status_code == 409 and late.json()["detail"]["code"] == "admin_action_not_applied", late.text
    assert _row(fac)["status"] == start


def test_an_older_edit_that_arrives_after_a_newer_one_landed_is_not_applied(fac, monkeypatch):
    older, newer = fac.bodies["edit"]

    async def scenario(send):
        hold = _writes(name=older["name"])
        _install(monkeypatch, [hold])
        task = send("edit", _key("old"), older)
        await _entered(hold, task)
        landed = await send("edit", _key("new"), newer)
        hold.go.set()
        return await task, landed

    late, landed = _overlap(fac, scenario)
    assert landed.status_code == 200, landed.text
    assert late.status_code == 409 and late.json()["detail"]["code"] == "admin_action_not_applied", late.text
    assert _row(fac)["name"] == newer["name"]


def test_an_edit_and_a_status_change_do_not_refuse_each_other_and_the_time_never_goes_back(fac, monkeypatch):
    async def scenario(send):
        hold = _writes(name="G5 late")
        _install(monkeypatch, [hold])
        late = send("edit", _key("late"), {"name": "G5 late"})
        await _entered(hold, late)
        assert (await send("disable", _key("early"), fac.bodies["disable"][0])).status_code == 200
        updated = _row(fac)["updated_at"]
        hold.go.set()
        return updated, await late

    updated, late = _overlap(fac, scenario)
    assert late.status_code == 200, late.text
    row = _row(fac)
    assert (row["name"], row["status"], row["updated_at"]) == ("G5 late", "disabled", updated)


# ---------------------------------------------------------------------------
# The drawer's path: the three editor commands run the same actions under their receipt's id

def _envelope(fac, adapter, record, data, request_id):
    base = fac.client.get(f"/api/editor-sources/{adapter}", headers=fac.headers,
                          params={"subject_id": fac.barn})
    assert base.status_code == 200, base.text
    return {"request_id": request_id, "base_version": base.json()["source_version"], "data": data,
            "context": {"subject_id": fac.barn, "source_version": "everyday-editor:v1", "record_id": record}}


COMMANDS = {"edit": ("admin_facility_editor", None, {"name": "G5 drawer"}),
            "disable": ("admin_facility_status_editor", "disable", {"reason_category": REASONS[0]}),
            "reenable": ("admin_facility_status_editor", "reenable", {})}


@pytest.mark.parametrize("route", ROUTES)
def test_an_editor_command_is_one_action_under_its_receipts_id(fac, route):
    _ready(fac, route)
    adapter, record, data = COMMANDS[route]
    path, request_id = f"/api/editor-commands/{adapter}/{route}", _key("alias")
    envelope = _envelope(fac, adapter, record, data, request_id)
    r = fac.client.post(path, headers=fac.headers, json=envelope)
    assert r.status_code == 200 and r.json()["state"] == "completed", r.text
    [claim] = _claims(fac)
    assert (claim["action"], claim["resource_type"], claim["state"]) == (ACTIONS[route], "facility", claims.COMPLETED)
    receipt = fac.db[RECEIPTS].find_one({"request_id": request_id, "adapter": adapter})
    assert claim["proof_key"] == receipt["_id"] and receipt["state"] == "completed"
    assert fac.db.audit_log.count_documents({"action": ACTIONS[route] + ".intent"}) == 1
    again = fac.client.post(path, headers=fac.headers, json=envelope)
    assert again.status_code == 200 and again.json() == r.json(), again.text
    assert len(_claims(fac)) == 1 and fac.db.audit_log.count_documents({"action": ACTIONS[route] + ".intent"}) == 1


@pytest.mark.parametrize("route", ROUTES)
def test_an_editor_command_whose_answer_was_lost_is_uncertain_and_its_receipt_confirms_it(fac, monkeypatch, route):
    """What the drawer receives when the write landed and its answer was lost, and what its "Check" then reads."""
    _ready(fac, route)
    adapter, record, data = COMMANDS[route]
    path, request_id = f"/api/editor-commands/{adapter}/{route}", _key("alias-lost")
    envelope = _envelope(fac, adapter, record, data, request_id)
    original, state = AsyncIOMotorCollection.update_one, {"armed": True}

    async def lose(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        if state["armed"] and self.name == "barns":
            state["armed"] = False
            raise AutoReconnect("synthetic: the answer was lost")
        return result

    with monkeypatch.context() as once:
        once.setattr(AsyncIOMotorCollection, "update_one", lose)
        lost = fac.client.post(path, headers=fac.headers, json=envelope)
    assert state["armed"] is False, "the write was not reached"
    assert lost.status_code == 503 and lost.json()["detail"]["code"] == "admin_action_uncertain", lost.text
    assert lost.json()["detail"]["message"].startswith("This action may have been applied")
    landed = _row(fac)
    check = fac.client.get(f"{path}/{request_id}", headers=fac.headers)
    assert check.status_code == 200 and check.json()["state"] == "completed", check.text
    assert _row(fac) == landed
    assert fac.db.audit_log.count_documents({"action": ACTIONS[route] + ".intent"}) == 1


# ---------------------------------------------------------------------------
# What a late edit from the drawer says

LATE_EDIT = ("This facility was changed after you opened it, so your edit was not saved. "
             "Reload the facility and make your edit again.")


def test_a_drawer_edit_that_a_later_save_overtook_says_the_facility_changed_and_is_released(fac, monkeypatch):
    adapter, record, _ = COMMANDS["edit"]
    request_id = _key("late-alias")
    envelope = _envelope(fac, adapter, record, {"name": "G5 drawer late"}, request_id)
    path = f"/api/editor-commands/{adapter}/edit"

    async def scenario(send):
        hold = _writes(name="G5 drawer late")
        _install(monkeypatch, [hold])
        transport = httpx.ASGITransport(app=fac.client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
            late = asyncio.ensure_future(api.post(path, headers=fac.headers, json=envelope))
            await _entered(hold, late)
            newer = await send("edit", _key("newer"), {"name": "G5 newer"})
            hold.go.set()
            return await late, newer

    late, newer = _overlap(fac, scenario)
    assert newer.status_code == 200, newer.text
    assert late.status_code == 200, late.text
    stored = fac.db[RECEIPTS].find_one({"request_id": request_id})
    assert stored["no_effect_proof"]["reason"] == "refused_before_write"  # the guard refuses it first
    assert stored.get("not_applied_cause") == "record_changed"
    assert {k: late.json()[k] for k in ("state", "rejection_code", "retry_with_new_request", "message")} == {
        "state": "rejected", "rejection_code": "command_not_applied", "retry_with_new_request": True, "message": LATE_EDIT}
    assert _row(fac)["name"] == "G5 newer"
    check = fac.client.get(f"{path}/{request_id}", headers=fac.headers)
    assert check.status_code == 200 and check.json()["message"] == LATE_EDIT, check.text


GENERAL = editor_commands.MODULE_NOT_APPLIED_MESSAGE


def _guard_refuses(monkeypatch, error):
    """The drawer's guarded barns write raises this before anything is sent; other writes run as they are."""
    original = admin_editor_commands.GuardedCollection.update_one

    async def refuse(self, query, update, *args, **kwargs):
        expected = admin_editor_commands._guard.get()
        if expected and expected["collection"] == self.name:
            raise error
        return await original(self, query, update, *args, **kwargs)
    monkeypatch.setattr(admin_editor_commands.GuardedCollection, "update_one", refuse)


def _drawer_edit(fac, request_id):
    adapter, record, _ = COMMANDS["edit"]
    return fac.client.post(f"/api/editor-commands/{adapter}/edit", headers=fac.headers,
                           json=_envelope(fac, adapter, record, {"name": "G5 drawer cause"}, request_id))


def _refused(response):
    assert response.status_code == 200, response.text
    body = response.json()
    assert {k: body[k] for k in ("state", "rejection_code", "retry_with_new_request")} == {
        "state": "rejected", "rejection_code": "command_not_applied", "retry_with_new_request": True}, body
    return body["message"]


_RUNNER_TARGET_CHANGED = {"code": "admin_action_target_changed", "message": "The record changed before this action could be saved."}


@pytest.mark.parametrize("error,words,cause", [
    (HTTPException(409, admin_editor_commands.TARGET_CHANGED), LATE_EDIT, "record_changed"),
    (HTTPException(409, admin_editor_commands.RECORD_CHANGED_WHILE_SAVING), LATE_EDIT, "record_changed"),
    (HTTPException(409, _RUNNER_TARGET_CHANGED), LATE_EDIT, "record_changed"),
    (HTTPException(503, "The current record could not be read, so nothing was changed."), GENERAL, None),
    (HTTPException(404, "Facility not found."), GENERAL, None),
    (HTTPException(409, "Facility already disabled."), GENERAL, None),
], ids=["guard-target-changed", "guard-record-changed", "runner-target-changed", "guard-read-failed-503",
        "not-found-404", "other-409"])
def test_a_refused_drawer_edit_says_the_facility_changed_only_when_its_refusal_shows_it(fac, monkeypatch, error, words, cause):
    before = _row(fac)
    request_id = _key("cause")
    _guard_refuses(monkeypatch, error)
    assert _refused(_drawer_edit(fac, request_id)) == words
    stored = fac.db[RECEIPTS].find_one({"request_id": request_id})
    assert stored["no_effect_proof"]["reason"] == "refused_before_write"
    assert stored.get("not_applied_cause") == cause
    assert _row(fac) == before
    check = fac.client.get(f"/api/editor-commands/admin_facility_editor/edit/{request_id}", headers=fac.headers)
    assert check.status_code == 200 and check.json()["message"] == words, check.text


def _left_pending(fac, monkeypatch, request_id):
    """A drawer edit whose own close did not run: its receipt stays pending, as a stopped process leaves it."""
    with monkeypatch.context() as held:
        _guard_refuses(held, HTTPException(409, admin_editor_commands.TARGET_CHANGED))

        async def unread(*args, **kwargs):
            return None
        held.setattr(admin_editor_commands, "_closed_after", unread)
        first = _drawer_edit(fac, request_id)
    assert first.status_code != 200, first.text
    assert fac.db[RECEIPTS].find_one({"request_id": request_id})["state"] == "pending"


def _check(fac, request_id):
    return fac.client.get(f"/api/editor-commands/admin_facility_editor/edit/{request_id}", headers=fac.headers)


def test_a_drawer_edit_closed_later_by_its_check_keeps_the_general_words(fac, monkeypatch):
    """The refusal showed the facility changed, but the receipt is closed later, by its check, without the refusal
    in hand: no cause is recorded, and the general words stand."""
    request_id = _key("later")
    _left_pending(fac, monkeypatch, request_id)
    assert _refused(_check(fac, request_id)) == GENERAL
    assert "not_applied_cause" not in fac.db[RECEIPTS].find_one({"request_id": request_id})


def test_a_drawer_edit_that_stopped_before_its_write_is_sealed_later_with_the_general_words(fac, monkeypatch):
    """A process that stopped while it held the claim, before its write began: the lease runs out, seal_unapplied
    seals it at the check, and nothing changed the facility. Staged from a pending receipt and a RUNNING claim whose
    lease has run out: an exception raised inside the effect cannot stand in for the stop, since the runner answers
    that as 503 admin_action_uncertain and does not seal it."""
    request_id = _key("stopped")
    _left_pending(fac, monkeypatch, request_id)
    claim = fac.db[claims.COLLECTION].find_one({"proof_key": fac.db[RECEIPTS].find_one({"request_id": request_id})["_id"]})
    fac.db[claims.COLLECTION].update_one({"_id": claim["_id"]}, {
        "$set": {"state": claims.RUNNING, "lease": "stopped-holder", "lease_until": "2000-01-01T00:00:00+00:00",
                 "effect_started_at": None}, "$unset": {"reason": "", "sealed_at": ""}})
    assert _refused(_check(fac, request_id)) == GENERAL
    stored = fac.db[RECEIPTS].find_one({"request_id": request_id})
    assert stored["no_effect_proof"]["reason"] == "refused_before_write" and "not_applied_cause" not in stored


@pytest.mark.parametrize("adapter,reason,cause,words", [
    ("admin_facility_editor", "superseded", None, LATE_EDIT),
    ("admin_facility_editor", "refused_before_write", "record_changed", LATE_EDIT),
    ("admin_facility_editor", "refused_before_write", None, GENERAL),
    ("admin_facility_editor", "refused_before_write", "something_else", GENERAL),
    ("admin_facility_editor", "never_recorded", "record_changed", LATE_EDIT),
    ("admin_facility_editor", "never_recorded", None, GENERAL),
    ("admin_facility_status_editor", "never_recorded", "record_changed", GENERAL),
    ("admin_facility_editor", "intent_refused", "record_changed", "Nothing was saved by this action. Submit it again."),
    ("admin_facility_status_editor", "superseded", None, GENERAL),
    ("admin_facility_status_editor", "refused_before_write", "record_changed", GENERAL),
    ("admin_support_editor", "superseded", None, GENERAL),
    ("admin_support_editor", "refused_before_write", "record_changed", GENERAL),
])
def test_only_a_facility_edit_the_facility_overtook_has_its_own_words(monkeypatch, adapter, reason, cause, words):
    """The receipt's words. The proof checks are the same for every adapter; only the message is chosen here."""
    monkeypatch.setattr(editor_commands, "_not_applied_rejection", lambda row: {"reason": reason})
    row = {"state": "rejected", "rejection_code": "command_not_applied", "request_id": "g5-words", "adapter": adapter,
           "action": "edit", **({"not_applied_cause": cause} if cause else {})}
    assert editor_commands.receipt_view(row, not_applied_validated=True)["message"] == words



# ---------------------------------------------------------------------------
# A drawer save over a version the facility has moved on from (admin_editor_commands.py's two version checks)

def _stale_save(fac, route, request_id, body):
    adapter, record, _ = COMMANDS[route]
    return fac.client.post(f"/api/editor-commands/{adapter}/{route}", headers=fac.headers,
                           json=_envelope(fac, adapter, record, body, request_id))


def _nothing_kept(fac, request_id, row):
    assert _row(fac) == row
    assert fac.db[RECEIPTS].find_one({"request_id": request_id}) is None
    assert not [c for c in _claims(fac) if c.get("idempotency_key") == request_id]


@pytest.mark.parametrize("route,words", [
    ("edit", LATE_EDIT),
    ("disable", "The administration record changed. Review the current record before acting."),
], ids=["facility-edit", "status-editor"])
def test_a_drawer_save_after_another_save_is_answered_before_anything_with_its_own_words(fac, route, words):
    """The first version check (in the command's preflight): someone else, or another tab, saved after this drawer
    opened. Only the facility edit has the facility's words; the status editor keeps the general ones."""
    adapter, record, body = COMMANDS[route]
    request_id = _key("stale-preflight")
    envelope = _envelope(fac, adapter, record, {"name": "G5 stale"} if route == "edit" else body, request_id)
    newer = _send(fac, "edit", _key("newer-save"), {"name": "G5 newer save"})
    assert newer.status_code == 200, newer.text
    row = _row(fac)
    r = fac.client.post(f"/api/editor-commands/{adapter}/{route}", headers=fac.headers, json=envelope)
    assert r.status_code == 409 and r.json()["detail"] == {"code": "editor_command_rejected", "message": words}, r.text
    _nothing_kept(fac, request_id, row)


def _moves_on_at(monkeypatch, read):
    """The facility moves on at one read of the record inside the command (after its receipt is stored): "target",
    the read perform() makes for the write; "second-check", the read made by perform()'s own run of the checks."""
    original, reads = admin_editor_commands.recovery.target, []

    async def moved_on(db, context):
        caller, outer = sys._getframe(1).f_code.co_name, sys._getframe(2).f_code.co_name
        collection, query, found = await original(db, context)
        here = "target" if caller == "perform" else "second-check" if (caller, outer) == ("preflight", "perform") else None
        reads.append(here)
        if here == read:
            found = {**found, "name": "G5 moved on"}
        return collection, query, found
    monkeypatch.setattr(admin_editor_commands.recovery, "target", moved_on)
    return reads


@pytest.mark.parametrize("read", ["target", "second-check"])
@pytest.mark.parametrize("route,words,cause", [
    ("edit", LATE_EDIT, "record_changed"),
    ("disable", GENERAL, None),
], ids=["facility-edit", "status-editor"])
def test_a_drawer_save_whose_facility_moves_on_after_its_receipt_is_stored_says_so(fac, monkeypatch, read, route, words, cause):
    """Either version check inside the command, after its receipt is stored: the refusal is sealed never_recorded,
    and only the facility edit records that the facility changed, so only it has the facility's words."""
    adapter, record, body = COMMANDS[route]
    request_id = _key("moved-" + read)
    envelope = _envelope(fac, adapter, record, body, request_id)
    row = _row(fac)
    reads = _moves_on_at(monkeypatch, read)
    r = fac.client.post(f"/api/editor-commands/{adapter}/{route}", headers=fac.headers, json=envelope)
    assert reads.count(read) == 1, reads
    assert _refused(r) == words
    stored = fac.db[RECEIPTS].find_one({"request_id": request_id})
    assert stored["no_effect_proof"]["reason"] == "never_recorded" and stored.get("not_applied_cause") == cause
    assert _row(fac) == row
    check = fac.client.get(f"/api/editor-commands/{adapter}/{route}/{request_id}", headers=fac.headers)
    assert check.status_code == 200 and check.json()["message"] == words, check.text


def test_a_refusal_inside_the_command_that_is_not_closed_does_not_say_the_edit_was_not_saved(fac, monkeypatch):
    """The second run of the checks, inside the command after its receipt is stored, when the command could not close
    the receipt itself: the action stays held, so its raw refusal must not tell the admin it was not saved."""
    adapter, record, body = COMMANDS["edit"]
    request_id = _key("moved-unclosed")
    envelope = _envelope(fac, adapter, record, body, request_id)
    _moves_on_at(monkeypatch, "second-check")

    async def unread(*args, **kwargs):
        return None
    monkeypatch.setattr(admin_editor_commands, "_closed_after", unread)
    r = fac.client.post(f"/api/editor-commands/{adapter}/edit", headers=fac.headers, json=envelope)
    assert r.status_code == 409, r.text
    assert LATE_EDIT not in r.text
    assert fac.db[RECEIPTS].find_one({"request_id": request_id})["state"] == "pending"


def test_a_guard_refusal_records_no_cause_for_another_adapter(fac, monkeypatch):
    """Only the facility edit records that the record changed: the status editor's guard refusal has no cause."""
    adapter, record, body = COMMANDS["disable"]
    request_id = _key("status-guard")
    envelope = _envelope(fac, adapter, record, body, request_id)
    _guard_refuses(monkeypatch, HTTPException(409, admin_editor_commands.TARGET_CHANGED))
    r = fac.client.post(f"/api/editor-commands/{adapter}/disable", headers=fac.headers, json=envelope)
    assert _refused(r) == GENERAL
    assert "not_applied_cause" not in fac.db[RECEIPTS].find_one({"request_id": request_id})


def test_the_screen_accepts_the_same_facility_words_the_server_sends():
    """useRegisteredEditor.js holds any not-applied receipt whose words it does not know, so its copy must match."""
    hook = (Path(__file__).resolve().parents[2] / "frontend/src/hooks/useRegisteredEditor.js").read_text()
    assert f'admin_facility_editor: "{editor_commands.FACILITY_EDIT_CHANGED_MESSAGE}",' in hook
