#!/usr/bin/env python3
"""FF-44-R003 / founder decision B28 (checklist P3): copy uploaded files to a
locked copy bucket, and keep a 7-day recovery window for deleted or replaced
files.

Cloudflare R2 has no replication, versioning or soft delete, so B28 is met
with a copy bucket that carries a 7-day bucket lock (a lock blocks deletes
and overwrites for 7 days after each object is written). The copy bucket
only ever gains new objects; nothing in it is overwritten:

    v/<key>/<time>-<etag>    one object per version of each main file, named
                             by when it was copied and the ETag of the body
                             it holds. The newest is the file's current copy.
    _reliability/manifest/   when each copied file was first seen missing
                             from main, one new object per reconcile run
                             (<time>-<sequence>.json).

Two jobs, both every 15 minutes or less:

    sync       copies each new or changed main file as a new version. It
               never deletes.
    reconcile  tracks files gone from main and deletes old objects under one
               rule: a version is kept until 7 days (plus an hour's margin)
               after it stopped being the newest, and a file's newest version
               until 7 days (plus the margin) after the file left main. A file that comes back is forgotten,
               and a file back and gone again starts a fresh window. Running
               it as often as sync keeps "missing since" accurate to the run.

Every delete is of an object written more than 7 days earlier, so the lock
never blocks one, and the manifest is written before any delete. Reconcile
deletes nothing when its clock and the copy bucket's differ by more than 5
minutes. To restore a file as it was at time T, take the newest v/<key>/
version the copy bucket wrote at or before T (accurate to one sync run), and
check the manifests for whether the file had already gone by then.

Guards, so a wrong setting or a mass overwrite or deletion cannot empty or
replace the copy unnoticed:
  - reconcile deletes nothing when many files are newly missing in one run,
    or when the main bucket shares no file with the copy. It still records
    what it sees for files it already tracks, and adds the new ones only
    once `--allow-missing N` accepts them.
  - both jobs exit 1 (an alert) when the last 24 hours hold an implausible
    number of changed or newly missing files, even if no single run did.
    Sync never holds a change back: every version is kept anyway.
Both default to a dry run that only counts; `--apply` acts. Runs of one job
must not overlap. Output is counts only: no object key, content or
credential. Nothing schedules this script; scheduling it is part of
applying P3.

    python backend/scripts/object_store_copy.py sync --store files [--apply]
    python backend/scripts/object_store_copy.py reconcile --store ai [--apply]

Configuration, by store (`files` reads STORAGE_*, `ai` reads AI_STORAGE_*):
  main: <P>ENDPOINT_URL, <P>REGION, <P>ACCESS_KEY_ID, <P>SECRET_ACCESS_KEY,
        <P>BUCKET (STORAGE_BUCKET_NAME is accepted for files)
  copy: COPY_<P>ENDPOINT_URL, COPY_<P>REGION, COPY_<P>ACCESS_KEY_ID,
        COPY_<P>SECRET_ACCESS_KEY, COPY_<P>BUCKET
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Callable, Dict, Iterator, List, Mapping, Optional, Tuple

RECOVERY_DAYS = 7
VERSIONS = "v/"
MANIFESTS = "_reliability/manifest/"
STAMP = "%Y%m%dT%H%M%SZ"
_STAMP_LEN = 16
_MAX_KEY_BYTES = 1024 - len(VERSIONS) - 1 - _STAMP_LEN - 1 - 40     # room for "/<stamp>-<etag>"
ALERT_WINDOW = timedelta(hours=24)
MAX_SKEW = timedelta(minutes=5)
# Deletes wait this much past the window, covering the length of a run and
# overlapping sync/reconcile runs, so nothing leaves even minutes early.
MARGIN = timedelta(hours=1)
# Refuse when more than this share of the copy changes at once (and more than
# the floor), unless the operator names the expected count.
MAX_FRACTION = 0.2
FLOOR = 10
_PREFIXES = {"files": "STORAGE_", "ai": "AI_STORAGE_"}


def _stamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(STAMP)


def _parse_stamp(text: str) -> Optional[datetime]:
    try:
        return datetime.strptime(text, STAMP).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def list_objects(client, bucket: str, prefix: str = "") -> Iterator[Dict]:
    """Every object as {Key, ETag, Size, LastModified}, across pages."""
    token: Optional[str] = None
    while True:
        params = {"Bucket": bucket, **({"Prefix": prefix} if prefix else {}),
                  **({"ContinuationToken": token} if token else {})}
        page = client.list_objects_v2(**params)
        for item in page.get("Contents", []) or []:
            yield {"Key": item["Key"], "ETag": item.get("ETag"), "Size": item.get("Size"),
                   "LastModified": item.get("LastModified")}
        if not page.get("IsTruncated"):
            return
        token = page.get("NextContinuationToken")
        if not token:
            raise RuntimeError("listing reported more pages but gave no continuation token")


def _etag_name(etag: Optional[str]) -> str:
    return "".join(ch for ch in str(etag or "") if ch.isalnum() or ch == "-") or "unknown"


def _versions(copy, copy_bucket: str) -> Dict[str, List[Dict]]:
    """Each copied file's versions, oldest first by `written`: when the copy
    bucket stored it, by the bucket's clock (what the lock counts from), so a
    sync host's clock cannot reorder them."""
    found: Dict[str, List[Dict]] = {}
    for obj in list_objects(copy, copy_bucket, VERSIONS):
        key, _, name = obj["Key"][len(VERSIONS):].rpartition("/")
        stamped = _parse_stamp(name[:_STAMP_LEN])
        if not key or stamped is None or name[_STAMP_LEN:_STAMP_LEN + 1] != "-":
            continue                                    # not written by this tool; left alone
        found.setdefault(key, []).append({**obj, "stamped": stamped, "etag": name[_STAMP_LEN + 1:],
                                          "written": obj["LastModified"] or stamped})
    for held in found.values():
        held.sort(key=lambda v: (v["written"], v["stamped"]))
    return found


