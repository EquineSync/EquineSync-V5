"""C (lead, 15 Nov 2026, option a): the provider editors' effect ids carry the provider's resolved barn.

Each provider editor (client requests, care reminders, messages, documents) names the row its command writes by an id
made from the provider, the adapter and the request id. The receipt key also carries the provider's resolved barn
(core/editor_commands.identity), so before this the same request id sent under a second resolved barn claimed a new
receipt but reached the first command's row: a reminder or message receipt could complete as the earlier record, and a
document upload ($setOnInsert on that id) answered "uploaded" at once with no upload. Now every id comes from
core/provider_editor_commands.command_id, which includes the barn, as core/notification_editor_commands does.

Per editor: a same-barn replay returns the stored receipt and writes once; a cross-barn replay writes its own row (or
is refused by its own checks), never completing as another barn's record; a provider with no barn reconciles. Exact
values throughout (ids are random hex, so never substrings of a response).

The provider editor harness (tests/test_provider_editor_recovery.py): real Mongo, no external sends or storage calls.
"""
from __future__ import annotations

from core.editor_commands import identity, version
from core.provider_editor_commands import command_id
from test_input_recovery import encrypted
from test_private_attachments_custody import scenario, setup_file
from test_provider_editor_recovery import command, lose_receipt, world

SCHEDULE = {"horse_id": "horse", "kind": "farrier", "interval_days": 42, "last_service_date": "2026-10-14"}
MESSAGE = {"horse_id": "horse", "to_user_id": "owner", "subject": "Trim", "body": "Completed today."}


async def _twice(c, adapter, action, data, request):
    """The same command sent twice, byte for byte (a client retrying): the second carries the first's base."""
    base = (await c.get("/api/editor-sources/" + adapter, params={"subject_id": "provider-dashboard"})).json()["source_version"]
    body = {"request_id": request, "base_version": base,
            "context": {"subject_id": "provider-dashboard", "source_version": "everyday-editor:v1"}, "data": data}
    first = await c.post(f"/api/editor-commands/{adapter}/{action}", json=body)
    again = await c.post(f"/api/editor-commands/{adapter}/{action}", json=body)
    return first, again


async def _receipt(db, actor, adapter, action, request):
    return await db.registered_editor_command_receipts.find_one(identity(actor, adapter, action, request))


async def _document_data(c, title):
    opened, attachment, _, _, _ = await setup_file(c, "provider_document_editor", "provider-dashboard",
                                                    source="everyday-editor:v1")
    form = {"horse_id": "horse", "kind": "farrier_report", "title": title}
    payload = {"form": form, "baseVersion": "new", "pendingCreate": None}
    assert (await c.put("/api/recovery-drafts/" + opened["draft_id"], json=encrypted(opened, payload))).status_code == 200
    return {**form, "private_draft_id": opened["draft_id"], "private_attachment_id": attachment}


async def _document(c, db, actor, title, request):
    return await command(c, "provider_document_editor", "attach", await _document_data(c, title), request)


def test_the_id_carries_the_resolved_barn_and_no_other_id_is_built_by_hand():
    a = {"id": "p1", "barn_id": "barn-a"}
    b = {"id": "p1", "barn_id": "barn-b"}
    assert command_id(a, "provider_reminder_editor", "req-001") == version(["p1", "barn-a", "provider_reminder_editor", "req-001"])
    assert command_id(a, "provider_reminder_editor", "req-001") != command_id(b, "provider_reminder_editor", "req-001")
    assert command_id({"id": "p1"}, "provider_reminder_editor", "req-001") == version(
        ["p1", "primary", "provider_reminder_editor", "req-001"])   # no barn: the primary barn
    import inspect
    from core import provider_editor_commands as module
    source = inspect.getsource(module)
    # command_id builds every id; _pre_barn_id only reads rows written before ids carried the barn.
    assert source.count("version([") == 2, "every provider editor id comes from command_id"
    assert "return version([user['id'],resolve_barn_id(user),adapter,request_id])" in source
    assert "return version([user['id'],adapter,request_id])" in source


