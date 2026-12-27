"""FF-28-R010 PR 2 (AC010), the participant reply's server half: a saved reply whose kept file is no longer available
still opens with its words, can be saved with or without the file, and a send that still names it is held.

"Draft includes attachment X and Alex; X revoked during timeout. When reopen and send. Then draft text recovers; X
unavailable and send held until removed/replaced; nothing auto-sent."

These already hold on ``main``; they pin it beside the reply form's change (ParticipantInbox.keptFiles.test.jsx), which
lists the kept files and lets each be removed. The file here is one a reply already sent, then withheld by its uploader
(CM-19, ``attachment_read_recheck``): the retained copy of a recorded reply is what a participant reopens after a lost
answer or a cleanup that didn't finish. A save that newly names a file is still asked about it.

Real loopback MongoDB replica set and the real app, as in test_participant_replies.py.
"""
import json

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core import input_recovery as recovery
from test_participant_inbox_reads import headers, row, seed
from test_participant_replies import counts, open_draft, payload, private_file, url

TEXT = "Words I typed before the file was withheld"


@pytest.fixture
def recheck(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "attachment_read_recheck")


def save(client, draft, revision, form, write_id, pending=None):
    """Save the reply's private copy at ``revision`` (the snapshot it replaces), as the reply form does."""
    import os
    nonce = os.urandom(12)
    data = AESGCM(recovery.unb64(draft["key_b64"])).encrypt(
        nonce, recovery.canonical({"form": form, "pendingCreate": pending}),
        recovery.canonical({**draft["binding"], "revision": revision + 1}))
    return client.put("/api/recovery-drafts/" + draft["draft_id"], headers=headers(), json={
        "expected_revision": revision, "write_id": write_id,
        "nonce_b64": recovery.b64(nonce), "ciphertext_b64": recovery.b64(data)})


def reopen(client, draft_id):
    return client.get("/api/recovery-drafts/" + draft_id, headers=headers())


def plain(opened):
    snap = opened["snapshot"]
    return json.loads(AESGCM(recovery.unb64(opened["key_b64"])).decrypt(
        recovery.unb64(snap["nonce_b64"]), recovery.unb64(snap["ciphertext_b64"]),
        recovery.canonical({**opened["binding"], "revision": snap["revision"]})))


def sent_then_withheld(client, db):
    """A reply sent with one file, its private copy kept with that file, then the file withheld by its uploader."""
    body = payload(client)
    draft = open_draft(client, body)
    identity, _ = private_file(client, draft)
    form = {"body": TEXT, "attachment_ids": [identity]}
    pending = {"request_id": body["request_id"], "state": "prepared"}
    assert save(client, draft, 0, form, "kept-files-save-1", pending).status_code == 200
    sent = client.post(url() + "/replies", headers=headers(), json={**body, "body": TEXT, "attachment_ids": [identity]})
    assert sent.status_code == 201, sent.text
    withheld = client.post(f"/api/messages/attachments/{identity}/withhold", headers=headers())
    assert withheld.status_code == 200 and withheld.json()["withheld"] is True, withheld.text
    return body, draft, identity


def test_a_saved_reply_whose_kept_file_was_withheld_reopens_with_its_words_and_the_file_named(
        client, isolated_app_database, recheck):
    db = seed(isolated_app_database)
    _, draft, identity = sent_then_withheld(client, db)
    opened = reopen(client, draft["draft_id"])
    assert opened.status_code == 200, opened.text
    # The words come back exactly, and the file is still named, so the form can say it is unavailable.
    assert plain(opened.json())["form"] == {"body": TEXT, "attachment_ids": [identity]}
    # Opening it released nothing about the file and wrote nothing.
    assert "Synthetic.pdf" not in opened.text
    assert db.message_attachments.find_one({"id": identity})["withheld"]


def test_a_saved_reply_with_a_withheld_file_can_be_saved_again_with_or_without_it(
        client, isolated_app_database, recheck):
    db = seed(isolated_app_database)
    _, draft, identity = sent_then_withheld(client, db)
    reopened = reopen(client, draft["draft_id"])
    assert reopened.status_code == 200, reopened.text
    opened = reopened.json()
    revision = opened["revision"]
    # Its own words can be changed while it still names the file.
    kept = save(client, opened, revision, {"body": TEXT + " (edited)", "attachment_ids": [identity]}, "kept-files-save-2")
    assert kept.status_code == 200, kept.text
    # And the file can be taken off it.
    removed = save(client, opened, revision + 1, {"body": TEXT, "attachment_ids": []}, "kept-files-save-3")
    assert removed.status_code == 200, removed.text
    assert plain(reopen(client, draft["draft_id"]).json())["form"] == {"body": TEXT, "attachment_ids": []}


def test_a_send_that_still_names_the_withheld_file_is_held_and_stores_nothing(client, isolated_app_database, recheck):
    db = seed(isolated_app_database)
    _, draft, identity = sent_then_withheld(client, db)
    assert reopen(client, draft["draft_id"]).status_code == 200
    before = counts(db)
    again = payload(client, request_id="kept-files-resend-1", body=TEXT, attachment_ids=[identity])
    held = client.post(url() + "/replies", headers=headers(), json=again)
    assert held.status_code in {404, 409}, held.text
    assert counts(db) == before
    assert db.message_attachments.find_one({"id": identity})["withheld"]


def test_a_save_that_newly_names_a_file_is_still_asked_about_it(client, isolated_app_database, recheck):
    db = seed(isolated_app_database)
    body = payload(client)
    draft = open_draft(client, body)
    # A file prepared for another conversation, and an id that names no file of this person's.
    db.messages.insert_one(row("another-root", "owner"))
    other = open_draft(client, payload(client, root="another-root", request_id="kept-files-other-1"), root="another-root")
    foreign, _ = private_file(client, other)
    for n, identity in enumerate((foreign, "no-such-file")):
        refused = save(client, draft, 0, {"body": TEXT, "attachment_ids": [identity]}, f"kept-files-new-{n}")
        assert refused.status_code in {404, 409}, refused.text
    assert db.private_input_recovery.find_one({"draft_id": draft["draft_id"]})["revision"] == 0

