"""The stored file behind a provider document that a provider dashboard uploaded. Such a file is kept in protected
recovery storage (encrypted, in the database), so a read answers its bytes and never a signed link.

Two live routes read it: the provider's own download and the horse-side download (the barn's staff and the owner).
This file holds what they answer: the status, the headers, the body and the read that is recorded. The hand-off of
such a document (FF-26-R006) is in test_provider_document_handoff_dashboard_uploads.py, which uses this file's world.

Real Mongo, a real attach through the provider document editor and real encrypted bytes; nothing is sent anywhere."""
from unittest.mock import AsyncMock
from uuid import uuid4

from routes import provider_documents
from test_input_recovery import encrypted
from test_private_attachments_custody import config, scenario, setup_file  # noqa: F401  (config: the recovery keys)

CONTENT = b"%PDF private original file"
FILE_HEADERS = {"content-type": "application/pdf", "cache-control": "no-store, private",
                "content-disposition": "attachment; filename*=UTF-8''private-original.pdf"}
LOST = {"code": "attachment_incomplete", "message": "Some retained bytes are unavailable."}
OWN = "/api/service-provider/documents/{}/download"
HORSE_SIDE = "/api/horses/horse/provider-documents/{}/download"
HANDOFFS = "/api/service-provider/document-handoffs"
EDITOR = {"subject_id": "provider-dashboard", "source_version": "everyday-editor:v1"}


async def world(c, db, actor, monkeypatch):
    """A provider with a grant on one horse in another barn, that horse's owner and that barn's manager. Returns the
    stand-in for audit.record, so a test can read which reads were recorded and in what order."""
    actor.update(role="service_provider", full_name="Test provider", email="provider@example.com",
                 provider_type="farrier")
    await db.users.insert_many([
        dict(actor),
        {"id": "owner", "barn_id": "horse-barn", "role": "horse_owner", "full_name": "Test owner",
         "email": "owner@example.com", "date_of_birth": "1980-01-01"},
        {"id": "manager", "barn_id": "horse-barn", "role": "barn_manager", "full_name": "Test manager",
         "email": "manager@example.com", "date_of_birth": "1980-01-01"}])
    await db.horses.insert_one({"id": "horse", "barn_id": "horse-barn", "owner_id": "owner", "name": "Valencia",
                                "status": "active"})
    await db.horse_provider_assignments.insert_one(
        {"id": "grant", "horse_id": "horse", "barn_id": "horse-barn", "provider_user_id": "author",
         "category": "farrier", "status": "active"})
    await db.subscriptions.insert_one({"owner_user_id": "author", "barn_id": "barn",
                                       "plan_tier_code": "service_provider_premium", "status": "active"})
    c._transport.app.include_router(provider_documents.build_router(db=db, get_current_user=lambda: actor),
                                    prefix="/api")
    record = AsyncMock()
    monkeypatch.setattr(provider_documents.audit, "record", record)
    return record


def as_person(actor, uid, role):
    actor.update(id=uid, role=role, barn_id="horse-barn")


ATTACH = "/api/editor-commands/provider_document_editor/attach"


async def ready_to_attach(c):
    """Upload a file the way the dashboard does, up to the attach command. Returns the command's body and where the
    file's bytes are kept (the draft and the attachment)."""
    opened, attachment, _, _, _ = await setup_file(c, "provider_document_editor", "provider-dashboard",
                                                   source="everyday-editor:v1")
    form = {"horse_id": "horse", "kind": "farrier_report", "title": "Trim notes"}
    saved = await c.put("/api/recovery-drafts/" + opened["draft_id"],
                        json=encrypted(opened, {"form": form, "baseVersion": "new", "pendingCreate": None}))
    assert saved.status_code == 200, saved.text
    source = await c.get("/api/editor-sources/provider_document_editor", params={"subject_id": "provider-dashboard"})
    body = {"request_id": "attach-" + uuid4().hex, "base_version": source.json()["source_version"], "context": EDITOR,
            "data": {**form, "private_draft_id": opened["draft_id"], "private_attachment_id": attachment}}
    return body, opened["draft_id"], attachment


