"""FF-40-R002: the person who imported a Gmail receipt opens the exact PDF the import kept, before any draft
(docs/INBOX_GMAIL_IMPORT.md, "Opening an imported PDF").

One immutable synthetic receipt, the same bytes and digest throughout, across the five scoped access cases: the
importer in the barn it was imported into; that access revoked before the read; that access revoked while the stored
copy is being fetched; another person in the same barn; and the importer working in another of their barns. The route
and the authority checks are the real ones, over the in-memory store the AI draft tests use; storage is a fake that
holds the private copy. No Mongo, Google or AI provider is involved, and any outgoing HTTP request fails the test.
"""
from __future__ import annotations

import hashlib
from copy import deepcopy

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import hlc_features
from core import inbox_gmail as inbox
from routes import inbox_gmail as routes
from services.ai_draft_extractor import private_ai_storage_key
from test_ai_draft_pipeline import FakeDb

RECEIPT = b"%PDF-1.4\n% synthetic receipt: Hay Co, Barn A, 40 bales, total 412.50\n%%EOF\n"
DIGEST = hashlib.sha256(RECEIPT).hexdigest()
SOURCE_ID = "ai_src_00000000-0000-4000-8000-0000000f4002"
FILENAME = "HayCo-receipt-4411.pdf"   # the Gmail attachment's own name; the source keeps only its hash
KEY = private_ai_storage_key(barn_id="barn-a", source_id=SOURCE_ID, filename=FILENAME)
PATH = f"/api/inbox/gmail/imports/{SOURCE_ID}/original"
IMPORTER = {"id": "importer", "role": "barn_manager", "barn_id": "barn-a", "email": "importer@barn-a.test",
            "email_verified": True}
NEIGHBOUR = {"id": "neighbour", "role": "barn_manager", "barn_id": "barn-a", "email": "neighbour@barn-a.test",
             "email_verified": True}
# The source row exactly as routes/inbox_gmail.import_part writes it (test_inbox_gmail's end-to-end case reads it back).
SOURCE = {"id": SOURCE_ID, "barn_id": "barn-a", "user_id": "importer", "source_type": "invoice",
          "filename": "source.pdf", "filename_present": True,
          "filename_sha256": hashlib.sha256(FILENAME.encode()).hexdigest(), "filename_extension": "pdf",
          "mime_type": "application/pdf", "byte_size": len(RECEIPT), "confirmed_byte_size": len(RECEIPT),
          "sha256": DIGEST, "storage_key": KEY, "status": "uploaded",
          "prompt_hint_present": False, "prompt_hint_sha256": None, "prompt_hint_length": 0,
          "origin": {"kind": "gmail", "connection_id": "inbox_conn_synthetic", "message_id": "m4411", "part_id": "1"},
          "created_at": "2026-12-06T09:00:00+00:00", "updated_at": "2026-12-06T09:00:00+00:00",
          "uploaded_at": "2026-12-06T09:00:00+00:00"}
# Words that would identify the file. A refusal carries none of them.
IDENTIFYING = [DIGEST, KEY, FILENAME, "HayCo", "412.50", "m4411", "inbox_conn_synthetic", SOURCE["filename_sha256"]]


class DB(FakeDb):
    def __getattr__(self, name):   # db.users as well as db["users"], as Motor allows (test_ai_original_sources.DB)
        return self[name]


class Storage:
    """The private AI store, holding the import's copy. ``during_read`` runs inside the fetch."""

    def __init__(self):
        self.objects = {KEY: RECEIPT}
        self.reads, self.puts, self.deletes = [], [], []
        self.during_read = None
        self.ready = True

    def configured(self):
        return self.ready

    def read_bytes(self, *, key, mime_type, max_bytes=None):
        self.reads.append({"key": key, "mime_type": mime_type, "max_bytes": max_bytes})
        content = self.objects[key]
        if self.during_read:
            self.during_read()
        if max_bytes is not None and len(content) > max_bytes:
            raise ValueError("Synthetic source exceeds its confirmed byte size")

        class Stored:
            bytes_value = content

        Stored.mime_type = mime_type
        return Stored()

    def put_bytes(self, **kwargs):
        self.puts.append(kwargs)

    def delete_key(self, **kwargs):
        self.deletes.append(kwargs)


