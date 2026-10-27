#!/usr/bin/env python3
"""FF-44-R003 / founder decision B28 (checklist P3): copy uploaded files to a
locked copy bucket, and remove deleted files from the copy after 7 days.

Cloudflare R2 has no replication and no soft delete, so B28 is met with two
jobs against a copy bucket that carries a 7-day bucket lock:

    sync       every 15 minutes or less. Copies objects that are new or
               changed in the main bucket. It never deletes.
    reconcile  daily. Records when each copy object's key first went
               missing from the main bucket, and deletes the copy once it has
               been missing for more than RECOVERY_DAYS. A key that comes
               back is forgotten. The lock counts from upload, not from the
               deletion, so the job keeps its own "missing since" record in a
               manifest object inside the copy bucket.

Both default to a dry run that counts what they would do. `--apply` acts.
Output is counts only: no object key, content or credential is printed.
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
from typing import Callable, Dict, Iterator, Mapping, Optional, Tuple

RECOVERY_DAYS = 7
# A misconfigured or empty main bucket would make every copy look deleted.
# Refuse to record or delete when more than this share of the copy is missing
# from main (and more than a handful of objects), so a wrong setting can never
# empty the copy a week later.
MAX_MISSING_FRACTION = 0.2
MAX_MISSING_FLOOR = 10
MANIFEST_KEY = "_reliability/missing-since.json"
_PREFIXES = {"files": "STORAGE_", "ai": "AI_STORAGE_"}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def list_objects(client, bucket: str) -> Iterator[Dict]:
    """Every object in a bucket as {Key, ETag, Size}, across pages."""
    token: Optional[str] = None
    while True:
        params = {"Bucket": bucket, **({"ContinuationToken": token} if token else {})}
        page = client.list_objects_v2(**params)
        for item in page.get("Contents", []) or []:
            yield {"Key": item["Key"], "ETag": item.get("ETag"), "Size": item.get("Size")}
        if not page.get("IsTruncated"):
            return
        token = page.get("NextContinuationToken")


def sync(main, main_bucket: str, copy, copy_bucket: str, *, apply: bool) -> Dict[str, int]:
    """Copy new or changed objects from main to copy. Never deletes."""
    present = {o["Key"]: (o["ETag"], o["Size"]) for o in list_objects(copy, copy_bucket)}
    stats = {"main_objects": 0, "already_copied": 0, "to_copy": 0, "copied": 0, "failed": 0}
    for obj in list_objects(main, main_bucket):
        if obj["Key"] == MANIFEST_KEY:
            continue
        stats["main_objects"] += 1
        if present.get(obj["Key"]) == (obj["ETag"], obj["Size"]):
            stats["already_copied"] += 1
            continue
        stats["to_copy"] += 1
        if not apply:
            continue
        try:
            got = main.get_object(Bucket=main_bucket, Key=obj["Key"])
            extra = {"ContentType": got["ContentType"]} if got.get("ContentType") else {}
            copy.put_object(Bucket=copy_bucket, Key=obj["Key"], Body=got["Body"].read(), **extra)
            stats["copied"] += 1
        except Exception:
            # A key reused inside the copy's lock window refuses the overwrite;
            # it is retried on the next run and stays counted as a failure.
            stats["failed"] += 1
    return stats


def _load_manifest(copy, copy_bucket: str) -> Dict[str, str]:
    try:
        raw = copy.get_object(Bucket=copy_bucket, Key=MANIFEST_KEY)["Body"].read()
    except Exception as error:
        if getattr(error, "response", {}).get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            return {}
        raise
    data = json.loads(raw or b"{}")
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        raise ValueError("The missing-since manifest is not a key-to-time map; refusing to delete anything.")
    return data


def reconcile(main, main_bucket: str, copy, copy_bucket: str, *, apply: bool,
              now: Optional[datetime] = None, days: int = RECOVERY_DAYS) -> Dict[str, int]:
    """Delete copies whose main object has been gone for more than `days`."""
    now = now or datetime.now(timezone.utc)
    in_main = {o["Key"] for o in list_objects(main, main_bucket)}
    in_copy = {o["Key"] for o in list_objects(copy, copy_bucket)} - {MANIFEST_KEY}
    gone = in_copy - in_main
    if len(gone) > MAX_MISSING_FLOOR and len(gone) > MAX_MISSING_FRACTION * len(in_copy):
        raise SystemExit(f"refusing: {len(gone)} of {len(in_copy)} copy objects are missing from the main bucket. "
                         "Check the main bucket settings before reconciling.")
    missing_since = _load_manifest(copy, copy_bucket)
    stats = {"copy_objects": len(in_copy), "missing_from_main": 0, "newly_missing": 0,
             "returned": 0, "due_for_deletion": 0, "deleted": 0, "failed": 0}
    manifest: Dict[str, str] = {}
    for key in sorted(gone):
        stats["missing_from_main"] += 1
        since = missing_since.get(key)
        if since is None:
            stats["newly_missing"] += 1
            manifest[key] = _iso(now)
            continue
        if now - datetime.fromisoformat(since) <= timedelta(days=days):
            manifest[key] = since
            continue
        stats["due_for_deletion"] += 1
        if not apply:
            manifest[key] = since
            continue
        try:
            copy.delete_object(Bucket=copy_bucket, Key=key)
            stats["deleted"] += 1
        except Exception:
            # Still inside its bucket lock (or a transient failure): keep the
            # record and try again tomorrow.
            stats["failed"] += 1
            manifest[key] = since
    stats["returned"] = len([k for k in missing_since if k in in_main])
    if apply:
        copy.put_object(Bucket=copy_bucket, Key=MANIFEST_KEY, ContentType="application/json",
                        Body=json.dumps(manifest, sort_keys=True).encode())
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
    args = parser.parse_args(argv)
    main_cfg, copy_cfg = _config(args.store, os.environ if env is None else env)
    run = sync if args.action == "sync" else reconcile
    stats = run(make_client(main_cfg), main_cfg["bucket"], make_client(copy_cfg), copy_cfg["bucket"], apply=args.apply)
    print(json.dumps({"action": args.action, "store": args.store, "applied": args.apply, **stats}, sort_keys=True))
    return 1 if stats.get("failed") else 0


if __name__ == "__main__":
    sys.exit(main())
