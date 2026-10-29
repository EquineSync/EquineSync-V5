"""FF-44-R003 / B28 (P3): the copy bucket only gains versions; a version is
kept until 7 days after it stopped being the newest, and a file's newest
version until 7 days after the file left main. The fake models R2's
time-based bucket lock, LastModified and multipart ETags, so every test also
proves no delete or write ever meets the lock. In-memory; no network, no
MongoDB."""
from __future__ import annotations

import hashlib
import io
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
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

    def __init__(self, clock, lock_days=None, page_size=3, skew=timedelta(0)):
        self.clock, self.lock_days, self.page_size, self.skew = clock, lock_days, page_size, skew
        self.objects = {}           # key -> (body, etag, modified)

    def put(self, key, body=b"x", multipart=False):
        etag = '"' + hashlib.md5(body).hexdigest() + ("-2" if multipart else "") + '"'
        self.objects[key] = (body, etag, self.clock())

    def _locked(self, key):
        return (self.lock_days is not None and key in self.objects
                and self.clock() - self.objects[key][2] < timedelta(days=self.lock_days))

    def list_objects_v2(self, Bucket, Prefix="", ContinuationToken=None, MaxKeys=None):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        start = int(ContinuationToken or 0)
        chunk = keys[start:start + (MaxKeys or self.page_size)]
        page = {"Contents": [{"Key": k, "ETag": self.objects[k][1], "Size": len(self.objects[k][0]),
                              "LastModified": self.objects[k][2]} for k in chunk],
                "IsTruncated": start + self.page_size < len(keys),
                "ResponseMetadata": {"HTTPHeaders": {"date": format_datetime(self.clock() + self.skew, usegmt=True)}}}
        if page["IsTruncated"]:
            page["NextContinuationToken"] = str(start + self.page_size)
        return page

    def get_object(self, Bucket, Key):
        body, etag, _ = self.objects[Key]
        return {"Body": io.BytesIO(body), "ETag": etag, "ContentType": "application/pdf"}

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


def _bodies(copy, key):
    return [copy.objects[k][0] for k in sorted(copy.objects) if k.startswith(f"{osc.VERSIONS}{key}/")]


def _manifests(copy):
    return [k for k in copy.objects if k.startswith(osc.MANIFESTS)]


def test_sync_copies_new_files_as_versions_and_never_deletes():
    clock, main, copy = _pair(3)
    copy.put(f"{osc.VERSIONS}only-in-copy/20261001T000000Z-abc")
    dry = osc.sync(main, "m", copy, "c", apply=False, now=clock())
    assert dry["new"] == 3 and len(copy.objects) == 1
    stats = _sync(main, copy, clock)
    assert stats["copied"] == 3 and stats["failed"] == 0 and len(copy.objects) == 4
    assert _bodies(copy, "live-1") == [b"x"]
    clock.advance(minutes=15)
    assert _sync(main, copy, clock)["already_copied"] == 3


def test_a_replaced_file_keeps_each_version_7_days_after_it_was_replaced():
    clock, main, copy = _pair(1)
    _sync(main, copy, clock)                                # v1 at day 0
    clock.advance(days=1)
    main.put("live-0", b"v2")
    _sync(main, copy, clock)                                # v2 at day 1
    clock.advance(days=5, hours=23)
    main.put("live-0", b"v3-bad")
    _sync(main, copy, clock)                                # v3 at day 6.96, a bad overwrite
    while clock() < T0 + timedelta(days=13, hours=23):
        clock.advance(hours=6)
        assert _reconcile(main, copy, clock)["failed"] == 0
        assert b"v2" in _bodies(copy, "live-0"), clock()    # v2 stays 7 days after v3 replaced it
    clock.advance(minutes=30)                               # 7 days 30 minutes: inside the margin
    assert _reconcile(main, copy, clock)["replaced_versions_due"] == 0 and b"v2" in _bodies(copy, "live-0")
    clock.advance(hours=6)
    _reconcile(main, copy, clock)
    assert _bodies(copy, "live-0") == [b"v3-bad"]


