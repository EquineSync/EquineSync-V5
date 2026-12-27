"""G7: the private-recovery key rewrap's apply run under the durable action runner, on a real MongoDB.

An apply run stores its audit intent before any key is rewrapped, carries an Idempotency-Key and applies once:
the same key answers with the saved result, the continuation id included. No one record proves a batch, so a
batch stopped after its first write is held, never run again under that key. The audit rows carry the counters
and the truncation flag only: no key id, wrapped material or record id. The gates are as before (super_admin,
then a step-up for an apply), and a dry run is unchanged: no key, no intent, nothing written.
"""
from __future__ import annotations

import csv
import json
import secrets
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import AutoReconnect

from core import admin_action_claims as claims
from core import audit_policy
from core import input_recovery as recovery
from core import recovery_disposition as disposition
from routes import retention as retention_routes
from test_admin_audit_p01e2 import _super_admin

URL = "/api/admin/retention/recovery/rewrap"
ACTION = "admin.retention.recovery.rewrap"
ROUTE = ("POST", URL)
OLD, NEW = bytes(range(32)), bytes(reversed(range(32)))
# Distinctive, so the audit rows can be searched for them.
OLD_ID, NEW_ID = "g7-keyring-old", "g7-keyring-new"


@pytest.fixture
def ring(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
    monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", disposition.POLICY_ID)
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", NEW_ID)
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({OLD_ID: recovery.b64(OLD), NEW_ID: recovery.b64(NEW)}))
    uid, barn, headers = _super_admin(db)
    tag = uuid.uuid4().hex[:10]
    drafts = [f"g7-draft-{tag}-{n}" for n in (1, 2, 3)]
    for draft in drafts:
        row = {"_id": draft, "draft_id": draft, "user_id": f"g7-owner-{tag}", "barn_id": barn,
               "adapter": "invoice_composer", "subject_id": "g7-subject", "record_id": "g7-record",
               "source_version": "g7:v1", "schema_version": recovery.SCHEMA_VERSION, "state": "active",
               "revision": 0, "snapshot": None, "retention_policy_id": disposition.POLICY_ID}
        row["wrapped_key"] = recovery._wrap(secrets.token_bytes(32), row, OLD_ID, OLD)
        db[recovery.COLLECTION].insert_one(row)
    return SimpleNamespace(db=db, client=client, uid=uid, headers=headers, drafts=drafts)


def _key(name):
    return f"g7-{name}-{uuid.uuid4().hex[:12]}"


def _send(ring, key, body, headers=None):
    return ring.client.post(URL, json=body, headers={**(headers or ring.headers), **({claims.HEADER: key} if key else {})})


def _answer(ring, key, body):
    """The answer, or None when the request raised instead of answering (a batch that failed as if it had
    never begun lets its store error out, and frees its key)."""
    try:
        return _send(ring, key, body)
    except Exception:
        return None


def _key_ids(ring):
    return [ring.db[recovery.COLLECTION].find_one({"_id": d})["wrapped_key"]["key_id"] for d in ring.drafts]


def _rows(ring):
    return list(ring.db.audit_log.find({"action": {"$in": [ACTION, ACTION + ".intent"]}}, {"_id": 0}))


def _claims(ring):
    return list(ring.db[claims.COLLECTION].find({"action": ACTION}))