def _too_many(count: int, total: int, allowed: int) -> bool:
    return count > allowed and count > FLOOR and count > MAX_FRACTION * max(total, 1)


def sync(main, main_bucket: str, copy, copy_bucket: str, *, apply: bool,
         now: Optional[datetime] = None, allow_changes: int = 0) -> Dict[str, int]:
    """Copy each new or changed main file as a new version; never delete."""
    now = now or datetime.now(timezone.utc)
    # The bucket's clock decides which manifests are current, so a sync host
    # running behind cannot miss a recorded deletion.
    server = _server_time(copy, copy_bucket)
    skewed = server is None or abs(server - now) > MAX_SKEW
    now = server or now
    versions = _versions(copy, copy_bucket)
    # A file recorded as gone that is back in main gets a fresh version even
    # with the same bytes: that restarts its window, so a restore that is
    # deleted again before reconcile sees it still gets its full 7 days.
    returned = set(_latest_manifest(copy, copy_bucket, now)[0]) if versions else set()
    stats = {"main_objects": 0, "already_copied": 0, "new": 0, "changed": 0, "returned": 0,
             "changed_last_24h": 0, "changes_alert": 0, "too_long": 0, "clock_skew": int(skewed),
             "copied": 0, "failed": 0}
    new: List[Dict] = []
    changed: List[Dict] = []
    for obj in list_objects(main, main_bucket):
        stats["main_objects"] += 1
        if len(obj["Key"].encode()) > _MAX_KEY_BYTES:
            stats["too_long"] += 1                       # no room for a version name; counted, never copied
            continue
        held = versions.get(obj["Key"])
        if not held:
            new.append(obj)
        elif obj["Key"] in returned:
            stats["returned"] += 1
            new.append(obj)
        elif held[-1]["etag"] == _etag_name(obj["ETag"]) and held[-1]["Size"] == obj["Size"]:
            stats["already_copied"] += 1
        else:
            changed.append(obj)
    stats["new"], stats["changed"] = len(new), len(changed)
    # Changes are never held back (every version is kept), but many of them
    # in a day, even spread over many runs, raise an alert.
    recent = {k for k, held in versions.items()
              if len(held) > 1 and now - held[-1]["written"] <= ALERT_WINDOW} | {o["Key"] for o in changed}
    stats["changed_last_24h"] = len(recent)
    if _too_many(len(recent), len(versions), allow_changes):
        stats["changes_alert"] = len(recent)
    if not apply:
        return stats
    stamp = _stamp(now)
    for obj in new + changed:
        try:
            got = main.get_object(Bucket=main_bucket, Key=obj["Key"])
            body = got["Body"].read()
            # Named by the ETag of the body actually read, so a file changed
            # mid-run is labelled with what the copy holds.
            etag = _etag_name(got.get("ETag") or obj["ETag"])
            extra = {"ContentType": got["ContentType"]} if got.get("ContentType") else {}
            copy.put_object(Bucket=copy_bucket, Key=f"{VERSIONS}{obj['Key']}/{stamp}-{etag}", Body=body, **extra)
            stats["copied"] += 1
        except Exception:
            stats["failed"] += 1
    return stats


