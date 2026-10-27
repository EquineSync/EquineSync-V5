"""FF-44-R003 / B28 (P3): the copy job copies without deleting and keeps the
previous copy before replacing a changed file; the daily reconcile deletes a
copy only after its main file has been gone for more than 7 days. The fake
models R2's time-based bucket lock, LastModified and multipart ETags.
In-memory; no network, no MongoDB."""
from __future__ import annotations

import hashlib
import io
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import object_store_copy as osc  # noqa: E402

T0 = datetime(2026, 10, 27, 12, tzinfo=timezone.utc)


class _Locked(Exception):
    pass


class FakeS3:
    """Objects with LastModified; an optional lock (days) blocks delete and
    overwrite until the object is that old, like an R2 bucket lock."""

    def __init__(self, clock, lock_days=None, page_size=3):
        self.clock, self.lock_days, self.page_size = clock, lock_days, page_size
        self.objects = {}           # key -> (body, etag, modified)

    def put(self, key, body=b"x", multipart=False):
        etag = hashlib.md5(body).hexdigest() + ("-2" if multipart else "")
        self.objects[key] = (body, etag, self.clock())

    def _locked(self, key):
        return (self.lock_days is not None and key in self.objects
                and self.clock() - self.objects[key][2] < timedelta(days=self.lock_days))

    def list_objects_v2(self, Bucket, Prefix="", ContinuationToken=None):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        start = int(ContinuationToken or 0)
        chunk = keys[start:start + self.page_size]
        page = {"Contents": [{"Key": k, "ETag": self.objects[k][1], "Size": len(self.objects[k][0]),
                              "LastModified": self.objects[k][2]} for k in chunk],
                "IsTruncated": start + self.page_size < len(keys)}
        if page["IsTruncated"]:
            page["NextContinuationToken"] = str(start + self.page_size)
        return page

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key][0]), "ContentType": "application/pdf"}

    def put_object(self, Bucket, Key, Body, ContentType=None):
        if self._locked(Key):
            raise _Locked(Key)
        self.put(Key, Body)

    def delete_object(self, Bucket, Key):
        if self._locked(Key):
            raise _Locked(Key)
        self.objects.pop(Key, None)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += timedelta(**kw)


def _pair(n_live=20):
    clock = Clock()
    main, copy = FakeS3(clock), FakeS3(clock, lock_days=7)
    for i in range(n_live):
        main.put(f"live-{i}")
    return clock, main, copy


def _sync(main, copy, clock, **kw):
    return osc.sync(main, "m", copy, "c", apply=True, now=clock(), **kw)


def _reconcile(main, copy, clock, **kw):
    return osc.reconcile(main, "m", copy, "c", apply=True, now=clock(), **kw)


def _manifest(copy):
    latest = sorted(k for k in copy.objects if k.startswith(osc.MANIFESTS))[-1]
    return json.loads(copy.objects[latest][0])


def test_sync_copies_new_files_and_never_deletes():
    clock, main, copy = _pair(3)
    copy.put("only-in-copy")
    dry = osc.sync(main, "m", copy, "c", apply=False, now=clock())
    assert dry["new"] == 3 and set(copy.objects) == {"only-in-copy"}
    stats = _sync(main, copy, clock)
    assert stats["copied"] == 3 and stats["failed"] == 0
    assert set(copy.objects) == {"only-in-copy", "live-0", "live-1", "live-2"}
    assert _sync(main, copy, clock)["already_copied"] == 3


def test_a_replaced_file_keeps_its_previous_copy_and_waits_for_the_lock():
    clock, main, copy = _pair(3)
    _sync(main, copy, clock)
    clock.advance(days=6)
    main.put("live-1", b"bad overwrite")
    young = _sync(main, copy, clock)
    assert young["deferred_by_lock"] == 1 and young["failed"] == 0 and copy.objects["live-1"][0] == b"x"
    # The new version is kept at once, beside the locked copy, and only once.
    newer = [k for k in copy.objects if k.startswith(osc.NEWER)]
    assert young["newer_kept"] == 1 and len(newer) == 1 and copy.objects[newer[0]][0] == b"bad overwrite"
    again = _sync(main, copy, clock)
    assert again["newer_kept"] == 0 and again["failed"] == 0
    clock.advance(days=2)                                   # the copy's lock has ended; the newer copy is 2 days old
    later = _sync(main, copy, clock)
    assert later["superseded_kept"] == 1 and later["copied"] == 1 and copy.objects["live-1"][0] == b"bad overwrite"
    kept = [k for k in copy.objects if k.startswith(osc.SUPERSEDED)]
    assert len(kept) == 1 and kept[0].endswith("/live-1") and copy.objects[kept[0]][0] == b"x"
    # The newer copy is still locked, so it waits out the window, then goes.
    held = _reconcile(main, copy, clock)
    assert held["newer_due"] == 0 and held["failed"] == 0
    clock.advance(days=5, hours=1)
    gone = _reconcile(main, copy, clock)
    assert gone["newer_due"] == 1 and gone["failed"] == 0
    assert not [k for k in copy.objects if k.startswith(osc.NEWER)]