# ---- care reminders ---------------------------------------------------------------------------------------------------

def test_reminder_same_barn_replay_returns_the_stored_receipt_and_writes_once(monkeypatch):
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        first, again = await _twice(c, "provider_reminder_editor", "create", SCHEDULE, "rem-001")
        assert first.status_code == 200 and first.json()["state"] == "completed", first.text
        assert again.status_code == 200 and again.json() == first.json(), again.text
        rows = await db.provider_care_schedules.find({}, {"_id": 0, "id": 1}).to_list(10)
        assert rows == [{"id": command_id(actor, "provider_reminder_editor", "rem-001")}]
        assert first.json()["result"]["id"] == rows[0]["id"]
    scenario(run)


def test_reminder_cross_barn_replay_writes_its_own_row_and_never_completes_as_the_earlier_one(monkeypatch):
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        first = await command(c, "provider_reminder_editor", "create", SCHEDULE, "rem-001")
        assert first.status_code == 200 and first.json()["state"] == "completed", first.text
        first_id = first.json()["result"]["id"]
        actor["barn_id"] = "another-barn"
        second = await command(c, "provider_reminder_editor", "create", {**SCHEDULE, "kind": "dental"}, "rem-001")
        assert second.status_code == 200 and second.json()["state"] == "completed", second.text
        second_id = second.json()["result"]["id"]
        assert second_id == command_id(actor, "provider_reminder_editor", "rem-001") and second_id != first_id
        kinds = {r["id"]: r["kind"] async for r in db.provider_care_schedules.find({}, {"_id": 0, "id": 1, "kind": 1})}
        assert kinds == {first_id: "farrier", second_id: "dental"}
        lost = await lose_receipt(c, db, actor, "provider_reminder_editor", "create", "rem-001")   # barn B's, lost
        assert lost.status_code == 200 and lost.json()["state"] == "completed", lost.text
        assert lost.json()["result"]["id"] == second_id                                     # its own row
    scenario(run)


def test_reminder_lost_response_of_a_provider_with_no_barn_reconciles_to_its_own_row(monkeypatch):
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        actor.pop("barn_id", None)
        await db.users.update_one({"id": actor["id"]}, {"$unset": {"barn_id": ""}})
        sent = await command(c, "provider_reminder_editor", "create", SCHEDULE, "rem-barnless")
        assert sent.status_code == 200 and sent.json()["state"] == "completed", sent.text
        lost = await lose_receipt(c, db, actor, "provider_reminder_editor", "create", "rem-barnless")
        assert lost.status_code == 200 and lost.json()["state"] == "completed", lost.text
        assert lost.json()["result"]["id"] == sent.json()["result"]["id"] == command_id(
            actor, "provider_reminder_editor", "rem-barnless")
    scenario(run)


# ---- messages ---------------------------------------------------------------------------------------------------------

def test_message_same_barn_replay_returns_the_stored_receipt_and_writes_once(monkeypatch):
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        first, again = await _twice(c, "provider_message_editor", "send", MESSAGE, "msg-001")
        assert first.status_code == 200 and first.json()["state"] == "completed", first.text
        assert again.status_code == 200 and again.json() == first.json(), again.text
        ids = [r["id"] async for r in db.messages.find({"provider_message": True}, {"_id": 0, "id": 1})]
        assert ids == [command_id(actor, "provider_message_editor", "msg-001")] == [first.json()["result"]["id"]]
    scenario(run)