async def attach(c):
    """Upload a file the way the dashboard does and attach it as a document. Returns the document id and where its
    bytes are kept (the draft and the attachment)."""
    body, draft, attachment = await ready_to_attach(c)
    made = await c.post(ATTACH, json=body)
    assert made.status_code == 200, made.text
    return made.json()["result"]["id"], draft, attachment


def uploads(record):
    """The document uploads recorded so far: their document ids."""
    return [call.kwargs["resource_id"] for call in record.await_args_list
            if call.kwargs.get("action") == "provider.document.uploaded"]


async def lose_the_bytes(db, draft, attachment):
    """Storage loss, the case the reader names "Some retained bytes are unavailable.": the file's one chunk is gone.
    No route removes a chunk; this stands for a loss in the database itself."""
    gone = await db.private_recovery_attachment_chunks.delete_one({"_id": f"{draft}:{attachment}:0"})
    assert gone.deleted_count == 1


async def hand_off(c, docid):
    made = await c.post(HANDOFFS, json={"horse_id": "horse", "document_ids": [docid],
                                        "recipient_user_ids": ["owner"], "purpose": "visit_results"})
    assert made.status_code == 201, made.text
    return made.json()["id"]


def reads(record):
    """The document reads recorded so far, in order: (document id, metadata)."""
    return [(call.kwargs["resource_id"], call.kwargs["metadata"]) for call in record.await_args_list
            if call.kwargs.get("action") == "provider.document.read"]


def file_headers(response):
    return {name: response.headers.get(name) for name in FILE_HEADERS}


def test_the_two_live_reads_of_a_dashboard_upload_answer_its_bytes_and_record_each_read(monkeypatch):
    async def run(c, db, actor):
        record = await world(c, db, actor, monkeypatch)
        docid, _, _ = await attach(c)
        own = await c.get(OWN.format(docid))
        assert own.status_code == 200 and own.content == CONTENT, own.text
        assert file_headers(own) == FILE_HEADERS
        as_person(actor, "owner", "horse_owner")
        side = await c.get(HORSE_SIDE.format(docid))
        assert side.status_code == 200 and side.content == CONTENT, side.text
        assert file_headers(side) == FILE_HEADERS
        as_person(actor, "manager", "barn_manager")
        staff = await c.get(HORSE_SIDE.format(docid))
        assert staff.status_code == 200 and staff.content == CONTENT, staff.text
        assert file_headers(staff) == FILE_HEADERS
        assert reads(record) == [(docid, {"horse_id": "horse", "viewer": "provider"}),
                                 (docid, {"horse_id": "horse", "viewer": "owner"}),
                                 (docid, {"horse_id": "horse", "viewer": "facility"})]
    scenario(run)


def test_a_live_read_whose_bytes_are_lost_answers_409_in_the_readers_shape_and_records_no_read(monkeypatch):
    async def run(c, db, actor):
        record = await world(c, db, actor, monkeypatch)
        docid, draft, attachment = await attach(c)
        await lose_the_bytes(db, draft, attachment)
        own = await c.get(OWN.format(docid))
        assert own.status_code == 409 and own.json() == {"detail": LOST}, own.text
        as_person(actor, "owner", "horse_owner")
        side = await c.get(HORSE_SIDE.format(docid))
        assert side.status_code == 409 and side.json() == {"detail": LOST}, side.text
        assert reads(record) == []
    scenario(run)


def test_a_live_read_of_a_dashboard_upload_not_marked_uploaded_answers_409_before_any_bytes(monkeypatch):
    """No writer leaves a dashboard upload in another status today (the attach command writes "uploaded"); both live
    routes refuse one all the same, and this holds that refusal where it is. The bytes are gone here too, so an answer
    in the reader's shape would mean the bytes were looked for before the status."""
    async def run(c, db, actor):
        record = await world(c, db, actor, monkeypatch)
        docid, draft, attachment = await attach(c)
        await db.provider_documents.update_one({"id": docid}, {"$set": {"status": "upload_pending"}})
        await lose_the_bytes(db, draft, attachment)
        own = await c.get(OWN.format(docid))
        assert own.status_code == 409 and own.json() == {"detail": "Document upload is not confirmed"}, own.text
        as_person(actor, "owner", "horse_owner")
        side = await c.get(HORSE_SIDE.format(docid))
        assert side.status_code == 409 and side.json() == {"detail": "Document upload is not confirmed"}, side.text
        assert reads(record) == []
    scenario(run)


