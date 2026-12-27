"""FF-31-R002 PR C test helpers (B34 controls): a synthetic versioned store, and a scanner's clean answer bound to the
exact bytes the API submitted. Not a test module."""
from __future__ import annotations

import asyncio
import hashlib
import os

import motor.motor_asyncio

import storage
from core import attachment_scan
from core import attachment_scan_evidence as evidence

PDF = b"%PDF-1.4 synthetic farrier note\n"


class VersionedStore(storage.StorageProvider):
    """An S3-like store that keeps every version of an object. ``versioned=False`` names no versions, as a bucket
    without versioning answers."""

    def __init__(self, versioned=True):
        self.objects, self.versioned, self.reads, self.clock = {}, versioned, [], 0

    def name(self):
        return "test_versioned"

    def put(self, key, data, content_type="application/pdf", *, same_second=False):
        """Each put is a second after the last, as S3's Last-Modified counts (one-second resolution), unless
        ``same_second``: then it is within the same second as the store's last put."""
        if not same_second:
            self.clock += 1
        versions = self.objects.setdefault(key, [])
        n = len(versions) + 1
        modified = f"2026-12-08T10:{self.clock // 60:02d}:{self.clock % 60:02d}+00:00"
        versions.append({"data": data, "version": f"v{n}" if self.versioned else None, "type": content_type,
                         "etag": '"' + hashlib.md5(data).hexdigest() + '"', "modified": modified})

    async def fetch(self, key, version_id=None):
        """The key's current bytes, or with ``version_id`` that version's, as S3's ``GetObject VersionId`` reads."""
        self.reads.append(key)
        versions = self.objects.get(key) or []
        if version_id is None:
            return versions[-1]["data"] if versions else None
        found = [v for v in versions if v["version"] == version_id]
        if not found:
            raise LookupError("NoSuchVersion")
        return found[-1]["data"]

    async def stat(self, key):
        if key not in self.objects:
            return {"exists": False}
        o = self.objects[key][-1]
        return {"exists": True, "size": len(o["data"]), "content_type": o["type"], "etag": o["etag"],
                "version_id": o["version"], "last_modified": o["modified"]}

    def prepare_read(self, *, key, ttl_minutes=15, version_id=None):
        return f"https://store.example.test/{key}?signed" + (f"&versionId={version_id}" if version_id else "")

    def prepare_upload(self, **kwargs):
        return storage.LocalDevStorage().prepare_upload(**kwargs)


def record_bound_clean(db, attachment_id, data=PDF):
    """What a scanner bound to the bytes does: the API submits the file's retained object (putting ``data`` there
    first if the store holds nothing), and the scanner answers clean for that submission."""
    store = storage._provider
    assert isinstance(store, VersionedStore), "install a VersionedStore first"
    key = db.message_attachments.find_one({"id": attachment_id})["storage_key"]
    if key not in store.objects:
        store.put(key, data)

    async def go():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            m = client[db.name]
            sub = await evidence.submit(m, attachment_id)
            return await attachment_scan.record_result(m, attachment_id, state="clean", scanner="test-stub",
                                                       submission_id=sub["submission_id"])
        finally:
            client.close()
    return asyncio.run(go())