def test_message_cross_barn_replay_writes_its_own_message_and_never_completes_as_the_earlier_one(monkeypatch):
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        first = await command(c, "provider_message_editor", "send", MESSAGE, "msg-001")
        assert first.status_code == 200 and first.json()["state"] == "completed", first.text
        first_id = first.json()["result"]["id"]
        actor["barn_id"] = "another-barn"
        second = await command(c, "provider_message_editor", "send", {**MESSAGE, "subject": "Shoes"}, "msg-001")
        assert second.status_code == 200 and second.json()["state"] == "completed", second.text
        second_id = second.json()["result"]["id"]
        assert second_id == command_id(actor, "provider_message_editor", "msg-001") and second_id != first_id
        subjects = {r["id"]: r["subject"] async for r in db.messages.find({"provider_message": True},
                                                                          {"_id": 0, "id": 1, "subject": 1})}
        assert subjects == {first_id: "Trim", second_id: "Shoes"}
        lost = await lose_receipt(c, db, actor, "provider_message_editor", "send", "msg-001")
        assert lost.status_code == 200 and lost.json()["state"] == "completed", lost.text
        assert lost.json()["result"]["id"] == second_id
    scenario(run)


# ---- documents --------------------------------------------------------------------------------------------------------

def test_document_same_barn_replay_returns_the_stored_receipt_and_writes_once(monkeypatch):
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        data = await _document_data(c, "Trim notes")
        first, again = await _twice(c, "provider_document_editor", "attach", data, "doc-001")
        assert first.status_code == 200 and first.json()["state"] == "completed", first.text
        assert again.status_code == 200 and again.json() == first.json(), again.text
        ids = [r["id"] async for r in db.provider_documents.find({}, {"_id": 0, "id": 1})]
        assert ids == [command_id(actor, "provider_document_editor", "doc-001")] == [first.json()["result"]["id"]]
        item = await db.private_recovery_attachments.find_one({"attachment_id": data["private_attachment_id"]})
        assert [d["target_id"] for d in item["dependencies"] if d["kind"] == "provider_document"] == ids   # bound to it
    scenario(run)


def test_document_cross_barn_replay_uploads_its_own_file_and_never_answers_uploaded_for_another(monkeypatch):
    """Before, the second attach's $setOnInsert matched the first document and answered "uploaded" at once: a file
    the provider chose was never stored. Now it is its own document, with its own title and attachment."""
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        first = await _document(c, db, actor, "Trim notes", "doc-001")
        assert first.status_code == 200 and first.json()["state"] == "completed", first.text
        first_id = first.json()["result"]["id"]
        actor["barn_id"] = "another-barn"
        second = await _document(c, db, actor, "Shoeing notes", "doc-001")
        assert second.status_code == 200, second.text
        body = second.json()
        assert body["state"] == "completed", body
        second_id = body["result"]["id"]
        assert body["result"] == {"id": second_id, "status": "uploaded"}
        assert second_id == command_id(actor, "provider_document_editor", "doc-001") and second_id != first_id
        titles = {r["id"]: r["title"] async for r in db.provider_documents.find({}, {"_id": 0, "id": 1, "title": 1})}
        assert titles == {first_id: "Trim notes", second_id: "Shoeing notes"}
        stored = await db.provider_documents.find_one({"id": second_id})
        assert stored["status"] == "uploaded" and stored["private_attachment_id"] != (
            await db.provider_documents.find_one({"id": first_id}))["private_attachment_id"]
        item = await db.private_recovery_attachments.find_one({"attachment_id": stored["private_attachment_id"]})
        assert [d["target_id"] for d in item["dependencies"] if d["kind"] == "provider_document"] == [second_id]
        first_row = await db.provider_documents.find_one({"id": first_id})
        assert first_row["title"] == "Trim notes"   # the earlier document is untouched
        lost = await lose_receipt(c, db, actor, "provider_document_editor", "attach", "doc-001")   # barn B's, lost
        assert lost.status_code == 200 and lost.json()["state"] == "completed", lost.text
        assert lost.json()["result"] == {"id": second_id, "status": "uploaded"}
    scenario(run)


# ---- client requests --------------------------------------------------------------------------------------------------

