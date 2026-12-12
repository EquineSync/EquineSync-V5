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


async def attach(c):
    """Upload a file the way the dashboard does and attach it as a document. Returns the document id and where its
    bytes are kept (the draft and the attachment)."""
    opened, attachment, _, _, _ = await setup_file(c, "provider_document_editor", "provider-dashboard",
                                                   source="everyday-editor:v1")
    form = {"horse_id": "horse", "kind": "farrier_report", "title": "Trim notes"}
    saved = await c.put("/api/recovery-drafts/" + opened["draft_id"],
                        json=encrypted(opened, {"form": form, "baseVersion": "new", "pendingCreate": None}))
    assert saved.status_code == 200, saved.text
    source = await c.get("/api/editor-sources/provider_document_editor", params={"subject_id": "provider-dashboard"})
    made = await c.post("/api/editor-commands/provider_document_editor/attach", json={
        "request_id": "attach-" + uuid4().hex, "base_version": source.json()["source_version"], "context": EDITOR,
        "data": {**form, "private_draft_id": opened["draft_id"], "private_attachment_id": attachment}})
    assert made.status_code == 200, made.text
    return made.json()["result"]["id"], opened["draft_id"], attachment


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