def test_a_multipart_upload_is_not_recopied_forever():
    clock = Clock()
    main, copy = FakeS3(clock), FakeS3(clock, lock_days=7)
    main.put("big.pdf", b"multipart body", multipart=True)
    assert _sync(main, copy, clock)["copied"] == 1
    clock.advance(days=9)
    assert _sync(main, copy, clock)["already_copied"] == 1


def test_a_same_size_change_is_a_new_version():
    clock, main, copy = _pair(1)
    main.put("live-0", b"aaaa")
    _sync(main, copy, clock)
    clock.advance(minutes=15)
    main.put("live-0", b"bbbb")
    assert _sync(main, copy, clock)["copied"] == 1 and _bodies(copy, "live-0")[-1] == b"bbbb"


def test_many_changes_are_all_copied_and_raise_an_alert_even_spread_over_runs():
    clock, main, copy = _pair(100)
    _sync(main, copy, clock)
    clock.advance(hours=1)
    alerts = []
    for run in range(6):                                    # 17 a run: no single run looks large
        for i in range(run * 17, min(run * 17 + 17, 100)):
            main.put(f"live-{i}", b"ransom")
        main.put(f"brand-new-{run}")
        result = _sync(main, copy, clock)
        assert result["failed"] == 0 and result["copied"] == min(17, 100 - run * 17) + 1
        alerts.append(result["changes_alert"])
        clock.advance(minutes=15)
    assert alerts[0] == 0 and alerts[-1] == 100
    assert _bodies(copy, "live-0") == [b"x", b"ransom"]     # nothing held back, nothing lost
    clock.advance(hours=24)
    assert _sync(main, copy, clock)["changes_alert"] == 0


def test_a_deleted_file_stays_seven_days_then_leaves_the_copy():
    clock, main, copy = _pair()
    _sync(main, copy, clock)
    clock.advance(hours=1)
    main.put("live-3", b"v2")
    _sync(main, copy, clock)                                # two versions, both still locked
    clock.advance(hours=1)
    del main.objects["live-3"]
    first = _reconcile(main, copy, clock)
    assert first["newly_missing"] == 1 and _bodies(copy, "live-3") == [b"x", b"v2"]
    for day in range(1, 8):
        clock.advance(days=1)
        result = _reconcile(main, copy, clock)
        assert result["failed"] == 0 and _bodies(copy, "live-3")[-1] == b"v2", day
    clock.advance(hours=1)
    assert _reconcile(main, copy, clock)["files_due"] == 0       # within the hour's margin
    clock.advance(hours=1)
    assert _reconcile(main, copy, clock)["files_due"] == 1 and _bodies(copy, "live-3") == []


def test_a_file_back_and_gone_again_gets_a_fresh_window():
    clock, main, copy = _pair()
    _sync(main, copy, clock)
    clock.advance(days=30)
    body = main.objects.pop("live-4")
    _reconcile(main, copy, clock)                           # day 30: missing
    clock.advance(days=5)
    main.objects["live-4"] = body                           # restored with the same bytes
    assert _sync(main, copy, clock)["returned"] == 1        # one fresh version marks the return
    assert _reconcile(main, copy, clock)["returned"] == 1   # seen back
    clock.advance(minutes=30)
    del main.objects["live-4"]                              # gone again
    _reconcile(main, copy, clock)                           # day 35: missing again
    clock.advance(days=6, hours=23)
    assert _reconcile(main, copy, clock)["failed"] == 0 and _bodies(copy, "live-4")[-1:] == [b"x"]
    clock.advance(hours=3)                                  # past the window and its margin
    _reconcile(main, copy, clock)
    assert _bodies(copy, "live-4") == []


def test_a_same_bytes_restore_gone_again_before_reconcile_still_gets_its_window():
    clock, main, copy = _pair()
    _sync(main, copy, clock)
    clock.advance(days=30)
    body = main.objects.pop("live-6")
    _reconcile(main, copy, clock)                           # day 30: recorded as gone
    clock.advance(days=6, hours=23, minutes=50)
    main.objects["live-6"] = body                           # restored with the same bytes
    assert _sync(main, copy, clock)["returned"] == 1        # a fresh version restarts the window
    clock.advance(minutes=5)
    del main.objects["live-6"]                              # gone again before reconcile ran
    for _ in range(7 * 24):                                 # hourly, through 7 days after it went
        clock.advance(hours=1)
        assert _reconcile(main, copy, clock)["failed"] == 0
        assert _bodies(copy, "live-6"), clock()
    clock.advance(hours=2, minutes=1)                       # 7 days and the margin after the first run that saw it gone
    _reconcile(main, copy, clock)
    assert _bodies(copy, "live-6") == []