def test_client_request_same_barn_replay_returns_the_stored_receipt_writes_once_and_counts_once(monkeypatch):
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
        first, again = await _twice(c, "provider_client_editor", "create", {"email": "once@example.com", "message": ""},
                                    "pcr-001")
        assert first.status_code == 200 and first.json()["state"] == "completed", first.text
        assert again.status_code == 200 and again.json() == first.json(), again.text
        ids = [r["id"] async for r in db.provider_client_requests.find({}, {"_id": 0, "id": 1})]
        assert ids == [command_id(actor, "provider_client_editor", "pcr-001")] == [first.json()["result"]["id"]]
        person = await db.outbound_invite_limits.find_one({"_id": "person:" + actor["id"]})
        assert len(person["hits"]) == 1   # one mail counted
    scenario(run)


# ---- a receipt pending across the change (the lead, 15 Nov 2026: option b) ------------------------------------------

WRITES = {   # adapter: (action, collection)
    "provider_reminder_editor": ("create", "provider_care_schedules"),
    "provider_message_editor": ("send", "messages"),
    "provider_document_editor": ("attach", "provider_documents"),
    "provider_client_editor": ("create", "provider_client_requests"),
}


async def _send(c, adapter, request, n=0):
    if adapter == "provider_reminder_editor":
        return await command(c, adapter, "create", {**SCHEDULE, "kind": ("farrier", "dental")[n]}, request)
    if adapter == "provider_message_editor":
        return await command(c, adapter, "send", {**MESSAGE, "subject": ("Trim", "Shoes")[n]}, request)
    if adapter == "provider_document_editor":
        return await command(c, adapter, "attach", await _document_data(c, ("Trim notes", "Shoeing notes")[n]), request)
    return await command(c, adapter, "create", {"email": ("a@example.com", "b@example.com")[n], "message": ""}, request)


async def _as_before_the_change(db, actor, adapter, request):
    """Rewrite the row this command wrote to the id it would have had before ids carried the barn, and the receipt to
    pending: a command whose response was lost just before the change."""
    action, collection = WRITES[adapter]
    new_id = command_id(actor, adapter, request)
    old_id = version([actor["id"], adapter, request])
    row = await db[collection].find_one({"id": new_id})
    await db[collection].delete_one({"id": new_id})
    if row.get("_id") == new_id:
        row["_id"] = old_id
    else:
        row.pop("_id", None)
    await db[collection].insert_one({**row, "id": old_id})
    await db.registered_editor_command_receipts.update_one(identity(actor, adapter, action, request),
                                                           {"$set": {"state": "pending"}, "$unset": {"result": ""}})
    return old_id


def _each_editor(fn):
    import pytest
    return pytest.mark.parametrize("adapter", list(WRITES))(fn)


@_each_editor
def test_a_receipt_pending_across_the_change_still_completes_with_the_row_written_under_the_old_id(monkeypatch,
                                                                                                  adapter):
    """Without this, the receipt would never reconcile, its form would stay held, and the held input could not be
    discarded ("A submitted action has an unresolved outcome. Reconcile it before deleting this draft.")."""
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        sent = await _send(c, adapter, "old-request")
        assert sent.status_code == 200 and sent.json()["state"] == "completed", sent.text
        old_id = await _as_before_the_change(db, actor, adapter, "old-request")
        checked = await c.get(f"/api/editor-commands/{adapter}/{WRITES[adapter][0]}/old-request")
        assert checked.status_code == 200 and checked.json()["state"] == "completed", checked.text
        assert checked.json()["result"]["id"] == old_id
        assert (await _receipt(db, actor, adapter, WRITES[adapter][0], "old-request"))["state"] == "completed"
    scenario(run)


