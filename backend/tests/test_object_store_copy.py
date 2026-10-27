"""FF-44-R003 / B28 (P3): the copy job copies without deleting, and the daily
reconcile deletes a copy only after its main object has been gone for more
than 7 days. In-memory S3 fake; no network, no MongoDB."""
from __future__ import annotations

import io
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import object_store_copy as osc  # noqa: E402


class _Missing(Exception):
    def __init__(self):
        self.response = {"Error": {"Code": "NoSuchKey"}}


class _Locked(Exception):
    pass


class FakeS3:
    def __init__(self, page_size=2):
        self.objects, self.locked, self.page_size, self.calls = {}, set(), page_size, []

    def put(self, key, body=b"x"):
        self.objects[key] = body

    def list_objects_v2(self, Bucket, ContinuationToken=None):
        keys = sorted(self.objects)
        start = int(ContinuationToken or 0)
        chunk = keys[start:start + self.page_size]
        page = {"Contents": [{"Key": k, "ETag": str(hash(self.objects[k])), "Size": len(self.objects[k])} for k in chunk],
                "IsTruncated": start + self.page_size < len(keys)}
        if page["IsTruncated"]:
            page["NextContinuationToken"] = str(start + self.page_size)
        return page

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise _Missing()
        return {"Body": io.BytesIO(self.objects[Key]), "ContentType": "application/pdf"}

    def put_object(self, Bucket, Key, Body, ContentType=None):
        if Key in self.locked and Key in self.objects:
            raise _Locked()
        self.calls.append(("put", Key))
        self.objects[Key] = Body

    def delete_object(self, Bucket, Key):
        if Key in self.locked:
            raise _Locked()
        self.calls.append(("delete", Key))
        self.objects.pop(Key, None)


NOW = datetime(2026, 10, 27, 12, tzinfo=timezone.utc)


def test_sync_copies_new_and_changed_objects_and_never_deletes():
    main, copy = FakeS3(), FakeS3()
    for k in ("a", "b", "c"):
        main.put(k)
    copy.put("a")
    copy.put("only-in-copy")
    dry = osc.sync(main, "m", copy, "c", apply=False)
    assert dry["to_copy"] == 2 and dry["copied"] == 0 and copy.calls == []
    stats = osc.sync(main, "m", copy, "c", apply=True)
    assert stats == {"main_objects": 3, "already_copied": 1, "to_copy": 2, "copied": 2, "failed": 0}
    assert set(copy.objects) == {"a", "b", "c", "only-in-copy"}
    main.put("b", b"changed")
    assert osc.sync(main, "m", copy, "c", apply=True)["copied"] == 1 and copy.objects["b"] == b"changed"
    assert not any(op == "delete" for op, _ in copy.calls)


def test_a_locked_overwrite_is_counted_as_failed_and_retried():
    main, copy = FakeS3(), FakeS3()
    main.put("k", b"new")
    copy.put("k", b"old")
    copy.locked.add("k")
    assert osc.sync(main, "m", copy, "c", apply=True)["failed"] == 1 and copy.objects["k"] == b"old"


def _world(n_live=20):
    main, copy = FakeS3(), FakeS3()
    for i in range(n_live):
        main.put(f"live-{i}")
        copy.put(f"live-{i}")
    copy.put("deleted-file")
    return main, copy


def test_reconcile_deletes_a_copy_only_after_seven_days_missing():
    main, copy = _world()
    first = osc.reconcile(main, "m", copy, "c", apply=True, now=NOW)
    assert first["newly_missing"] == 1 and first["deleted"] == 0 and "deleted-file" in copy.objects
    assert json.loads(copy.objects[osc.MANIFEST_KEY]) == {"deleted-file": NOW.isoformat()}
    on_day_7 = osc.reconcile(main, "m", copy, "c", apply=True, now=NOW + timedelta(days=7))
    assert on_day_7["deleted"] == 0 and "deleted-file" in copy.objects
    later = osc.reconcile(main, "m", copy, "c", apply=True, now=NOW + timedelta(days=7, hours=1))
    assert later["deleted"] == 1 and "deleted-file" not in copy.objects
    assert json.loads(copy.objects[osc.MANIFEST_KEY]) == {}
    assert all(k.startswith("live-") or k == osc.MANIFEST_KEY for k in copy.objects)


def test_a_key_that_returns_is_forgotten_and_dry_run_changes_nothing():
    main, copy = _world()
    osc.reconcile(main, "m", copy, "c", apply=True, now=NOW)
    main.put("deleted-file")
    back = osc.reconcile(main, "m", copy, "c", apply=True, now=NOW + timedelta(days=1))
    assert back["returned"] == 1 and json.loads(copy.objects[osc.MANIFEST_KEY]) == {}
    main2, copy2 = _world()
    before = dict(copy2.objects)
    osc.reconcile(main2, "m", copy2, "c", apply=False, now=NOW)
    assert copy2.objects == before


def test_a_copy_still_inside_its_lock_is_kept_and_retried():
    main, copy = _world()
    osc.reconcile(main, "m", copy, "c", apply=True, now=NOW)
    copy.locked.add("deleted-file")
    result = osc.reconcile(main, "m", copy, "c", apply=True, now=NOW + timedelta(days=8))
    assert result["failed"] == 1 and "deleted-file" in copy.objects
    assert "deleted-file" in json.loads(copy.objects[osc.MANIFEST_KEY])


def test_an_empty_or_wrong_main_bucket_never_starts_deleting_the_copy():
    main, copy = FakeS3(), _world()[1]
    with pytest.raises(SystemExit, match="refusing"):
        osc.reconcile(main, "m", copy, "c", apply=True, now=NOW)
    assert osc.MANIFEST_KEY not in copy.objects


def test_a_corrupt_manifest_refuses_to_delete():
    main, copy = _world()
    copy.put(osc.MANIFEST_KEY, b'["not", "a", "map"]')
    with pytest.raises(ValueError):
        osc.reconcile(main, "m", copy, "c", apply=True, now=NOW + timedelta(days=30))
    assert "deleted-file" in copy.objects


def test_cli_refuses_a_copy_that_is_the_main_bucket_and_prints_counts_only(capsys):
    env = {f"{side}STORAGE_{k}": v for side in ("", "COPY_") for k, v in
           {"ENDPOINT_URL": "https://acct.r2.example", "ACCESS_KEY_ID": "id", "SECRET_ACCESS_KEY": "secret-value",
            "BUCKET": "same"}.items()}
    with pytest.raises(SystemExit, match="copy bucket is the main bucket"):
        osc.main(["sync", "--store", "files"], env=env)
    env["COPY_STORAGE_BUCKET"] = "copy"
    main, copy = FakeS3(), FakeS3()
    main.put("private/horse-photo.jpg")
    clients = iter([main, copy])
    assert osc.main(["sync", "--store", "files"], env=env, make_client=lambda cfg: next(clients)) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["to_copy"] == 1
    assert "horse-photo" not in out and "secret-value" not in out