def _rows(db):
    # Reading a collection that was never written makes an empty one in FakeDb; empty and absent are the same here.
    return deepcopy({name: collection.rows for name, collection in db.items() if collection.rows})


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, inbox.FEATURE)
    sent = []

    async def no_network(self, request, *args, **kwargs):
        sent.append(str(request.url))
        raise AssertionError("Opening an imported PDF must not contact Google or an AI provider")
    monkeypatch.setattr(httpx.AsyncClient, "send", no_network)

    db = DB()
    db["users"].rows = [deepcopy(IMPORTER), deepcopy(NEIGHBOUR)]
    db["barns"].rows = [{"id": "barn-a", "status": "active"}, {"id": "barn-b", "status": "active"}]
    # The importer also works in barn B (a current membership with a role), so barn B is theirs to switch to.
    db["account_memberships"].rows = [{"id": "membership-b", "user_id": "importer", "barn_id": "barn-b",
                                       "role": "barn_manager", "account_type": "facility",
                                       "membership_status": "active"}]
    db["ai_draft_sources"].rows = [deepcopy(SOURCE)]
    storage = Storage()
    holder = {"user": IMPORTER}

    async def current():
        return dict(holder["user"])

    app = FastAPI()
    app.include_router(routes.build_router(db=db, get_current_user=current, storage_client=storage), prefix="/api")
    client = TestClient(app)

    def as_user(user):
        holder["user"] = user
        return client

    return {"db": db, "storage": storage, "as_user": as_user, "sent": sent}


def _refused(response, status):
    assert response.status_code == status, response.text
    assert not response.content.startswith(b"%PDF") and RECEIPT not in response.content
    assert response.headers.get("content-type", "").startswith("application/json")
    for word in IDENTIFYING:
        assert word not in response.text, word
    assert "no-store" in response.headers.get("cache-control", "")


def _ours(response):
    """This read's own refusal, not an earlier gate's: the scope found nothing for this person in this barn."""
    assert response.json()["detail"]["code"] == "inbox_gmail_original_unavailable"


def _role(db, user_id, role):
    next(row for row in db["users"].rows if row["id"] == user_id)["role"] = role


def test_one_receipt_across_the_five_access_cases(world):
    db, storage, as_user = world["db"], world["storage"], world["as_user"]
    before = _rows(db)

    # 1. Allowed: the importer, working in the barn the receipt was imported into, gets the exact bytes, privately.
    opened = as_user(IMPORTER).get(PATH)
    assert opened.status_code == 200, opened.text
    assert opened.content == RECEIPT and hashlib.sha256(opened.content).hexdigest() == DIGEST
    assert opened.headers.get("content-type", "") == "application/pdf"
    cache, vary = opened.headers.get("cache-control", ""), opened.headers.get("vary", "").lower()
    assert "no-store" in cache and "private" in cache
    assert "authorization" in vary and "x-active-barn" in vary
    assert opened.headers.get("x-content-type-options", "") == "nosniff"
    assert opened.headers.get("content-disposition", "") == 'attachment; filename="imported.pdf"'   # never Gmail's name
    # The stored private copy, read once and bounded by the size the import recorded.
    assert storage.reads == [{"key": KEY, "mime_type": "application/pdf", "max_bytes": len(RECEIPT)}]

    # 2. Access revoked before the read: nothing is fetched and nothing about the file is said.
    _role(db, "importer", "rider")
    _refused(as_user(IMPORTER).get(PATH), 403)
    assert len(storage.reads) == 1
    _role(db, "importer", "barn_manager")

    # 3. Access revoked while the stored copy is being fetched: the fetched bytes are not released.
    storage.during_read = lambda: _role(db, "importer", "rider")
    _refused(as_user(IMPORTER).get(PATH), 403)
    assert len(storage.reads) == 2
    storage.during_read = None
    _role(db, "importer", "barn_manager")

    # 4. Another person in the same barn, with the same role: importer-only, so there is nothing for them.
    refused = as_user(NEIGHBOUR).get(PATH)
    _refused(refused, 404)
    _ours(refused)

    # 5. The importer working in another of their barns: the receipt belongs to barn A, so barn B shows nothing.
    refused = as_user({**IMPORTER, "barn_id": "barn-b"}).get(PATH)
    _refused(refused, 404)
    _ours(refused)
    assert len(storage.reads) == 2   # neither of the last two reached storage

    # The same receipt still opens for its importer in barn A, unchanged.
    again = as_user(IMPORTER).get(PATH)
    assert again.status_code == 200 and again.content == RECEIPT

    # A read throughout: no row written or changed anywhere (no draft, official record, usage or audit row), the
    # private copy untouched, nothing stored or deleted, and no request to Google or an AI provider.
    assert _rows(db) == before
    assert "ai_draft_jobs" not in before and "ai_usage_daily" not in before
    assert storage.objects == {KEY: RECEIPT} and storage.puts == [] and storage.deletes == []
    assert world["sent"] == []


