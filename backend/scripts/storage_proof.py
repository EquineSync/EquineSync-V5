"""Gate D storage proof, bucket half (G1 close-out A8; readiness rubric items
``object_storage_r2`` and ``premium_document_uploads``).

Proves, against the real Cloudflare R2 bucket the service is configured
for, the four operations provider document uploads depend on: a presigned
PUT, the PUT itself, a short-lived signed read that returns the same bytes,
and the delete the retention job uses. It uses ``backend/storage.py``
exactly as the routes do and writes one small text object under
``proofs/`` that it removes at the end.

Run where the ``STORAGE_*`` variables are set, never with values typed on a
command line: on the Mac through ``op run --env-file`` with the vault items,
or in the Gate D / staging service shell. Output is evidence only: provider,
bucket, endpoint host, key, sizes, HTTP codes, digest match, timings. No
credential and no signed URL is printed.

    cd backend && python scripts/storage_proof.py [--keep]

The second half of the proof, the application routes (upload intent,
confirm, provider signed read, facility list and read, audit rows), is run
through the app with a provider and a facility account; see
docs/STORAGE_PROOF_RUNBOOK.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from storage import S3CompatibleStorage, get_provider  # noqa: E402


def _http(method: str, url: str, body: bytes | None = None, content_type: str | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method)
    if content_type:
        req.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--keep", action="store_true", help="leave the proof object in the bucket (default: delete it)")
    args = parser.parse_args()

    provider = get_provider()
    if not isinstance(provider, S3CompatibleStorage):
        print("refusing: STORAGE_PROVIDER is not r2/s3 or the STORAGE_* variables are not set; "
              "this proof only means something against the real bucket.", file=sys.stderr)
        return 2

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    key = f"proofs/storage-proof-{stamp}.txt"
    payload = f"EquineSync storage proof {stamp}\n".encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    evidence: dict = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": provider.name(),
        "bucket": provider.bucket,
        "endpoint_host": urlsplit(provider.endpoint_url).hostname,
        "key": key,
        "byte_size": len(payload),
        "sha256": digest,
        "steps": [],
    }

    def step(name: str, **fields):
        evidence["steps"].append({"step": name, **fields})
        print(f"  {name}: " + ", ".join(f"{k}={v}" for k, v in fields.items()))

    print(f"== storage proof against {provider.name()} bucket {provider.bucket}")
    t0 = time.monotonic()
    intent = provider.prepare_upload(key=key, mime="text/plain", byte_size=len(payload), ttl_minutes=5)
    step("prepare_upload", method=intent.upload_method, url_signed=bool(intent.upload_url), expires_at=intent.expires_at,
         ms=round((time.monotonic() - t0) * 1000))

    t0 = time.monotonic()
    code, _ = _http("PUT", intent.upload_url, payload, "text/plain")
    step("put_object", http=code, ms=round((time.monotonic() - t0) * 1000))
    if code not in (200, 201, 204):
        print("FAILED: the presigned PUT was refused; check the bucket name, CORS is not involved here, "
              "and that the key has write permission on this bucket.", file=sys.stderr)
        return 1

    t0 = time.monotonic()
    read_url = provider.prepare_read(key=key, ttl_minutes=5)
    code, body = _http("GET", read_url)
    match = hashlib.sha256(body).hexdigest() == digest
    step("signed_read", http=code, bytes=len(body), sha256_match=match, ms=round((time.monotonic() - t0) * 1000))
    if code != 200 or not match:
        print("FAILED: the signed read did not return the object that was written.", file=sys.stderr)
        return 1

    code, _ = _http("GET", provider.public_url_for(key))
    step("unsigned_public_url", http=code, note="documents are read through signed URLs only; a 4xx here is the expected posture")

    if not args.keep:
        import asyncio
        t0 = time.monotonic()
        asyncio.run(provider.delete(key))
        code, _ = _http("GET", provider.prepare_read(key=key, ttl_minutes=1))
        step("delete_object", read_after_delete_http=code, ms=round((time.monotonic() - t0) * 1000))
        if code == 200:
            print("FAILED: the object is still readable after delete.", file=sys.stderr)
            return 1

    evidence["result"] = "PASS"
    out = ROOT.parent / "outputs" / f"storage-proof-{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(evidence, indent=1), encoding="utf-8")
    print(f"PASS. Evidence written to {out} (no secrets, no signed URLs).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