def test_a_same_size_single_part_change_is_never_taken_as_current():
    clock = Clock()
    main, copy = FakeS3(clock), FakeS3(clock, lock_days=7)
    main.put("note.txt", b"aaaa")
    clock.advance(minutes=1)
    copy.put("note.txt", b"bbbb")       # written later, same size, different content
    clock.advance(days=8)
    stats = _sync(main, copy, clock)
    assert stats["already_copied"] == 0 and stats["copied"] == 1 and copy.objects["note.txt"][0] == b"aaaa"


def test_many_young_copies_replaced_at_once_also_trip_the_guard():
    clock, main, copy = _pair(30)
    _sync(main, copy, clock)
    clock.advance(hours=1)                                  # every copy still locked
    for i in range(12):
        main.put(f"live-{i}", b"ransom")
    assert _sync(main, copy, clock)["changes_refused"] == 12
    assert not [k for k in copy.objects if k.startswith(osc.NEWER)]
    # Accepted once, the parked changes never block a later run.
    assert _sync(main, copy, clock, allow_changes=12)["newer_kept"] == 12
    clock.advance(minutes=15)
    later = _sync(main, copy, clock)
    assert later["changes_refused"] == 0 and later["deferred_by_lock"] == 0 and later["failed"] == 0


def test_a_newer_copy_of_a_deleted_file_lasts_the_full_window_after_the_deletion():
    clock, main, copy = _pair(3)
    _sync(main, copy, clock)
    clock.advance(hours=1)
    main.put("live-1", b"v2")
    _sync(main, copy, clock)                                # v2 parked under newer/, copy still v1
    clock.advance(days=6, hours=21)
    del main.objects["live-1"]                              # deleted just before the copy unlocks
    for _ in range(8):
        clock.advance(days=1)
        assert _reconcile(main, copy, clock)["failed"] == 0
        newer = [k for k in copy.objects if k.startswith(osc.NEWER)]
        assert len(newer) == 1 and copy.objects[newer[0]][0] == b"v2"
    clock.advance(days=1)
    _reconcile(main, copy, clock)
    assert "live-1" not in copy.objects and not [k for k in copy.objects if k.startswith(osc.NEWER)]


def test_a_failing_replacement_keeps_the_old_version_only_once():
    clock, main, copy = _pair(3)
    _sync(main, copy, clock)
    clock.advance(days=8)
    main.put("live-0", b"v2")
    real_get = main.get_object

    def broken_get(Bucket, Key):
        if Key == "live-0":
            raise OSError("read failed")
        return real_get(Bucket=Bucket, Key=Key)

    main.get_object = broken_get
    first = _sync(main, copy, clock)
    clock.advance(minutes=15)
    second = _sync(main, copy, clock)
    assert first["superseded_kept"] == 1 and second["superseded_kept"] == 0
    assert first["failed"] == second["failed"] == 1
    assert len([k for k in copy.objects if k.startswith(osc.SUPERSEDED)]) == 1
    main.get_object = real_get
    clock.advance(minutes=15)
    assert _sync(main, copy, clock)["copied"] == 1 and copy.objects["live-0"][0] == b"v2"