@pytest.mark.parametrize("revocation", ["disabled", "session", "facility", "membership"])
def test_other_withdrawn_access_releases_nothing(world, revocation):
    db, storage = world["db"], world["storage"]
    user = IMPORTER
    if revocation == "disabled":
        db["users"].rows[0]["disabled"] = True
    elif revocation == "session":
        db["users"].rows[0]["session_version"] = 1
    elif revocation == "facility":
        db["barns"].rows[0]["status"] = "disabled"
    else:   # the importer's place in a second barn ends: the receipt imported there is out of reach
        user = {**IMPORTER, "barn_id": "barn-b"}
        db["ai_draft_sources"].rows[0]["barn_id"] = "barn-b"
        db["account_memberships"].rows[0]["membership_status"] = "revoked"
    response = world["as_user"](user).get(PATH)
    _refused(response, 401 if revocation == "session" else 403)
    assert storage.reads == []


@pytest.mark.parametrize("change", ["deleted", "discarded", "replaced", "drafted"])
def test_source_removed_or_changed_during_the_fetch_releases_nothing(world, change):
    db, storage = world["db"], world["storage"]
    row = db["ai_draft_sources"].rows[0]
    if change == "deleted":
        storage.during_read = lambda: row.update(deleted_at="2026-12-06T09:30:00+00:00")
    elif change == "discarded":
        storage.during_read = lambda: row.update(status="discarded")
    elif change == "replaced":
        storage.during_read = lambda: row.update(storage_key="ai-sources/barn-a/other/source.pdf")
    else:   # a draft started from it meanwhile pins the bytes it sent; the read holds rather than race it
        storage.during_read = lambda: row.update(verified_sha256=DIGEST)
    _refused(world["as_user"](IMPORTER).get(PATH), 409)


@pytest.mark.parametrize("problem", ["other_bytes", "longer", "unreadable", "unconfigured"])
def test_a_stored_copy_that_is_not_the_imported_file_is_never_served(world, problem):
    storage = world["storage"]
    if problem == "other_bytes":   # same length, different content: the recorded digest decides
        storage.objects[KEY] = RECEIPT.replace(b"412.50", b"999.99")
    elif problem == "longer":
        storage.objects[KEY] = RECEIPT + b"appended"
    elif problem == "unreadable":
        def broken(**kwargs):
            raise RuntimeError("storage said " + RECEIPT.decode("latin-1"))
        storage.read_bytes = broken
    else:
        storage.ready = False
    response = world["as_user"](IMPORTER).get(PATH)
    _refused(response, 503)
    _ours(response)
    assert b"999.99" not in response.content and b"appended" not in response.content


def test_matching_plain_text_labelled_as_pdf_gets_the_generic_refusal(world):
    text = b"Synthetic hay receipt for one delivery"
    row = world["db"]["ai_draft_sources"].rows[0]
    row.update(byte_size=len(text), confirmed_byte_size=len(text), sha256=hashlib.sha256(text).hexdigest())
    world["storage"].objects[KEY] = text

    response = world["as_user"](IMPORTER).get(PATH)

    assert world["storage"].reads == [{"key": KEY, "mime_type": "application/pdf", "max_bytes": len(text)}]
    _refused(response, 503)
    assert response.json() == {"detail": {"code": "inbox_gmail_original_unavailable",
                                          "message": "This imported file isn't available to you here."}}


@pytest.mark.parametrize("kind", ["upload", "inline_text", "image", "not_yet_stored", "deleted", "discarded",
                                  "no_digest"])
def test_only_a_retained_pdf_from_a_gmail_import_opens_here(world, kind):
    row = world["db"]["ai_draft_sources"].rows[0]
    if kind == "upload":   # the browser upload path has its own flow; this read is for Gmail imports
        row.pop("origin")
    elif kind == "inline_text":
        row.update(mime_type="text/plain", status="inline_ready")
    elif kind == "image":
        row.update(mime_type="image/png")
    elif kind == "not_yet_stored":
        row.update(status="upload_pending")
    elif kind == "deleted":
        row.update(deleted_at="2026-12-06T09:30:00+00:00")
    elif kind == "discarded":
        row.update(discarded_at="2026-12-06T09:30:00+00:00")
    else:
        row.pop("sha256")
    response = world["as_user"](IMPORTER).get(PATH)
    _refused(response, 404)
    _ours(response)
    assert world["storage"].reads == []


def test_switched_off_the_route_is_not_there(world, monkeypatch):
    monkeypatch.delenv(hlc_features.ENV_VAR)
    response = world["as_user"](IMPORTER).get(PATH)
    assert response.status_code == 404 and RECEIPT not in response.content
    assert world["storage"].reads == []
