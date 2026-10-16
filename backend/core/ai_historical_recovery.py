"""Read-only author history for obsolete private AI review versions.

No editing, confirmation restoration, operational save or provider call.
"""
import json
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core.tenancy import resolve_barn_id


def source_aad(row):
    from core.input_recovery import binding_for, canonical
    return canonical({"binding": binding_for(row), "purpose": "ai-original-output-v1"})


async def capture_original_output(db, user, row, key):
    from core.input_recovery import MAX_BYTES, b64, canonical, fail
    from routes.ai_assistant import _output_version
    job = await db.ai_draft_jobs.find_one({"id": row["record_id"], "user_id": user["id"], "barn_id": row["barn_id"]})
    if not job or _output_version(job) != row["source_version"]:
        fail(409, "recovery_source_changed", "The source changed. Open its current review before restoring edits.")
    value = {name: job.get(name) for name in ("source_id", "source_type", "source_sha256", "draft_result")}
    value["source_version"] = row["source_version"]
    plaintext = canonical(value)
    if len(plaintext) > MAX_BYTES:
        fail(422, "recovery_source_too_large", "This source is too large for private version recovery.")
    nonce = secrets.token_bytes(12)
    return {"source_id": job.get("source_id"), "nonce_b64": b64(nonce),
            "ciphertext_b64": b64(AESGCM(key).encrypt(nonce, plaintext, source_aad(row)))}


async def historical_review(db, user, draft_id):
    from core.input_recovery import RecoveryStore, authorize, configuration, fail, _unwrap, unb64, validate_subject_fields
    from core.recovery_disposition import require_current_policy
    _, keys, _ = configuration()
    row = await db.private_input_recovery.find_one({"draft_id": draft_id, "user_id": user["id"],
        "barn_id": resolve_barn_id(user), "adapter": "ai_review", "state": "active"})
    if not row:
        fail(404, "recovery_not_found", "This private recovery draft is unavailable.")
    access = await authorize(db, user, row, allow_historical_ai=True)
    if not access["historical"]:
        fail(409, "recovery_current_version", "This version is current. Use its current review.")
    require_current_policy(row)
    key = _unwrap(row, keys)
    payload = RecoveryStore(db)._decrypt_snapshot(row, key)
    await validate_subject_fields(db, user, row, payload)
    original = None
    envelope = row.get("ai_original_output")
    if envelope:
        try:
            original = json.loads(AESGCM(key).decrypt(unb64(envelope["nonce_b64"], 12), unb64(envelope["ciphertext_b64"]), source_aad(row)))
        except (KeyError, InvalidTag, ValueError, TypeError, UnicodeDecodeError):
            fail(422, "recovery_invalid", "The historical source could not be verified.")
    # Return display-only raw input. Pending commands and saved review choices
    # never enter the editable current-version confirmation flow.
    return {"draft_id": row["draft_id"], "record_id": row["record_id"], "source_version": row["source_version"],
        "current_source_version": access["current_source_version"], "historical": True, "read_only": True,
        "unconfirmed": True, "official_action": False, "original_output": original,
        "original_output_available": original is not None,
        "private_input": {name: payload.get(name) for name in ("reviewNote", "candidateEdits")}}