def test_versions_follow_the_bucket_clock_not_the_sync_host_clock():
    clock, main, copy = _pair(1)
    _sync(main, copy, clock)
    clock.advance(hours=1)
    main.put("live-0", b"v2")
    osc.sync(main, "m", copy, "c", apply=True, now=clock() + timedelta(hours=2))   # a fast host
    clock.advance(minutes=15)
    main.put("live-0", b"v3")
    _sync(main, copy, clock)                                # corrected host: stamps earlier than v2's
    clock.advance(minutes=15)
    again = _sync(main, copy, clock)
    assert again["already_copied"] == 1 and again["copied"] == 0
    clock.advance(days=8)
    assert _reconcile(main, copy, clock)["failed"] == 0 and _bodies(copy, "live-0")[-1:] == [b"v3"]


def test_a_file_recopied_between_runs_restarts_its_window():
    clock, main, copy = _pair()
    _sync(main, copy, clock)
    clock.advance(days=30)
    del main.objects["live-5"]
    _reconcile(main, copy, clock)                           # day 30: missing
    clock.advance(days=2)
    main.put("live-5", b"v2")
    _sync(main, copy, clock)                                # day 32: back with new content
    clock.advance(minutes=10)
    del main.objects["live-5"]                              # gone before reconcile saw it back
    clock.advance(minutes=5)
    _reconcile(main, copy, clock)
    clock.advance(days=6, hours=23)
    assert _reconcile(main, copy, clock)["failed"] == 0 and _bodies(copy, "live-5")[-1] == b"v2"
    clock.advance(hours=3)                                  # past the window and its margin
    _reconcile(main, copy, clock)
    assert _bodies(copy, "live-5") == []


def test_manifests_are_new_objects_each_run_and_age_out():
    clock, main, copy = _pair()
    _sync(main, copy, clock)
    for _ in range(3):
        _reconcile(main, copy, clock)
        clock.advance(hours=1)
    assert len(_manifests(copy)) == 3
    copy.put(f"{osc.MANIFESTS}stray.txt")
    clock.advance(days=8, hours=1)
    result = _reconcile(main, copy, clock)
    assert result["old_manifests_due"] == 4 and result["failed"] == 0 and len(_manifests(copy)) == 1


def test_an_empty_or_wrong_main_bucket_never_starts_deleting():
    clock, main, copy = _pair(3)
    _sync(main, copy, clock)
    main.objects.clear()
    with pytest.raises(SystemExit, match="refusing"):
        _reconcile(main, copy, clock)
    for i in range(5):
        main.put(f"someone-else-{i}")
    with pytest.raises(SystemExit, match="refusing"):
        _reconcile(main, copy, clock)
    # Refusing runs delete nothing and start no file's window.
    assert all(json.loads(copy.objects[k][0]) == {} for k in _manifests(copy))
    assert all(_bodies(copy, f"live-{i}") == [b"x"] for i in range(3))


def test_a_refusing_reconcile_still_tracks_known_files_and_deletes_nothing():
    clock, main, copy = _pair(30)
    _sync(main, copy, clock)
    clock.advance(days=30)
    del main.objects["live-29"]
    _reconcile(main, copy, clock)                           # day 30: live-29 tracked
    clock.advance(days=1)
    for i in range(15):
        del main.objects[f"live-{i}"]                       # a mass deletion: reconcile refuses from here
    body = None
    for day in range(2, 9):
        if day == 3:
            main.put("live-29")                             # restored with the same bytes
        if day == 5:
            body = main.objects.pop("live-29")              # and gone again
        with pytest.raises(SystemExit, match="refusing"):
            _reconcile(main, copy, clock)
        clock.advance(days=1)
    assert body is not None and _bodies(copy, "live-0") == [b"x"]
    _reconcile(main, copy, clock, allow_missing=16)         # day 9: accepted
    assert _bodies(copy, "live-29") == [b"x"]               # its window restarted when it came back