def test_an_attach_repeated_with_its_request_id_answers_as_the_first_did_and_writes_nothing_more(monkeypatch):
    async def run(c, db, actor):
        record = await world(c, db, actor, monkeypatch)
        body, _, _ = await ready_to_attach(c)
        first = await c.post(ATTACH, json=body)
        assert first.status_code == 200, first.text
        docid = first.json()["result"]["id"]
        assert uploads(record) == [docid]
        again = await c.post(ATTACH, json=body)
        assert again.status_code == 200 and again.json()["result"] == first.json()["result"], again.text
        assert await db.provider_documents.count_documents({}) == 1
        assert uploads(record) == [docid]
    scenario(run)


def test_an_attach_whose_file_is_discarded_after_its_check_is_refused_before_anything_is_written(monkeypatch):
    """The command checks that the file is ready, then records the new document as a dependency of the file with a
    write that matches only a ready file, then writes the document. A file with no dependency can be discarded
    (recovery_attachments.discard), so a discard can land between the check and that write. The discard here is the
    real one, run right after the command's own check has read the file (the read is wrapped to make that order
    certain; the first read is the preflight's). The command then refuses in the check's own words: no document
    row, no upload recorded, and the discarded file is left as the discard made it. The refusal is recorded on the
    command's receipt as saving nothing (module_action_not_applied), so the dashboard releases the attempt, and the
    same request again answers the same refusal from that receipt, never "not yet confirmed"."""
    from core import provider_editor_commands as commands
    from core import recovery_attachments

    async def run(c, db, actor):
        record = await world(c, db, actor, monkeypatch)
        body, draft, attachment = await ready_to_attach(c)
        real, reads_of_the_file = commands.manifest, []

        async def read_then_discard(db_, user, draft_id, attachment_id):
            found = await real(db_, user, draft_id, attachment_id)
            reads_of_the_file.append(attachment_id)
            if len(reads_of_the_file) == 2:
                gone = await recovery_attachments.discard(db_, user, draft_id, attachment_id)
                assert gone["discarded"] is True
            return found

        monkeypatch.setattr(commands, "manifest", read_then_discard)
        made = await c.post(ATTACH, json=body)
        assert reads_of_the_file == [attachment, attachment]
        assert made.status_code == 200, made.text
        said = made.json()
        assert (said["state"], said.get("rejection_code"), said.get("requires_source_review")) == (
            "rejected", "module_action_not_applied", True), said
        assert said["message"] == "Preserve the complete file in this provider editor first"
        again = await c.post(ATTACH, json=body)
        assert again.status_code == 200 and again.json() == said, again.text
        assert await db.provider_documents.count_documents({}) == 0
        assert uploads(record) == []
        _, _, item = await real(db, actor, draft, attachment)
        assert (item["state"], item.get("dependencies")) == ("discarded", [])
    scenario(run)


def test_an_attach_whose_file_is_discarded_after_the_preflight_is_refused_by_its_own_check_as_saving_nothing(
        monkeypatch):
    """The command re-runs its check after its receipt is claimed (the first read of the file is the preflight's, the
    second the command's own). A discard landing between the two is refused by that check, which writes nothing, so
    the refusal is recorded on the receipt as saving nothing, as a refusal at the guarded write is: the same request
    again answers the same, and no document row or upload is recorded."""
    from core import provider_editor_commands as commands
    from core import recovery_attachments

    async def run(c, db, actor):
        record = await world(c, db, actor, monkeypatch)
        body, draft, attachment = await ready_to_attach(c)
        real, reads_of_the_file = commands.manifest, []

        async def read_then_discard(db_, user, draft_id, attachment_id):
            found = await real(db_, user, draft_id, attachment_id)
            reads_of_the_file.append(attachment_id)
            if len(reads_of_the_file) == 1:
                gone = await recovery_attachments.discard(db_, user, draft_id, attachment_id)
                assert gone["discarded"] is True
            return found

        monkeypatch.setattr(commands, "manifest", read_then_discard)
        made = await c.post(ATTACH, json=body)
        assert reads_of_the_file == [attachment, attachment]
        assert made.status_code == 200, made.text
        said = made.json()
        assert (said["state"], said.get("rejection_code"), said.get("requires_source_review")) == (
            "rejected", "module_action_not_applied", True), said
        assert said["message"] == "Preserve the complete file in this provider editor first"
        again = await c.post(ATTACH, json=body)
        assert again.status_code == 200 and again.json() == said, again.text
        assert await db.provider_documents.count_documents({}) == 0
        assert uploads(record) == []
        _, _, item = await real(db, actor, draft, attachment)
        assert (item["state"], item.get("dependencies")) == ("discarded", [])
    scenario(run)


