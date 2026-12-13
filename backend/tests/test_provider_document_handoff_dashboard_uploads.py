"""FF-26-R006 for a document a provider dashboard uploaded: it is kept in protected recovery storage, and it can be
handed to a named recipient, listed for them and read as its bytes (behind PROVIDER_FEATURES=document_handoff).

Who may read is checked and the read is recorded before any bytes are read. The world, the real attach and the lost
bytes come from test_provider_document_stored_file_reads.py, which holds the two live reads of the same file."""
from test_private_attachments_custody import config, scenario  # noqa: F401  (config: the recovery keys)
from test_provider_document_stored_file_reads import (
    CONTENT, FILE_HEADERS, HANDOFFS, LOST, as_person, attach, file_headers, hand_off, lose_the_bytes, reads, world)


def test_a_dashboard_upload_is_handed_off_listed_and_read_as_its_bytes(monkeypatch):
    async def run(c, db, actor):
        monkeypatch.setenv("PROVIDER_FEATURES", "document_handoff")
        record = await world(c, db, actor, monkeypatch)
        docid, draft, attachment = await attach(c)
        hid = await hand_off(c, docid)
        as_person(actor, "owner", "horse_owner")
        listed = await c.get("/api/me/document-handoffs")
        assert listed.status_code == 200, listed.text
        items = listed.json()["items"]
        assert [(item["id"], [d["id"] for d in item["documents"]]) for item in items] == [(hid, [docid])]
        document = items[0]["documents"][0]
        assert (document["title"], document["filename"], document["mime_type"], document["byte_size"]) == (
            "Trim notes", "private-original.pdf", "application/pdf", len(CONTENT))
        assert draft not in listed.text and attachment not in listed.text   # nothing that says where it is kept
        got = await c.get(f"/api/me/document-handoffs/{hid}/documents/{docid}/download")
        assert got.status_code == 200 and got.content == CONTENT, got.text
        assert file_headers(got) == FILE_HEADERS
        assert reads(record) == [(docid, {"viewer": "handoff_recipient", "handoff_id": hid})]
    scenario(run)


def test_who_may_read_is_checked_and_the_read_recorded_before_any_bytes_are_read(monkeypatch):
    async def run(c, db, actor):
        monkeypatch.setenv("PROVIDER_FEATURES", "document_handoff")
        record = await world(c, db, actor, monkeypatch)
        docid, draft, attachment = await attach(c)
        hid = await hand_off(c, docid)
        path = f"/api/me/document-handoffs/{hid}/documents/{docid}/download"
        await lose_the_bytes(db, draft, attachment)
        # Someone the hand-off does not name is refused as not found, with no read recorded: the lost bytes are never
        # reached, so the answer is not the reader's 409.
        as_person(actor, "manager", "barn_manager")
        other = await c.get(path)
        assert other.status_code == 404 and other.json() == {"detail": "Document not found"}, other.text
        assert reads(record) == []
        # The named recipient: the read is recorded first, then the bytes turn out to be lost.
        as_person(actor, "owner", "horse_owner")
        lost = await c.get(path)
        assert lost.status_code == 409 and lost.json() == {"detail": LOST}, lost.text
        assert reads(record) == [(docid, {"viewer": "handoff_recipient", "handoff_id": hid})]
    scenario(run)


def test_a_withdrawn_hand_off_of_a_dashboard_upload_reads_nothing_and_records_nothing(monkeypatch):
    async def run(c, db, actor):
        monkeypatch.setenv("PROVIDER_FEATURES", "document_handoff")
        record = await world(c, db, actor, monkeypatch)
        docid, _, _ = await attach(c)
        hid = await hand_off(c, docid)
        withdrawn = await c.post(f"{HANDOFFS}/{hid}/withdraw")
        assert withdrawn.status_code == 200 and withdrawn.json()["status"] == "withdrawn", withdrawn.text
        as_person(actor, "owner", "horse_owner")
        assert (await c.get("/api/me/document-handoffs")).json()["items"] == []
        gone = await c.get(f"/api/me/document-handoffs/{hid}/documents/{docid}/download")
        assert gone.status_code == 404 and gone.json() == {"detail": "Document not found"}, gone.text
        assert reads(record) == []
    scenario(run)