@_each_editor
@__import__("pytest").mark.parametrize("other_state", ["pending", "completed"])
def test_an_old_id_row_is_not_used_when_the_request_id_was_also_claimed_under_another_barn(monkeypatch, adapter,
                                                                                         other_state):
    """The deploy-case receipt (barn A, pending, its row under the old id) is checked while another barn's receipt for
    the same request id exists with no row of its own, pending (still in flight, or held) or completed. The old-id
    row could be either barn's, so barn A's receipt stays held instead of completing as possibly the other's."""
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        sent = await _send(c, adapter, "two-barns")
        assert sent.status_code == 200 and sent.json()["state"] == "completed", sent.text
        await _as_before_the_change(db, actor, adapter, "two-barns")
        mine = identity(actor, adapter, WRITES[adapter][0], "two-barns")
        other = identity({**actor, "barn_id": "another-barn"}, adapter, WRITES[adapter][0], "two-barns")
        await db.registered_editor_command_receipts.insert_one({**other, "context": {"subject_id": "provider-dashboard",
                                                                "source_version": "everyday-editor:v1",
                                                                "adapter": adapter},
                                                                "fingerprint": "x", "base_version": "new",
                                                                "state": other_state, "started_at": "2026-11-14T23:00:00+00:00"})
        checked = await c.get(f"/api/editor-commands/{adapter}/{WRITES[adapter][0]}/two-barns")
        assert checked.status_code == 200 and checked.json()["state"] != "completed", checked.text
        assert (await db.registered_editor_command_receipts.find_one(mine))["state"] == "pending"
    scenario(run)


@_each_editor
def test_a_receipt_pending_across_the_change_completes_even_after_the_request_id_is_used_in_another_barn(monkeypatch,
                                                                                                        adapter):
    """Review of e428f1ee: barn A's receipt was left pending before the change; after it, the provider sends the same
    request id in barn B, which writes its own record under its own id. The old-id row can then only be barn A's, so
    barn A's receipt still completes with it (not held for good, with an input that can never be discarded)."""
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        sent = await _send(c, adapter, "old-request")
        assert sent.status_code == 200 and sent.json()["state"] == "completed", sent.text
        old_id = await _as_before_the_change(db, actor, adapter, "old-request")
        actor["barn_id"] = "another-barn"
        later = await _send(c, adapter, "old-request", 1)   # barn B, after the change
        assert later.status_code == 200 and later.json()["state"] == "completed", later.text
        assert later.json()["result"]["id"] == command_id(actor, adapter, "old-request")
        actor["barn_id"] = "barn"
        checked = await c.get(f"/api/editor-commands/{adapter}/{WRITES[adapter][0]}/old-request")
        assert checked.status_code == 200 and checked.json()["state"] == "completed", checked.text
        assert checked.json()["result"]["id"] == old_id
    scenario(run)


@__import__("pytest").mark.parametrize("state, code", [("rejected", "module_action_not_applied"),
                                                       ("withdrawn", "withdrawn_before_claim")])
def test_a_rejected_receipt_in_another_barn_does_not_hold_the_old_request(monkeypatch, state, code):
    """A withdrawn one never arrived, so it wrote nothing. The one rejected state reachable here: before the change, a client request sent with the same request id under
    another barn met barn A's row on the duplicate key and was read as nothing saved (#1476). It wrote nothing, so
    barn A's receipt, left pending across the change, still completes with its old-id row."""
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        adapter = "provider_client_editor"
        sent = await _send(c, adapter, "old-request")
        assert sent.status_code == 200 and sent.json()["state"] == "completed", sent.text
        old_id = await _as_before_the_change(db, actor, adapter, "old-request")
        key = identity({**actor, "barn_id": "another-barn"}, adapter, "create", "old-request")
        await db.registered_editor_command_receipts.insert_one({**key, "context": {"subject_id": "provider-dashboard",
                                                                "source_version": "everyday-editor:v1",
                                                                "adapter": adapter},
                                                                "fingerprint": "x", "base_version": "new",
                                                                "state": state, "rejection_code": code,
                                                                "started_at": "2026-11-14T23:00:00+00:00"})
        checked = await c.get(f"/api/editor-commands/{adapter}/create/old-request")
        assert checked.status_code == 200 and checked.json()["state"] == "completed", checked.text
        assert checked.json()["result"]["id"] == old_id
    scenario(run)

