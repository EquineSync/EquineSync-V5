"""FF-31-R002 PR C follow-up (lead, #1701 8021765240): a withheld file's placeholder carries the fields an older copy
of the app checks, with fixed values.

An older copy of the app checks every attachment of every listed message for a text ``filename``
(``frontend/src/lib/participantInbox.js`` before #2110, at cefd205c: ``identity(a?.id) && typeof a.filename ===
"string"``). A placeholder of only ``{"id", "withheld": true}`` fails that check, so one withheld file in any listed
conversation stops the whole Inbox loading on that copy, and a retry fails the same way. So the placeholder also
carries ``filename``, ``mime_type`` and ``byte_size``, with the types a readable file is listed with. The values are
fixed, never the file's own name, type or size. Both places that build a placeholder use one function, and new
screens keep keying on ``withheld``.

Real Mongo, the app's own routes, synthetic people and files; nothing is scanned.
"""
from __future__ import annotations

import pytest

from core import attachment_scan

RECHECK = "attachment_read_recheck"
PLACEHOLDER = {"withheld": True, "filename": "File withheld", "mime_type": "application/octet-stream", "byte_size": 0}
REAL = {"filename": "lameness-x-ray-Comet.png", "mime_type": "image/png", "byte_size": 48213}
HELD_MARK = {"at": "2026-12-07T00:00:00+00:00", "by": "uploader", "by_user_id": "trainer"}


def _older_copy_accepts(file) -> bool:
    """The older copy's check of one attachment: ``identity(a?.id)`` (a non-empty string of at most 256 characters)
    and ``typeof a.filename === "string"``; and the types a readable file is listed with (``mime_type`` text,
    ``byte_size`` a whole number, never below 0), for an older screen that shows the type or size."""
    ident = file.get("id") if isinstance(file, dict) else None
    return (isinstance(ident, str) and 0 < len(ident) <= 256 and isinstance(file.get("filename"), str)
            and isinstance(file.get("mime_type"), str) and type(file.get("byte_size")) is int
            and file["byte_size"] >= 0)


def _real_values_in(shown) -> set:
    return {value for value in REAL.values() if value in shown.values()}


@pytest.fixture
def recheck_on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", RECHECK)


# ---------------- The one function ----------------

@pytest.mark.parametrize("asset", [
    {"id": "f1", **REAL, "withheld": HELD_MARK, "message_id": "m1", "barn_id": "b1", "status": "uploaded",
     "uploader_user_id": "trainer", "sha256": "a" * 64, "storage_key": "private/m1/f1"},
    {"id": "f1", "filename": "", "mime_type": "text/plain", "byte_size": 3, "scan_state": "infected"},
    {"id": "f1"},
])
def test_a_placeholder_has_the_old_fields_with_fixed_values_and_none_of_the_file_s_own(asset):
    """Whatever the file was, the placeholder is the same: its id, ``withheld``, and the fixed name, type and size.
    Nothing else of the row (its uploader, hash or storage key) is carried."""
    shown = attachment_scan.placeholder(asset)
    assert shown == {"id": "f1", **PLACEHOLDER}
    assert _older_copy_accepts(shown)
    assert _real_values_in(shown) == set()


# ---------------- Every place that lists a withheld file ----------------

def test_the_message_list_shows_the_fixed_placeholder(client, isolated_app_database, recheck_on):
    """``/api/messages``: the read loop (``clean_attachments_only`` with the recheck on) builds the same placeholder."""
    from test_ff31_r002_read_recheck import _sent_file, _withhold
    from test_ff31_r002_scan_gate import ADMIN, GROOM, _listed
    from test_message_attachment_confirm_bind import _headers, _seed
    db = isolated_app_database
    _seed(db)
    att, message_id = _sent_file(client)
    db.message_attachments.update_many({"id": att}, {"$set": REAL})
    db.messages.update_one({"id": message_id}, {"$set": {"attachments": [{"id": att, **REAL}]}})
    assert _withhold(client, ADMIN, att).status_code == 200
    listed = client.get("/api/messages", headers=_headers(*GROOM))
    assert listed.status_code == 200, listed.text
    assert _listed(client, GROOM, message_id) == [{"id": att, **PLACEHOLDER}]
    assert all(_older_copy_accepts(a) for m in listed.json() for a in m.get("attachments") or [])
    assert "lameness" not in listed.text and "image/png" not in listed.text and "48213" not in listed.text


def test_the_participant_conversation_shows_the_fixed_placeholder(client, isolated_app_database, recheck_on):
    """``/api/messages/conversations/{id}`` (core/participant_inbox.py) uses the same function."""
    from test_participant_inbox_reads import BARN, headers, seed
    db = seed(isolated_app_database)
    db.messages.update_one({"id": "incoming-owner"}, {"$set": {"attachments": [{"id": "att-p", **REAL}]}})
    db.message_attachments.insert_one({"id": "att-p", **REAL, "message_id": "incoming-owner", "barn_id": BARN,
                                       "status": "uploaded", "uploader_user_id": "trainer", "withheld": HELD_MARK})
    view = client.get("/api/messages/conversations/incoming-owner", headers=headers("owner", "horse_owner"))
    assert view.status_code == 200, view.text
    assert view.json()["messages"][0]["attachments"] == [{"id": "att-p", **PLACEHOLDER}]
    assert "lameness" not in view.text and "image/png" not in view.text and "48213" not in view.text