def test_a_run_whose_clock_disagrees_with_the_bucket_deletes_nothing():
    clock = Clock()
    main, copy = FakeS3(clock), FakeS3(clock, lock_days=7, skew=timedelta(days=-6))
    main.put("live-0")
    _sync(main, copy, clock)
    del main.objects["live-0"]
    with pytest.raises(SystemExit, match="clock"):
        _reconcile(main, copy, clock)
    assert _bodies(copy, "live-0") == [b"x"] and not _manifests(copy)


def test_many_files_missing_over_a_day_raise_an_alert():
    clock, main, copy = _pair(100)
    _sync(main, copy, clock)
    results = []
    for run in range(6):
        for i in range(run * 9, run * 9 + 9):
            del main.objects[f"live-{i}"]
        results.append(_reconcile(main, copy, clock))
        clock.advance(minutes=15)
    assert results[0]["missing_alert"] == 0 and results[-1]["missing_alert"] == 54


def test_a_key_too_long_for_a_version_name_is_counted_not_failed():
    clock, main, copy = _pair(1)
    main.put("k" * 1000)
    result = _sync(main, copy, clock)
    assert result["too_long"] == 1 and result["failed"] == 0 and result["copied"] == 1


def test_a_large_real_deletion_proceeds_only_when_named_and_only_once():
    clock, main, copy = _pair(30)
    _sync(main, copy, clock)
    for i in range(15):
        del main.objects[f"live-{i}"]
    with pytest.raises(SystemExit, match="allow-missing"):
        _reconcile(main, copy, clock)
    assert _reconcile(main, copy, clock, allow_missing=15)["newly_missing"] == 15
    clock.advance(minutes=15)
    assert _reconcile(main, copy, clock)["newly_missing"] == 0


def test_steady_deletions_never_wedge_the_reconcile():
    clock, main, copy = _pair(30)
    _sync(main, copy, clock)
    for n in range(20):
        del main.objects[f"live-{n}"]
        assert _reconcile(main, copy, clock)["failed"] == 0, n
        clock.advance(hours=12)
    assert _bodies(copy, "live-0") == [] and _bodies(copy, "live-19") == [b"x"]


def test_a_corrupt_latest_manifest_falls_back_to_the_one_before_and_is_reported():
    clock, main, copy = _pair()
    _sync(main, copy, clock)
    del main.objects["live-3"]
    _reconcile(main, copy, clock)                           # a good manifest records live-3
    clock.advance(hours=1)
    copy.put(f"{osc.MANIFESTS}{osc._stamp(clock())}-000.json", b'{"live-3": "not a time"}')
    copy.put(f"{osc.MANIFESTS}20300101T000000Z-000.json", b"{}")          # future-dated: ignored
    clock.advance(days=7, hours=1)
    result = _reconcile(main, copy, clock)
    assert result["bad_manifests_skipped"] == 1 and _bodies(copy, "live-3") == []


def test_a_listing_without_a_continuation_token_stops():
    class Broken:
        def list_objects_v2(self, **_):
            return {"Contents": [], "IsTruncated": True}
    with pytest.raises(RuntimeError):
        list(osc.list_objects(Broken(), "b"))