def test_a_file_back_and_gone_again_between_runs_gets_a_fresh_window():
    clock, main, copy = _pair()
    _sync(main, copy, clock)
    clock.advance(days=30)
    del main.objects["live-5"]
    _reconcile(main, copy, clock)                           # day 30: missing
    clock.advance(days=2)
    main.put("live-5", b"v2")
    _sync(main, copy, clock)                                # day 32: back, copy rewritten
    clock.advance(hours=12)
    del main.objects["live-5"]                              # gone again before the next reconcile
    clock.advance(hours=12)
    _reconcile(main, copy, clock)                           # day 33
    for _ in range(7):
        clock.advance(days=1)
        result = _reconcile(main, copy, clock)
        assert result["failed"] == 0 and "live-5" in copy.objects
    clock.advance(hours=1)
    assert _reconcile(main, copy, clock)["failed"] == 0 and "live-5" not in copy.objects


def test_a_multipart_upload_is_not_recopied_forever():
    clock, main, copy = FakeS3(Clock()), None, None
    clock = Clock()
    main, copy = FakeS3(clock), FakeS3(clock, lock_days=7)
    main.put("big.pdf", b"multipart body", multipart=True)
    clock.advance(minutes=1)
    assert _sync(main, copy, clock)["copied"] == 1
    clock.advance(days=9)
    assert _sync(main, copy, clock)["already_copied"] == 1


def test_many_files_replaced_at_once_refuses_unless_expected():
    clock, main, copy = _pair(30)
    _sync(main, copy, clock)
    clock.advance(days=8)
    for i in range(12):
        main.put(f"live-{i}", b"ransom")
    main.put("brand-new")
    held = _sync(main, copy, clock)
    # The changes are held back; the new file is still copied (B28's 15 minutes).
    assert held["changes_refused"] == 12 and held["copied"] == 1 and "brand-new" in copy.objects
    assert copy.objects["live-0"][0] == b"x" and not [k for k in copy.objects if k.startswith(osc.SUPERSEDED)]
    assert _sync(main, copy, clock, allow_changes=12)["copied"] == 12


def test_a_deleted_file_stays_seven_days_then_leaves_the_copy():
    clock, main, copy = _pair()
    _sync(main, copy, clock)
    clock.advance(days=30)                                  # long past the copy's lock
    del main.objects["live-3"]
    first = _reconcile(main, copy, clock)
    assert first["newly_missing"] == 1 and "live-3" in copy.objects
    for day in range(1, 8):
        clock.advance(days=1)
        assert _reconcile(main, copy, clock)["deleted"] == 0 and "live-3" in copy.objects, day
    clock.advance(hours=1)
    assert _reconcile(main, copy, clock)["deleted"] >= 1 and "live-3" not in copy.objects
    assert all(k.startswith(("live-", osc.RESERVED)) for k in copy.objects)


def test_a_file_that_returns_and_goes_missing_again_gets_a_fresh_window():
    clock, main, copy = _pair()
    _sync(main, copy, clock)
    clock.advance(days=30)
    body = main.objects.pop("live-4")
    _reconcile(main, copy, clock)                           # day 0: missing
    clock.advance(days=2)
    main.objects["live-4"] = body
    assert _reconcile(main, copy, clock)["returned"] == 1   # day 2: back
    clock.advance(days=4)
    del main.objects["live-4"]
    _reconcile(main, copy, clock)                           # day 6: missing again
    clock.advance(days=1, hours=1)
    assert _reconcile(main, copy, clock)["deleted"] == 0 and "live-4" in copy.objects


def test_manifests_are_new_objects_each_run_so_the_lock_never_blocks_them():
    clock, main, copy = _pair()
    _sync(main, copy, clock)
    for _ in range(3):
        _reconcile(main, copy, clock)
        clock.advance(hours=1)
    assert len([k for k in copy.objects if k.startswith(osc.MANIFESTS)]) == 3


def test_superseded_copies_and_old_manifests_age_out():
    clock, main, copy = _pair(3)
    _sync(main, copy, clock)
    clock.advance(days=8)
    main.put("live-0", b"v2")
    _sync(main, copy, clock)
    _reconcile(main, copy, clock)
    clock.advance(days=9)
    result = _reconcile(main, copy, clock)
    assert result["superseded_due"] == 1 and result["failed"] == 0
    assert not [k for k in copy.objects if k.startswith(osc.SUPERSEDED)]
    # The newest manifest read is always kept, so the first one goes on the next run.
    assert result["old_manifests_due"] == 0
    clock.advance(hours=1)
    assert _reconcile(main, copy, clock)["old_manifests_due"] == 1
    assert len([k for k in copy.objects if k.startswith(osc.MANIFESTS)]) == 2