def test_an_inbox_with_one_withheld_file_still_loads_every_other_row(client, isolated_app_database, recheck_on):
    """``/api/messages/inbox``: three conversations, one with a withheld file, one with a readable file and one with
    none. Every row is listed, and every file of every message passes the older copy's check, so that copy loads the
    whole page (with ``{"id", "withheld": true}`` alone its check fails on the first row and nothing loads)."""
    from test_participant_inbox_reads import BARN, headers, row, seed
    db = seed(isolated_app_database)
    readable = {"id": "att-open", "filename": "feed-plan.pdf", "mime_type": "application/pdf", "byte_size": 900}
    db.messages.update_one({"id": "incoming-owner"}, {"$set": {"attachments": [{"id": "att-held", **REAL}]}})
    db.messages.insert_many([row("incoming-owner-2", "owner", created_at="2026-10-19T02:00:00Z",
                                 attachments=[dict(readable)]),
                             row("incoming-owner-3", "owner", created_at="2026-10-19T03:00:00Z")])
    base = {"barn_id": BARN, "status": "uploaded", "uploader_user_id": "trainer"}
    db.message_attachments.insert_many([
        {"id": "att-held", **REAL, **base, "message_id": "incoming-owner", "withheld": HELD_MARK},
        {**readable, **base, "message_id": "incoming-owner-2"}])
    page = client.get("/api/messages/inbox", headers=headers("owner", "horse_owner"))
    assert page.status_code == 200, page.text
    items = {item["conversation_id"]: item for item in page.json()["items"]}
    assert set(items) == {"incoming-owner", "incoming-owner-2", "incoming-owner-3"}
    files = [a for item in items.values() for m in item["messages"] for a in m["attachments"]]
    assert all(_older_copy_accepts(a) for a in files)
    assert items["incoming-owner"]["messages"][0]["attachments"] == [{"id": "att-held", **PLACEHOLDER}]
    assert items["incoming-owner-2"]["messages"][0]["attachments"] == [readable]
    assert items["incoming-owner-3"]["messages"][0]["attachments"] == []
    assert "lameness" not in page.text and "image/png" not in page.text and "48213" not in page.text


# ---------------- One function ----------------

def _marked(asset):
    return {"id": asset["id"], "withheld": True, "filename": "MARKED", "mime_type": "text/x-marked", "byte_size": 7}


@pytest.mark.parametrize("surface", ["message_list", "participant_conversation", "participant_inbox", "owner_staff_read"])
def test_every_list_builds_its_placeholder_with_the_one_function(client, isolated_app_database, recheck_on, monkeypatch,
                                                                  surface):
    """Replace ``attachment_scan.placeholder`` and each list shows what the replacement returns: none builds its own."""
    db = isolated_app_database
    monkeypatch.setattr(attachment_scan, "placeholder", _marked)
    if surface == "message_list":
        from test_ff31_r002_read_recheck import _sent_file, _withhold
        from test_ff31_r002_scan_gate import ADMIN, GROOM, _listed
        from test_message_attachment_confirm_bind import _seed
        _seed(db)
        att, message_id = _sent_file(client)
        assert _withhold(client, ADMIN, att).status_code == 200
        shown = _listed(client, GROOM, message_id)
    elif surface == "owner_staff_read":
        from test_ordinary_owner_messages import canonical_root, setup, staff_read
        from test_participant_inbox_reads import BARN
        setup(db)
        root = canonical_root(client)
        att = "held-file"
        db.messages.update_one({"id": root}, {"$set": {"attachments": [{"id": att}]}})
        db.message_attachments.insert_one({"id": att, **REAL, "message_id": root, "barn_id": BARN, "status": "uploaded",
                                           "withheld": HELD_MARK})
        result = staff_read(client, root)
        assert result.status_code == 200, result.text
        shown = result.json()["messages"][0]["attachments"]
    else:
        from test_participant_inbox_reads import BARN, headers, seed
        seed(db)
        att = "att-p"
        db.messages.update_one({"id": "incoming-owner"}, {"$set": {"attachments": [{"id": att, **REAL}]}})
        db.message_attachments.insert_one({"id": att, **REAL, "message_id": "incoming-owner", "barn_id": BARN,
                                           "status": "uploaded", "uploader_user_id": "trainer", "withheld": HELD_MARK})
        if surface == "participant_conversation":
            view = client.get("/api/messages/conversations/incoming-owner", headers=headers("owner", "horse_owner"))
            assert view.status_code == 200, view.text
            shown = view.json()["messages"][0]["attachments"]
        else:
            page = client.get("/api/messages/inbox", headers=headers("owner", "horse_owner"))
            assert page.status_code == 200, page.text
            [item] = [i for i in page.json()["items"] if i["conversation_id"] == "incoming-owner"]
            shown = item["messages"][0]["attachments"]
    assert shown == [_marked({"id": att})]
