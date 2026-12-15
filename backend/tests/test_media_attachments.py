"""FU-HLC-01: the shared attachment piece (core/media_attachments.py), with a made-up record type.

A record type describes itself once (a ``Spec``) and hands over its edit rule as a function; every shared function
asks that rule first, so no caller reaches a row or a link without it. Real MongoDB (a replica set: confirm and remove
are transactions) with an in-memory store standing in for the object store.

What is pinned here:
- the switch: off, every function answers 404 and writes nothing, and ``links_for`` gives nothing;
- the rule runs before any row or link; a view never carries a storage key, a provider name or a lasting address;
- an intent: the record type's own statement, JPEG only, the byte cap and long edge of each copy, links that sign the
  type and the exact length, and a new intent retires the same person's earlier pending one;
- confirm: only its starter; twice is one photo; every refusal of the design's section 6, each leaving the rows pending
  and nothing current; a copy that is not the size named is refused before its bytes are read; the checks run
  whatever ``verified_uploads`` says; replace retires the earlier photo in the same
  transaction; two confirms at once leave one current;
- remove archives, and no link is made for an archived photo; ``links_for`` gives only current rows of the named
  subjects, slot and record type; links last 15 minutes and are reused only while ten or more remain;
- retention: the never-confirmed sweep removes a week-old pending row's object, then the row; the 30-day purge removes
  an archived row's object first; a hold on the uploader keeps the rows; a row another service holds is never handed
  to the object store; the purge adds the store filter with ``$and``, every other collection keeps its query, and a
  filter on a clinical collection keeps both conditions;
- a spec for many photos, or for a kind other than an image, is refused until that slice exists.
"""
from __future__ import annotations

import asyncio
import io
import struct
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

import storage
from core import media_attachments as ma
from core import retention
from core.mongo import mongo_client_kwargs

KB, MB = 1024, 1024 * 1024
STATEMENT = ma.Statement(key="fine_v1", text="This picture is fine.")
WRITER = {"refuse": None, "calls": []}
SWITCH = {"on": True}
HOOK = {"calls": [], "raise": None}

CANNOT_VERIFY = "This storage cannot verify uploads, so the upload cannot be confirmed."
NOT_FINISHED = "The file has not finished uploading."
MISMATCH = "The uploaded file does not match the upload that was started."
CHECK_LATER = "The upload could not be checked just now. Try confirming again."
NOT_A_PHOTO = {"code": "not_a_photo", "message": "This file is not a JPEG photo this app can show. Choose the photo again."}


def _jpeg(width=1600, height=1200, *, exif=None, color=(120, 80, 40)):
    from PIL import Image
    image = Image.new("RGB", (width, height), color)
    for x in range(0, width, 37):                     # some detail, so the file is not trivially small
        for y in range(0, height, 41):
            image.putpixel((x, y), (255 - color[0], 200, (x * y) % 255))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85, **({"exif": exif} if exif is not None else {}))
    return out.getvalue()


def _jpeg_as(mode, *, width=1600, height=1200, progressive=False):
    """A JPEG in another colour mode, or progressive: the shapes a browser or a camera may write."""
    from PIL import Image
    colour = {"RGB": (120, 80, 40), "L": 90, "CMYK": (10, 60, 90, 20)}[mode]
    image = Image.new(mode, (width, height), colour)
    for x in range(0, width, 37):
        for y in range(0, height, 41):
            image.putpixel((x, y), {"RGB": (30, 200, (x * y) % 255), "L": (x * y) % 255,
                                    "CMYK": (200, 10, (x * y) % 255, 0)}[mode])
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85, progressive=progressive)
    return out.getvalue()


def _noise_jpeg(width, height):
    """A JPEG of noise at full quality: large for its size."""
    import random
    from PIL import Image
    rng = random.Random(7)
    out = io.BytesIO()
    Image.frombytes("RGB", (width, height), bytes(rng.getrandbits(8) for _ in range(width * height * 3))).save(
        out, "JPEG", quality=100)
    return out.getvalue()


def _with_segment(data: bytes, marker: int, payload: bytes) -> bytes:
    """``data`` with an application segment inserted right after the start-of-image marker."""
    return data[:2] + bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload + data[2:]


def _undecodable(data: bytes) -> bytes:
    """``data`` with its first Huffman table's code counts zeroed: every segment still walks and the header still
    opens, but the picture cannot be decoded."""
    i = 2
    while data[i + 1] != 0xC4:
        i += 2 + ((data[i + 2] << 8) | data[i + 3])
    return data[:i + 5] + bytes(16) + data[i + 21:]


def _png(width=1600, height=1200):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (width, height), (10, 20, 30)).save(out, "PNG")
    return out.getvalue()


def _exif_with_location():
    from PIL import Image
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"                           # Make
    exif[0x8825] = {1: "N", 2: (40.0, 1.0, 2.0)}         # the GPS block
    return exif


DISPLAY = _jpeg(1600, 1200)
THUMB = _jpeg(640, 480)