def _latest_manifest(copy, copy_bucket: str, now: datetime) -> Tuple[Dict[str, str], int]:
    """The newest readable manifest, and how many newer ones were skipped.
    A malformed or future-dated key never counts as the newest, and an
    unreadable manifest (locked for 7 days) falls back to the one before, so
    one bad object never wedges every run. The run is reported (exit 1): the
    older manifest can hold an earlier time for a file that came back and
    went again in between."""
    stamped = sorted((t, o["Key"]) for o in list_objects(copy, copy_bucket, MANIFESTS)
                     for t in [_parse_stamp(o["Key"][len(MANIFESTS):len(MANIFESTS) + _STAMP_LEN])]
                     if o["Key"].endswith(".json") and t and t <= now + MAX_SKEW)
    skipped = 0
    for _, key in reversed(stamped):
        try:
            data = json.loads(copy.get_object(Bucket=copy_bucket, Key=key)["Body"].read() or b"{}")
            if isinstance(data, dict) and all(isinstance(v, str) and datetime.fromisoformat(v).tzinfo
                                              for v in data.values()):
                return data, skipped
        except Exception:
            pass
        skipped += 1
    return {}, skipped


def _server_time(client, bucket: str) -> Optional[datetime]:
    """The copy bucket's clock, from a listing's Date header (no write)."""
    page = client.list_objects_v2(Bucket=bucket, Prefix=MANIFESTS, MaxKeys=1)
    date = ((page.get("ResponseMetadata") or {}).get("HTTPHeaders") or {}).get("date")
    try:
        return parsedate_to_datetime(date) if date else None
    except (TypeError, ValueError):
        return None


def _write_manifest(copy, copy_bucket: str, now: datetime, manifest: Dict[str, str]) -> None:
    # A new manifest key every run: the lock forbids overwriting the previous
    # one, even from a run a moment ago, so a sequence number follows the time.
    # It is written before any delete, so a failed write deletes nothing.
    stamp = f"{MANIFESTS}{_stamp(now)}-"
    seq = sum(1 for _ in list_objects(copy, copy_bucket, stamp))
    copy.put_object(Bucket=copy_bucket, Key=f"{stamp}{seq:03d}.json", ContentType="application/json",
                    Body=json.dumps(manifest, sort_keys=True).encode())


def reconcile(main, main_bucket: str, copy, copy_bucket: str, *, apply: bool,
              now: Optional[datetime] = None, days: int = RECOVERY_DAYS, allow_missing: int = 0) -> Dict[str, int]:
    """Delete what the window no longer covers; see the module docstring."""
    now = now or datetime.now(timezone.utc)
    window = timedelta(days=days)
    server = _server_time(copy, copy_bucket)
    if server is None or abs(server - now) > MAX_SKEW:
        raise SystemExit("refusing: this run's clock and the copy bucket's clock disagree by more than "
                         f"{int(MAX_SKEW.total_seconds() // 60)} minutes (or the bucket sent no time).")
    in_main = {o["Key"] for o in list_objects(main, main_bucket)}
    versions = _versions(copy, copy_bucket)
    in_copy = set(versions)
    gone = in_copy - in_main
    missing_since, skipped = _latest_manifest(copy, copy_bucket, now)
    returned = len([k for k in missing_since if k in in_main])
    # A file copied again after its recorded time came back and went again
    # between runs: its window starts over.
    missing_since = {k: v for k, v in missing_since.items()
                     if not (k in versions and versions[k][-1]["written"] > datetime.fromisoformat(v))}
    # Judge only files newly missing since the last run, so files already
    # waiting out their window never block later runs. A main bucket that
    # shares nothing with the copy is the wrong bucket, at any size.
    newly = gone - set(missing_since)
    wrong_bucket = bool(in_copy) and not (in_copy & in_main) and allow_missing < len(newly)
    if wrong_bucket or _too_many(len(newly), len(in_copy), allow_missing):
        if apply:
            # Keep watching the files already tracked (one that comes back is
            # forgotten), add none of the new ones, delete nothing.
            _write_manifest(copy, copy_bucket, now, {k: v for k, v in missing_since.items() if k in gone})
        raise SystemExit(f"refusing: {len(newly)} of {len(in_copy)} copied files newly missing from the main bucket. "
                         "Check the main bucket settings, or pass --allow-missing with the expected count.")
    stats = {"copied_files": len(in_copy), "missing_from_main": len(gone), "newly_missing": len(newly),
             "returned": returned, "files_due": 0,
             "replaced_versions_due": 0, "old_manifests_due": 0, "bad_manifests_skipped": skipped,
             "missing_last_24h": 0, "missing_alert": 0, "deleted": 0, "failed": 0}
    manifest: Dict[str, str] = {}
    due: List[str] = []
    for key in sorted(gone):
        since = missing_since.get(key, now.isoformat())
        manifest[key] = since          # due files too: a failed delete is retried next run
        if now - datetime.fromisoformat(since) > window + MARGIN:
            stats["files_due"] += 1
            due.extend(v["Key"] for v in versions[key])
    recent = [k for k, since in manifest.items() if now - datetime.fromisoformat(since) <= ALERT_WINDOW]
    stats["missing_last_24h"] = len(recent)
    if _too_many(len(recent), len(in_copy), allow_missing):
        stats["missing_alert"] = len(recent)
    for key, held in versions.items():
        if key in gone and now - datetime.fromisoformat(manifest[key]) > window + MARGIN:
            continue                   # already due in full
        # A version is kept until 7 days after the next one replaced it.
        for older, newer in zip(held, held[1:]):
            if now - newer["written"] > window + MARGIN:
                due.append(older["Key"])
                stats["replaced_versions_due"] += 1
    # Old manifests (and stray keys) go after the window plus a day; the
    # manifest this run writes first always remains.
    manifests_due = [o["Key"] for o in list_objects(copy, copy_bucket, MANIFESTS)
                     if now - (o["LastModified"] or now) > window + timedelta(days=1)]
    stats["old_manifests_due"] = len(manifests_due)
    if not apply:
        return stats
    _write_manifest(copy, copy_bucket, now, manifest)
    for key in due + manifests_due:
        try:
            copy.delete_object(Bucket=copy_bucket, Key=key)
            stats["deleted"] += 1
        except Exception:
            # Every due object is past its lock, so a failure is real. The
            # run reports it; the next run finds it due again.
            stats["failed"] += 1
    return stats


