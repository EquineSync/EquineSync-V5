"""D-V11 staff filing (founder, 7 Nov 2026), behind CARE_STAFF_CERTIFICATE_FILING_ENABLED: barn staff may file a
client's certificate on the owner's behalf, and the care provider and their details are never hidden from the owner.

Each path that shows the owner a horse document is checked for who issued it and who filed it, in which role and barn:
the list, the history, the download, the export manifest and the notice the owner is sent. The editor's attach path
is checked with the private-file harness, including a vet name the staff member typed for an AI draft.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from test_horse_documents_a9 import PDF, _upload, world  # noqa: E402,F401  (world is a fixture)

from core import horse_documents as hdocs  # noqa: E402

VET = "Dr. Ines Calder, DVM"
STAFF_NAME = "A9 horse_owner"   # _signup names every account by its signup role; the world then makes this one a manager
FILED = {"uploaded_by_role": "facility", "uploaded_by_name": STAFF_NAME, "uploaded_by_barn_name": "A9 Barn"}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(hdocs.STAFF_FILING_ENV, "true")


def _owner_notices(db, owner_id):
    return list(db.notifications.find({"user_id": owner_id, "event_type": hdocs.FILED_FOR_OWNER_EVENT}, {"_id": 0}))


def _shown(row):
    return {k: row.get(k) for k in (*FILED, "issuer", "issuer_entry")}


def test_off_barn_staff_cannot_file_and_see_no_upload_controls(client, world, monkeypatch):
    monkeypatch.delenv(hdocs.STAFF_FILING_ENV, raising=False)
    hid = world["hid"]
    listing = client.get(f"/api/horses/{hid}/documents", headers=world["mgr"]).json()
    assert listing["viewer"] == "facility" and listing["can_upload"] is False and listing["can_correct"] is False
    assert "can_correct_staff_filed_only" not in listing
    r = client.post(f"/api/horses/{hid}/documents/upload-intent", json={**PDF, "kind": "cvi"}, headers=world["mgr"])
    assert r.status_code == 403 and "provider on the owner's behalf" in r.text


def test_staff_file_and_the_owner_sees_who_filed_and_who_issued_on_every_path(client, world, on, monkeypatch):
    db, hid = world["db"], world["hid"]
    monkeypatch.setenv("COMMS_FEATURES", "media_export")
    mgr_listing = client.get(f"/api/horses/{hid}/documents", headers=world["mgr"]).json()
    assert mgr_listing["can_upload"] is True and mgr_listing["can_correct"] is True
    assert mgr_listing["can_correct_staff_filed_only"] is True and mgr_listing["can_archive"] is False

    doc = _upload(client, world["mgr"], hid, title="Coggins 2026", issuer=VET)
    assert doc["owner_user_id"] == world["owner_id"], "the document is the owner's, whoever filed it"
    expected = {**FILED, "issuer": VET, "issuer_entry": "typed"}
    assert _shown(doc) == expected

    # the list
    listing = client.get(f"/api/horses/{hid}/documents", headers=world["owner"]).json()
    assert listing["viewer"] == "owner" and "can_correct_staff_filed_only" not in listing
    assert [_shown(d) for d in listing["items"]] == [expected]
    # the download
    read = client.get(f"/api/horses/{hid}/documents/{doc['id']}/download", headers=world["owner"])
    assert read.status_code == 200 and _shown(read.json()["document"]) == expected
    # the export manifest
    manifest = client.get(f"/api/horses/{hid}/documents/export-manifest", headers=world["owner"])
    assert manifest.status_code == 200, manifest.text
    assert [_shown(e) for e in manifest.json()["included"] if e["id"] == doc["id"]] == [expected]
    # the notice: the owner, never the staff member who filed it
    (notice,) = _owner_notices(db, world["owner_id"])
    assert notice["title"] == "Coggins 2026 filed for Paper" and notice["event_id"] == doc["id"]
    assert notice["summary"] == f"{STAFF_NAME} (barn staff, A9 Barn) filed it for you. Issued by {VET} (as typed)."
    assert db.notifications.count_documents({"event_type": hdocs.FILED_FOR_OWNER_EVENT}) == 1
    # a repeated confirmation tells the owner nothing new
    again = client.post(f"/api/horses/{hid}/documents/{doc['id']}/confirm", json={"byte_size": PDF["byte_size"]}, headers=world["mgr"])
    assert again.status_code == 200 and len(_owner_notices(db, world["owner_id"])) == 1


def test_staff_correct_only_what_staff_filed_and_the_owner_sees_the_filer_in_history(client, world, on):
    db, hid = world["db"], world["hid"]
    owners = _upload(client, world["owner"], hid, title="Owner's Coggins")
    providers = _upload(client, world["prov"], hid, kind="vaccination_certificate", title="Spring vaccinations")
    staffs = _upload(client, world["mgr"], hid, kind="cvi", title="CVI for the show", issuer=VET)
    for prior in (owners, providers):
        r = client.post(f"/api/horses/{hid}/documents/upload-intent", headers=world["mgr"],
                        json={**PDF, "kind": prior["kind"], "supersedes_document_id": prior["id"], "correction_reason": "Clearer scan"})
        assert r.status_code == 403 and "only a document barn staff filed" in r.text, prior["title"]
    fixed = _upload(client, world["mgr"], hid, kind="cvi", supersedes_document_id=staffs["id"], correction_reason="Wrong date", issuer=VET)
    listing = client.get(f"/api/horses/{hid}/documents", headers=world["owner"]).json()
    assert {d["id"]: d["uploaded_by_role"] for d in listing["items"]} == {
        fixed["id"]: "facility", providers["id"]: "provider", owners["id"]: "owner"}
    history = {d["id"]: d for d in listing["history"]}
    assert history[staffs["id"]]["status"] == "superseded"
    assert _shown(history[staffs["id"]]) == {**FILED, "issuer": VET, "issuer_entry": "typed"}
    # each staff filing told the owner once; the owner's and the provider's own uploads did not
    assert sorted(n["event_id"] for n in _owner_notices(db, world["owner_id"])) == sorted([staffs["id"], fixed["id"]])
    # the provider and the owner correct as before, without the staff-only flag
    for who in ("owner", "prov"):
        body = client.get(f"/api/horses/{hid}/documents", headers=world[who]).json()
        assert body["can_correct"] is True and "can_correct_staff_filed_only" not in body, who


def _intent(client, world, **body):
    r = client.post(f"/api/horses/{world['hid']}/documents/upload-intent", json={**PDF, "kind": "coggins_eia", **body}, headers=world["mgr"])
    assert r.status_code == 201, r.text
    return r.json()["document"]


def _confirm(client, world, doc_id):
    return client.post(f"/api/horses/{world['hid']}/documents/{doc_id}/confirm", json={"byte_size": PDF["byte_size"]}, headers=world["mgr"])


def test_a_notice_lost_to_a_failure_part_way_is_sent_by_the_retry_and_never_twice(client, world, on, monkeypatch):
    """Two owners; the notice to the one told last (owners are told in id order) fails once. The confirmation that failed leaves its side effects pending,
    and the retry sends the missing notice without a second copy of the first."""
    from core import in_app_notices
    db = world["db"]
    second = client.get("/api/auth/me", headers=world["other"]).json()["id"]
    db.horses.update_one({"id": world["hid"]}, {"$set": {"secondary_owner_ids": [second]}})
    first, last = sorted([world["owner_id"], second])
    real, failed = in_app_notices.update_one, []

    async def flaky(db_, filter_, update, **kw):
        if filter_.get("_id", "").endswith(":" + last) and not failed:
            failed.append(filter_["_id"])
            raise RuntimeError("notice store unavailable")
        return await real(db_, filter_, update, **kw)
    monkeypatch.setattr(in_app_notices, "update_one", flaky)
    doc = _intent(client, world, issuer=VET)
    with pytest.raises(RuntimeError):
        _confirm(client, world, doc["id"])
    assert failed and db.horse_documents.find_one({"id": doc["id"]})["side_effects_pending"] is True
    assert [n["user_id"] for n in db.notifications.find({"event_type": hdocs.FILED_FOR_OWNER_EVENT})] == [first]
    for _ in range(2):   # the retry finishes it; a later one finds nothing left to do
        assert _confirm(client, world, doc["id"]).status_code == 200
    told = sorted(n["user_id"] for n in db.notifications.find({"event_type": hdocs.FILED_FOR_OWNER_EVENT}))
    assert told == [first, last]
    assert "side_effects_pending" not in db.horse_documents.find_one({"id": doc["id"]})


def test_a_pending_side_effect_reruns_without_a_second_notice(client, world, on):
    db = world["db"]
    doc = _upload(client, world["mgr"], world["hid"], issuer=VET)
    db.horse_documents.update_one({"id": doc["id"]}, {"$set": {"side_effects_pending": True}})
    assert _confirm(client, world, doc["id"]).status_code == 200
    assert len(_owner_notices(db, world["owner_id"])) == 1


def test_staff_cannot_correct_another_barns_filing_after_the_horse_moved(client, world, on):
    db, hid = world["db"], world["hid"]
    earlier = _upload(client, world["mgr"], hid, kind="cvi", issuer=VET)
    db.horse_documents.update_one({"id": earlier["id"]}, {"$set": {"barn_id": "barn_before_the_move"}})
    r = client.post(f"/api/horses/{hid}/documents/upload-intent", headers=world["mgr"],
                    json={**PDF, "kind": "cvi", "supersedes_document_id": earlier["id"], "correction_reason": "Clearer scan"})
    assert r.status_code == 403 and "only a document barn staff filed" in r.text
    ours = _upload(client, world["mgr"], hid, kind="cvi", issuer=VET)
    listed = {d["id"]: d for d in client.get(f"/api/horses/{hid}/documents", headers=world["mgr"]).json()["items"]}
    assert (listed[earlier["id"]]["staff_may_correct"], listed[ours["id"]]["staff_may_correct"]) == (False, True)
    owner_view = client.get(f"/api/horses/{hid}/documents", headers=world["owner"]).json()["items"]
    assert all("staff_may_correct" not in d for d in owner_view)


def test_a_staff_upload_started_while_on_does_not_confirm_once_filing_is_off(client, world, on, monkeypatch):
    doc = _intent(client, world)
    monkeypatch.delenv(hdocs.STAFF_FILING_ENV)
    assert _confirm(client, world, doc["id"]).status_code == 403
    assert world["db"].horse_documents.find_one({"id": doc["id"]})["status"] == hdocs.STATUS_PENDING
    assert _owner_notices(world["db"], world["owner_id"]) == []


def test_an_upload_already_made_still_finishes_after_filing_is_turned_off(client, world, on, monkeypatch):
    """The switch gates a staff upload becoming a document, never the follow-up an earlier confirmation left undone."""
    db = world["db"]
    doc = _upload(client, world["mgr"], world["hid"], issuer=VET)
    db.notifications.delete_many({"event_type": hdocs.FILED_FOR_OWNER_EVENT})
    db.horse_documents.update_one({"id": doc["id"]}, {"$set": {"side_effects_pending": True}})
    monkeypatch.delenv(hdocs.STAFF_FILING_ENV)
    assert _confirm(client, world, doc["id"]).status_code == 200
    assert len(_owner_notices(db, world["owner_id"])) == 1
    assert "side_effects_pending" not in db.horse_documents.find_one({"id": doc["id"]})


def test_a_staff_filing_with_no_issuer_says_so(client, world, on):
    _upload(client, world["mgr"], world["hid"], kind="vaccination_certificate")
    (notice,) = _owner_notices(world["db"], world["owner_id"])
    assert notice["title"] == "Vaccination certificate filed for Paper"
    assert notice["summary"] == f"{STAFF_NAME} (barn staff, A9 Barn) filed it for you. No issuer was entered."


def test_staff_the_owner_removed_cannot_file_even_with_filing_on(client, world, on):
    """FD-27: the fence in resolve_horse_for_reader runs before the filing rule, so a removed staff member sees no horse."""
    db, hid = world["db"], world["hid"]
    mgr_id = client.get("/api/auth/me", headers=world["mgr"]).json()["id"]
    db.horses.update_one({"id": hid}, {"$set": {hdocs.REMOVED_FIELD: [mgr_id]}})
    assert client.get(f"/api/horses/{hid}/documents", headers=world["mgr"]).status_code == 404
    r = client.post(f"/api/horses/{hid}/documents/upload-intent", json={**PDF, "kind": "cvi"}, headers=world["mgr"])
    assert r.status_code == 404 and db.horse_documents.count_documents({"horse_id": hid}) == 0


def test_an_owner_whose_home_is_another_barn_is_told_which_barn_filed_it(client, world, on):
    db, hid = world["db"], world["hid"]
    db.users.update_one({"id": world["owner_id"]}, {"$set": {"barn_id": "barn_elsewhere"}})
    _upload(client, world["mgr"], hid, title="Coggins 2026", issuer=VET)
    (notice,) = _owner_notices(db, world["owner_id"])
    assert notice["title"] == "A9 Barn: Coggins 2026 filed for Paper" and notice["barn_id"] == world["bid"]
    assert notice["summary"] == f"{STAFF_NAME} (barn staff, A9 Barn) filed it for you. Issued by {VET} (as typed)."


def test_only_staff_who_read_and_write_health_records_may_file(monkeypatch):
    staff = {"id": "s", "role": "barn_manager"}
    no_health = {"id": "n", "role": "horse_owner"}   # a facility viewer only through review, holding neither capability
    monkeypatch.delenv(hdocs.STAFF_FILING_ENV, raising=False)
    assert not hdocs.may_upload(staff, hdocs.VIEWER_FACILITY)
    assert hdocs.may_upload(no_health, hdocs.VIEWER_OWNER) and hdocs.may_upload(no_health, hdocs.VIEWER_PROVIDER)
    monkeypatch.setenv(hdocs.STAFF_FILING_ENV, "true")
    assert hdocs.may_upload(staff, hdocs.VIEWER_FACILITY)
    assert not hdocs.may_upload(no_health, hdocs.VIEWER_FACILITY)
    assert not hdocs.may_upload(staff, hdocs.VIEWER_MINOR_OWNER)
    with pytest.raises(hdocs.HTTPException) as refused:
        hdocs.require_uploader(hdocs.VIEWER_FACILITY, no_health)
    assert refused.value.status_code == 403 and "barn health staff" in refused.value.detail


def test_staff_attach_through_the_editor_tells_the_owner_and_spends_their_typed_vet_name(monkeypatch):
    """The editor's attach path (private file, receipt), as barn staff: the owner's notice names the filer, the barn and
    the vet the staff member typed for their own AI draft, and that draft's name is spent on the document."""
    from unittest.mock import AsyncMock
    from routes import horse_documents as routes
    from test_private_attachments_custody import scenario, setup_file

    async def run(c, db, actor):
        actor["full_name"] = "Sam Staff"
        await db.barns.insert_one({"id": "barn", "name": "Willow Barn"})
        await db.horses.insert_one({"id": "horse", "barn_id": "barn", "owner_id": "owner-1", "name": "Valencia"})
        await db.users.insert_one(dict(actor))
        c._transport.app.include_router(routes.build_router(db=db, get_current_user=lambda: actor), prefix="/api")
        monkeypatch.setattr(routes.audit, "record", AsyncMock())
        monkeypatch.setenv(hdocs.STAFF_FILING_ENV, "true")   # staff open the upload box only while filing is on
        opened, attachment, _, _, _ = await setup_file(c, "document_editor_upload", "horse", source="everyday-editor:v1")
        await db.ai_draft_jobs.insert_one({"id": "staff-job", "user_id": actor["id"], "barn_id": "barn", "source_id": "scan",
                                           "source_type": "care_evidence",
                                           "certificate_answer": {"veterinarian_name": VET, "typed_at": "2026-11-07T00:00:00+00:00"}})
        body = {"request_id": "staff-attach", "base_version": "new", "context": {"subject_id": "horse", "source_version": "everyday-editor:v1"},
                "data": {"kind": "coggins_eia", "private_draft_id": opened["draft_id"], "private_attachment_id": attachment,
                         "issuer": VET, "certificate_job_id": "staff-job"}}
        monkeypatch.delenv(hdocs.STAFF_FILING_ENV, raising=False)
        refused = await c.post("/api/editor-commands/document_editor_upload/attach", json={**body, "request_id": "while-off"})
        assert refused.status_code == 403, refused.text
        monkeypatch.setenv(hdocs.STAFF_FILING_ENV, "true")
        result = await c.post("/api/editor-commands/document_editor_upload/attach", json=body)
        assert result.status_code == 200 and result.json()["state"] == "completed", result.text
        docid = result.json()["result"]["id"]
        filed = await db.horse_documents.find_one({"id": docid})
        assert (filed["uploaded_by_role"], filed["uploaded_by_name"], filed["uploaded_by_barn_name"], filed["owner_user_id"]) == (
            "facility", "Sam Staff", "Willow Barn", "owner-1")
        notices = await db.notifications.find({"event_type": hdocs.FILED_FOR_OWNER_EVENT}).to_list(10)
        assert [(n["user_id"], n["summary"], n["barn_id"]) for n in notices] == [
            ("owner-1", f"Sam Staff (barn staff, Willow Barn) filed it for you. Issued by {VET} (as typed).", "barn")]
        assert (await db.ai_draft_jobs.find_one({"id": "staff-job"}))["certificate_filed"] == {"document_id": docid, "veterinarian_name": VET}
        replay = await c.post("/api/editor-commands/document_editor_upload/attach", json=body)
        assert replay.json()["state"] == "completed"
        assert await db.notifications.count_documents({"event_type": hdocs.FILED_FOR_OWNER_EVENT}) == 1
        # The editor's correction keeps the same barn rule: not a filing another barn's staff made before the horse moved.
        await db.horse_documents.update_one({"id": docid}, {"$set": {"barn_id": "barn-before-the-move"}})
        opened, again, _, _, _ = await setup_file(c, "document_editor_upload", "horse", source="everyday-editor:v1")
        correction = {**body, "request_id": "staff-correction", "data": {**body["data"], "private_draft_id": opened["draft_id"],
                      "private_attachment_id": again, "certificate_job_id": "", "supersedes_document_id": docid, "correction_reason": "Clearer scan"}}
        refused = await c.post("/api/editor-commands/document_editor_upload/attach", json=correction)
        assert refused.status_code == 403 and "only a document barn staff filed" in refused.text, refused.text
        assert (await db.horse_documents.find_one({"id": docid}))["status"] == "uploaded"
    scenario(run)
