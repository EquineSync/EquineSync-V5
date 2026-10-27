#!/usr/bin/env python3
"""FF-44-R003 / founder decision B28 (checklist P3): copy uploaded files to a
locked copy bucket, and keep a 7-day recovery window for deleted or replaced
files.

Cloudflare R2 has no replication and no soft delete, so B28 is met with two
jobs against a copy bucket that carries a 7-day bucket lock (a lock blocks
deletes and overwrites for 7 days after each object is written):

    sync       every 15 minutes or less. Copies new objects. When a file was
               replaced in the main bucket, the previous copy is first kept
               under _reliability/superseded/<time>/ so a bad overwrite can
               be undone for 7 days. If the copy is still locked, the new
               version is kept at once under _reliability/newer/<key>/<etag>
               and replaces the copy when the lock allows. It never deletes.
    reconcile  daily. Records when each copy's key first went missing from
               the main bucket and deletes the copy once it has been missing
               for more than RECOVERY_DAYS. A key that comes back is
               forgotten. Superseded copies, newer copies and old manifests
               are removed after the same window; a newer copy whose file has
               gone from main stays until that file's own window ends.

The lock counts from when each object was written, not from a deletion, so
reconcile keeps its own "missing since" record. Each run writes a new
manifest object (never overwriting one the lock still protects), and writes
it before deleting anything.

Both jobs refuse implausibly large changes, so a wrong setting or a mass
overwrite cannot empty or replace the copy: reconcile refuses many files
newly missing (or a main bucket that shares no file with the copy); sync
holds back many replaced files but still copies new ones, and exits 1.
`--allow-missing N` / `--allow-changes N` accept a known large change. Both default to a dry run that only counts;
`--apply` acts. Output is counts only: no object key, content or credential.
Nothing schedules this script; scheduling it is part of applying P3.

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
from typing import Callable, Dict, Iterator, List, Mapping, Optional, Tuple

RECOVERY_DAYS = 7
LOCK_DAYS = 7          # the copy bucket's lock rule; an object younger than this cannot be replaced
RESERVED = "_reliability/"
MANIFESTS = RESERVED + "manifest/"
SUPERSEDED = RESERVED + "superseded/"
NEWER = RESERVED + "newer/"
STAMP = "%Y%m%dT%H%M%SZ"
# Refuse when more than this share of the copy changes at once (and more than
# the floor), unless the operator names the expected count.
MAX_FRACTION = 0.2
FLOOR = 10
_PREFIXES = {"files": "STORAGE_", "ai": "AI_STORAGE_"}


def _stamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(STAMP)


def _parse_stamp(text: str) -> datetime:
    return datetime.strptime(text, STAMP).replace(tzinfo=timezone.utc)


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


def _is_current(main_obj: Dict, copy_obj: Dict) -> bool:
    """The copy holds this version. A single-part upload's ETag is its MD5 on
    both sides, so the ETag decides. A multipart upload's ETag ("...-N")
    never matches a re-upload, so only then does a copy of the same size
    written after the main object count as current."""
    if main_obj["Size"] != copy_obj["Size"]:
        return False
    if main_obj["ETag"] == copy_obj["ETag"]:
        return True
    multipart = "-" in str(main_obj["ETag"] or "").strip('"')
    return bool(multipart and main_obj["LastModified"] and copy_obj["LastModified"]
                and copy_obj["LastModified"] >= main_obj["LastModified"])


def _etag_name(obj: Dict) -> str:
    return "".join(ch for ch in str(obj["ETag"] or "") if ch.isalnum() or ch == "-") or "unknown"


def _too_many(count: int, total: int, allowed: int) -> bool:
    return count > allowed and count > FLOOR and count > MAX_FRACTION * max(total, 1)


def sync(main, main_bucket: str, copy, copy_bucket: str, *, apply: bool,
         now: Optional[datetime] = None, allow_changes: int = 0) -> Dict[str, int]:
    """Copy new objects; keep the previous copy before replacing a changed one."""
    now = now or datetime.now(timezone.utc)
    copies = {o["Key"]: o for o in list_objects(copy, copy_bucket) if not o["Key"].startswith(RESERVED)}
    newer_kept = {o["Key"] for o in list_objects(copy, copy_bucket, NEWER)}
    # (key, ETag) of every previous version already kept, so a replacement
    # that keeps failing never keeps the same old version twice.
    superseded_have = {(o["Key"][len(SUPERSEDED):].partition("/")[2], o["ETag"])
                       for o in list_objects(copy, copy_bucket, SUPERSEDED)}
    stats = {"main_objects": 0, "already_copied": 0, "new": 0, "changed": 0, "deferred_by_lock": 0,
             "changes_refused": 0, "copied": 0, "superseded_kept": 0, "newer_kept": 0, "failed": 0}
    new: List[Dict] = []
    changed: List[Dict] = []
    deferred: List[Dict] = []
    for obj in list_objects(main, main_bucket):
        if obj["Key"].startswith(RESERVED):
            continue
        stats["main_objects"] += 1
        current = copies.get(obj["Key"])
        if current is None:
            new.append(obj)
        elif _is_current(obj, current):
            stats["already_copied"] += 1
        elif current["LastModified"] and now - current["LastModified"] < timedelta(days=LOCK_DAYS):
            # The lock still protects this copy. Keep the new version now
            # under newer/; it replaces the copy once the lock allows.
            if f"{NEWER}{obj['Key']}/{_etag_name(obj)}" not in newer_kept:
                deferred.append(obj)
        else:
            changed.append(obj)
    stats["new"], stats["changed"], stats["deferred_by_lock"] = len(new), len(changed), len(deferred)
    # The guard judges only changes not already kept, so a change accepted
    # once never blocks later runs. A refusal holds back the changes, never
    # the new files: those are still copied every run.
    if _too_many(len(changed) + len(deferred), len(copies), allow_changes):
        stats["changes_refused"] = len(changed) + len(deferred)
        changed, deferred = [], []
    if not apply:
        return stats
    for obj in deferred:
        key = f"{NEWER}{obj['Key']}/{_etag_name(obj)}"
        try:
            got = main.get_object(Bucket=main_bucket, Key=obj["Key"])
            extra = {"ContentType": got["ContentType"]} if got.get("ContentType") else {}
            copy.put_object(Bucket=copy_bucket, Key=key, Body=got["Body"].read(), **extra)
            stats["newer_kept"] += 1
        except Exception:
            stats["failed"] += 1
    for obj in changed:
        if (obj["Key"], copies[obj["Key"]]["ETag"]) in superseded_have:
            new.append(obj)               # kept by an earlier run whose replacement failed
            continue
        try:
            old = copy.get_object(Bucket=copy_bucket, Key=obj["Key"])
            extra = {"ContentType": old["ContentType"]} if old.get("ContentType") else {}
            copy.put_object(Bucket=copy_bucket, Key=f"{SUPERSEDED}{_stamp(now)}/{obj['Key']}",
                            Body=old["Body"].read(), **extra)
            stats["superseded_kept"] += 1
        except Exception:
            stats["failed"] += 1
            continue                      # never replace a copy whose old version was not kept
        new.append(obj)
    for obj in new:
        try:
            got = main.get_object(Bucket=main_bucket, Key=obj["Key"])
            extra = {"ContentType": got["ContentType"]} if got.get("ContentType") else {}
            copy.put_object(Bucket=copy_bucket, Key=obj["Key"], Body=got["Body"].read(), **extra)
            stats["copied"] += 1
        except Exception:
            stats["failed"] += 1
    return stats


def _stamp_of(key: str, prefix: str, suffix: str = "") -> Optional[datetime]:
    """The time in a reserved key, or None for a malformed key."""
    text = key[len(prefix):].split("/", 1)[0]
    if suffix:
        if not text.endswith(suffix):
            return None
        text = text[:-len(suffix)]
    try:
        return _parse_stamp(text)
    except ValueError:
        return None


def _latest_manifest(copy, copy_bucket: str, now: datetime) -> Tuple[Dict[str, str], List[str], int]:
    # Only well-formed stamps, never one from the future (clock skew), so a
    # stray or skewed key can never pin an old manifest as the latest.
    stamped = sorted((t, o["Key"]) for o in list_objects(copy, copy_bucket, MANIFESTS)
                     for t in [_stamp_of(o["Key"], MANIFESTS, ".json")] if t and t <= now + timedelta(minutes=5))
    keys = [k for _, k in stamped]
    for key in reversed(keys):
        # A manifest that cannot be read is skipped for the one before it,
        # and reported, so one bad object (locked for 7 days) never wedges
        # every run. Each skip is counted in the run's output.
        try:
            data = json.loads(copy.get_object(Bucket=copy_bucket, Key=key)["Body"].read() or b"{}")
            if isinstance(data, dict) and all(isinstance(v, str) and datetime.fromisoformat(v).tzinfo
                                              for v in data.values()):
                return data, keys, keys.index(key) - len(keys) + 1
        except Exception:
            pass
    return {}, keys, -len(keys)


def reconcile(main, main_bucket: str, copy, copy_bucket: str, *, apply: bool,
              now: Optional[datetime] = None, days: int = RECOVERY_DAYS, allow_missing: int = 0) -> Dict[str, int]:
    """Delete copies gone from main for more than `days`; age out superseded copies."""
    now = now or datetime.now(timezone.utc)
    window = timedelta(days=days)
    in_main = {o["Key"] for o in list_objects(main, main_bucket) if not o["Key"].startswith(RESERVED)}
    copied = {o["Key"]: o for o in list_objects(copy, copy_bucket) if not o["Key"].startswith(RESERVED)}
    in_copy = set(copied)
    gone = in_copy - in_main
    missing_since, manifest_keys, skipped = _latest_manifest(copy, copy_bucket, now)
    # A copy rewritten after its recorded time came back and went again
    # between runs: its window starts over.
    missing_since = {k: v for k, v in missing_since.items()
                     if not (k in copied and copied[k]["LastModified"]
                             and copied[k]["LastModified"] > datetime.fromisoformat(v))}
    # Judge only files newly missing since the last run, so files already
    # waiting out their window never block later runs. A main bucket that
    # shares nothing with the copy is the wrong bucket, at any size.
    newly = gone - set(missing_since)
    wrong_bucket = bool(in_copy) and not (in_copy & in_main) and allow_missing < len(newly)
    if wrong_bucket or _too_many(len(newly), len(in_copy), allow_missing):
        raise SystemExit(f"refusing: {len(newly)} of {len(in_copy)} copied files newly missing from the main bucket. "
                         "Check the main bucket settings, or pass --allow-missing with the expected count.")
    stats = {"copy_objects": len(in_copy), "missing_from_main": len(gone), "newly_missing": 0,
             "returned": len([k for k in missing_since if k in in_main]), "due_for_deletion": 0,
             "superseded_due": 0, "newer_due": 0, "old_manifests_due": 0, "bad_manifests_skipped": -skipped,
             "deleted": 0, "failed": 0}
    manifest: Dict[str, str] = {}
    due: List[str] = []
    for key in sorted(gone):
        since = missing_since.get(key)
        if since is None:
            stats["newly_missing"] += 1
            manifest[key] = now.isoformat()
        else:
            manifest[key] = since          # due keys too: a failed delete is retried tomorrow
            if now - datetime.fromisoformat(since) > window:
                due.append(key)
    stats["due_for_deletion"] = len(due)
    # Aged by when each object was written, which is what the lock counts.
    superseded_due = [o["Key"] for o in list_objects(copy, copy_bucket, SUPERSEDED)
                      if o["LastModified"] and now - o["LastModified"] > window]
    # A newer version kept while its copy was locked ages out the same way,
    # unless its file has since gone from main: it may then hold the only
    # copy of the latest content, so it stays until that file's window ends.
    due_set = set(due)
    newer_due = []
    for o in list_objects(copy, copy_bucket, NEWER):
        base = o["Key"][len(NEWER):].rpartition("/")[0]
        if base in gone and base not in due_set:
            continue
        if o["LastModified"] and now - o["LastModified"] > window:
            newer_due.append(o["Key"])
    manifests_due = [k for k in manifest_keys[:-1]
                     if now - _stamp_of(k, MANIFESTS, ".json") > window + timedelta(days=1)]
    stats["superseded_due"], stats["old_manifests_due"] = len(superseded_due), len(manifests_due)
    stats["newer_due"] = len(newer_due)
    if not apply:
        return stats
    # A new manifest key every run: the lock forbids overwriting the previous
    # one. It is written before any delete, so a failed write deletes nothing.
    copy.put_object(Bucket=copy_bucket, Key=f"{MANIFESTS}{_stamp(now)}.json", ContentType="application/json",
                    Body=json.dumps(manifest, sort_keys=True).encode())
    for key in due + superseded_due + newer_due + manifests_due:
        try:
            copy.delete_object(Bucket=copy_bucket, Key=key)
            stats["deleted"] += 1
        except Exception:
            # Every due object is past its lock, so a failure is real. The
            # run reports it; the key stays in the manifest and is retried.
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
    parser.add_argument("--allow-changes", type=int, default=0, help="sync: accept this many changed files")
    args = parser.parse_args(argv)
    main_cfg, copy_cfg = _config(args.store, os.environ if env is None else env)
    clients = (make_client(main_cfg), main_cfg["bucket"], make_client(copy_cfg), copy_cfg["bucket"])
    if args.action == "sync":
        stats = sync(*clients, apply=args.apply, allow_changes=args.allow_changes)
    else:
        stats = reconcile(*clients, apply=args.apply, allow_missing=args.allow_missing)
    print(json.dumps({"action": args.action, "store": args.store, "applied": args.apply, **stats}, sort_keys=True))
    if stats.get("changes_refused"):
        print(f"refusing: {stats['changes_refused']} copied files changed in the main bucket; new files were "
              "still copied. If the changes are expected, pass --allow-changes with the count.", file=sys.stderr)
    return 1 if stats.get("failed") or stats.get("changes_refused") or stats.get("bad_manifests_skipped") else 0


if __name__ == "__main__":
    sys.exit(main())
