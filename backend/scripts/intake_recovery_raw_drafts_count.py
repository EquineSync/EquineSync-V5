#!/usr/bin/env python3
"""Read-only count: private recovery drafts of barn walk notes and voice transcripts that still hold a young
rider's name (promotion 76 checklist; lead's option A, 1 Nov 2026).

Since core/recovery_intake_redaction, the server withholds young riders' names from these drafts before
storing them. Drafts saved before that change, and not saved since, may still hold the raw text. This script
tells the founder how many, per barn, so they can decide whether to rewrite them.

FOUNDER-RUN ONLY. It needs the protected-recovery keyring (INPUT_RECOVERY_ENABLED, _ACTIVE_KEY_ID,
_KEYRING_JSON, _RETENTION_POLICY_ID) as well as MONGO_URL and DB_NAME, because it decrypts each draft in memory
to look. It is never an app route and is not run by the AI group on production. It never writes, and it never
prints draft text, names or person ids: only barn ids and counts.

    MONGO_URL=... DB_NAME=... INPUT_RECOVERY_...=... python backend/scripts/intake_recovery_raw_drafts_count.py > counts.json

Per barn:
- ``in_scope``: drafts whose text is (or was) a barn walk or voice transcript, in ai_intake or ai_workflow;
- ``holding_a_young_riders_name``: of those, drafts whose stored text still changes when names are withheld;
- ``already_withheld``: drafts saved since the change (redaction recorded on the row) or holding no name;
- ``completed`` (content-free markers) and ``undecryptable`` (a missing wrapping key) are counted apart;
- ``unchecked``: in-scope drafts of a barn whose riders could not be read for the check (too many riders, or a
  read error), so the founder sees that barn needs another look rather than a count that silently left it out.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import warnings
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# The app's modules are imported on first use, not at load: core.db builds a client from MONGO_URL as it is
# imported, and a malformed URL must fail inside main()'s guard, reported by its type only.

ADAPTERS = ("ai_intake", "ai_workflow")


def _texts(row, payload):
    """The stored text fields of a walk or transcript draft, or None when the draft is out of scope."""
    from core.recovery_intake_redaction import FLAG, SOURCES, _in_scope
    if row.get("adapter") == "ai_intake":
        if not (row.get(FLAG) or _in_scope(payload.get("sourceType"))):
            return None
        pending = payload.get("pendingCreate") if isinstance(payload.get("pendingCreate"), dict) else {}
        return [payload.get("sourceText"), payload.get("prompt"), *(v for v in pending.values() if isinstance(v, str))]
    sticky = set(row.get(SOURCES) or [])
    texts = []
    for source in payload.get("sources") or []:
        if isinstance(source, dict) and (_in_scope(source.get("source_type")) or (source.get("client_id") and str(source["client_id"]) in sticky)):
            texts += [source.get("source_text"), source.get("prompt")]
    if not texts:
        return None
    # Retained attempts are read only for an in-scope draft; in a workflow mixing types this may over-count
    # (an invoice attempt naming a rider), which errs towards reporting a draft for review.
    for entry in (payload.get("attempts") or {}).values():
        inner = (((entry or {}).get("body") or {}).get("payload") or {}) if isinstance(entry, dict) else {}
        if isinstance(inner, dict):
            texts += [inner.get("source_text"), inner.get("prompt")]
    return texts


async def count(db):
    from core import input_recovery as recovery
    from core.ai_minor_names import barn_minor_names, redactor
    _, keys, _ = recovery.configuration()
    cleaners = {}
    out = defaultdict(lambda: defaultdict(int))
    for row in await db[recovery.COLLECTION].find({}, {"_id": 0}).to_list(None):
        if row.get("adapter") not in ADAPTERS or not row.get("snapshot"):
            continue
        barn = row.get("barn_id") or "unknown"
        try:
            snapshot = row["snapshot"]
            key = recovery._unwrap(row, keys)
            plain = recovery.AESGCM(key).decrypt(recovery.unb64(snapshot["nonce_b64"], 12), recovery.unb64(snapshot["ciphertext_b64"]),
                                                 recovery.snapshot_aad(row, snapshot["revision"]))
            payload = json.loads(plain)
        except Exception:
            out[barn]["undecryptable"] += 1
            continue
        if "_recovery_completed" in payload:
            out[barn]["completed"] += 1
            continue
        found = _texts(row, payload)
        if found is None:
            continue
        texts = [t for t in found if isinstance(t, str) and t]
        out[barn]["in_scope"] += 1
        if barn not in cleaners:
            try:
                cleaners[barn] = redactor(await barn_minor_names(db, {"barn_id": barn, "role": "admin"}))
            except Exception:
                cleaners[barn] = None
        clean = cleaners[barn]
        if clean is None:
            out[barn]["unchecked"] += 1
            continue
        if any(clean(t, None) != t for t in texts):
            out[barn]["holding_a_young_riders_name"] += 1
        else:
            out[barn]["already_withheld"] += 1
    return {"barns": {barn: dict(counts) for barn, counts in sorted(out.items())},
            "totals": {k: sum(c.get(k, 0) for c in out.values()) for k in ("in_scope", "holding_a_young_riders_name",
                                                                            "already_withheld", "completed", "undecryptable",
                                                                            "unchecked")}}


async def main() -> int:
    from motor.motor_asyncio import AsyncIOMotorClient
    url, name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not url or not name:
        print("Set MONGO_URL and DB_NAME", file=sys.stderr)
        return 2
    client = None
    try:  # a client (ours, or core.db's on import) parses the URL and can quote part of it: reported by type only
        with warnings.catch_warnings():  # pymongo warns about a bad URL option by quoting its value
            warnings.simplefilter("ignore")
            from core import input_recovery  # noqa: F401  (imports core.db, which reads MONGO_URL)
            client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=5000)
        print(json.dumps(await count(client[name]), indent=2, sort_keys=True))
    except Exception as exc:  # the keyring not configured, among others; never echo a value
        print(f"Count failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
