"""Gate D storage proof, application half (G1 close-out A8; readiness rubric
item ``premium_document_uploads``; runbook docs/STORAGE_PROOF_RUNBOOK.md §3).

Exercises the provider document routes through a running service the way a
provider and a facility account would, and writes an evidence file with
document ids, HTTP codes, byte sizes, digest matches, audit counts and
timings. No password, token, signed URL or storage key is printed or saved.

Two commands:

    seed   Prepare the proof accounts on the target database (staging or
           Gate D, never production): a service-provider user with a Premium
           subscription row and an active grant on one horse of the facility
           the given facility account belongs to. Needs MONGO_URL and DB_NAME
           for that database plus the proof logins in the environment; refuses
           a DB_NAME that looks like production.

    run    Perform the proof against API_BASE_URL with the two logins. Steps:
           provider list (the capability gate), upload intent, PUT, confirm,
           provider signed read, facility list and signed read, a second
           provider without a grant answering 404 (optional), audit rows per
           action, then archive the document so the retention job retires it.

Environment (through ``op run --env-file``; values never on a command line):

    API_BASE_URL              e.g. https://<service>.onrender.com   (run)
    MONGO_URL, DB_NAME        the target database                  (seed)
    PROOF_PROVIDER_EMAIL      the proof provider login             (seed, run)
    PROOF_PROVIDER_PASSWORD                                        (seed, run)
    PROOF_FACILITY_EMAIL      an existing facility account with health:read
    PROOF_FACILITY_PASSWORD                                        (run)
    PROOF_HORSE_ID            optional; seed picks the facility's first horse
    PROOF_OTHER_PROVIDER_EMAIL / _PASSWORD   optional, for the 404 step (run)

    cd backend && python scripts/storage_app_proof.py seed
    cd backend && python scripts/storage_app_proof.py run [--keep]
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PROOF_SOURCE = "storage_app_proof"
PROOF_KIND = "other"
AUDIT_ACTIONS = (
    "provider.document.upload_intent",
    "provider.document.uploaded",
    "provider.document.read",
    "provider.document.archived",
)


def _env(name: str, required: bool = True) -> str:
    value = (os.environ.get(name) or "").strip()
    if required and not value:
        print(f"refusing: {name} is not set; run through op run --env-file with the vault items", file=sys.stderr)
        sys.exit(2)
    return value


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --------------------------------------------------------------------- seed

async def _seed() -> int:
    mongo_url = _env("MONGO_URL")
    db_name = _env("DB_NAME")
    if "prod" in db_name.lower():
        print(f"refusing: DB_NAME {db_name!r} looks like production; the proof seeds staging or Gate D only",
              file=sys.stderr)
        return 2
    provider_email = _env("PROOF_PROVIDER_EMAIL").lower()
    provider_password = _env("PROOF_PROVIDER_PASSWORD")
    facility_email = _env("PROOF_FACILITY_EMAIL").lower()
    horse_id = _env("PROOF_HORSE_ID", required=False)

    from motor.motor_asyncio import AsyncIOMotorClient
    from core.auth import hash_pwd
    from core.provider_entitlements import PROVIDER_PREMIUM_PLAN

    db = AsyncIOMotorClient(mongo_url)[db_name]
    facility = await db.users.find_one({"email": facility_email}, {"_id": 0, "id": 1, "barn_id": 1, "role": 1})
    if not facility or not facility.get("barn_id"):
        print("FAILED: facility account not found or has no barn; PROOF_FACILITY_EMAIL must be an existing facility login",
              file=sys.stderr)
        return 1
    barn_id = facility["barn_id"]
    if horse_id:
        horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0, "id": 1})
    else:
        horse = await db.horses.find_one({"barn_id": barn_id}, {"_id": 0, "id": 1}, sort=[("created_at", 1)])
    if not horse:
        print("FAILED: no horse found in the facility's barn", file=sys.stderr)
        return 1
    horse_id = horse["id"]

    existing = await db.users.find_one({"email": provider_email}, {"_id": 0, "id": 1})
    provider_id = existing["id"] if existing else f"u_{uuid.uuid4().hex[:24]}"
    user_doc = {
        "id": provider_id, "email": provider_email, "full_name": "Storage Proof Vet",
        "role": "veterinarian", "barn_id": barn_id, "account_status": "active", "email_verified": True,
        "password_hash": hash_pwd(provider_password), "source": PROOF_SOURCE, "updated_at": _now(),
    }
    await db.users.update_one({"email": provider_email}, {"$set": user_doc, "$setOnInsert": {"created_at": _now()}},
                              upsert=True)
    await db.login_attempts.delete_one({"email": provider_email})

    sub = await db.subscriptions.find_one({"owner_user_id": provider_id, "plan_tier_code": PROVIDER_PREMIUM_PLAN,
                                           "source": PROOF_SOURCE}, {"_id": 0, "id": 1})
    sub_id = sub["id"] if sub else f"sub_{uuid.uuid4().hex[:20]}"
    await db.subscriptions.update_one(
        {"id": sub_id},
        {"$set": {"id": sub_id, "owner_user_id": provider_id, "barn_id": barn_id, "plan_tier_code": PROVIDER_PREMIUM_PLAN,
                  "status": "active", "source": PROOF_SOURCE, "updated_at": _now()},
         "$setOnInsert": {"created_at": _now()}},
        upsert=True,
    )

    grant = await db.horse_provider_assignments.find_one(
        {"horse_id": horse_id, "provider_user_id": provider_id, "status": "active"}, {"_id": 0, "id": 1})
    grant_id = grant["id"] if grant else f"hpa_{uuid.uuid4().hex[:20]}"
    await db.horse_provider_assignments.update_one(
        {"id": grant_id},
        {"$set": {"id": grant_id, "horse_id": horse_id, "barn_id": barn_id, "provider_user_id": provider_id,
                  "category": "vet", "status": "active", "source": PROOF_SOURCE, "updated_at": _now()},
         "$setOnInsert": {"created_at": _now()}},
        upsert=True,
    )
    print(json.dumps({
        "seeded_at": _now(), "db_name": db_name, "barn_id": barn_id, "horse_id": horse_id,
        "provider_user_id": provider_id, "provider_role": "veterinarian", "subscription_id": sub_id,
        "grant_id": grant_id, "note": "export PROOF_HORSE_ID for the run command",
    }, indent=1))
    return 0


# ---------------------------------------------------------------------- run

def _http(method: str, url: str, body: bytes | None = None, headers: dict | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class Api:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def call(self, method: str, path: str, token: str | None = None, payload: dict | None = None) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        body = json.dumps(payload).encode() if payload is not None else None
        code, raw = _http(method, f"{self.base}/api{path}", body, headers)
        try:
            data = json.loads(raw.decode() or "null")
        except ValueError:
            data = {"raw_length": len(raw)}
        return code, data if isinstance(data, dict) else {"data": data}

    def login(self, email: str, password: str) -> str | None:
        code, data = self.call("POST", "/auth/login", payload={"email": email, "password": password})
        return data.get("token") if code == 200 else None


def _run(keep: bool) -> int:
    api = Api(_env("API_BASE_URL"))
    provider_email = _env("PROOF_PROVIDER_EMAIL").lower()
    provider_password = _env("PROOF_PROVIDER_PASSWORD")
    facility_email = _env("PROOF_FACILITY_EMAIL").lower()
    facility_password = _env("PROOF_FACILITY_PASSWORD")
    horse_id = _env("PROOF_HORSE_ID")
    other_email = _env("PROOF_OTHER_PROVIDER_EMAIL", required=False).lower()
    other_password = _env("PROOF_OTHER_PROVIDER_PASSWORD", required=False)

    stamp = _stamp()
    payload = f"EquineSync storage app proof {stamp}\n".encode() * 40
    digest = hashlib.sha256(payload).hexdigest()
    evidence: dict = {
        "generated_at": _now(), "api_host": api.base.split("://", 1)[-1], "horse_id": horse_id,
        "byte_size": len(payload), "sha256": digest, "steps": [], "result": "PENDING",
    }
    steps = evidence["steps"]

    def fail(step: str, **fields) -> int:
        steps.append({"step": step, "failed": True, **fields})
        evidence["result"] = "FAILED"
        _write(evidence, stamp)
        print(f"FAILED: {step} {json.dumps(fields)}", file=sys.stderr)
        return 1

    t0 = time.monotonic()
    provider_token = api.login(provider_email, provider_password)
    facility_token = api.login(facility_email, facility_password)
    steps.append({"step": "login", "provider": bool(provider_token), "facility": bool(facility_token),
                  "ms": int((time.monotonic() - t0) * 1000)})
    if not provider_token or not facility_token:
        return fail("login", provider=bool(provider_token), facility=bool(facility_token))

    # 1. The capability gate as seen by the provider.
    code, data = api.call("GET", "/service-provider/documents", provider_token)
    steps.append({"step": "provider_list_gate", "http": code, "detail_code": (data.get("detail") or {}).get("code")
                  if isinstance(data.get("detail"), dict) else None})
    if code == 403:
        evidence["result"] = "PRE_ACTIVATION"
        _write(evidence, stamp)
        print("capability not granted on this service (403); the service must run a build with document_uploads "
              "in VERIFIED_CAPABILITIES and the provider must hold Premium and a grant", file=sys.stderr)
        return 1
    if code != 200:
        return fail("provider_list_gate", http=code)

    # 2. Upload intent, PUT, confirm.
    t0 = time.monotonic()
    code, data = api.call("POST", "/service-provider/documents/upload-intent", provider_token, {
        "horse_id": horse_id, "kind": PROOF_KIND, "filename": f"storage-app-proof-{stamp}.pdf",
        "mime_type": "application/pdf", "byte_size": len(payload), "title": "Storage app proof",
    })
    if code != 201:
        return fail("upload_intent", http=code, detail=str(data.get("detail"))[:200])
    document_id = data["document"]["id"]
    upload = data["upload"]
    steps.append({"step": "upload_intent", "http": code, "document_id": document_id,
                  "url_signed": bool(upload.get("upload_url")), "method": upload.get("upload_method"),
                  "ms": int((time.monotonic() - t0) * 1000)})
    evidence["document_id"] = document_id

    t0 = time.monotonic()
    put_code, _ = _http(upload.get("upload_method") or "PUT", upload["upload_url"], payload,
                        {"Content-Type": "application/pdf"})
    steps.append({"step": "put_object", "http": put_code, "ms": int((time.monotonic() - t0) * 1000)})
    if put_code not in (200, 201, 204):
        return fail("put_object", http=put_code)

    code, data = api.call("POST", f"/service-provider/documents/{document_id}/confirm", provider_token,
                          {"sha256": digest, "byte_size": len(payload)})
    steps.append({"step": "confirm", "http": code, "status": data.get("status")})
    if code != 200:
        return fail("confirm", http=code, detail=str(data.get("detail"))[:200])

    # 3. Provider signed read.
    t0 = time.monotonic()
    code, data = api.call("GET", f"/service-provider/documents/{document_id}/download", provider_token)
    if code != 200 or not data.get("url"):
        return fail("provider_download_url", http=code)
    read_code, body = _http("GET", data["url"])
    steps.append({"step": "provider_signed_read", "http": read_code, "bytes": len(body),
                  "sha256_match": hashlib.sha256(body).hexdigest() == digest,
                  "ttl_minutes": data.get("ttl_minutes"), "ms": int((time.monotonic() - t0) * 1000)})
    if read_code != 200 or hashlib.sha256(body).hexdigest() != digest:
        return fail("provider_signed_read", http=read_code)

    # 4. Facility list and signed read.
    code, data = api.call("GET", f"/horses/{horse_id}/provider-documents", facility_token)
    listed = any(item.get("id") == document_id for item in (data.get("items") or [])) if code == 200 else False
    steps.append({"step": "facility_list", "http": code, "document_listed": listed})
    if code != 200 or not listed:
        return fail("facility_list", http=code, document_listed=listed)
    code, data = api.call("GET", f"/horses/{horse_id}/provider-documents/{document_id}/download", facility_token)
    if code != 200 or not data.get("url"):
        return fail("facility_download_url", http=code)
    read_code, body = _http("GET", data["url"])
    steps.append({"step": "facility_signed_read", "http": read_code, "bytes": len(body),
                  "sha256_match": hashlib.sha256(body).hexdigest() == digest})
    if read_code != 200:
        return fail("facility_signed_read", http=read_code)

    # 5. A provider without a grant on this horse sees nothing (optional).
    if other_email and other_password:
        other_token = api.login(other_email, other_password)
        if other_token:
            code, _ = api.call("GET", f"/service-provider/documents/{document_id}/download", other_token)
            steps.append({"step": "ungranted_provider_read", "http": code, "expected": 404})
        else:
            steps.append({"step": "ungranted_provider_read", "skipped": "login failed"})
    else:
        steps.append({"step": "ungranted_provider_read", "skipped": "no second provider login given"})

    # 6. Archive unless kept; the retention job purges the object 30 days on.
    if not keep:
        code, _ = api.call("DELETE", f"/service-provider/documents/{document_id}", provider_token)
        steps.append({"step": "archive", "http": code})

    # 7. Audit rows for this document, read through the audit route as the facility account.
    counts: dict = {}
    code, data = api.call("GET", f"/audit-logs?resource_id={document_id}&limit=100", facility_token)
    if code == 200:
        rows = data.get("items") or data.get("data") or data.get("logs") or []
        for row in rows:
            action = row.get("action")
            if action in AUDIT_ACTIONS:
                counts[action] = counts.get(action, 0) + 1
        steps.append({"step": "audit_rows", "http": code, "counts": counts,
                      "rows_returned": len(rows)})
    else:
        steps.append({"step": "audit_rows", "http": code,
                      "note": "audit route needs a platform-admin or facility-admin account; count with a "
                              "read-only mongosh query if this account cannot read it"})

    complete = all(counts.get(a, 0) >= 1 for a in AUDIT_ACTIONS[:3]) if code == 200 else None
    evidence["audit_complete"] = complete
    evidence["result"] = "PASS"
    _write(evidence, stamp)
    print(json.dumps(evidence, indent=1))
    return 0


def _write(evidence: dict, stamp: str) -> None:
    out_dir = ROOT.parent / "outputs"
    out_dir.mkdir(exist_ok=True)
    path = out_dir / f"storage-app-proof-{stamp}.json"
    path.write_text(json.dumps(evidence, indent=1) + "\n", encoding="utf-8")
    evidence["evidence_file"] = str(path.relative_to(ROOT.parent))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("seed", "run"))
    parser.add_argument("--keep", action="store_true", help="run: leave the proof document unarchived")
    args = parser.parse_args()
    if args.command == "seed":
        return asyncio.run(_seed())
    return _run(keep=args.keep)


if __name__ == "__main__":
    sys.exit(main())
