"""FF-31-R002 PR B: a message attachment opens only once a scan has found it clean (``attachment_scan_gate``, dormant).

With ``COMMS_FEATURES=attachment_scan_gate`` every file a message can carry starts ``pending`` when it is confirmed (or
prepared from a private draft). Only ``core.attachment_scan.record_result`` moves it on: to ``clean``, ``infected`` or
``unavailable`` (the scanner couldn't answer, so it may be tried again); ``clean`` and ``infected`` are final. Then:

- a send refuses any file that isn't clean (a new message, a participant reply, a correction request's evidence);
- a download needs clean, and so does every list of a message's files (the message list, the conversation read, the
  owner-message read);
- with no scanner, nothing records a result, so every file stays pending and nothing opens.

A file confirmed while the switch was off has no scan state, and counts as not clean once it is on. With the switch
off nothing here changes. Real Mongo, the app's own routes, synthetic people and files; nothing is scanned or sent.
"""
from __future__ import annotations

import asyncio
import os

import motor.motor_asyncio
import pytest

from core import attachment_scan
from test_message_attachment_confirm_bind import BARN, _confirm, _headers, _intent, _seed, _send

ADMIN = ("ma_admin", "admin")
GROOM = ("ma_groom", "groom")
NOT_CLEAN = ["pending", "infected", "unavailable", "unscanned"]


@pytest.fixture
def gate_on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", attachment_scan.GATE)


@pytest.fixture
def gate_off(monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)


def _record(db, attachment_id, state):
    """What a scanner would do: record its result through the one writer."""
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await attachment_scan.record_result(client[db.name], attachment_id, state=state, scanner="test-stub")
        finally:
            client.close()
    return asyncio.run(run())


def _set_state(db, attachment_id, state):
    """Put a file straight into a state (``unscanned``: no state at all, as a file confirmed before the switch)."""
    if state == "unscanned":
        db.message_attachments.update_one({"id": attachment_id}, {"$unset": {"scan_state": ""}})
    else:
        db.message_attachments.update_one({"id": attachment_id}, {"$set": {"scan_state": state}})


def _uploaded(client, actor=ADMIN):
    attachment_id = _intent(client, _headers(*actor))
    assert _confirm(client, _headers(*actor), attachment_id).status_code == 200
    return attachment_id


def _listed(client, actor, message_id):
    listed = client.get("/api/messages", headers=_headers(*actor))
    assert listed.status_code == 200, listed.text
    return next(m for m in listed.json() if m["id"] == message_id)["attachments"]


def _download(client, actor, message_id, attachment_id):
    return client.get(f"/api/messages/{message_id}/attachments/{attachment_id}/download", headers=_headers(*actor))


# ---------------- The switch ----------------

def test_with_the_gate_off_nothing_changes(client, isolated_app_database, gate_off):
    db = isolated_app_database
    _seed(db)
    att = _uploaded(client)
    assert "scan_state" not in db.message_attachments.find_one({"id": att})       # no state is written
    _set_state(db, att, "infected")                                               # and a recorded one is ignored
    sent = _send(client, _headers(*ADMIN), [att])
    assert sent.status_code == 200, sent.text
    message_id = sent.json()["id"]
    assert [a["id"] for a in _listed(client, GROOM, message_id)] == [att]
    assert _download(client, GROOM, message_id, att).status_code == 200


# ---------------- A new file waits for its scan ----------------

def test_a_confirmed_file_starts_pending(client, isolated_app_database, gate_on):
    db = isolated_app_database
    _seed(db)
    att = _uploaded(client)
    row = db.message_attachments.find_one({"id": att})
    assert row["scan_state"] == "pending" and row["scan_state_at"] == row["uploaded_at"]
    assert _confirm(client, _headers(*ADMIN), att).status_code == 200               # a replay doesn't reset it
    _set_state(db, att, "clean")
    assert _confirm(client, _headers(*ADMIN), att).status_code == 200
    assert db.message_attachments.find_one({"id": att})["scan_state"] == "clean"


@pytest.mark.parametrize("state", NOT_CLEAN)
def test_a_send_refuses_a_file_that_is_not_clean(client, isolated_app_database, gate_on, state):
    db = isolated_app_database
    _seed(db)
    clean, other = _uploaded(client), _uploaded(client)
    assert _record(db, clean, "clean")
    _set_state(db, other, state)
    refused = _send(client, _headers(*ADMIN), [clean, other])
    assert refused.status_code == 422, refused.text
    # True for every state, an infected file included: no "yet", since infected is final.
    assert refused.json()["detail"] == "A file hasn't passed its safety check, so it can't be sent."
    assert db.messages.count_documents({}) == 0
    assert [r.get("message_id") for r in db.message_attachments.find({})] == [None, None]   # nothing bound


def test_a_clean_file_is_sent_listed_and_opened(client, isolated_app_database, gate_on):
    db = isolated_app_database
    _seed(db)
    att = _uploaded(client)
    assert _record(db, att, "clean")
    sent = _send(client, _headers(*ADMIN), [att])
    assert sent.status_code == 200, sent.text
    message_id = sent.json()["id"]
    assert [a["id"] for a in _listed(client, GROOM, message_id)] == [att]
    opened = _download(client, GROOM, message_id, att)
    assert opened.status_code == 200, opened.text
    assert opened.json()["filename"] == "schedule.pdf"