def _config(store: str, env: Mapping[str, str]) -> Tuple[Dict[str, str], Dict[str, str]]:
    prefix = _PREFIXES[store]

    def side(p: str) -> Dict[str, str]:
        bucket = env.get(f"{p}BUCKET") or (env.get("STORAGE_BUCKET_NAME") if p == "STORAGE_" else None)
        values = {"endpoint_url": env.get(f"{p}ENDPOINT_URL"), "region_name": env.get(f"{p}REGION") or "auto",
                  "aws_access_key_id": env.get(f"{p}ACCESS_KEY_ID"),
                  "aws_secret_access_key": env.get(f"{p}SECRET_ACCESS_KEY"), "bucket": bucket}
        absent = [name for name, value in values.items() if not value]
        if absent:
            raise SystemExit(f"missing configuration for {p}*: {', '.join(sorted(absent))}")
        return values

    main, copy = side(prefix), side("COPY_" + prefix)
    if (main["endpoint_url"], main["bucket"]) == (copy["endpoint_url"], copy["bucket"]):
        raise SystemExit("refusing: the copy bucket is the main bucket")
    return main, copy


def _client(values: Dict[str, str]):
    import boto3
    return boto3.client("s3", **{k: v for k, v in values.items() if k != "bucket"})


def main(argv=None, env: Optional[Mapping[str, str]] = None,
         make_client: Callable[[Dict[str, str]], object] = _client) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("sync", "reconcile"))
    parser.add_argument("--store", choices=tuple(_PREFIXES), required=True)
    parser.add_argument("--apply", action="store_true", help="act; without it the run only counts")
    parser.add_argument("--allow-missing", type=int, default=0,
                        help="reconcile: accept this many files newly missing from main")
    parser.add_argument("--allow-changes", type=int, default=0,
                        help="sync: no alert for up to this many files changed in the last 24 hours")
    args = parser.parse_args(argv)
    main_cfg, copy_cfg = _config(args.store, os.environ if env is None else env)
    try:
        clients = (make_client(main_cfg), main_cfg["bucket"], make_client(copy_cfg), copy_cfg["bucket"])
        if args.action == "sync":
            stats = sync(*clients, apply=args.apply, allow_changes=args.allow_changes)
        else:
            stats = reconcile(*clients, apply=args.apply, allow_missing=args.allow_missing)
    except SystemExit:
        raise
    except Exception as error:
        # Provider errors can carry endpoints, bucket names or keys: print
        # only the error type.
        print(f"error: {type(error).__name__}; nothing further was done", file=sys.stderr)
        return 2
    print(json.dumps({"action": args.action, "store": args.store, "applied": args.apply, **stats}, sort_keys=True))
    alerts = [name for name in ("failed", "changes_alert", "missing_alert", "bad_manifests_skipped", "too_long",
                                "clock_skew")
              if stats.get(name)]
    if alerts:
        print(f"attention: {', '.join(alerts)} (see counts)", file=sys.stderr)
    return 1 if alerts else 0


if __name__ == "__main__":
    sys.exit(main())