class Store:
    """The object store, in memory. ``name`` is a real store's, so the retention job counts its deletes."""

    def __init__(self):
        self.objects, self.uploads, self.reads, self.deleted = {}, [], [], []
        self.stat_none = False           # a store that cannot tell (the local stub)
        self.stat_answer = None          # else, when set: this answer, or this error raised
        self.fetch_answer = None
        self.fetched = []                # the keys whose bytes were read

    def name(self):
        return "s3_compatible"

    def prepare_upload(self, *, key, mime, byte_size, ttl_minutes=15, signed_length=None):
        self.uploads.append({"key": key, "mime": mime, "byte_size": byte_size, "ttl": ttl_minutes,
                             "signed_length": signed_length})
        expires = (datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)).isoformat()
        return storage.UploadIntent(media_id="store-side-id", upload_url=f"https://store.test/put/{key}?signed",
                                    upload_method="PUT", public_url=f"https://public.test/{key}", storage_key=key,
                                    expires_at=expires)

    def prepare_read(self, *, key, ttl_minutes=15):
        self.reads.append((key, ttl_minutes))
        return f"https://store.test/get/{key}?ttl={ttl_minutes}&n={len(self.reads)}"

    def public_url_for(self, key):
        return f"https://public.test/{key}"

    async def stat(self, key):
        await asyncio.sleep(0.02)        # a real store answers later: concurrent confirmations overlap here
        if self.stat_none:
            return None
        if self.stat_answer is not None:
            if isinstance(self.stat_answer, Exception):
                raise self.stat_answer
            return self.stat_answer
        if key not in self.objects:
            return {"exists": False}
        data, content_type = self.objects[key]
        return {"exists": True, "size": len(data), "content_type": content_type, "etag": f'"{len(data)}-{data[-8:].hex()}"'}

    async def fetch(self, key):
        self.fetched.append(key)
        if self.fetch_answer is not None:
            if isinstance(self.fetch_answer, Exception):
                raise self.fetch_answer
            return self.fetch_answer
        return self.objects.get(key, (None, None))[0]

    async def delete(self, key):
        self.deleted.append(key)
        self.objects.pop(key, None)

    def put(self, intent, name, data, content_type="image/jpeg"):
        """What the browser does with the intent's link for one copy."""
        key = next(u["key"] for u in self.uploads if u["key"] in intent["uploads"][name]["upload_url"])
        self.objects[key] = (data, content_type)
        return key


async def _writer(db, user, subject_id):
    WRITER["calls"].append((user["id"], subject_id))
    if WRITER["refuse"] is not None:
        raise WRITER["refuse"]
    if subject_id == "missing":
        raise HTTPException(404, "Widget not found")
    return ma.Subject(subject_id=subject_id, barn_id="barn-w", horse_id=None)


async def _on_current_changed(db, subject, *, session, media_changed):
    HOOK["calls"].append(subject.subject_id)
    if HOOK["raise"] is not None:
        raise HOOK["raise"]
    return subject.subject_id == "typed"     # whether a typed address was cleared


def _spec(**over):
    fields = dict(
        subject_type="widget", slot="cover", kind="image", storage_kind="horse_photo", single=True,
        renditions=(ma.Rendition("display", frozenset({"image/jpeg"}), 2 * MB, 2048),
                    ma.Rendition("thumb", frozenset({"image/jpeg"}), 400 * KB, 800)),
        statement=STATEMENT, enabled=lambda: SWITCH["on"], writer=_writer, audit_action="widget.cover",
        audit_resource_type="widget_cover", on_current_changed=_on_current_changed)
    return ma.Spec(**{**fields, **over})


SPEC = _spec()
ANN = {"id": "u-ann", "role": "barn_manager", "barn_id": "barn-w", "full_name": "Ann"}
BEA = {"id": "u-bea", "role": "trainer", "barn_id": "barn-w", "full_name": "Bea"}


def _files(display=DISPLAY, thumb=THUMB, changes=None):
    files = {"display": {"mime_type": "image/jpeg", "byte_size": len(display), "width": 1600, "height": 1200},
             "thumb": {"mime_type": "image/jpeg", "byte_size": len(thumb), "width": 640, "height": 480}}
    for name, change in (changes or {}).items():
        files[name] = {**files[name], **change}
    return files


@pytest.fixture
def world(mongo_url, _require_mongo, monkeypatch):
    """``world(scenario)`` runs ``scenario(db, store)`` on a fresh database with the store in place."""
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.delenv("COMMS_FEATURES", raising=False)          # the checks never depend on verified_uploads
    store = Store()
    monkeypatch.setattr("storage.get_provider", lambda: store)
    WRITER.update(refuse=None, calls=[])
    HOOK.update({"calls": [], "raise": None})
    SWITCH["on"] = True
    ma.reset_link_cache()

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_media_attachments_test_" + uuid.uuid4().hex]
            try:
                await ma.ensure_indexes(db)
                await scenario(db, store)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def _intent(db, user=ANN, subject="w-1", files=None, statement_key=STATEMENT.key, spec=SPEC):
    return await ma.create_intent(db, user, spec, subject, files or _files(), statement_key=statement_key)


async def _uploaded(db, store, user=ANN, subject="w-1", spec=SPEC):
    intent = await _intent(db, user, subject, spec=spec)
    store.put(intent, "display", DISPLAY)
    store.put(intent, "thumb", THUMB)
    return intent


async def _rows(db, **query):
    return await db[ma.COLLECTION].find(query, {"_id": 0}).sort([("media_id", 1), ("rendition", 1)]).to_list(None)


async def _refused(call, status):
    with pytest.raises(HTTPException) as caught:
        await call
    assert caught.value.status_code == status, caught.value.detail
    return caught.value.detail


# ---- the switch ----