def test_an_empty_or_wrong_main_bucket_never_starts_deleting_even_a_small_copy():
    clock, main, copy = _pair(3)
    _sync(main, copy, clock)
    main.objects.clear()
    with pytest.raises(SystemExit, match="refusing"):
        _reconcile(main, copy, clock)
    assert not [k for k in copy.objects if k.startswith(osc.MANIFESTS)]


def test_a_large_real_deletion_proceeds_only_when_named():
    clock, main, copy = _pair(30)
    _sync(main, copy, clock)
    for i in range(15):
        del main.objects[f"live-{i}"]
    with pytest.raises(SystemExit, match="allow-missing"):
        _reconcile(main, copy, clock)
    assert _reconcile(main, copy, clock, allow_missing=15)["newly_missing"] == 15
    # The next day's run judges only files newly missing, so it needs no flag.
    clock.advance(days=1)
    assert _reconcile(main, copy, clock)["newly_missing"] == 0


def test_steady_daily_deletions_never_wedge_the_reconcile():
    clock, main, copy = _pair(30)
    _sync(main, copy, clock)
    clock.advance(days=30)
    deleted = 0
    for day in range(10):
        for _ in range(2):
            del main.objects[f"live-{deleted}"]
            deleted += 1
        assert _reconcile(main, copy, clock)["failed"] == 0, day
        clock.advance(days=1)
    assert "live-0" not in copy.objects and "live-19" in copy.objects


def test_a_wrong_main_bucket_with_other_files_is_refused():
    clock, main, copy = _pair(3)
    _sync(main, copy, clock)
    main.objects.clear()
    for i in range(5):
        main.put(f"someone-else-{i}")
    with pytest.raises(SystemExit, match="refusing"):
        _reconcile(main, copy, clock)
    assert not [k for k in copy.objects if k.startswith(osc.MANIFESTS)]


def test_a_future_or_malformed_manifest_key_is_ignored():
    clock, main, copy = _pair()
    _sync(main, copy, clock)
    clock.advance(days=30)
    del main.objects["live-3"]
    _reconcile(main, copy, clock)
    copy.put(f"{osc.MANIFESTS}20300101T000000Z.json", b"{}")
    copy.put(f"{osc.MANIFESTS}latest.json", b"{}")
    copy.put(f"{osc.SUPERSEDED}not-a-time/live-1", b"x")
    clock.advance(days=7, hours=1)
    assert _reconcile(main, copy, clock)["deleted"] >= 1 and "live-3" not in copy.objects


def test_a_corrupt_latest_manifest_falls_back_to_the_one_before_and_is_reported():
    clock, main, copy = _pair()
    _sync(main, copy, clock)
    clock.advance(days=30)
    del main.objects["live-3"]
    _reconcile(main, copy, clock)                           # a good manifest records live-3
    clock.advance(hours=1)
    copy.put(f"{osc.MANIFESTS}{osc._stamp(clock())}.json", b'{"live-3": "not a time"}')
    clock.advance(days=7)
    result = _reconcile(main, copy, clock)
    assert result["bad_manifests_skipped"] == 1 and "live-3" not in copy.objects


def test_a_listing_without_a_continuation_token_stops():
    class Broken:
        def list_objects_v2(self, **_):
            return {"Contents": [], "IsTruncated": True}
    with pytest.raises(RuntimeError):
        list(osc.list_objects(Broken(), "b"))


def test_cli_refuses_a_copy_that_is_the_main_bucket_and_prints_counts_only(capsys):
    env = {f"{side}STORAGE_{k}": v for side in ("", "COPY_") for k, v in
           {"ENDPOINT_URL": "https://acct.r2.example", "ACCESS_KEY_ID": "id", "SECRET_ACCESS_KEY": "secret-value",
            "BUCKET": "same"}.items()}
    with pytest.raises(SystemExit, match="copy bucket is the main bucket"):
        osc.main(["sync", "--store", "files"], env=env)
    env["COPY_STORAGE_BUCKET"] = "copy"
    clock = Clock()
    main, copy = FakeS3(clock), FakeS3(clock)
    main.put("private/horse-photo.jpg")
    clients = iter([main, copy])
    assert osc.main(["sync", "--store", "files"], env=env, make_client=lambda cfg: next(clients)) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["new"] == 1
    assert "horse-photo" not in out and "secret-value" not in out