def _first_write_fails_after(monkeypatch, writes_before_failing):
    """The rewrap's row writes reach the store this many times; the next one raises."""
    original, seen = AsyncIOMotorCollection.update_one, []

    async def patched(self, *args, **kwargs):
        if self.name == recovery.COLLECTION:
            seen.append(True)
            if len(seen) == writes_before_failing + 1:
                raise AutoReconnect("synthetic: connection lost")
        return await original(self, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", patched)
    return seen


# ---------------------------------------------------------------------------
# Gates and the dry run, as before

def test_an_apply_run_without_a_key_is_refused_and_rewraps_nothing(ring):
    r = _send(ring, None, {"apply": True})
    assert r.status_code == 428, r.text
    assert _key_ids(ring) == [OLD_ID] * 3 and _rows(ring) == [] and _claims(ring) == []


def test_only_a_super_admin_reaches_the_runner(ring):
    ring.db.users.update_one({"id": ring.uid}, {"$set": {"platform_role": "platform_admin"}})
    r = _send(ring, _key("pa"), {"apply": True})
    assert r.status_code == 403, r.text
    assert _key_ids(ring) == [OLD_ID] * 3 and _claims(ring) == []


def test_a_dry_run_needs_no_key_and_writes_no_intent(ring):
    r = _send(ring, None, {"apply": False})
    assert r.status_code == 200 and r.json()["mode"] == "dry_run", r.text
    assert r.json()["counts"] == {"would_rewrap": 3} and "audit_action_id" not in r.json()
    assert _key_ids(ring) == [OLD_ID] * 3 and _rows(ring) == [] and _claims(ring) == []


# ---------------------------------------------------------------------------
# One apply per key, and its answer

def test_an_apply_run_rewraps_once_and_its_key_answers_the_same_again(ring):
    key = _key("once")
    first = _send(ring, key, {"apply": True, "limit": 2})
    assert first.status_code == 200, first.text
    body = first.json()
    assert (body["mode"], body["counts"], body["truncated"], body["next_after"]) == (
        "apply", {"rewrapped": 2}, True, ring.drafts[1])
    assert (body["audit_outcome"], body["audit_outcome_recorded"], body["idempotency_key"]) == ("success", True, key)
    assert _key_ids(ring) == [NEW_ID, NEW_ID, OLD_ID]
    stamped = [ring.db[recovery.COLLECTION].find_one({"_id": d})["last_key_rotation"] for d in ring.drafts[:2]]
    again = _send(ring, key, {"apply": True, "limit": 2})
    assert again.status_code == 200 and again.json()["replayed"] is True, again.text
    # The whole answer again, continuation included. Run a second time it would count two rows already current.
    assert {k: v for k, v in again.json().items() if k != "replayed"} == body
    assert [ring.db[recovery.COLLECTION].find_one({"_id": d})["last_key_rotation"] for d in ring.drafts[:2]] == stamped
    assert len(_claims(ring)) == 1
    assert sorted(row["metadata"]["phase"] for row in _rows(ring)) == ["intent", "outcome"]
    # The next batch, from the continuation id, under a new key.
    rest = _send(ring, _key("rest"), {"apply": True, "limit": 2, "after": body["next_after"]})
    assert rest.status_code == 200, rest.text
    assert (rest.json()["counts"], rest.json()["truncated"], rest.json()["next_after"]) == ({"rewrapped": 1}, False, None)
    assert _key_ids(ring) == [NEW_ID] * 3


def test_a_key_sent_with_a_different_batch_is_refused(ring):
    key = _key("mismatch")
    assert _send(ring, key, {"apply": True, "limit": 1}).status_code == 200
    r = _send(ring, key, {"apply": True, "limit": 2})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "admin_action_mismatch", r.text
    assert _key_ids(ring) == [NEW_ID, OLD_ID, OLD_ID]


# ---------------------------------------------------------------------------
# What the audit rows may hold

_RUNNER_INTENT = {"claim_id", "idempotency_key_supplied", "attempt", "action_id", "phase"}
_RUNNER_OUTCOME = {"action_id", "phase", "external_started_at"}


def _assert_content_free(ring):
    """Neither row names a key id, wrapped material or a record id."""
    text = json.dumps(_rows(ring), default=str)
    for secret in (OLD_ID, NEW_ID, "nonce", "ciphertext", "wrapped_key", *ring.drafts):
        assert secret not in text, secret


def test_the_audit_rows_carry_only_the_counters_and_the_truncation_flag(ring):
    first = _send(ring, _key("rows"), {"apply": True, "limit": 2})
    assert first.status_code == 200, first.text
    [intent] = [row for row in _rows(ring) if row["metadata"]["phase"] == "intent"]
    [outcome] = [row for row in _rows(ring) if row["metadata"]["phase"] == "outcome"]
    assert set(intent["metadata"]) == _RUNNER_INTENT | {"limit", "continues_batch"}, intent["metadata"]
    assert (intent["metadata"]["limit"], intent["metadata"]["continues_batch"]) == (2, False)
    assert set(outcome["metadata"]) == _RUNNER_OUTCOME | {"counts", "truncated"}, outcome["metadata"]
    assert outcome["metadata"]["counts"] == {"rewrapped": 2} and outcome["metadata"]["truncated"] is True
    assert outcome["resource_id"] == "rewrap_batch" and outcome["outcome"] == "success"
    _assert_content_free(ring)
    # A continued batch says only that it continues one.
    assert _send(ring, _key("rows2"), {"apply": True, "after": first.json()["next_after"]}).status_code == 200
    continued = [row for row in _rows(ring) if row["metadata"]["phase"] == "intent" and row["metadata"]["continues_batch"]]
    assert len(continued) == 1
    _assert_content_free(ring)


def test_no_counter_outside_the_allowlist_reaches_the_outcome_or_the_answer(ring, monkeypatch):
    async def leaky(db, **kwargs):
        await kwargs["begin"]()
        return {"mode": "apply", "truncated": False, "next_after": None,
                "counts": {"rewrapped": 1, "held": True, "from_key_id": OLD_ID, "wrapped_key": "material",
                           "would_rewrap": 2.0, "key_unavailable": 3}}
    monkeypatch.setattr(disposition, "rewrap_batch", leaky)
    r = _send(ring, _key("leak"), {"apply": True})
    assert r.status_code == 200, r.text
    assert r.json()["counts"] == {"rewrapped": 1, "key_unavailable": 3}
    [outcome] = [row for row in _rows(ring) if row["metadata"]["phase"] == "outcome"]
    assert outcome["metadata"]["counts"] == {"rewrapped": 1, "key_unavailable": 3}
    assert set(outcome["metadata"]["counts"]) <= set(retention_routes._REWRAP_COUNTERS)
    assert all(type(v) is int for v in outcome["metadata"]["counts"].values())
    _assert_content_free(ring)


# ---------------------------------------------------------------------------
# Refusals and uncertainty

def test_an_intent_the_audit_store_refuses_rewraps_nothing_and_frees_the_key(ring, monkeypatch):
    original = AsyncIOMotorCollection.insert_one

    async def refuse(self, doc, *args, **kwargs):
        if self.name == "audit_log" and doc.get("action") == ACTION + ".intent":
            raise AutoReconnect("synthetic: the audit store is unreachable")
        return await original(self, doc, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", refuse)
    key = _key("refused")
    r = _send(ring, key, {"apply": True})
    assert r.status_code == 503, r.text
    assert _key_ids(ring) == [OLD_ID] * 3 and _rows(ring) == []
    [claim] = _claims(ring)
    assert (claim["state"], claim["effect_started_at"], claim.get("result")) == (claims.OPEN, None, None)
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", original)
    assert _send(ring, key, {"apply": True}).status_code == 200 and _key_ids(ring) == [NEW_ID] * 3


def test_a_keyring_that_is_not_configured_is_refused_before_any_intent(ring, monkeypatch):
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "false")
    key = _key("unconfigured")
    r = _send(ring, key, {"apply": True})
    assert r.status_code == 503 and r.json()["detail"]["code"] == "recovery_unavailable", r.text
    assert _rows(ring) == [] and _key_ids(ring) == [OLD_ID] * 3
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
    assert _send(ring, key, {"apply": True}).status_code == 200 and _key_ids(ring) == [NEW_ID] * 3


def test_a_batch_stopped_after_its_first_write_is_uncertain_and_never_run_again_under_its_key(ring, monkeypatch):
    seen = _first_write_fails_after(monkeypatch, 1)
    key = _key("stopped")
    first = _answer(ring, key, {"apply": True})
    assert first is not None and first.status_code == 503, first and first.text
    said = first.json()["detail"]
    assert (said["code"], said["idempotency_key"], said["audit_outcome"]) == ("admin_action_uncertain", key, "uncertain")
    [claim] = _claims(ring)
    assert said["action_id"] == claim["action_id"] and claim["state"] == claims.UNCERTAIN
    assert _key_ids(ring) == [NEW_ID, OLD_ID, OLD_ID] and len(seen) == 2
    again = _send(ring, key, {"apply": True})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "admin_action_unresolved", again.text
    assert len(seen) == 2 and _key_ids(ring) == [NEW_ID, OLD_ID, OLD_ID]
    [outcome] = [row for row in _rows(ring) if row["metadata"]["phase"] == "outcome"]
    assert outcome["outcome"] == "uncertain"
    _assert_content_free(ring)


def test_a_first_write_that_fails_is_after_the_batch_began_so_its_key_is_held(ring, monkeypatch):
    seen = _first_write_fails_after(monkeypatch, 0)
    key = _key("first-write")
    first = _answer(ring, key, {"apply": True})
    assert first is not None and first.status_code == 503, first and first.text
    assert first.json()["detail"]["code"] == "admin_action_uncertain", first.text
    assert len(seen) == 1 and _key_ids(ring) == [OLD_ID] * 3
    again = _send(ring, key, {"apply": True})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "admin_action_unresolved", again.text
    assert len(seen) == 1


def test_a_read_that_fails_before_the_first_write_applied_nothing_and_frees_the_key(ring, monkeypatch):
    real = disposition.active_holds

    async def unreadable(db):
        raise AutoReconnect("synthetic: the holds could not be read")
    monkeypatch.setattr(disposition, "active_holds", unreadable)
    key = _key("holds")
    with pytest.raises(AutoReconnect):
        _send(ring, key, {"apply": True})
    [claim] = _claims(ring)
    assert (claim["state"], claim["effect_started_at"], claim.get("result")) == (claims.OPEN, None, None)
    assert _key_ids(ring) == [OLD_ID] * 3
    monkeypatch.setattr(disposition, "active_holds", real)
    assert _send(ring, key, {"apply": True}).status_code == 200 and _key_ids(ring) == [NEW_ID] * 3


# ---------------------------------------------------------------------------
# The class

def test_the_rewrap_is_a_cryptographic_custody_action_as_the_approved_matrix_says():
    key = ("POST", "/api/admin/retention/recovery/rewrap")
    assert audit_policy.ACTION_CLASS[key] == "cryptographic_custody" and key in audit_policy.FAIL_CLOSED_ACTIONS
    assert key not in audit_policy.UNRESOLVED
    assert audit_policy.classify(*key) == "fail_closed_action:cryptographic_custody"
    matrix = Path(__file__).resolve().parents[2] / "docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.csv"
    with matrix.open(newline="") as handle:
        rows = [row for row in csv.reader(handle) if row[:2] == list(key)]
    assert len(rows) == 1 and "cryptographic_custody" in rows[0] and "FAIL_CLOSED_ACTION (D-08a)" in rows[0]
