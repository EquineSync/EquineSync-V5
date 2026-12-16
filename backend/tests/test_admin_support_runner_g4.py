"""G4: the three support ticket writes under the durable action runner, on a real MongoDB.

A status and an assignment replace what the ticket says, so the write lands only over the
value its audit row names, and a later one always stays. A note replaces nothing: it is
kept once, whatever order two of them arrive in. Every case goes through the assembled
app; the overlapping ones hold a request at an exact store call, as the G2 suite does.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import AutoReconnect

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import audit  # noqa: E402
from test_admin_audit_p01e2 import _super_admin  # noqa: E402
from test_admin_webhook_note_runner_g2 import _entered, _Hold, _install  # noqa: E402

PREFIX = "admin.portal.support."
ACTIONS = {"status": PREFIX + "status_change", "assign": PREFIX + "assign", "notes": PREFIX + "add_note"}
NOTE = "G4-PRIVATE-NOTE"
EMAIL = "g4-private-helper@example.test"
EXPIRED = "2000-01-01T00:00:00.000000+00:00"
ROUTES = list(ACTIONS)


@pytest.fixture
def desk(client, isolated_app_database):
    db = isolated_app_database
    uid, _barn, headers = _super_admin(db)
    oid, tag = ObjectId(), uuid.uuid4().hex[:12]
    helpers = [f"g4-helper-{n}-{tag}" for n in (1, 2)]
    db.users.insert_many([
        {"id": helpers[0], "platform_role": "support_admin", "email": EMAIL},
        {"id": helpers[1], "platform_role": "support_admin", "email": "second@example.test"},
        {"id": f"g4-billing-{tag}", "platform_role": "billing_admin", "email": "billing@example.test"}])
    db.support_tickets.insert_one({"_id": oid, "id": f"g4-ticket-{tag}", "status": "new", "internal_notes": []})
    return SimpleNamespace(
        db=db, client=client, uid=uid, headers=headers, oid=oid, ticket=f"g4-ticket-{tag}", tag=tag,
        url=f"/api/admin/portal/support/st_{oid}/",
        # two different requests for each route
        bodies={"status": ({"status": "in_progress"}, {"status": "waiting"}),
                "assign": ({"assignee_user_id": helpers[0]}, {"assignee_user_id": helpers[1]}),
                "notes": ({"body": NOTE}, {"body": "second note"})})


def _key(name):
    return f"g4-{name}-{uuid.uuid4().hex[:12]}"


def _post(desk, route, key, body, headers=None):
    return desk.client.post(desk.url + route, json=body,
                            headers={**(headers or desk.headers), **({claims.HEADER: key} if key else {})})


def _row(desk):
    return desk.db.support_tickets.find_one({"_id": desk.oid})


def _value(desk, route):
    """What the ticket says now, in the words of the request that would set it."""
    row = _row(desk)
    if route == "notes":
        return [{"body": n["body"]} for n in row["internal_notes"]]
    field = {"status": "status", "assign": "assignee_user_id"}[route]
    return {field: row.get(field)}


def _claims(desk):
    return list(desk.db[claims.COLLECTION].find({"resource_id": desk.ticket}).sort("created_at", 1))


def _audit(desk, action_id, phase):
    return list(desk.db.audit_log.find({"metadata.action_id": action_id, "metadata.phase": phase}))


def _writes(route, body):
    def match(query, update, *rest):
        if route == "notes":
            return ((update.get("$push") or {}).get("internal_notes") or {}).get("body") == body["body"]
        return all((update.get("$set") or {}).get(k) == v for k, v in body.items())
    return _Hold("support_tickets", "update_one", match)


def _overlap(desk, scenario):
    async def run():
        transport = httpx.ASGITransport(app=desk.client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
            def send(route, key, body):
                return asyncio.ensure_future(
                    api.post(desk.url + route, headers={**desk.headers, claims.HEADER: key}, json=body))
            return await scenario(send)
    return desk.client.portal.call(run)


# ---------------------------------------------------------------------------
# One write, its evidence, and what is refused

@pytest.mark.parametrize("route", ROUTES)
def test_a_support_write_without_a_key_is_refused_before_anything_is_written(desk, route):
    before = _row(desk)
    r = _post(desk, route, None, desk.bodies[route][0])
    assert r.status_code == 428 and r.json()["detail"]["code"] == "admin_action_key_required", r.text
    assert _row(desk) == before and _claims(desk) == []
    assert desk.db.audit_log.count_documents({"action": {"$regex": "^admin\\.portal\\.support\\."}}) == 0


@pytest.mark.parametrize("route", ROUTES)
def test_a_support_write_is_saved_once_and_its_key_answers_the_same_again(desk, route):
    body, other = desk.bodies[route]
    key = _key("once")
    first = _post(desk, route, key, body)
    assert first.status_code == 200 and first.json()["ok"] is True, first.text
    assert first.json()["audit_outcome_recorded"] is True
    saved = _row(desk)
    again = _post(desk, route, key, body)
    assert again.status_code == 200 and again.json()["replayed"] is True, again.text
    same = {k: v for k, v in first.json().items() if k in ("ok", "status", "assignee_user_id", "note_id")}
    assert len(same) == 2 and {k: again.json().get(k) for k in same} == same
    changed = _post(desk, route, key, other)
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "admin_action_mismatch", changed.text
    assert _row(desk) == saved
    assert _value(desk, route) == ([body] if route == "notes" else body)
    [intent] = _audit(desk, first.json()["audit_action_id"], "intent")
    [outcome] = _audit(desk, first.json()["audit_action_id"], "outcome")
    assert (intent["action"], outcome["action"]) == (ACTIONS[route] + ".intent", ACTIONS[route])
    assert (intent["resource_type"], intent["resource_id"]) == ("support_ticket", desk.ticket)
    assert outcome["outcome"] == "success"


def test_the_audit_rows_and_the_ticket_say_what_each_write_did(desk):
    helper = desk.bodies["assign"][0]["assignee_user_id"]
    status = _post(desk, "status", _key("s"), {"status": "resolved"}).json()
    row = _row(desk)
    assert row["status"] == "resolved" and row["resolved_at"] == row["updated_at"]
    assign = _post(desk, "assign", _key("a"), {"assignee_user_id": helper}).json()
    note = _post(desk, "notes", _key("n"), {"body": NOTE}).json()
    row = _row(desk)
    assert (row["assignee_user_id"], row["assignee_email"]) == (helper, EMAIL)
    [saved] = row["internal_notes"]
    assert (saved["id"], saved["author_user_id"], saved["body"]) == (note["note_id"], desk.uid, NOTE)
    for phase in ("intent", "outcome"):
        [s], [a], [n] = (_audit(desk, x["audit_action_id"], phase) for x in (status, assign, note))
        assert (s["metadata"]["before"], s["metadata"]["after"]) == ("new", "resolved")
        assert (a["metadata"]["before_user_id"], a["metadata"]["after_user_id"]) == (None, helper)
        assert n["metadata"]["note_present"] is True
    removed = _post(desk, "assign", _key("r"), {"assignee_user_id": None})
    assert removed.status_code == 200 and removed.json()["assignee_user_id"] is None, removed.text
    assert (_row(desk)["assignee_user_id"], _row(desk)["assignee_email"]) == (None, None)


def test_the_note_and_the_assignees_email_stay_on_the_ticket_and_no_answer_shows_a_proof(desk):
    answers = [_post(desk, route, _key("quiet"), desk.bodies[route][0]) for route in ROUTES]
    assert all(r.status_code == 200 for r in answers)
    assert len(_claims(desk)) == 3
    for kept in (str(list(desk.db.audit_log.find({}))), str(_claims(desk))):
        assert NOTE not in kept and EMAIL not in kept
    assert claims.PROOF_FIELD in _row(desk)
    for read in ("/api/admin/portal/support", desk.url.rstrip("/")):
        seen = desk.client.get(read, headers=desk.headers)
        assert seen.status_code == 200 and str(desk.oid) in seen.text, (read, seen.text[:200])
        assert claims.PROOF_FIELD not in seen.text, read
    assert claims.PROOF_FIELD not in "".join(r.text for r in answers)


@pytest.mark.parametrize("route,body,words", [
    ("status", {"status": "archived"}, "Invalid status."),
    ("assign", {"assignee_user_id": "g4-no-such-user"}, "Assignee user not found."),
    ("assign", {"assignee_user_id": "BILLING"}, "Assignee must be a support-capable platform admin."),
])
def test_a_change_the_ticket_cannot_take_keeps_its_words_and_writes_nothing(desk, route, body, words):
    body = {k: f"g4-billing-{desk.tag}" if v == "BILLING" else v for k, v in body.items()}
    before = _row(desk)
    r = _post(desk, route, _key("bad"), body)
    assert r.status_code == 400 and r.json()["detail"] == words, r.text
    assert _row(desk) == before
    assert desk.db.audit_log.count_documents({"action": {"$regex": "^" + ACTIONS[route].replace(".", "\\.")}}) == 0


@pytest.mark.parametrize("route", ROUTES)
def test_a_missing_ticket_is_not_found_and_leaves_no_action(desk, route):
    url = desk.url.replace(str(desk.oid), str(ObjectId()))
    r = desk.client.post(url + route, json=desk.bodies[route][0],
                         headers={**desk.headers, claims.HEADER: _key("gone")})
    assert r.status_code == 404 and r.json()["detail"] == "Ticket not found.", r.text
    assert desk.db[claims.COLLECTION].count_documents({}) == 0


@pytest.mark.parametrize("route", ROUTES)
def test_a_support_write_is_refused_while_the_audit_store_is_down_and_its_key_works_afterwards(desk, monkeypatch, route):
    before, key, body = _row(desk), _key("outage"), desk.bodies[route][0]

    class Refusing:
        async def insert_one(self, doc):
            raise RuntimeError("synthetic: audit store down")

    with monkeypatch.context() as down:
        down.setattr(audit, "db", SimpleNamespace(audit_log=Refusing()))
        r = _post(desk, route, key, body)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "audit_unavailable", r.text
    assert _row(desk) == before
    assert _post(desk, route, key, body).status_code == 200
    assert _value(desk, route) == ([body] if route == "notes" else body)


@pytest.mark.parametrize("route", ROUTES)
def test_a_replay_asks_for_support_access_again(desk, route):
    key, body = _key("access"), desk.bodies[route][0]
    assert _post(desk, route, key, body).status_code == 200
    desk.db.users.update_one({"id": desk.uid}, {"$set": {"platform_role": "billing_admin"}})
    assert _post(desk, route, key, body).status_code == 403


# ---------------------------------------------------------------------------
# A lost answer, and a write planned over a value that has since changed

@pytest.mark.parametrize("route", ROUTES)
def test_a_landed_write_whose_answer_was_lost_is_settled_and_not_made_twice(desk, monkeypatch, route):
    body, key = desk.bodies[route][0], _key("lost")
    original, hold, state = AsyncIOMotorCollection.update_one, _writes(route, body), {"armed": True}

    async def lose(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        if state["armed"] and self.name == "support_tickets" and hold.match(*args):
            state["armed"] = False
            raise AutoReconnect("synthetic: the answer was lost")
        return result

    with monkeypatch.context() as once:
        once.setattr(AsyncIOMotorCollection, "update_one", lose)
        lost = _post(desk, route, key, body)
    assert state["armed"] is False, "the write was not reached"
    assert lost.status_code == 503 and lost.json()["detail"]["audit_outcome"] == "uncertain", lost.text
    landed = _row(desk)
    settled = _post(desk, route, key, body)
    assert settled.status_code == 200 and settled.json()["reconciled"] is True, settled.text
    assert _row(desk) == landed  # nothing is written again, the time included
    if route == "notes":
        assert settled.json()["note_id"] == landed["internal_notes"][0]["id"]
    aid = settled.json()["audit_action_id"]
    assert [r["outcome"] for r in _audit(desk, aid, "outcome") + _audit(desk, aid, "resolution")] == ["uncertain", "success"]


@pytest.mark.parametrize("route", ["status", "assign"])
def test_a_change_planned_over_a_value_that_has_since_changed_is_refused(desk, monkeypatch, route):
    """Something outside the runner moves the field between the plan and the write."""
    body, other = desk.bodies[route]

    async def scenario(send):
        hold = _writes(route, body)
        _install(monkeypatch, [hold])
        task = send(route, _key("moved"), body)
        await _entered(hold, task)
        desk.db.support_tickets.update_one({"_id": desk.oid}, {"$set": other})
        hold.go.set()
        return await task

    r = _overlap(desk, scenario)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "admin_action_target_changed", r.text
    assert _value(desk, route) == other


# ---------------------------------------------------------------------------
# Two keys on one ticket

@pytest.mark.parametrize("route", ["status", "assign"])
def test_an_older_change_that_arrives_after_a_newer_one_landed_is_not_applied(desk, monkeypatch, route):
    """The newer change puts back the value the older one was planned over, so only the order stops it."""
    older_body, newer_body = desk.bodies[route]
    field = next(iter(older_body))
    start = {field: _row(desk).get(field)}

    async def scenario(send):
        hold = _writes(route, older_body)
        _install(monkeypatch, [hold])
        older = send(route, _key("old"), older_body)
        await _entered(hold, older)
        newer = [await send(route, _key("new"), newer_body), await send(route, _key("back"), start)]
        hold.go.set()
        return await older, newer

    older, newer = _overlap(desk, scenario)
    assert [r.status_code for r in newer] == [200, 200], [r.text for r in newer]
    assert older.status_code == 409 and older.json()["detail"]["code"] == "admin_action_not_applied", older.text
    assert _value(desk, route) == start


def test_a_note_that_arrives_after_a_newer_one_is_kept_too(desk, monkeypatch):
    first, second = desk.bodies["notes"]

    async def scenario(send):
        hold = _writes("notes", first)
        _install(monkeypatch, [hold])
        older = send("notes", _key("old"), first)
        await _entered(hold, older)
        newer = await send("notes", _key("new"), second)
        hold.go.set()
        return await older, newer

    older, newer = _overlap(desk, scenario)
    assert newer.status_code == 200, newer.text
    assert older.status_code == 200, older.text
    assert _value(desk, "notes") == [second, first]
    assert [c["order_group"] for c in _claims(desk)] == [None, None]
    assert not [k for k in _row(desk)[claims.PROOF_FIELD] if k.startswith("order_")]
    # stored as saved; both views show them as written, each with its time
    stored = _row(desk)["internal_notes"]
    assert stored[0]["ts"] > stored[1]["ts"]
    shown = desk.client.get(desk.url.rstrip("/"), headers=desk.headers).json()["ticket"]["internal_notes"]
    assert [(n["body"], n["ts"]) for n in shown] == [(n["body"], n["ts"]) for n in reversed(stored)]
    review = desk.client.get("/api/editor-sources/admin_support_editor", headers=desk.headers,
                             params={"subject_id": f"st_{desk.oid}", "review": True}).json()["review"][0]["values"]
    assert review["internal_notes"] == [{"body": n["body"], "ts": n["ts"]} for n in reversed(stored)]


def test_a_first_note_that_arrives_after_its_own_retry_landed_is_not_kept_twice(desk, monkeypatch):
    body, key = desk.bodies["notes"][0], _key("same")

    async def scenario(send):
        hold = _writes("notes", body)
        _install(monkeypatch, [hold])
        first = send("notes", key, body)
        await _entered(hold, first)
        early = await send("notes", key, body)
        desk.db[claims.COLLECTION].update_one({"resource_id": desk.ticket}, {"$set": {"lease_until": EXPIRED}})
        retry = await send("notes", key, body)
        hold.go.set()
        return early, retry, await first

    early, retry, first = _overlap(desk, scenario)
    assert early.status_code == 409 and early.json()["detail"]["code"] == "admin_action_in_progress", early.text
    assert (retry.status_code, first.status_code) == (200, 200), (retry.text, first.text)
    assert retry.json()["note_id"] == first.json()["note_id"]
    assert _value(desk, "notes") == [body]


def test_a_note_whose_request_was_lost_holds_up_no_later_note_and_can_be_sent_again(desk, monkeypatch):
    lost_body, next_body = desk.bodies["notes"]
    original, state, key = AsyncIOMotorCollection.update_one, {"armed": True}, _key("lost")

    async def lose(self, *args, **kwargs):
        if state["armed"] and self.name == "support_tickets":
            state["armed"] = False
            raise AutoReconnect("synthetic: the request never reached the server")
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", lose)
    first = _post(desk, "notes", key, lost_body)
    assert first.status_code == 503, first.text
    assert NOTE not in str(_claims(desk))  # nor while it is unsettled
    for n in range(2):
        assert _post(desk, "notes", _key(f"next{n}"), next_body).status_code == 200
    again = _post(desk, "notes", key, lost_body)
    assert again.status_code == 200, again.text
    assert again.json()["audit_action_id"] == first.json()["detail"]["action_id"]  # the same action, not a new one
    assert _value(desk, "notes") == [next_body, next_body, lost_body]


def test_the_three_writes_do_not_refuse_each_other(desk, monkeypatch):
    """A status held at its write while an assignment and a note land: each has its own fields."""
    async def scenario(send):
        hold = _writes("status", desk.bodies["status"][0])
        _install(monkeypatch, [hold])
        status = send("status", _key("s"), desk.bodies["status"][0])
        await _entered(hold, status)
        rest = [await send(route, _key(route), desk.bodies[route][0]) for route in ("assign", "notes")]
        hold.go.set()
        return [await status, *rest]

    answers = _overlap(desk, scenario)
    assert [r.status_code for r in answers] == [200, 200, 200], [r.text for r in answers]
    for route in ROUTES:
        body = desk.bodies[route][0]
        assert _value(desk, route) == ([body] if route == "notes" else body)


def test_an_editor_command_whose_answer_was_lost_is_held_and_then_confirmed_without_a_second_write(desk, monkeypatch):
    """Through the assembled app: the drawer's own path, with the ticket's write landed and its answer lost."""
    base = desk.client.get("/api/editor-sources/admin_support_editor", headers=desk.headers,
                           params={"subject_id": f"st_{desk.oid}"})
    assert base.status_code == 200, base.text
    path, request_id = "/api/editor-commands/admin_support_editor/notes", _key("alias")
    envelope = {"request_id": request_id, "base_version": base.json()["source_version"], "data": {"body": NOTE},
                "context": {"subject_id": f"st_{desk.oid}", "source_version": "everyday-editor:v1", "record_id": "note"}}
    original, state = AsyncIOMotorCollection.update_one, {"armed": True}

    async def lose(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        if state["armed"] and self.name == "support_tickets":
            state["armed"] = False
            raise AutoReconnect("synthetic: the answer was lost")
        return result

    with monkeypatch.context() as once:
        once.setattr(AsyncIOMotorCollection, "update_one", lose)
        lost = desk.client.post(path, headers=desk.headers, json=envelope)
    assert state["armed"] is False, "the write was not reached"
    assert lost.status_code >= 400, lost.text
    assert lost.json()["detail"]["code"] != "editor_command_rejected", lost.text  # never "nothing happened"
    landed = _row(desk)
    for answer in (desk.client.get(f"{path}/{request_id}", headers=desk.headers),
                   desk.client.post(path, headers=desk.headers, json=envelope)):
        assert answer.status_code == 200 and answer.json()["state"] == "completed", answer.text
    assert _row(desk) == landed and _value(desk, "notes") == [{"body": NOTE}]
    assert desk.db.audit_log.count_documents({"action": ACTIONS["notes"] + ".intent"}) == 1


@pytest.mark.parametrize("route", ROUTES)
def test_a_write_that_lands_late_does_not_turn_the_updated_time_back(desk, monkeypatch, route):
    other = "notes" if route == "assign" else "assign"

    async def scenario(send):
        hold = _writes(route, desk.bodies[route][0])
        _install(monkeypatch, [hold])
        late = send(route, _key("late"), desk.bodies[route][0])
        await _entered(hold, late)
        assert (await send(other, _key("early"), desk.bodies[other][0])).status_code == 200
        updated = _row(desk)["updated_at"]
        hold.go.set()
        return updated, await late

    updated, late = _overlap(desk, scenario)
    assert late.status_code == 200, late.text
    assert _row(desk)["updated_at"] == updated


# ---------------------------------------------------------------------------
# The drawer's path. Its receipt is not run again, so what a direct retry repairs, it does not. Where
# nothing was applied its receipt closes (test_admin_receipt_closing_g4b.py); a lost write stays pending.

def _envelope(desk, route, body, request_id):
    base = desk.client.get("/api/editor-sources/admin_support_editor", headers=desk.headers,
                           params={"subject_id": f"st_{desk.oid}"}).json()["source_version"]
    record = {"status": "status", "assign": "assignment", "notes": "note"}[route]
    return {"request_id": request_id, "base_version": base, "data": body,
            "context": {"subject_id": f"st_{desk.oid}", "source_version": "everyday-editor:v1", "record_id": record}}


COMMAND = "/api/editor-commands/admin_support_editor/"


NOT_APPLIED = {"state": "rejected", "rejection_code": "command_not_applied", "retry_with_new_request": True,
               "message": "Nothing was saved by this action. Review the current record, then submit it again."}


def _is_closed(desk, route, envelope, answer):
    check = desk.client.get(f"{COMMAND}{route}/{envelope['request_id']}", headers=desk.headers)
    for r in (answer, check):
        assert r.status_code == 200 and {k: r.json().get(k) for k in NOT_APPLIED} == NOT_APPLIED, r.text


def _still_pending(desk, route, envelope):
    for r in (desk.client.get(f"{COMMAND}{route}/{envelope['request_id']}", headers=desk.headers),
              desk.client.post(COMMAND + route, headers=desk.headers, json=envelope)):
        assert r.status_code == 200 and r.json()["state"] == "pending", r.text


def test_a_note_lost_through_the_editor_is_not_added_by_sending_it_again(desk, monkeypatch):
    envelope = _envelope(desk, "notes", {"body": NOTE}, _key("gone"))
    original, state = AsyncIOMotorCollection.update_one, {"armed": True}

    async def lose(self, *args, **kwargs):
        if state["armed"] and self.name == "support_tickets":
            state["armed"] = False
            raise AutoReconnect("synthetic: the request never reached the server")
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", lose)
    lost = desk.client.post(COMMAND + "notes", headers=desk.headers, json=envelope)
    assert state["armed"] is False and lost.status_code == 503, lost.text
    _still_pending(desk, "notes", envelope)
    assert _value(desk, "notes") == []
    [claim] = _claims(desk)
    assert claim["state"] == claims.UNCERTAIN


@pytest.mark.parametrize("route", ROUTES)
def test_a_direct_note_that_lands_while_an_editor_command_is_saving_refuses_the_command(desk, monkeypatch, route):
    """The command matches the whole ticket it read, so any other write stops it, and its receipt closes."""
    body = {"body": "from the drawer"} if route == "notes" else desk.bodies[route][0]
    envelope = _envelope(desk, route, body, _key("race"))
    before = _value(desk, route)

    async def run():
        transport = httpx.ASGITransport(app=desk.client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
            hold = _writes(route, body)
            _install(monkeypatch, [hold])
            command = asyncio.ensure_future(api.post(COMMAND + route, headers=desk.headers, json=envelope))
            await _entered(hold, command)
            direct = await api.post(desk.url + "notes", json={"body": NOTE},
                                    headers={**desk.headers, claims.HEADER: _key("direct")})
            hold.go.set()
            return direct, await command

    direct, command = desk.client.portal.call(run)
    assert direct.status_code == 200, direct.text
    assert _value(desk, route) == ([{"body": NOTE}] if route == "notes" else before)
    _is_closed(desk, route, envelope, command)


def test_an_assignee_who_loses_support_access_after_the_first_check_is_refused_inside_the_action(desk, monkeypatch):
    """Direct: refused, nothing written, and the key is free again once they have access."""
    import routes.admin_portal.support as support
    helper, key = desk.bodies["assign"][0]["assignee_user_id"], _key("role")
    before = _row(desk)
    desk.db.users.update_one({"id": helper}, {"$set": {"platform_role": "billing_admin"}})
    refused = _post(desk, "assign", key, {"assignee_user_id": helper})
    assert refused.status_code == 400 and _row(desk) == before, refused.text
    desk.db.users.update_one({"id": helper}, {"$set": {"platform_role": "support_admin"}})
    assert _post(desk, "assign", key, {"assignee_user_id": helper}).status_code == 200
    # Through the editor: access goes after the receipt is stored, between the command's check and the action's own.
    desk.db.support_tickets.update_one({"_id": desk.oid}, {"$set": {"assignee_user_id": None}})
    envelope = _envelope(desk, "assign", {"assignee_user_id": helper}, _key("role-alias"))
    real, before, withdrawn = support.check_support_change, len(_claims(desk)), []

    async def check(db, action, data):
        if len(_claims(desk)) > before:  # the action has begun: this is its own check
            withdrawn.append(action)
            desk.db.users.update_one({"id": helper}, {"$set": {"platform_role": "billing_admin"}})
        return await real(db, action, data)

    monkeypatch.setattr(support, "check_support_change", check)
    late = desk.client.post(COMMAND + "assign", headers=desk.headers, json=envelope)
    assert withdrawn == ["assign"]
    assert _row(desk)["assignee_user_id"] is None
    _is_closed(desk, "assign", envelope, late)


def test_a_receipt_finds_its_action_through_an_index(desk):
    """Every receipt read looks its action up by the receipt's id. As for the unsettled read, the plan is what matters."""
    plan = desk.db.command("explain", {"find": claims.COLLECTION, "filter": {"proof_key": "a" * 64}},
                           verbosity="queryPlanner")
    assert "proof_key_1" in str(plan["queryPlanner"]["winningPlan"])
    assert not desk.db[claims.COLLECTION].index_information()["proof_key_1"].get("unique")