def test_an_attach_whose_grant_ends_after_the_preflight_is_refused_in_that_checks_words_as_saving_nothing(monkeypatch):
    """The re-run check refuses in its own words, whatever its 4xx: here the provider's grant on the horse ends after
    the preflight, so the re-run's grant read answers 404 "Horse not found". That refusal is recorded on the receipt
    as saving nothing, with those words, and the file is left ready with nothing depending on it."""
    from core import provider_editor_commands as commands

    async def run(c, db, actor):
        record = await world(c, db, actor, monkeypatch)
        body, draft, attachment = await ready_to_attach(c)
        real, reads_of_the_file = commands.manifest, []

        async def read_then_end_the_grant(db_, user, draft_id, attachment_id):
            found = await real(db_, user, draft_id, attachment_id)
            reads_of_the_file.append(attachment_id)
            if len(reads_of_the_file) == 1:
                ended = await db_.horse_provider_assignments.delete_one({"id": "grant"})
                assert ended.deleted_count == 1
            return found

        monkeypatch.setattr(commands, "manifest", read_then_end_the_grant)
        made = await c.post(ATTACH, json=body)
        assert reads_of_the_file == [attachment]
        assert made.status_code == 200, made.text
        said = made.json()
        assert (said["state"], said.get("rejection_code"), said.get("requires_source_review")) == (
            "rejected", "module_action_not_applied", True), said
        assert said["message"] == "Horse not found"
        again = await c.post(ATTACH, json=body)
        assert again.status_code == 200 and again.json() == said, again.text
        assert await db.provider_documents.count_documents({}) == 0
        assert uploads(record) == []
        item = await db.private_recovery_attachments.find_one({"draft_id": draft, "attachment_id": attachment})
        assert (item["state"], item.get("dependencies") or []) == ("ready", [])
    scenario(run)


def test_an_attach_whose_re_run_check_answers_503_is_left_held_and_saves_nothing(monkeypatch):
    """A 5xx from the re-run check (here the protected draft's key cannot be read, in the reader's own shape) is not
    recorded as a refusal: the command answers it as it is and its receipt stays pending, as the provider client
    editor's create does. Nothing is written: no document row, no upload, and the file stays ready."""
    from core import input_recovery
    from core import provider_editor_commands as commands

    async def run(c, db, actor):
        record = await world(c, db, actor, monkeypatch)
        body, draft, attachment = await ready_to_attach(c)
        real, reads_of_the_file = commands.manifest, []

        async def read_then_lose_the_key(db_, user, draft_id, attachment_id):
            reads_of_the_file.append(attachment_id)
            if len(reads_of_the_file) == 2:
                input_recovery.fail(503, "recovery_key_unavailable",
                                    "This protected draft cannot currently be unlocked.")
            return await real(db_, user, draft_id, attachment_id)

        monkeypatch.setattr(commands, "manifest", read_then_lose_the_key)
        made = await c.post(ATTACH, json=body)
        assert reads_of_the_file == [attachment, attachment]
        assert made.status_code == 503, made.text
        assert made.json()["detail"]["code"] == "recovery_key_unavailable"
        receipt = await db.registered_editor_command_receipts.find_one(
            {"request_id": body["request_id"], "adapter": "provider_document_editor", "action": "attach"})
        assert receipt["state"] == "pending", receipt
        assert await db.provider_documents.count_documents({}) == 0
        assert uploads(record) == []
        item = await db.private_recovery_attachments.find_one({"draft_id": draft, "attachment_id": attachment})
        assert (item["state"], item.get("dependencies") or []) == ("ready", [])
    scenario(run)