@pytest.mark.parametrize("state", NOT_CLEAN)
def test_a_sent_file_that_is_not_clean_is_not_listed_and_does_not_open(
        client, isolated_app_database, monkeypatch, state):
    """Sent before the switch went on (so never scanned), or found otherwise since."""
    db = isolated_app_database
    _seed(db)
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    kept, other = _uploaded(client), _uploaded(client)
    sent = _send(client, _headers(*ADMIN), [kept, other])
    assert sent.status_code == 200, sent.text
    message_id = sent.json()["id"]
    monkeypatch.setenv("COMMS_FEATURES", attachment_scan.GATE)
    _set_state(db, kept, "clean")
    _set_state(db, other, state)
    for actor in (GROOM, ADMIN):                                                  # the recipient and the sender
        assert [a["id"] for a in _listed(client, actor, message_id)] == [kept]
        assert _download(client, actor, message_id, kept).status_code == 200
        refused = _download(client, actor, message_id, other)
        assert refused.status_code == 404 and "schedule.pdf" not in refused.text


def test_with_no_scanner_every_file_stays_pending_and_nothing_opens(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    earlier = _uploaded(client)
    sent = _send(client, _headers(*ADMIN), [earlier])
    assert sent.status_code == 200, sent.text
    message_id = sent.json()["id"]
    monkeypatch.setenv("COMMS_FEATURES", attachment_scan.GATE)
    new = [_uploaded(client) for _ in range(3)]
    assert {r["scan_state"] for r in db.message_attachments.find({"id": {"$in": new}})} == {"pending"}
    assert _send(client, _headers(*ADMIN), new[:1]).status_code == 422
    assert _listed(client, GROOM, message_id) == []
    assert _download(client, GROOM, message_id, earlier).status_code == 404


# ---------------- Recording a result ----------------

def test_a_scan_result_only_moves_a_file_forward(client, isolated_app_database, gate_on):
    db = isolated_app_database
    _seed(db)
    att = _uploaded(client)
    assert _record(db, att, "unavailable")                     # the scanner couldn't answer: try again later
    assert _record(db, att, "clean")
    assert not _record(db, att, "infected")                    # clean is final
    row = db.message_attachments.find_one({"id": att})
    assert row["scan_state"] == "clean" and row["scan_result"]["scanner"] == "test-stub"

    bad = _uploaded(client)
    assert _record(db, bad, "infected")
    assert not _record(db, bad, "clean")                       # infected is final too
    assert db.message_attachments.find_one({"id": bad})["scan_state"] == "infected"

    earlier = _uploaded(client)
    _set_state(db, earlier, "unscanned")                       # a file from before the switch can be scanned
    assert _record(db, earlier, "clean")

    unfinished = _intent(client, _headers(*ADMIN))             # nothing to scan before the upload is confirmed
    assert not _record(db, unfinished, "clean")
    assert not _record(db, "no-such-file", "clean")
    waiting = _uploaded(client)                                # a pending file a filter would match
    assert not _record(db, {"$ne": None}, "clean")             # an id, never a filter that matches every file
    assert db.message_attachments.find_one({"id": waiting})["scan_state"] == "pending"
    with pytest.raises(ValueError):
        _record(db, att, "pending")                            # a scan answers; it doesn't reset


# ---------------- Replies, correction evidence and the conversation reads ----------------

def test_a_participant_reply_holds_a_private_file_until_it_is_clean(client, isolated_app_database, gate_on):
    from test_participant_inbox_reads import headers as inbox_headers, seed as inbox_seed
    from test_participant_replies import counts, open_draft, payload, private_file, url
    db = inbox_seed(isolated_app_database)
    body = payload(client)
    opened = open_draft(client, body)
    identity, content = private_file(client, opened)
    assert db.message_attachments.find_one({"id": identity})["scan_state"] == "pending"
    body["attachment_ids"] = [identity]
    before = counts(db)
    held = client.post(url() + "/replies", headers=inbox_headers(), json=body)
    assert held.status_code == 422, held.text
    assert held.json()["detail"] == attachment_scan.NOT_CLEAN                 # the sender is told why
    assert held.headers["cache-control"] == "no-store, private"               # and the refusal stays private
    assert counts(db) == before and db.message_attachments.find_one({"id": identity})["message_id"] is None
    assert _record(db, identity, "clean")
    sent = client.post(url() + "/replies", headers=inbox_headers(), json=body)
    assert sent.status_code == 201, sent.text
    message_id = sent.json()["result"]["id"]
    opened_file = client.get(f"/api/messages/{message_id}/attachments/{identity}/download",
                             headers=inbox_headers("trainer", "trainer"))
    assert opened_file.status_code == 200 and opened_file.content == content


def test_a_correction_request_takes_and_opens_only_clean_evidence(client, isolated_app_database, gate_on, monkeypatch):
    from core import hlc_features
    from test_clinical_correction_requests import _ask, _asked, _for_horse, _injury, _mine, _typed, _upload
    from test_clinical_corrections import _as, _seed as hlc_seed
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    db = isolated_app_database
    hlc_seed(db)
    rid = _injury(client)
    att = _upload(client)
    refused = _ask(client, **_typed(rid, attachment_ids=[att]))
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == attachment_scan.NOT_CLEAN              # the owner is told why
    assert db.message_attachments.find_one({"id": att}).get("correction_request_id") is None
    assert _record(db, att, "clean")
    request_id = _asked(client, rid, attachment_ids=[att])
    from core.clinical_correction_requests import evidence_path
    import storage
    from test_clinical_correction_requests import _Holding
    monkeypatch.setattr(storage, "_provider", _Holding())           # a store that holds the file's bytes
    evidence = evidence_path(request_id, att)
    assert client.get(evidence, headers=_as("owner_o")).status_code == 200
    _set_state(db, att, "infected")
    assert client.get(evidence, headers=_as("owner_o")).status_code == 404
    assert _mine(client)[request_id]["attachments"] == []                      # the requester's own list
    decider = _for_horse(client, "manager")                                    # and a decider's
    assert decider.status_code == 200, decider.text
    assert {r["id"]: r for r in decider.json()["requests"]}[request_id]["attachments"] == []


def test_the_conversation_read_lists_only_clean_files(client, isolated_app_database, gate_on):
    from test_participant_inbox_reads import BARN as INBOX_BARN, headers as inbox_headers, seed as inbox_seed
    db = inbox_seed(isolated_app_database)
    db.messages.update_one({"id": "incoming-owner"},
                           {"$set": {"attachments": [{"id": "clean-file"}, {"id": "held-file"}]}})
    db.message_attachments.insert_many([
        {"id": name, "message_id": "incoming-owner", "barn_id": INBOX_BARN, "status": "uploaded",
         "filename": name + ".pdf", "mime_type": "application/pdf", "byte_size": 21, "scan_state": state}
        for name, state in (("clean-file", "clean"), ("held-file", "pending"))])
    read = client.get("/api/messages/conversations/incoming-owner", headers=inbox_headers())
    assert read.status_code == 200, read.text
    assert [a["id"] for a in read.json()["messages"][0]["attachments"]] == ["clean-file"]


def test_the_owner_message_read_lists_only_clean_files(client, isolated_app_database, gate_on):
    from test_ordinary_owner_messages import canonical_root, setup, staff_read
    from test_participant_inbox_reads import BARN as INBOX_BARN
    db = setup(isolated_app_database)
    root = canonical_root(client)
    db.messages.update_one({"id": root}, {"$set": {"attachments": [{"id": "clean-file"}, {"id": "held-file"}]}})
    db.message_attachments.insert_many([
        {"id": name, "message_id": root, "barn_id": INBOX_BARN, "status": "uploaded", "filename": name + ".txt",
         "mime_type": "text/plain", "byte_size": 9, "scan_state": state}
        for name, state in (("clean-file", "clean"), ("held-file", "unavailable"))])
    read = staff_read(client, root)
    assert read.status_code == 200, read.text
    assert [a["id"] for a in read.json()["messages"][0]["attachments"]] == ["clean-file"]


# ---------------- Every other read of a message's files ----------------

def _sent_before_the_gate(client, db, monkeypatch, **extra):
    """A message with two files, sent with the switch off; then the switch goes on and only one is found clean."""
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    kept, held = _uploaded(client), _uploaded(client)
    sent = client.post("/api/messages", headers=_headers(*ADMIN),
                       json={"subject": "Farrier Friday", "body": "Bring Comet in", "attachment_ids": [kept, held],
                             **extra})
    assert sent.status_code == 200, sent.text
    monkeypatch.setenv("COMMS_FEATURES", attachment_scan.GATE)
    _set_state(db, kept, "clean")
    return sent.json()["id"], kept


def _motor(db, call):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await call(client[db.name])
        finally:
            client.close()
    return asyncio.run(run())


def test_the_staff_conversation_lists_only_clean_files(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    message_id, kept = _sent_before_the_gate(client, db, monkeypatch)
    read = client.get(f"/api/messages/{message_id}/conversation", headers=_headers(*ADMIN))
    assert read.status_code == 200, read.text
    assert [a["id"] for a in read.json()["messages"][0]["attachments"]] == [kept]


def test_an_acknowledged_message_lists_only_clean_files(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    message_id, kept = _sent_before_the_gate(client, db, monkeypatch)
    for _ in range(2):                                             # the first read and an acknowledgement again
        read = client.post(f"/api/messages/{message_id}/read", headers=_headers(*GROOM))
        assert read.status_code == 200, read.text
        assert [a["id"] for a in read.json()["attachments"]] == [kept]


def test_a_replayed_send_lists_only_clean_files(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    message_id, kept = _sent_before_the_gate(client, db, monkeypatch, request_id="scan-gate-replay-01")
    held = next(r["id"] for r in db.message_attachments.find({"message_id": message_id}) if r["id"] != kept)
    again = client.post("/api/messages", headers=_headers(*ADMIN),
                        json={"subject": "Farrier Friday", "body": "Bring Comet in", "attachment_ids": [kept, held],
                              "request_id": "scan-gate-replay-01"})
    assert again.status_code == 200, again.text
    assert again.json()["id"] == message_id and [a["id"] for a in again.json()["attachments"]] == [kept]


def test_the_provider_message_list_lists_only_clean_files(client, isolated_app_database, monkeypatch):
    from core import provider_messaging
    db = isolated_app_database
    _seed(db)
    message_id, kept = _sent_before_the_gate(client, db, monkeypatch)
    rows = _motor(db, lambda mdb: provider_messaging.list_provider_messages(mdb, {"id": "ma_admin"}))
    assert [a["id"] for a in next(r for r in rows if r["id"] == message_id)["attachments"]] == [kept]


def test_the_care_request_conversation_lists_only_clean_files(client, isolated_app_database, gate_on, monkeypatch):
    from core import care_owner_requests
    db = isolated_app_database
    _seed(db)

    async def visible(db, user, barn_id, horse_id, rid):
        return {"id": rid}, None, None, None
    monkeypatch.setattr(care_owner_requests, "_visible", visible)
    db.messages.insert_one({"id": "care-thread-1", "barn_id": BARN, "care_owner_request_id": "care-req-1",
                            "from_user_id": "ma_admin", "subject": "Hay", "body": "Order placed",
                            "created_at": "2026-12-06T00:00:00+00:00",
                            "attachments": [{"id": "clean-file"}, {"id": "held-file"}]})
    db.message_attachments.insert_many([
        {"id": name, "message_id": "care-thread-1", "barn_id": BARN, "status": "uploaded", "scan_state": state}
        for name, state in (("clean-file", "clean"), ("held-file", "infected"))])
    user = {"id": "ma_admin", "role": "admin", "barn_id": BARN}
    rows = _motor(db, lambda mdb: care_owner_requests.messages_for(
        mdb, user=user, barn_id=BARN, horse_id="h1", rid="care-req-1"))
    assert [a["id"] for a in rows[0]["attachments"]] == ["clean-file"]


def test_a_corrected_message_lists_only_clean_files(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    monkeypatch.setenv("COMMS_FEATURES", attachment_scan.GATE + ",message_corrections")
    db.messages.insert_one({"id": "to-correct", "barn_id": BARN, "from_user_id": "ma_admin", "to_user_id": "ma_groom",
                            "subject": "Farrier", "body": "Friday at ten", "visibility": "staff_only",
                            "created_at": "2026-12-06T00:00:00+00:00", "read": False, "read_by": [],
                            "attachments": [{"id": "clean-file"}, {"id": "held-file"}]})
    db.message_attachments.insert_many([
        {"id": name, "message_id": "to-correct", "barn_id": BARN, "status": "uploaded", "scan_state": state}
        for name, state in (("clean-file", "clean"), ("held-file", "unavailable"))])
    body = {"body": "Friday at eleven", "expected_version": 1, "request_id": "cor-scan-0001"}
    for _ in range(2):                                             # the correction and its replay
        fixed = client.post("/api/messages/to-correct/corrections", headers=_headers(*ADMIN), json=body)
        assert fixed.status_code == 200, fixed.text
        assert [a["id"] for a in fixed.json()["attachments"]] == ["clean-file"]


def test_a_reply_draft_holding_a_pending_file_still_saves_and_reopens(client, isolated_app_database, gate_on):
    """Only the send waits for the scan: the person's own draft, and the file in it, stay theirs to keep working on."""
    import json as _json
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from core import input_recovery as recovery
    from test_participant_inbox_reads import headers as inbox_headers, seed as inbox_seed
    from test_participant_replies import cipher, open_draft, payload, private_file
    db = inbox_seed(isolated_app_database)
    body = payload(client)
    opened = open_draft(client, body)
    identity, _ = private_file(client, opened)
    assert db.message_attachments.find_one({"id": identity})["scan_state"] == "pending"
    current = client.get("/api/recovery-drafts/" + opened["draft_id"], headers=inbox_headers())
    assert current.status_code == 200, current.text
    opened = {**opened, "revision": current.json()["revision"]}
    form = {"form": {"body": "Reply with the farrier's note", "attachment_ids": [identity]}, "pendingCreate": None}
    saved = client.put("/api/recovery-drafts/" + opened["draft_id"], headers=inbox_headers(), json=cipher(opened, form))
    assert saved.status_code == 200, saved.text
    restored = client.get("/api/recovery-drafts/" + opened["draft_id"], headers=inbox_headers())
    assert restored.status_code == 200, restored.text
    snap = restored.json()["snapshot"]
    plain = AESGCM(recovery.unb64(restored.json()["key_b64"])).decrypt(
        recovery.unb64(snap["nonce_b64"]), recovery.unb64(snap["ciphertext_b64"]),
        recovery.canonical({**restored.json()["binding"], "revision": restored.json()["revision"]}))
    assert _json.loads(plain)["form"]["attachment_ids"] == [identity]


def test_the_send_claim_itself_takes_only_clean_files(client, isolated_app_database, gate_on, monkeypatch):
    """A file found not clean after compose checked it: the claim, inside the send's transaction, still refuses it."""
    from core.provider_messaging import ATTACHMENT_NOT_CLAIMABLE
    db = isolated_app_database
    _seed(db)
    att = _uploaded(client)
    monkeypatch.setattr(attachment_scan, "is_clean", lambda row: True)      # compose's own check lets it through
    refused = _send(client, _headers(*ADMIN), [att])
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == ATTACHMENT_NOT_CLAIMABLE
    assert db.messages.count_documents({}) == 0 and db.message_attachments.find_one({"id": att})["message_id"] is None


def test_a_correction_that_lost_a_race_to_its_own_retry_lists_only_clean_files(client, isolated_app_database,
                                                                               monkeypatch):
    from core import message_corrections
    db = isolated_app_database
    _seed(db)
    monkeypatch.setenv("COMMS_FEATURES", attachment_scan.GATE + ",message_corrections")
    db.messages.insert_one({"id": "to-correct", "barn_id": BARN, "from_user_id": "ma_admin", "to_user_id": "ma_groom",
                            "subject": "Farrier", "body": "Friday at ten", "visibility": "staff_only",
                            "created_at": "2026-12-06T00:00:00+00:00", "read": False, "read_by": [],
                            "attachments": [{"id": "clean-file"}, {"id": "held-file"}]})
    db.message_attachments.insert_many([
        {"id": name, "message_id": "to-correct", "barn_id": BARN, "status": "uploaded", "scan_state": state}
        for name, state in (("clean-file", "clean"), ("held-file", "pending"))])
    original = message_corrections._recheck_recipients

    async def the_retry_lands_first(*args, **kwargs):
        await original(*args, **kwargs)
        db.messages.update_one({"id": "to-correct"}, {
            "$set": {"body": "Friday at eleven", "correction_version": 2, "correction_versions": [
                {"version": 1, "body": "Friday at ten", "at": "2026-12-06T00:00:00+00:00", "reason": None},
                {"version": 2, "body": "Friday at eleven", "at": "2026-12-06T00:01:00+00:00", "reason": None}]},
            "$push": {"correction_requests": {"request_id": "cor-scan-0002", "version": 2}}})
    monkeypatch.setattr(message_corrections, "_recheck_recipients", the_retry_lands_first)
    fixed = client.post("/api/messages/to-correct/corrections", headers=_headers(*ADMIN),
                        json={"body": "Friday at eleven", "expected_version": 1, "request_id": "cor-scan-0002"})
    assert fixed.status_code == 200, fixed.text
    assert [a["id"] for a in fixed.json()["attachments"]] == ["clean-file"]


def test_a_scanner_can_record_results_before_the_switch_goes_on(client, isolated_app_database, gate_off):
    db = isolated_app_database
    _seed(db)
    att = _uploaded(client)
    assert "scan_state" not in db.message_attachments.find_one({"id": att})
    assert _record(db, att, "clean")
    assert db.message_attachments.find_one({"id": att})["scan_state"] == "clean"


def test_a_malformed_file_entry_in_a_message_does_not_break_the_list(client, isolated_app_database, gate_on):
    db = isolated_app_database
    _seed(db)
    db.messages.insert_one({"id": "odd-message", "barn_id": BARN, "from_user_id": "ma_admin", "subject": "Hay",
                            "body": "Order placed", "visibility": "staff_only",
                            "created_at": "2026-12-06T00:00:00+00:00", "read": False, "read_by": [],
                            "attachments": [{"id": 7}, "loose", {"id": "clean-file"}]})
    db.message_attachments.insert_one({"id": "clean-file", "message_id": "odd-message", "barn_id": BARN,
                                       "status": "uploaded", "scan_state": "clean"})
    assert [a["id"] for a in _listed(client, GROOM, "odd-message")] == ["clean-file"]


def test_a_reply_draft_naming_a_file_sent_before_the_switch_still_reopens(
        client, isolated_app_database, monkeypatch):
    """The draft check asks whether the file belongs to the conversation, not whether it may be shown: no bytes are
    released, and the author's own sent file stays theirs to name."""
    from test_participant_inbox_reads import headers as inbox_headers, seed as inbox_seed
    from test_participant_replies import cipher, open_draft, payload, private_file, url
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    inbox_seed(isolated_app_database)
    body = payload(client)
    opened = open_draft(client, body)
    identity, _ = private_file(client, opened)
    current = client.get("/api/recovery-drafts/" + opened["draft_id"], headers=inbox_headers())
    opened = {**opened, "revision": current.json()["revision"]}
    form = {"form": {"body": "Reply with the farrier's note", "attachment_ids": [identity]}, "pendingCreate": None}
    saved = client.put("/api/recovery-drafts/" + opened["draft_id"], headers=inbox_headers(), json=cipher(opened, form))
    assert saved.status_code == 200, saved.text
    body["attachment_ids"] = [identity]
    sent = client.post(url() + "/replies", headers=inbox_headers(), json=body)
    assert sent.status_code == 201, sent.text
    monkeypatch.setenv("COMMS_FEATURES", attachment_scan.GATE)
    reopened = client.get("/api/recovery-drafts/" + opened["draft_id"], headers=inbox_headers())
    assert reopened.status_code == 200, reopened.text


def test_a_participant_download_is_checked_by_the_reply_authority_too(client, isolated_app_database, monkeypatch):
    """The download's own clause isn't the only check on a reply's file: the reply authority it calls lists only
    clean files as well. Only a person's own draft check asks for the unfiltered list."""
    from fastapi import HTTPException
    from core.participant_replies import authorize_asset_read
    from test_participant_inbox_reads import headers as inbox_headers, seed as inbox_seed
    from test_participant_replies import open_draft, payload, private_file, url
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    db = inbox_seed(isolated_app_database)
    body = payload(client)
    identity, _ = private_file(client, open_draft(client, body))
    body["attachment_ids"] = [identity]
    sent = client.post(url() + "/replies", headers=inbox_headers(), json=body)
    assert sent.status_code == 201, sent.text
    monkeypatch.setenv("COMMS_FEATURES", attachment_scan.GATE)
    user = db.users.find_one({"id": "owner"}, {"_id": 0})
    message = db.messages.find_one({"id": sent.json()["result"]["id"]}, {"_id": 0})

    def authorize():
        attachment = db.message_attachments.find_one({"id": identity}, {"_id": 0})
        return _motor(db, lambda motor_db: authorize_asset_read(motor_db, user, message, attachment))

    with pytest.raises(HTTPException) as denied:
        authorize()                                       # sent before the switch: no scan state, so not clean
    assert denied.value.status_code == 404
    _set_state(db, identity, "clean")
    assert authorize() is None


def test_a_file_another_request_holds_is_refused_as_already_used(client, isolated_app_database, monkeypatch):
    """The "still being checked" refusal is only for a file the owner could otherwise use."""
    from core import hlc_features
    from core.clinical_correction_requests import FILES_NOT_USABLE
    from test_clinical_correction_requests import _ask, _asked, _typed, _upload
    from test_clinical_corrections import _injury, _seed as hlc_seed
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    db = isolated_app_database
    hlc_seed(db)
    att = _upload(client)
    _asked(client, _injury(client), attachment_ids=[att])          # taken with the switch off: no scan state
    monkeypatch.setenv("COMMS_FEATURES", attachment_scan.GATE)
    again = _ask(client, **_typed(_injury(client), attachment_ids=[att]))
    assert again.status_code == 422, again.text
    assert again.json()["detail"] == FILES_NOT_USABLE


def test_a_message_refuses_a_file_a_correction_request_holds_as_already_used(client, isolated_app_database, gate_on):
    """The composer's "not clean" refusal is only for a file the send could otherwise take. A file held as a correction
    request's evidence (the field that request's claim writes) gets the existing refusal, whatever its scan says."""
    from core.provider_messaging import ATTACHMENT_NOT_CLAIMABLE
    db = isolated_app_database
    _seed(db)
    att = _uploaded(client)
    db.message_attachments.update_one({"id": att}, {"$set": {"correction_request_id": "synthetic-request"}})
    for state in NOT_CLEAN + ["clean"]:
        _set_state(db, att, state)
        refused = _send(client, _headers(*ADMIN), [att])
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == ATTACHMENT_NOT_CLAIMABLE, state
    assert db.messages.count_documents({}) == 0


def test_a_file_id_that_cannot_be_compared_does_not_break_the_list(client, isolated_app_database, gate_on):
    """Both passes over a message's files take only a string id: an id stored as an object or a list (legacy data)
    is left out, and the clean file beside it is still listed."""
    db = isolated_app_database
    _seed(db)
    db.messages.insert_one({"id": "odd-ids", "barn_id": BARN, "from_user_id": "ma_admin", "subject": "Hay",
                            "body": "Order placed", "visibility": "staff_only",
                            "created_at": "2026-12-06T00:00:00+00:00", "read": False, "read_by": [],
                            "attachments": [{"id": {"$ne": None}}, {"id": ["clean-file"]}, {"id": None}, {},
                                            {"id": "clean-file"}]})
    db.message_attachments.insert_one({"id": "clean-file", "message_id": "odd-ids", "barn_id": BARN,
                                       "status": "uploaded", "scan_state": "clean"})
    assert [a["id"] for a in _listed(client, GROOM, "odd-ids")] == ["clean-file"]


UNKNOWN_STATES = ["quarantined", "", "CLEAN", "Pending", None, {"state": "pending"}, ["pending"]]


@pytest.mark.parametrize("switch", ["on", "off"])
def test_a_scan_result_moves_a_file_only_from_its_documented_starting_states(client, isolated_app_database,
                                                                              monkeypatch, switch):
    """Pending, unavailable, or no state at all (a file confirmed before the switch) can take a result. Any other
    stored state, unknown or malformed, stays as it is and the file stays held, whichever way the switch is."""
    if switch == "on":
        monkeypatch.setenv("COMMS_FEATURES", attachment_scan.GATE)
    else:
        monkeypatch.delenv("COMMS_FEATURES", raising=False)
    db = isolated_app_database
    _seed(db)
    for stored in UNKNOWN_STATES:
        att = _uploaded(client)
        db.message_attachments.update_one({"id": att}, {"$set": {"scan_state": stored}})
        assert not _record(db, att, "clean"), stored
        row = db.message_attachments.find_one({"id": att})
        assert row["scan_state"] == stored and "scan_result" not in row, stored
    for start in ("pending", "unavailable", "absent"):
        att = _uploaded(client)
        if start == "absent":
            db.message_attachments.update_one({"id": att}, {"$unset": {"scan_state": ""}})
        else:
            db.message_attachments.update_one({"id": att}, {"$set": {"scan_state": start}})
        assert _record(db, att, "clean"), start
        assert db.message_attachments.find_one({"id": att})["scan_state"] == "clean"


MALFORMED_CLEAN = [["clean"], ["infected", "clean"], ["pending", "clean"], "CLEAN", {"state": "clean"}]


@pytest.mark.parametrize("stored", MALFORMED_CLEAN, ids=["array-clean", "array-infected-clean", "array-pending-clean",
                                                          "upper-case", "object"])
def test_a_malformed_scan_state_is_never_read_as_clean(client, isolated_app_database, monkeypatch, stored):
    """Only the plain value "clean" is clean, in every check: a list holding it, another letter case or an object
    is held. It isn't listed or opened, and a send refuses it, with the same answer from each check."""
    db = isolated_app_database
    _seed(db)
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    kept, other = _uploaded(client), _uploaded(client)
    sent = _send(client, _headers(*ADMIN), [kept, other])
    assert sent.status_code == 200, sent.text
    message_id = sent.json()["id"]
    monkeypatch.setenv("COMMS_FEATURES", attachment_scan.GATE)
    _set_state(db, kept, "clean")
    db.message_attachments.update_one({"id": other}, {"$set": {"scan_state": stored}})
    for actor in (GROOM, ADMIN):                                                  # the recipient and the sender
        assert [a["id"] for a in _listed(client, actor, message_id)] == [kept]
        assert _download(client, actor, message_id, other).status_code == 404
    unsent = _uploaded(client)
    db.message_attachments.update_one({"id": unsent}, {"$set": {"scan_state": stored}})
    refused = _send(client, _headers(*ADMIN), [unsent])
    assert refused.status_code == 422 and refused.json()["detail"] == attachment_scan.NOT_CLEAN
    row = db.message_attachments.find_one({"id": unsent})
    assert row["message_id"] is None and row["scan_state"] == stored


def test_malformed_attachment_data_never_breaks_a_read(client, isolated_app_database, gate_on):
    """A message whose file list isn't a list reads as having no files, and a file row whose id isn't a string is
    never taken for a listed file: the read itself always answers."""
    db = isolated_app_database
    _seed(db)
    base = {"barn_id": BARN, "from_user_id": "ma_admin", "subject": "Hay", "body": "Order placed",
            "visibility": "staff_only", "created_at": "2026-12-06T00:00:00+00:00", "read": False, "read_by": []}
    for i, odd in enumerate([5, 1.5, True, "files", {"id": "clean-file"}]):
        db.messages.insert_one({**base, "id": f"odd-list-{i}", "attachments": odd})
    db.messages.insert_one({**base, "id": "array-row", "attachments": [{"id": "arr-file"}, {"id": "clean-file"}]})
    db.message_attachments.insert_many([
        {"id": ["arr-file", "other"], "message_id": "array-row", "barn_id": BARN, "status": "uploaded",
         "scan_state": "clean"},
        {"id": "clean-file", "message_id": "array-row", "barn_id": BARN, "status": "uploaded", "scan_state": "clean"}])
    for i in range(5):
        assert _listed(client, GROOM, f"odd-list-{i}") == []
    assert [a["id"] for a in _listed(client, GROOM, "array-row")] == ["clean-file"]


@pytest.mark.parametrize("stored", [["clean"], "CLEAN"], ids=["array-clean", "upper-case"])
def test_a_correction_request_refuses_evidence_with_a_malformed_clean_state(client, isolated_app_database, gate_on,
                                                                           monkeypatch, stored):
    """The correction claim reads "clean" exactly as the other checks do: a list holding it is not clean, and the
    owner is told the same thing the composer would tell them."""
    from core import hlc_features
    from test_clinical_correction_requests import _ask, _typed, _upload
    from test_clinical_corrections import _injury, _seed as hlc_seed
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    db = isolated_app_database
    hlc_seed(db)
    att = _upload(client)
    db.message_attachments.update_one({"id": att}, {"$set": {"scan_state": stored}})
    refused = _ask(client, **_typed(_injury(client), attachment_ids=[att]))
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == attachment_scan.NOT_CLEAN
    assert db.message_attachments.find_one({"id": att}).get("correction_request_id") is None


def test_a_correction_request_with_an_unusable_file_is_told_that_first(client, isolated_app_database, gate_on,
                                                                       monkeypatch):
    """"Not clean" is only for a request whose every file is the owner's to use but for its scan: a file that's
    missing or already used is the problem to tell them about, as the composer and a reply do."""
    from core import hlc_features
    from core.clinical_correction_requests import FILES_NOT_USABLE
    from test_clinical_correction_requests import _ask, _typed, _upload
    from test_clinical_corrections import _injury, _seed as hlc_seed
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    db = isolated_app_database
    hlc_seed(db)
    pending = _upload(client)
    sent = _upload(client)
    assert _record(db, sent, "clean")
    db.message_attachments.update_one({"id": sent}, {"$set": {"message_id": "sent-elsewhere"}})
    for other in ("no-such-file", sent):
        refused = _ask(client, **_typed(_injury(client), attachment_ids=[pending, other]))
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == FILES_NOT_USABLE, other
    alone = _ask(client, **_typed(_injury(client), attachment_ids=[pending]))
    assert alone.status_code == 422 and alone.json()["detail"] == attachment_scan.NOT_CLEAN
    assert db.message_attachments.count_documents({"correction_request_id": {"$ne": None}}) == 0


def test_duplicate_file_rows_never_hide_a_clean_file(client, isolated_app_database, gate_on):
    """Legacy data may hold several rows for one id (nothing indexes it): the clean read isn't capped at the number
    of ids, so a clean file in another message is still listed."""
    db = isolated_app_database
    _seed(db)
    base = {"barn_id": BARN, "from_user_id": "ma_admin", "subject": "Hay", "body": "Order placed",
            "visibility": "staff_only", "created_at": "2026-12-06T00:00:00+00:00", "read": False, "read_by": []}
    db.messages.insert_many([{**base, "id": "dup-message", "attachments": [{"id": "dup-file"}]},
                             {**base, "id": "good-message", "attachments": [{"id": "good-file"}]}])
    db.message_attachments.insert_many(
        [{"id": "dup-file", "message_id": "dup-message", "barn_id": BARN, "status": "uploaded", "scan_state": "clean"}
         for _ in range(3)]
        + [{"id": "good-file", "message_id": "good-message", "barn_id": BARN, "status": "uploaded",
            "scan_state": "clean"}])
    assert [a["id"] for a in _listed(client, GROOM, "good-message")] == ["good-file"]
    assert [a["id"] for a in _listed(client, GROOM, "dup-message")] == ["dup-file"]


# ---------------- Every check reads "clean" exactly: a stored list holding it is held on each path ----------------

def test_a_participant_reply_refuses_a_file_with_a_malformed_clean_state(client, isolated_app_database, gate_on):
    from test_participant_inbox_reads import headers as inbox_headers, seed as inbox_seed
    from test_participant_replies import counts, open_draft, payload, private_file, url
    db = inbox_seed(isolated_app_database)
    body = payload(client)
    identity, _ = private_file(client, open_draft(client, body))
    db.message_attachments.update_one({"id": identity}, {"$set": {"scan_state": ["clean"]}})
    body["attachment_ids"] = [identity]
    before = counts(db)
    refused = client.post(url() + "/replies", headers=inbox_headers(), json=body)
    assert refused.status_code == 422 and refused.json()["detail"] == attachment_scan.NOT_CLEAN
    assert counts(db) == before and db.message_attachments.find_one({"id": identity})["message_id"] is None


def test_the_send_claim_itself_refuses_a_malformed_clean_state(client, isolated_app_database, gate_on, monkeypatch):
    from core.provider_messaging import ATTACHMENT_NOT_CLAIMABLE
    db = isolated_app_database
    _seed(db)
    att = _uploaded(client)
    db.message_attachments.update_one({"id": att}, {"$set": {"scan_state": ["clean"]}})
    monkeypatch.setattr(attachment_scan, "is_clean", lambda row: True)      # compose's own check lets it through
    refused = _send(client, _headers(*ADMIN), [att])
    assert refused.status_code == 422 and refused.json()["detail"] == ATTACHMENT_NOT_CLAIMABLE
    assert db.messages.count_documents({}) == 0 and db.message_attachments.find_one({"id": att})["message_id"] is None


def test_the_conversation_read_holds_a_malformed_clean_state(client, isolated_app_database, gate_on):
    from test_participant_inbox_reads import BARN as INBOX_BARN, headers as inbox_headers, seed as inbox_seed
    db = inbox_seed(isolated_app_database)
    db.messages.update_one({"id": "incoming-owner"},
                           {"$set": {"attachments": [{"id": "clean-file"}, {"id": "held-file"}]}})
    db.message_attachments.insert_many([
        {"id": name, "message_id": "incoming-owner", "barn_id": INBOX_BARN, "status": "uploaded",
         "filename": name + ".pdf", "mime_type": "application/pdf", "byte_size": 21, "scan_state": state}
        for name, state in (("clean-file", "clean"), ("held-file", ["clean"]))])
    read = client.get("/api/messages/conversations/incoming-owner", headers=inbox_headers())
    assert read.status_code == 200, read.text
    assert [a["id"] for a in read.json()["messages"][0]["attachments"]] == ["clean-file"]


def test_the_owner_message_read_holds_a_malformed_clean_state(client, isolated_app_database, gate_on):
    from test_ordinary_owner_messages import canonical_root, setup, staff_read
    from test_participant_inbox_reads import BARN as INBOX_BARN
    db = setup(isolated_app_database)
    root = canonical_root(client)
    db.messages.update_one({"id": root}, {"$set": {"attachments": [{"id": "clean-file"}, {"id": "held-file"}]}})
    db.message_attachments.insert_many([
        {"id": name, "message_id": root, "barn_id": INBOX_BARN, "status": "uploaded", "filename": name + ".txt",
         "mime_type": "text/plain", "byte_size": 9, "scan_state": state}
        for name, state in (("clean-file", "clean"), ("held-file", ["clean"]))])
    read = staff_read(client, root)
    assert read.status_code == 200, read.text
    assert [a["id"] for a in read.json()["messages"][0]["attachments"]] == ["clean-file"]


def test_correction_evidence_with_a_malformed_clean_state_does_not_open(client, isolated_app_database, gate_on,
                                                                       monkeypatch):
    from core import hlc_features
    from core.clinical_correction_requests import evidence_path
    import storage
    from test_clinical_correction_requests import _Holding, _asked, _upload
    from test_clinical_corrections import _as, _injury, _seed as hlc_seed
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    db = isolated_app_database
    hlc_seed(db)
    att = _upload(client)
    assert _record(db, att, "clean")
    request_id = _asked(client, _injury(client), attachment_ids=[att])
    monkeypatch.setattr(storage, "_provider", _Holding())
    evidence = evidence_path(request_id, att)
    assert client.get(evidence, headers=_as("owner_o")).status_code == 200
    db.message_attachments.update_one({"id": att}, {"$set": {"scan_state": ["clean"]}})
    assert client.get(evidence, headers=_as("owner_o")).status_code == 404


def test_a_message_naming_a_held_file_is_refused_as_not_claimable_first(client, isolated_app_database, gate_on):
    """With a file a correction request holds among them, the send can't happen whatever the scans say: the sender
    is told that, not to wait for a pending file of theirs."""
    from core.provider_messaging import ATTACHMENT_NOT_CLAIMABLE
    db = isolated_app_database
    _seed(db)
    pending, held = _uploaded(client), _uploaded(client)
    _set_state(db, held, "clean")
    db.message_attachments.update_one({"id": held}, {"$set": {"correction_request_id": "synthetic-request"}})
    refused = _send(client, _headers(*ADMIN), [pending, held])
    assert refused.status_code == 422 and refused.json()["detail"] == ATTACHMENT_NOT_CLAIMABLE
    assert db.messages.count_documents({}) == 0


def _correction_files_case(client, db, monkeypatch, kind):
    """The owner's own pending file plus one other file of the given kind; returns the ids to name."""
    from test_clinical_correction_requests import _upload
    pending = _upload(client)
    if kind == "clean":
        other = _upload(client)
        assert _record(db, other, "clean")
    elif kind == "another-person":
        other = _upload(client, "groom_g")
    elif kind == "sent-unscanned":
        other = _upload(client)
        db.message_attachments.update_one({"id": other}, {"$set": {"message_id": "sent-elsewhere"},
                                                          "$unset": {"scan_state": ""}})
    elif kind == "unconfirmed":
        other = _upload(client, confirm=False)
    elif kind == "protected-recovery":
        other = _upload(client)
        db.message_attachments.update_one({"id": other}, {"$set": {"storage_provider": "protected_recovery"}})
    else:   # "reply-draft": bound to a protected participant reply
        other = _upload(client)
        db.message_attachments.update_one({"id": other}, {"$set": {"inbox_root_id": "some-root"}})
    return [pending, other]


@pytest.mark.parametrize("kind", ["clean", "another-person", "sent-unscanned", "unconfirmed", "protected-recovery",
                                  "reply-draft"])
def test_a_correction_request_says_not_clean_only_when_waiting_would_do(client, isolated_app_database, gate_on,
                                                                       monkeypatch, kind):
    """With the owner's own pending file, a clean file of theirs leaves only the scan to wait for (not clean); any
    other file the claim can't take is told first (not usable), whatever its own scan state."""
    from core import hlc_features
    from core.clinical_correction_requests import FILES_NOT_USABLE
    from test_clinical_correction_requests import _ask, _typed
    from test_clinical_corrections import _injury, _seed as hlc_seed
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    db = isolated_app_database
    hlc_seed(db)
    named = _correction_files_case(client, db, monkeypatch, kind)
    refused = _ask(client, **_typed(_injury(client), attachment_ids=named))
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == (attachment_scan.NOT_CLEAN if kind == "clean" else FILES_NOT_USABLE)
    assert db.message_attachments.count_documents({"correction_request_id": {"$ne": None}}) == 0