def test_every_state_stays_recoverable_for_seven_days_and_no_run_meets_the_lock():
    """25 days of random edits, deletions and restores (same or new bytes),
    with both jobs every hour."""
    rng = random.Random(44)
    clock = Clock()
    main, copy = FakeS3(clock, page_size=50), FakeS3(clock, lock_days=7, page_size=50)
    keys = [f"k{i}" for i in range(12)]
    ended = []                                              # (body, when it stopped being main's)
    last = {}
    counter = 0
    for key in keys:
        counter += 1
        main.put(key, f"{key}-{counter}".encode())
    for _ in range(25 * 24):
        assert _sync(main, copy, clock)["failed"] == 0
        assert _reconcile(main, copy, clock, allow_missing=len(keys))["failed"] == 0
        held = {body for k, (body, _, _) in copy.objects.items() if k.startswith(osc.VERSIONS)}
        for key in keys:
            if key in main.objects:
                assert main.objects[key][0] in held, (clock(), key)
        for body, when in ended:
            if clock() - when <= timedelta(days=7):
                assert body in held, (clock(), body, when)
        clock.advance(hours=1)
        key = rng.choice(keys)
        roll = rng.random()
        if key in main.objects and roll < 0.15:
            ended.append((main.objects[key][0], clock()))
            counter += 1
            main.put(key, f"{key}-{counter}".encode())
        elif key in main.objects and roll < 0.25:
            last[key] = main.objects.pop(key)
            ended.append((last[key][0], clock()))
        elif key not in main.objects and roll < 0.5:
            if rng.random() < 0.5 and key in last:
                main.objects[key] = last[key]               # restored with the same bytes
            else:
                counter += 1
                main.put(key, f"{key}-{counter}".encode())
    assert len(ended) > 40


def test_cli_refuses_a_copy_that_is_the_main_bucket_and_prints_counts_only(capsys):
    env = {f"{side}STORAGE_{k}": v for side in ("", "COPY_") for k, v in
           {"ENDPOINT_URL": "https://acct.r2.example", "ACCESS_KEY_ID": "id", "SECRET_ACCESS_KEY": "secret-value",
            "BUCKET": "same"}.items()}
    with pytest.raises(SystemExit, match="copy bucket is the main bucket"):
        osc.main(["sync", "--store", "files"], env=env)
    env["COPY_STORAGE_BUCKET"] = "copy"
    clock = Clock()
    clock.now = datetime.now(timezone.utc)                  # the CLI runs on real time
    main, copy = FakeS3(clock), FakeS3(clock)
    main.put("private/horse-photo.jpg")
    clients = iter([main, copy])
    assert osc.main(["sync", "--store", "files"], env=env, make_client=lambda cfg: next(clients)) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["new"] == 1
    assert "horse-photo" not in out and "secret-value" not in out


def test_cli_reports_a_provider_error_by_type_only(capsys):
    env = {f"{side}STORAGE_{k}": v for side in ("", "COPY_") for k, v in
           {"ENDPOINT_URL": "https://acct.r2.example", "ACCESS_KEY_ID": "id", "SECRET_ACCESS_KEY": "secret-value",
            "BUCKET": "main-bucket"}.items()}
    env["COPY_STORAGE_BUCKET"] = "copy-bucket"

    class Down:
        def list_objects_v2(self, **_):
            raise ConnectionError("https://acct.r2.example/copy-bucket/_reliability/manifest/ unreachable")

    assert osc.main(["sync", "--store", "files"], env=env, make_client=lambda cfg: Down()) == 2
    captured = capsys.readouterr()
    assert "ConnectionError" in captured.err
    assert "r2.example" not in captured.err + captured.out and "bucket" not in captured.err + captured.out


def test_a_malformed_endpoint_is_reported_by_type_only(capsys):
    env = {f"{side}STORAGE_{k}": v for side in ("", "COPY_") for k, v in
           {"ENDPOINT_URL": "acct123private.r2.example", "ACCESS_KEY_ID": "id", "SECRET_ACCESS_KEY": "secret-value",
            "BUCKET": "main-bucket"}.items()}
    env["COPY_STORAGE_BUCKET"] = "copy-bucket"

    def build(cfg):
        raise ValueError(f"Invalid endpoint: {cfg['endpoint_url']}")

    assert osc.main(["sync", "--store", "files"], env=env, make_client=build) == 2
    captured = capsys.readouterr()
    assert "ValueError" in captured.err and "acct123private" not in captured.err + captured.out


def test_a_sync_host_running_behind_still_sees_the_latest_manifest():
    clock, main, copy = _pair()
    _sync(main, copy, clock)
    clock.advance(days=30)
    body = main.objects.pop("live-7")
    _reconcile(main, copy, clock)                           # recorded gone, by the bucket's clock
    clock.advance(hours=12)
    main.objects["live-7"] = body                           # restored with the same bytes
    slow = osc.sync(main, "m", copy, "c", apply=True, now=clock() - timedelta(days=1))
    assert slow["clock_skew"] == 1 and slow["returned"] == 1