def test_with_the_switch_off_every_function_answers_404_and_writes_nothing(world):
    async def scenario(db, store):
        intent = await _uploaded(db, store)
        SWITCH["on"] = False
        before = await _rows(db)
        WRITER["calls"].clear()
        for call in (_intent(db), ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"]), ma.remove(db, ANN, SPEC, "w-1")):
            await _refused(call, 404)
        assert await ma.links_for(db, SPEC, ["w-1"], "display") == {}
        assert WRITER["calls"] == [] and await _rows(db) == before and store.reads == []
    world(scenario)


# ---- the rule first ----

def test_the_rule_runs_before_any_row_or_link_and_its_refusal_is_the_answer(world):
    async def scenario(db, store):
        intent = await _uploaded(db, store)
        WRITER["refuse"] = HTTPException(403, "Only barn management may do this")
        uploads_before = len(store.uploads)
        assert await _refused(_intent(db), 403) == "Only barn management may do this"
        assert len(store.uploads) == uploads_before and len(await _rows(db)) == 2
        await _refused(ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"]), 403)
        assert {r["status"] for r in await _rows(db)} == {ma.STATUS_PENDING}
        await _refused(ma.remove(db, ANN, SPEC, "w-1"), 403)
        assert store.reads == [] and HOOK["calls"] == []
    world(scenario)


def test_a_subject_the_rule_cannot_find_is_its_404(world):
    async def scenario(db, store):
        assert await _refused(_intent(db, subject="missing"), 404) == "Widget not found"
        assert await _rows(db) == []
    world(scenario)


# ---- the intent ----

def test_an_intent_answers_two_signed_links_and_stores_two_pending_rows(world):
    async def scenario(db, store):
        intent = await _intent(db)
        assert set(intent) == {"media_id", "expires_at", "uploads"}
        assert set(intent["uploads"]) == {"display", "thumb"}
        for upload in intent["uploads"].values():
            assert set(upload) == {"upload_url", "upload_method", "mime_type", "expires_at"}
            assert upload["upload_method"] == "PUT" and upload["mime_type"] == "image/jpeg"
        # The links sign the type and the exact length, whatever verified_uploads says, for 15 minutes.
        assert sorted((u["signed_length"], u["mime"], u["ttl"]) for u in store.uploads) == sorted(
            [(len(DISPLAY), "image/jpeg", 15), (len(THUMB), "image/jpeg", 15)])
        rows = await _rows(db)
        assert [r["rendition"] for r in rows] == ["display", "thumb"]
        for row in rows:
            assert (row["status"], row["media_id"], row["subject_type"], row["subject_id"], row["slot"]) == (
                ma.STATUS_PENDING, intent["media_id"], "widget", "w-1", "cover")
            assert (row["kind"], row["provider"], row["single"], row["barn_id"]) == ("image", "object_store", True, "barn-w")
            assert row["storage_provider"] == "s3_compatible" and row["storage_key"]
            assert (row["uploaded_by_user_id"], row["uploaded_by_role"], row["statement_key"]) == (
                "u-ann", "barn_manager", "fine_v1")
            assert row["created_at"] and "archived_at" not in row
        assert "public.test" not in repr(intent)
    world(scenario)


@pytest.mark.parametrize("statement_key", [None, "", "fine_v0", "FINE_V1"])
def test_an_intent_without_the_current_statement_is_refused(world, statement_key):
    async def scenario(db, store):
        detail = await _refused(_intent(db, statement_key=statement_key), 422)
        assert detail["code"] == "statement_required"
        assert detail["statement"] == {"key": "fine_v1", "text": "This picture is fine."}
        assert await _rows(db) == [] and store.uploads == []
    world(scenario)


TOO_LARGE = "This photo's file is too large to save. Choose another photo."


@pytest.mark.parametrize("name, change, words", [
    ("display", {"mime_type": "image/png"}, "This file type is not accepted here. Use a JPEG file."),
    ("thumb", {"mime_type": "image/heic"}, "This file type is not accepted here. Use a JPEG file."),
    ("display", {"byte_size": 0}, "This file is empty. Choose the file again."),
    ("display", {"byte_size": 2 * MB + 1}, TOO_LARGE),
    ("thumb", {"byte_size": 400 * KB + 1}, TOO_LARGE),
    ("display", {"byte_size": 9 * MB}, TOO_LARGE),
    ("display", {"width": 2049, "height": 1000}, "This photo is larger than 2048 pixels on its long edge. Choose the photo again."),
    ("thumb", {"width": 600, "height": 801}, "This photo is larger than 800 pixels on its long edge. Choose the photo again."),
], ids=["png display", "heic thumb", "empty", "display over its cap", "thumb over its cap", "over storage's 8 MB",
        "display edge", "thumb edge"])
def test_an_intent_for_a_file_that_cannot_be_kept_is_refused_with_its_sentence(world, name, change, words):
    async def scenario(db, store):
        assert await _refused(_intent(db, files=_files(changes={name: change})), 400) == words
        assert await _rows(db) == [] and store.uploads == []
    world(scenario)


@pytest.mark.parametrize("files", [
    {"display": _files()["display"]},
    {**_files(), "original": {"mime_type": "image/jpeg", "byte_size": 10, "width": 10, "height": 10}},
], ids=["a copy missing", "an extra copy"])
def test_an_intent_must_name_exactly_the_record_types_copies(world, files):
    async def scenario(db, store):
        assert await _refused(_intent(db, files=files), 422) == "Send one file for each of: display, thumb."
        assert await _rows(db) == []
    world(scenario)


def test_a_new_intent_retires_the_same_persons_earlier_pending_one_and_no_one_elses(world):
    async def scenario(db, store):
        first = await _intent(db)
        others = await _intent(db, user=BEA)
        elsewhere = await _intent(db, subject="w-2")
        second = await _intent(db)
        status = {}
        for row in await _rows(db):
            status.setdefault(row["media_id"], set()).add(row["status"])
        assert status[first["media_id"]] == {ma.STATUS_WITHDRAWN}
        for kept in (second, others, elsewhere):
            assert status[kept["media_id"]] == {ma.STATUS_PENDING}
        withdrawn = await _rows(db, media_id=first["media_id"])
        assert all(r["archived_at"] and r["archived_by"] == "u-ann" for r in withdrawn)   # the 30-day purge takes them
        await _refused(ma.confirm(db, ANN, SPEC, "w-1", first["media_id"]), 409)
    world(scenario)


# ---- confirm ----

def test_confirm_makes_the_photo_current_and_answers_its_view_without_a_key_or_lasting_address(world):
    async def scenario(db, store):
        intent = await _uploaded(db, store)
        view = await ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"])
        rows = await _rows(db)
        assert {r["status"] for r in rows} == {ma.STATUS_CURRENT} and all(r["confirmed_at"] for r in rows)
        assert {r["rendition"]: (r["width"], r["height"], r["byte_size"]) for r in rows} == {
            "display": (1600, 1200, len(DISPLAY)), "thumb": (640, 480, len(THUMB))}
        assert all(r.get("etag") for r in rows)                 # tells the checked object from a later one
        assert set(view) == {"media_id", "kind", "source", "url", "thumb_url", "width", "height", "uploaded_at"}
        assert (view["media_id"], view["kind"], view["source"], view["width"], view["height"]) == (
            intent["media_id"], "image", "uploaded", 1600, 1200)
        assert view["url"].startswith("https://store.test/get/") and view["thumb_url"] != view["url"]
        values = set(map(str, view.values()))
        assert not values & {r["storage_key"] for r in rows}
        assert not any(word in str(view) for word in ("public.test", "s3_compatible", "object_store"))
        assert HOOK["calls"] == ["w-1"]
    world(scenario)


def test_only_the_person_who_started_an_upload_confirms_it(world):
    async def scenario(db, store):
        intent = await _uploaded(db, store)
        assert await _refused(ma.confirm(db, BEA, SPEC, "w-1", intent["media_id"]), 403) == \
            "Only the person who started this upload can confirm it."
        assert {r["status"] for r in await _rows(db)} == {ma.STATUS_PENDING} and HOOK["calls"] == []
    world(scenario)


def test_an_unknown_upload_or_one_for_another_subject_is_not_found(world):
    async def scenario(db, store):
        intent = await _uploaded(db, store)
        assert await _refused(ma.confirm(db, ANN, SPEC, "w-1", "med_unknown"), 404) == "This photo upload was not found."
        await _refused(ma.confirm(db, ANN, SPEC, "w-2", intent["media_id"]), 404)
        await _refused(ma.confirm(db, ANN, _spec(slot="banner"), "w-1", intent["media_id"]), 404)
        assert {r["status"] for r in await _rows(db)} == {ma.STATUS_PENDING}
    world(scenario)


def test_confirming_twice_is_one_photo(world):
    async def scenario(db, store):
        intent = await _uploaded(db, store)
        first = await ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"])
        again = await ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"])
        assert again["media_id"] == first["media_id"]
        assert len(await _rows(db, status=ma.STATUS_CURRENT)) == 2 and HOOK["calls"] == ["w-1"]
        assert await db.audit_log.count_documents({"action": "widget.cover.set"}) == 1
    world(scenario)


def test_the_same_upload_confirmed_four_times_at_once_is_one_photo(world):
    async def scenario(db, store):
        intent = await _uploaded(db, store)
        answers = await asyncio.gather(*(ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"]) for _ in range(4)),
                                       return_exceptions=True)
        assert all(isinstance(a, dict) and a["media_id"] == intent["media_id"] for a in answers), answers
        assert len(await _rows(db, status=ma.STATUS_CURRENT)) == 2
        assert await db.audit_log.count_documents({"action": "widget.cover.set"}) == 1
    world(scenario)


def _display_as(data, content_type="image/jpeg"):
    def prepare(store, intent):
        store.put(intent, "display", data, content_type)
    return prepare


def _then(prepare, **store_answers):
    def both(store, intent):
        prepare(store, intent)
        for name, value in store_answers.items():
            setattr(store, name, value)
    return both


# case -> (the display bytes the intent declares, what the store holds or answers, status, detail).
# Each leaves both rows pending and nothing current.
REFUSALS = {
    "the store cannot verify": (DISPLAY, _then(_display_as(DISPLAY), stat_none=True), 409, CANNOT_VERIFY),
    "not uploaded yet": (DISPLAY, lambda store, intent: None, 409, NOT_FINISHED),
    "the store failed": (DISPLAY, _then(_display_as(DISPLAY), stat_answer=RuntimeError("unreachable")), 503, CHECK_LATER),
    "another size": (DISPLAY, _display_as(DISPLAY + b"\x00"), 409, MISMATCH),
    "another type": (DISPLAY, _display_as(DISPLAY, "image/png"), 409, MISMATCH),
    "the bytes read are not the size the store said": (
        DISPLAY, _then(_display_as(DISPLAY), fetch_answer=DISPLAY + b"\xff\xd9"), 409, MISMATCH),
    "no bytes to read": (DISPLAY, _then(_display_as(DISPLAY), fetch_answer=b""), 503, CHECK_LATER),
    "the read failed": (DISPLAY, _then(_display_as(DISPLAY), fetch_answer=RuntimeError("timed out")), 503, CHECK_LATER),
    "png bytes": (_png(), _display_as(_png()), 409, NOT_A_PHOTO),
    "a cut-short jpeg": (DISPLAY[: len(DISPLAY) // 2], _display_as(DISPLAY[: len(DISPLAY) // 2]), 409, NOT_A_PHOTO),
    "text behind a jpeg signature": ((b"\xff\xd8\xff" + b"words, not a photo " * 40),
                                     _display_as(b"\xff\xd8\xff" + b"words, not a photo " * 40), 409, NOT_A_PHOTO),
    "bytes after the end of the image": (DISPLAY + b"<?php echo 1; ?>", _display_as(DISPLAY + b"<?php echo 1; ?>"), 409,
                                         NOT_A_PHOTO),
    "an exif block": (_jpeg(exif=_exif_with_location()), _display_as(_jpeg(exif=_exif_with_location())), 409, NOT_A_PHOTO),
    "an xmp block": (_with_segment(DISPLAY, 0xE1, b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta/>"),
                     _display_as(_with_segment(DISPLAY, 0xE1, b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta/>")), 409,
                     NOT_A_PHOTO),
    "an iptc block": (_with_segment(DISPLAY, 0xED, b"Photoshop 3.0\x008BIM\x04\x04\x00\x00\x00\x00\x00\x00"),
                      _display_as(_with_segment(DISPLAY, 0xED, b"Photoshop 3.0\x008BIM\x04\x04\x00\x00\x00\x00\x00\x00")),
                      409, NOT_A_PHOTO),
    "another width than declared": (_jpeg(1599, 1200), _display_as(_jpeg(1599, 1200)), 409, NOT_A_PHOTO),
    "a cmyk jpeg": (_jpeg_as("CMYK"), _display_as(_jpeg_as("CMYK")), 409, NOT_A_PHOTO),
    "a jpeg that does not decode": (_undecodable(DISPLAY), _display_as(_undecodable(DISPLAY)), 409, NOT_A_PHOTO),
}


@pytest.mark.parametrize("case", sorted(REFUSALS))
def test_each_check_refuses_and_leaves_the_rows_pending_with_nothing_current(world, case):
    declared, prepare, status, detail = REFUSALS[case]

    async def scenario(db, store):
        intent = await _intent(db, files=_files(display=declared))
        store.put(intent, "thumb", THUMB)
        prepare(store, intent)
        assert await _refused(ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"]), status) == detail
        assert {r["status"] for r in await _rows(db)} == {ma.STATUS_PENDING}
        assert HOOK["calls"] == [] and await db.audit_log.count_documents({"action": "widget.cover.set"}) == 0
    world(scenario)


@pytest.mark.parametrize("rendition, width, height", [("display", 2100, 1200), ("thumb", 1000, 750)])
def test_confirm_refuses_a_copy_over_its_long_edge_even_when_its_row_says_that_size(world, rendition, width, height):
    """The intent refuses the size first; confirm checks the file itself, so a row that names it does not let it in."""
    async def scenario(db, store):
        big = _jpeg(width, height)
        intent = await _intent(db)
        store.put(intent, "display", big if rendition == "display" else DISPLAY)
        store.put(intent, "thumb", big if rendition == "thumb" else THUMB)
        await db[ma.COLLECTION].update_one({"media_id": intent["media_id"], "rendition": rendition},
                                           {"$set": {"width": width, "height": height, "byte_size": len(big)}})
        assert await _refused(ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"]), 409) == NOT_A_PHOTO
        assert await _rows(db, status=ma.STATUS_CURRENT) == []
    world(scenario)


@pytest.mark.parametrize("mode, progressive", [("RGB", True), ("L", False), ("L", True)],
                         ids=["progressive colour", "grey", "progressive grey"])
def test_a_grey_or_progressive_jpeg_is_a_photo(world, mode, progressive):
    async def scenario(db, store):
        shown = _jpeg_as(mode, progressive=progressive)
        intent = await _intent(db, files=_files(display=shown))
        store.put(intent, "display", shown)
        store.put(intent, "thumb", THUMB)
        await ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"])
        assert {r["status"] for r in await _rows(db)} == {ma.STATUS_CURRENT}
    world(scenario)


def test_confirm_refuses_a_copy_over_its_bytes_even_when_its_row_says_that_size(world):
    """The intent refuses the size first; confirm checks what the store holds, so a row that names it does not let it
    in."""
    async def scenario(db, store):
        big = _noise_jpeg(640, 480)
        assert len(big) > SPEC.renditions[-1].max_bytes
        intent = await _intent(db)
        store.put(intent, "display", DISPLAY)
        store.put(intent, "thumb", big)
        await db[ma.COLLECTION].update_one({"media_id": intent["media_id"], "rendition": "thumb"},
                                           {"$set": {"byte_size": len(big)}})
        assert await _refused(ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"]), 409) == MISMATCH
        assert await _rows(db, status=ma.STATUS_CURRENT) == []
    world(scenario)


def test_a_stored_copy_of_another_size_is_refused_before_its_bytes_are_read(world):
    """The store's size is compared first, so an object that is not the size the intent named is never fetched."""
    async def scenario(db, store):
        intent = await _intent(db)
        store.put(intent, "display", DISPLAY + bytes(KB))
        store.put(intent, "thumb", THUMB)
        assert await _refused(ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"]), 409) == MISMATCH
        assert store.fetched == []
    world(scenario)


def test_the_checks_run_with_verified_uploads_on_as_off(world, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "verified_uploads")

    async def scenario(db, store):
        located = _jpeg(exif=_exif_with_location())
        intent = await _intent(db, files=_files(display=located))
        store.put(intent, "display", located)
        store.put(intent, "thumb", THUMB)
        assert await _refused(ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"]), 409) == NOT_A_PHOTO
    world(scenario)


def test_a_confirm_after_the_sweep_claimed_the_upload_is_refused(world):
    async def scenario(db, store):
        intent = await _uploaded(db, store)
        await db[ma.COLLECTION].update_many({"media_id": intent["media_id"]},
                                            {"$set": {"status": retention.STATUS_UPLOAD_ABANDONED}})
        assert await _refused(ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"]), 409) == \
            "This upload can no longer be confirmed. Choose the photo again."
    world(scenario)


def test_a_refusal_inside_the_transaction_leaves_everything_as_it_was(world):
    async def scenario(db, store):
        first = await _uploaded(db, store)
        await ma.confirm(db, ANN, SPEC, "w-1", first["media_id"])
        second = await _uploaded(db, store)
        HOOK["raise"] = HTTPException(409, {"code": "merged", "message": "Merged meanwhile"})
        assert (await _refused(ma.confirm(db, ANN, SPEC, "w-1", second["media_id"]), 409))["code"] == "merged"
        assert {r["media_id"] for r in await _rows(db, status=ma.STATUS_CURRENT)} == {first["media_id"]}
        assert {r["status"] for r in await _rows(db, media_id=second["media_id"])} == {ma.STATUS_PENDING}
    world(scenario)


# ---- replace, remove, and one current at a time ----

def test_a_new_photo_retires_the_earlier_one_in_the_same_transaction(world):
    async def scenario(db, store):
        first = await _uploaded(db, store)
        await ma.confirm(db, ANN, SPEC, "w-1", first["media_id"])
        second = await _uploaded(db, store, user=BEA)
        await ma.confirm(db, BEA, SPEC, "w-1", second["media_id"])
        old = await _rows(db, media_id=first["media_id"])
        assert {r["status"] for r in old} == {ma.STATUS_REPLACED}
        assert all(r["archived_at"] and r["archived_by"] == "u-bea" and r["replaced_by_media_id"] == second["media_id"]
                   for r in old)
        assert {r["media_id"] for r in await _rows(db, status=ma.STATUS_CURRENT)} == {second["media_id"]}
        replaced = await db.audit_log.find_one({"action": "widget.cover.replaced"}, {"_id": 0})
        assert replaced["resource_id"] == first["media_id"]
    world(scenario)


def test_two_different_photos_confirmed_at_once_leave_one_current(world):
    async def scenario(db, store):
        mine = await _uploaded(db, store)
        hers = await _uploaded(db, store, user=BEA)
        answers = await asyncio.gather(ma.confirm(db, ANN, SPEC, "w-1", mine["media_id"]),
                                       ma.confirm(db, BEA, SPEC, "w-1", hers["media_id"]), return_exceptions=True)
        assert all(isinstance(a, dict) for a in answers), answers
        current = await _rows(db, status=ma.STATUS_CURRENT)
        assert len(current) == 2 and len({r["media_id"] for r in current}) == 1
        assert len(await _rows(db, status=ma.STATUS_REPLACED)) == 2
    world(scenario)


def test_remove_archives_the_photo_and_no_link_is_made_for_it_again(world):
    async def scenario(db, store):
        intent = await _uploaded(db, store)
        await ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"])
        assert await ma.remove(db, BEA, SPEC, "w-1") == {"removed": True}
        rows = await _rows(db)
        assert {r["status"] for r in rows} == {ma.STATUS_REMOVED}
        assert all(r["archived_at"] and r["archived_by"] == "u-bea" for r in rows)
        ma.reset_link_cache()
        reads = len(store.reads)
        assert await ma.links_for(db, SPEC, ["w-1"], "display") == {}
        assert len(store.reads) == reads
        assert await db.audit_log.count_documents({"action": "widget.cover.removed"}) == 1
    world(scenario)


def test_remove_with_nothing_to_remove_answers_the_same_and_records_nothing(world):
    async def scenario(db, store):
        assert await ma.remove(db, ANN, SPEC, "w-1") == {"removed": False}
        assert await db.audit_log.count_documents({"action": "widget.cover.removed"}) == 0
    world(scenario)


def test_remove_with_only_a_typed_address_clears_it(world):
    async def scenario(db, store):
        assert await ma.remove(db, ANN, SPEC, "typed") == {"removed": True}
        assert HOOK["calls"] == ["typed"]
        row = await db.audit_log.find_one({"action": "widget.cover.removed"}, {"_id": 0})
        assert row["metadata"]["had_typed_address"] is True and row["metadata"]["media_ids"] == []
    world(scenario)


# ---- the links ----

def test_links_for_gives_only_current_rows_of_the_named_subjects_slot_and_record_type(world):
    async def scenario(db, store):
        mine = await _uploaded(db, store)
        await ma.confirm(db, ANN, SPEC, "w-1", mine["media_id"])
        await _uploaded(db, store)                                       # a newer upload, still pending
        other = await _uploaded(db, store, subject="w-2")
        await ma.confirm(db, ANN, SPEC, "w-2", other["media_id"])     # current, but not asked for
        banner = _spec(slot="banner")
        theirs = await _uploaded(db, store, spec=banner)
        await ma.confirm(db, ANN, banner, "w-1", theirs["media_id"])    # current, in another slot
        await db[ma.COLLECTION].insert_many([
            {"id": "gadget-row", "media_id": "med_gadget", "subject_type": "gadget", "subject_id": "w-1",
             "slot": "cover", "rendition": "display", "status": ma.STATUS_CURRENT, "single": True, "kind": "image",
             "provider": "object_store", "storage_key": "k/gadget.jpg", "width": 10, "height": 10},
            {"id": "video-row", "media_id": "med_video", "subject_type": "widget", "subject_id": "w-3",
             "slot": "cover", "rendition": "display", "status": ma.STATUS_CURRENT, "single": True, "kind": "video",
             "provider": "video_service"},
            # Each with a key, so only its kind, or only its store, keeps it out.
            {"id": "kind-row", "media_id": "med_kind", "subject_type": "widget", "subject_id": "w-4",
             "slot": "cover", "rendition": "display", "status": ma.STATUS_CURRENT, "single": True, "kind": "video",
             "provider": "object_store", "storage_key": "k/kind.mp4", "width": 10, "height": 10},
            {"id": "store-row", "media_id": "med_store", "subject_type": "widget", "subject_id": "w-5",
             "slot": "cover", "rendition": "display", "status": ma.STATUS_CURRENT, "single": True, "kind": "image",
             "provider": "video_service", "storage_key": "k/store.jpg", "width": 10, "height": 10},
        ])
        ma.reset_link_cache()
        reads = len(store.reads)
        links = await ma.links_for(db, SPEC, ["w-1", "w-3", "w-4", "w-5", "w-9"], "display")
        assert set(links) == {"w-1"} and links["w-1"]["media_id"] == mine["media_id"]
        # A link is made for each row the query finds, so one read means no other row was found, whatever its order.
        assert len(store.reads) == reads + 1
        assert set(links["w-1"]) == {"media_id", "kind", "url", "width", "height", "uploaded_at"}
        thumbs = await ma.links_for(db, SPEC, ["w-1"], "thumb")
        assert (thumbs["w-1"]["width"], thumbs["w-1"]["height"]) == (640, 480)
        assert thumbs["w-1"]["url"] != links["w-1"]["url"]
        gadget = await ma.links_for(db, _spec(subject_type="gadget"), ["w-1"], "display")
        assert gadget["w-1"]["media_id"] == "med_gadget"
    world(scenario)


def test_a_link_lasts_fifteen_minutes_and_is_reused_only_while_ten_or_more_remain(world, monkeypatch):
    clock = {"now": datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)}

    async def scenario(db, store):
        intent = await _uploaded(db, store)
        await ma.confirm(db, ANN, SPEC, "w-1", intent["media_id"])
        monkeypatch.setattr(ma, "now_utc", lambda: clock["now"])
        ma.reset_link_cache()
        before = len(store.reads)
        first = (await ma.links_for(db, SPEC, ["w-1"], "display"))["w-1"]["url"]
        assert store.reads[-1][1] == 15 and len(store.reads) == before + 1
        clock["now"] += timedelta(minutes=5)                          # ten minutes left: reused
        assert (await ma.links_for(db, SPEC, ["w-1"], "display"))["w-1"]["url"] == first
        assert len(store.reads) == before + 1
        clock["now"] += timedelta(seconds=1)                          # under ten left: a fresh one
        fresh = (await ma.links_for(db, SPEC, ["w-1"], "display"))["w-1"]["url"]
        assert fresh != first and len(store.reads) == before + 2
    world(scenario)


def test_the_link_cache_keeps_a_bounded_number_of_links(world, monkeypatch):
    monkeypatch.setattr(ma, "LINK_CACHE_SIZE", 3)

    async def scenario(db, store):
        for index in range(5):
            ma.read_link(f"k/{index}.jpg")
        assert len(ma._LINKS) == 3 and "k/0.jpg" not in ma._LINKS and "k/4.jpg" in ma._LINKS
    world(scenario)


# ---- the audit rows ----

def test_the_audit_rows_name_the_media_and_never_a_link_a_key_or_an_address(world):
    async def scenario(db, store):
        first = await _uploaded(db, store, subject="typed")
        await ma.confirm(db, ANN, SPEC, "typed", first["media_id"])
        second = await _uploaded(db, store, subject="typed")
        await ma.confirm(db, ANN, SPEC, "typed", second["media_id"])
        await ma.remove(db, ANN, SPEC, "typed")
        rows = await db.audit_log.find({"action": {"$regex": "^widget\\.cover\\."}}, {"_id": 0}).to_list(None)
        assert sorted(r["action"] for r in rows) == sorted(
            ["widget.cover.upload_intent"] * 2 + ["widget.cover.set"] * 2 + ["widget.cover.replaced", "widget.cover.removed"])
        keys = [r["storage_key"] for r in await _rows(db)]
        for row in rows:
            assert row["resource_type"] == "widget_cover" and row["barn_id"] == "barn-w"
            text = repr(row)
            assert "http" not in text and not any(key in text for key in keys)
        set_row = next(r for r in rows if r["action"] == "widget.cover.set" and r["resource_id"] == second["media_id"])
        meta = set_row["metadata"]
        assert meta["subject_id"] == "typed" and meta["media_ids"] == [second["media_id"]]
        assert meta["replaced_media_ids"] == [first["media_id"]]
        assert meta["sizes"] == {"display": len(DISPLAY), "thumb": len(THUMB)}
        assert meta["uploader_role"] == "barn_manager" and meta["had_typed_address"] is True
    world(scenario)


# ---- purge_subject ----

def test_purge_subject_archives_every_row_of_a_deleted_record_whatever_the_switch(world):
    async def scenario(db, store):
        current = await _uploaded(db, store)
        await ma.confirm(db, ANN, SPEC, "w-1", current["media_id"])
        await _uploaded(db, store)
        SWITCH["on"] = False
        assert await ma.purge_subject(db, SPEC, "w-1", actor=ANN) == 4
        rows = await _rows(db, subject_id="w-1")
        assert {r["status"] for r in rows} == {ma.STATUS_REMOVED} and all(r["archived_at"] for r in rows)
    world(scenario)


# ---- retention ----

def _week_ago():
    return (datetime.now(timezone.utc) - timedelta(days=retention.ABANDONED_UPLOAD_DAYS + 1)).isoformat()


def _month_ago():
    return (datetime.now(timezone.utc) - timedelta(days=retention.SOFT_DELETE_RECOVERY_DAYS + 1)).isoformat()


@pytest.fixture
def sweeping(monkeypatch):
    from audit_test_support import fake_audit_store
    fake_audit_store(monkeypatch)
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.setenv("RETENTION_JOB_APPLY", "true")


def test_the_sweep_removes_a_week_old_pending_photo_object_first_then_its_rows(world, sweeping):
    async def scenario(db, store):
        old = await _uploaded(db, store)
        fresh = await _uploaded(db, store, subject="w-2")
        await db[ma.COLLECTION].update_many({"media_id": old["media_id"]}, {"$set": {"created_at": _week_ago()}})
        keys = [r["storage_key"] for r in await _rows(db, media_id=old["media_id"])]
        run = await retention.run_retention_job(db, apply=True)
        swept = run["phases"]["abandoned_uploads"]["collections"][ma.COLLECTION]
        assert (swept["purged"], swept["objects_deleted"]) == (2, 2)
        assert sorted(store.deleted) == sorted(keys)
        assert await _rows(db, media_id=old["media_id"]) == []
        assert len(await _rows(db, media_id=fresh["media_id"])) == 2
    world(scenario)


def test_the_purge_removes_an_archived_photo_object_first_then_its_rows(world, sweeping):
    async def scenario(db, store):
        first = await _uploaded(db, store)
        await ma.confirm(db, ANN, SPEC, "w-1", first["media_id"])
        await ma.remove(db, ANN, SPEC, "w-1")
        await db[ma.COLLECTION].update_many({}, {"$set": {"archived_at": _month_ago()}})
        keys = [r["storage_key"] for r in await _rows(db)]
        run = await retention.run_retention_job(db, apply=True)
        purged = run["phases"]["soft_delete_recovery_expired"]["collections"][ma.COLLECTION]
        assert (purged["purged"], purged["objects_deleted"]) == (2, 2)
        assert sorted(store.deleted) == sorted(keys) and await _rows(db) == []
    world(scenario)


def test_a_hold_on_the_uploader_keeps_the_rows_and_the_objects(world, sweeping):
    async def scenario(db, store):
        removed = await _uploaded(db, store)
        await ma.confirm(db, ANN, SPEC, "w-1", removed["media_id"])
        await ma.remove(db, BEA, SPEC, "w-1")
        await db[ma.COLLECTION].update_many({}, {"$set": {"archived_at": _month_ago()}})
        pending = await _uploaded(db, store, subject="w-2")
        await db[ma.COLLECTION].update_many({"media_id": pending["media_id"]}, {"$set": {"created_at": _week_ago()}})
        await retention.place_legal_hold(db, reference="Notice 2026-77", reason="Dispute",
                                         scope={"user_id": "u-ann"}, placed_by={"id": "u-platform"})
        await retention.run_retention_job(db, apply=True)
        assert len(await _rows(db)) == 4 and store.deleted == []
    world(scenario)


def test_a_row_another_service_holds_is_never_handed_to_the_object_store(world, sweeping):
    """Room for video: a row whose ``provider`` is not the object store is left to that service's own clean-up."""
    async def scenario(db, store):
        await db[ma.COLLECTION].insert_many([
            {"id": "v-pending", "media_id": "med_v1", "subject_type": "widget", "subject_id": "w-1", "slot": "cover",
             "rendition": "display", "kind": "video", "provider": "video_service", "status": ma.STATUS_PENDING,
             "created_at": _week_ago(), "storage_key": "video/uid-1", "storage_provider": "video_service"},
            {"id": "v-removed", "media_id": "med_v2", "subject_type": "widget", "subject_id": "w-1", "slot": "cover",
             "rendition": "display", "kind": "video", "provider": "video_service", "status": ma.STATUS_REMOVED,
             "archived_at": _month_ago(), "storage_key": "video/uid-2", "storage_provider": "video_service"},
        ])
        await retention.run_retention_job(db, apply=True)
        assert store.deleted == [] and len(await _rows(db)) == 2
    world(scenario)


def _soft_delete_queries(monkeypatch):
    """The query the 30-day purge hands over for each soft-delete collection, recorded as it runs."""
    seen = {}
    purge = retention._purge_collection

    async def recording(db, name, query, **kwargs):
        if kwargs.get("phase") == "soft_delete_recovery_expired":
            seen[name] = query
        return await purge(db, name, query, **kwargs)
    monkeypatch.setattr(retention, "_purge_collection", recording)
    return seen


def test_the_purge_joins_the_store_filter_with_and_and_every_other_collection_keeps_its_query(world, sweeping,
                                                                                             monkeypatch):
    """The photo rows' filter is added the way the clinical condition is, with ``$and``; a collection without a
    filter gets exactly the query it had before this change."""
    seen = _soft_delete_queries(monkeypatch)

    async def scenario(db, store):
        run = await retention.run_retention_job(db, apply=False)
        expired = {"archived_at": {"$lte": run["phases"]["soft_delete_recovery_expired"]["cutoff"]}}
        assert seen[ma.COLLECTION] == {"$and": [expired, {"provider": "object_store"}]}
        assert set(seen) == set(retention.SOFT_DELETE_COLLECTIONS)
        for name in set(retention.SOFT_DELETE_COLLECTIONS) - {ma.COLLECTION}:
            clinical = retention.CLINICAL_RECORD_COLLECTIONS.get(name)
            assert seen[name] == ({"$and": [expired, {"$nor": [clinical[1]]}]} if clinical else expired), name
    world(scenario)


def test_a_filter_on_a_clinical_collection_keeps_both_conditions(world, sweeping, monkeypatch):
    """No collection has both today, so one is given a filter here: the filter and the clinical condition are each
    joined to the query with ``$and``, and neither replaces the other."""
    name = next(n for n in retention.SOFT_DELETE_COLLECTIONS if n in retention.CLINICAL_RECORD_COLLECTIONS)
    extra = {"provider": "elsewhere"}
    monkeypatch.setitem(retention.SOFT_DELETE_FILTERS, name, extra)
    seen = _soft_delete_queries(monkeypatch)

    async def scenario(db, store):
        run = await retention.run_retention_job(db, apply=False)
        expired = {"archived_at": {"$lte": run["phases"]["soft_delete_recovery_expired"]["cutoff"]}}
        clinical = retention.CLINICAL_RECORD_COLLECTIONS[name][1]
        assert seen[name] == {"$and": [{"$and": [expired, extra]}, {"$nor": [clinical]}]}
    world(scenario)


# ---- what the piece refuses to describe yet ----

def test_a_spec_for_many_photos_or_for_another_kind_is_refused_until_that_slice_exists():
    with pytest.raises(ValueError, match="one photo per subject and slot"):
        _spec(single=False)
    with pytest.raises(ValueError, match="image"):
        _spec(kind="video")
    with pytest.raises(ValueError, match="rendition"):
        _spec(renditions=())


def test_the_indexes_keep_one_current_photo_per_subject_slot_and_copy(world):
    async def scenario(db, store):
        await ma.ensure_indexes(db)                                       # twice is fine
        info = await db[ma.COLLECTION].index_information()
        assert any(spec.get("unique") and spec.get("partialFilterExpression") == {"status": "current", "single": True}
                   and [k for k, _ in spec["key"]] == ["subject_type", "subject_id", "slot", "rendition"]
                   for spec in info.values())
        keys = {tuple(k for k, _ in spec["key"]) for spec in info.values()}
        assert {("media_id",), ("status", "created_at"), ("subject_type", "subject_id", "slot", "status", "rendition")} <= keys
    world(scenario)
