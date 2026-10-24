"""P01-E2 rework (Codex R-487-01, R-487-02): canonical actions under a durable identity.

The D-08a contract for a fail-closed action: intent before the mutation, the
outcome linked by a stable action identity, safe before/after evidence,
uncertainty reconciled, and a retry that never repeats an effect. These cases
drive the canonical routes through the real application on the local database
and inject the failures Codex reproduced: an acknowledgement lost after the
write committed, a write delayed past its retry, a retry while the first
attempt still holds the action, a changed payload under the same key, a lost
outcome row, and the starter reset that used to delete its own intent.

Failure injection patches Motor's ``update_one`` / ``delete_many`` for one
named collection, once; everything else is the shipped code path.
"""
from __future__ import annotations

import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import AutoReconnect

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import audit  # noqa: E402
from idempotency_test_support import auto_keyed  # noqa: E402
from test_admin_audit_p01e2 import _Flaky, _super_admin  # noqa: E402


@pytest.fixture
def actor(client, isolated_app_database):
    uid, barn, headers = _super_admin(isolated_app_database)
    # P01-E2 (R-487-D08): every mutating call names one operation; `raw` sends exactly what a test gives it
    return SimpleNamespace(db=isolated_app_database, client=auto_keyed(client), raw=client, uid=uid, barn=barn,
                           headers=headers)


def _fault(monkeypatch, collection: str, *, mode: str, method: str = "update_one"):
    """Arm one fault on the next ``method`` call against ``collection``.

    ``after``: the write commits, then its acknowledgement is lost.
    ``before``: the request is lost before the server applies it; its
    arguments are kept so the test can deliver it late (a delayed write)."""
    original = getattr(AsyncIOMotorCollection, method)
    state = {"armed": True, "delayed": None}

    async def patched(self, *args, **kwargs):
        if state["armed"] and self.name == collection:
            state["armed"] = False
            if mode == "before":
                state["delayed"] = (args, kwargs)
                raise AutoReconnect("synthetic: request lost before the server applied it")
            await original(self, *args, **kwargs)
            raise AutoReconnect("synthetic: acknowledgement lost after the write committed")
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, method, patched)
    return state


def _rows(db, action, **meta):
    query = {"action": action, **{f"metadata.{k}": v for k, v in meta.items()}}
    return list(db.audit_log.find(query).sort([("ts", 1), ("_id", 1)]))


def _ticket(db):
    oid = ObjectId()
    db.support_tickets.insert_one({"_id": oid, "id": "tk_" + uuid.uuid4().hex[:8], "status": "new", "internal_notes": []})
    return oid, f"/api/admin/portal/support/st_{oid}/notes"


def _notes(db, oid):
    return db.support_tickets.find_one({"_id": oid})["internal_notes"]


def _hdr(actor, key=None):
    return {**actor.headers, **({claims.HEADER: key} if key else {})}


# ---------------------------------------------------------------------------
# AC-1: a support note whose acknowledgement is lost is confirmed, never doubled

def test_ac1_lost_ack_note_is_confirmed_by_the_same_key_with_one_note_and_one_action_id(actor, monkeypatch):
    db = actor.db
    oid, url = _ticket(db)
    _fault(monkeypatch, "support_tickets", mode="after")
    key = "ac1-" + uuid.uuid4().hex[:12]

    first = actor.client.post(url, headers=_hdr(actor, key), json={"body": "AC1-PRIVATE-NOTE"})
    assert first.status_code == 503, first.text
    detail = first.json()["detail"]
    assert detail["code"] == "admin_action_uncertain" and detail["idempotency_key"] == key
    aid = detail["action_id"]
    assert len(_notes(db, oid)) == 1  # the write committed
    assert [r["outcome"] for r in _rows(db, "admin.portal.support.add_note", action_id=aid)] == ["uncertain"]

    retry = actor.client.post(url, headers=_hdr(actor, key), json={"body": "AC1-PRIVATE-NOTE"})
    assert retry.status_code == 200, retry.text
    body = retry.json()
    assert body["reconciled"] is True and body["audit_action_id"] == aid and body["audit_outcome_recorded"] is True
    assert len(_notes(db, oid)) == 1  # not appended again
    assert len(_rows(db, "admin.portal.support.add_note.intent", action_id=aid)) == 1
    resolution = _rows(db, "admin.portal.support.add_note", action_id=aid, phase="resolution")
    assert len(resolution) == 1 and resolution[0]["outcome"] == "success"

    again = actor.client.post(url, headers=_hdr(actor, key), json={"body": "AC1-PRIVATE-NOTE"})
    assert again.status_code == 200 and again.json()["replayed"] is True and again.json()["audit_action_id"] == aid
    assert again.json()["note_id"] == body["note_id"] == _notes(db, oid)[0]["id"]
    assert len(_notes(db, oid)) == 1
    assert len(_rows(db, "admin.portal.support.add_note", action_id=aid)) == 2  # uncertain + resolution, no more
    # the note body never reaches an audit row or the action record
    assert "AC1-PRIVATE-NOTE" not in str(list(db.audit_log.find({})))
    assert "AC1-PRIVATE-NOTE" not in str(list(db[claims.COLLECTION].find({})))


def test_ac2_a_request_without_a_key_is_refused_before_anything_happens(actor):
    """R-487-D08: the identity must be the caller's before any effect, so a
    request without Idempotency-Key is refused (428) with no claim, no audit
    row and no note; losing that answer is harmless."""
    db = actor.db
    oid, url = _ticket(db)
    claims_before = db[claims.COLLECTION].count_documents({})
    r = actor.raw.post(url, headers=actor.headers, json={"body": "no key"})
    assert r.status_code == 428 and r.json()["detail"]["code"] == "admin_action_key_required", r.text
    assert r.json()["detail"]["suggested_key"].startswith("key_")
    assert _notes(db, oid) == [] and db[claims.COLLECTION].count_documents({}) == claims_before
    assert not _rows(db, "admin.portal.support.add_note.intent")


def test_ac2b_a_whole_lost_answer_is_recovered_by_the_callers_key_and_two_keys_are_two_notes(actor):
    """R-487-D08: the caller made the key, so losing the whole first answer is
    recovered by repeating it; different input under that key is refused; a
    second intended note uses a second key."""
    db = actor.db
    oid, url = _ticket(db)
    key = "ac2b-" + uuid.uuid4().hex[:12]
    actor.raw.post(url, headers=_hdr(actor, key), json={"body": "once"})  # the answer is never read: lost
    assert len(_notes(db, oid)) == 1
    retry = actor.raw.post(url, headers=_hdr(actor, key), json={"body": "once"})
    assert retry.status_code == 200 and retry.json()["replayed"] is True and len(_notes(db, oid)) == 1
    changed = actor.raw.post(url, headers=_hdr(actor, key), json={"body": "different"})
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "admin_action_mismatch"
    second = actor.raw.post(url, headers=_hdr(actor, "ac2b-second-" + uuid.uuid4().hex[:8]), json={"body": "once"})
    assert second.status_code == 200 and len(_notes(db, oid)) == 2


# ---------------------------------------------------------------------------
# AC-3: a delayed write delivered after its retry applies nothing

def test_ac3_a_delayed_first_write_delivered_after_the_retry_applies_nothing(actor, monkeypatch):
    db = actor.db
    oid, url = _ticket(db)
    state = _fault(monkeypatch, "support_tickets", mode="before")
    key = "ac3-" + uuid.uuid4().hex[:12]
    first = actor.client.post(url, headers=_hdr(actor, key), json={"body": "late"})
    assert first.status_code == 503
    aid = first.json()["detail"]["action_id"]
    assert _notes(db, oid) == []  # not applied yet

    retry = actor.client.post(url, headers=_hdr(actor, key), json={"body": "late"})
    assert retry.status_code == 200 and retry.json()["audit_action_id"] == aid
    assert len(_notes(db, oid)) == 1

    # the first attempt's write finally reaches the server: keyed to the same action, it matches nothing
    (args, kwargs) = state["delayed"]
    assert db.support_tickets.update_one(*args, **kwargs).matched_count == 0
    assert len(_notes(db, oid)) == 1
    outcomes = [r["outcome"] for r in _rows(db, "admin.portal.support.add_note", action_id=aid)]
    assert outcomes == ["uncertain", "success"]
    assert len(_rows(db, "admin.portal.support.add_note.intent", action_id=aid)) == 1  # one intent row, one id


# ---------------------------------------------------------------------------
# AC-4: a retry while the first attempt still holds the action does nothing

def test_ac4_a_concurrent_retry_is_held_and_takes_over_only_after_the_lease(actor):
    db = actor.db
    oid, url = _ticket(db)
    key = "ac4-" + uuid.uuid4().hex[:12]
    ticket_id = db.support_tickets.find_one({"_id": oid})["id"]
    claim_id = claims._digest({"actor": actor.uid, "action": "admin.portal.support.add_note",
                               "type": "support_ticket", "id": ticket_id, "key": key})
    now = datetime.now(timezone.utc)
    db[claims.COLLECTION].insert_one({
        "_id": claim_id, "action": "admin.portal.support.add_note", "resource_type": "support_ticket",
        "resource_id": ticket_id, "actor_id": actor.uid, "proof_key": f"admin_action:{claim_id}",
        "fingerprint": claims._digest({"ticket_ref": f"st_{oid}", "body": "race"}), "key_supplied": True,
        "action_id": "held-action-id", "state": claims.RUNNING, "lease": "first-attempt",
        "lease_until": (now + timedelta(seconds=60)).isoformat(), "attempts": 1,
        "unresolved": f"admin.portal.support.add_note|support_ticket|{ticket_id}", "plan": None, "evidence": {}})

    held = actor.client.post(url, headers=_hdr(actor, key), json={"body": "race"})
    assert held.status_code == 409 and held.json()["detail"]["code"] == "admin_action_in_progress"
    assert held.json()["detail"]["action_id"] == "held-action-id"
    assert _notes(db, oid) == [] and not _rows(db, "admin.portal.support.add_note.intent", action_id="held-action-id")

    # the first attempt died: once its lease lapses the retry takes over under the same action id
    db[claims.COLLECTION].update_one({"_id": claim_id}, {"$set": {"lease_until": (now - timedelta(seconds=1)).isoformat()}})
    taken = actor.client.post(url, headers=_hdr(actor, key), json={"body": "race"})
    assert taken.status_code == 200 and taken.json()["audit_action_id"] == "held-action-id"
    assert len(_notes(db, oid)) == 1
    assert db[claims.COLLECTION].find_one({"_id": claim_id})["state"] == claims.COMPLETED


def test_ac5_the_same_key_with_different_input_is_refused_before_any_effect(actor):
    db = actor.db
    oid, url = _ticket(db)
    key = "ac5-" + uuid.uuid4().hex[:12]
    assert actor.client.post(url, headers=_hdr(actor, key), json={"body": "one"}).status_code == 200
    other = actor.client.post(url, headers=_hdr(actor, key), json={"body": "two"})
    assert other.status_code == 409 and other.json()["detail"]["code"] == "admin_action_mismatch"
    assert [n["body"] for n in _notes(db, oid)] == ["one"]
    bad = actor.client.post(url, headers=_hdr(actor, "no spaces!"), json={"body": "three"})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "admin_action_key_invalid"
    assert len(_notes(db, oid)) == 1


# ---------------------------------------------------------------------------
# AC-6: a fee-tier assignment whose acknowledgement is lost before the ledger

def _provider(db, tier="standard"):
    uid = uuid.uuid4().hex
    db.users.insert_one({"id": uid, "email": f"vet-{uid[:8]}@example.com", "role": "veterinarian",
                         "role_status": "active", "account_status": "active", "full_name": "Vet",
                         "provider_billing_tier": tier, "provider_billing_fee_bps_override": None})
    return uid, f"/api/admin/billing/providers/{uid}/fee-tier"


def _ledger(db, uid):
    return list(db.billing_actions.find({"action": "fee_tier.assign", "provider_user_id": uid}))


def test_ac6_a_landed_fee_tier_without_its_ledger_is_completed_by_the_retry_not_answered_as_a_noop(actor, monkeypatch):
    db = actor.db
    vet, url = _provider(db)
    _fault(monkeypatch, "users", mode="after")
    key = "ac6-" + uuid.uuid4().hex[:12]
    first = actor.client.put(url, headers=_hdr(actor, key), json={"tier": "pro", "reason": "ac6"})
    assert first.status_code == 503 and first.json()["detail"]["code"] == "admin_action_uncertain"
    aid = first.json()["detail"]["action_id"]
    assert db.users.find_one({"id": vet})["provider_billing_tier"] == "pro" and _ledger(db, vet) == []

    retry = actor.client.put(url, headers=_hdr(actor, key), json={"tier": "pro", "reason": "ac6"})
    assert retry.status_code == 200, retry.text
    assert retry.json()["reconciled"] is True and retry.json()["audit_action_id"] == aid
    ledger = _ledger(db, vet)
    assert len(ledger) == 1
    assert (ledger[0]["previous_fee_tier"], ledger[0]["new_fee_tier"], ledger[0]["audit_action_id"]) == ("standard", "pro", aid)
    assert retry.json()["previous"]["tier"] == "standard" and retry.json()["current"]["tier"] == "pro"
    assert len(_rows(db, "admin.billing.fee_tier.assign", action_id=aid, phase="resolution")) == 1

    # a later request under a new key finds the terms already set: a true no-op now, nothing written
    later = actor.client.put(url, headers=actor.headers, json={"tier": "pro", "reason": "ac6"})
    assert later.status_code == 200 and later.json()["noop"] is True and len(_ledger(db, vet)) == 1


def test_ac7_a_new_identity_settles_an_earlier_landed_assignment_before_answering_a_noop(actor, monkeypatch):
    """Codex's fee-tier reproduction: the retry carried no key of the first attempt."""
    db = actor.db
    vet, url = _provider(db)
    _fault(monkeypatch, "users", mode="after")
    first = actor.client.put(url, headers=actor.headers, json={"tier": "pro", "reason": "ac7"})
    assert first.status_code == 503
    aid = first.json()["detail"]["action_id"]

    second = actor.client.put(url, headers=actor.headers, json={"tier": "pro", "reason": "ac7"})
    assert second.status_code == 200 and second.json()["noop"] is True
    ledger = _ledger(db, vet)
    assert len(ledger) == 1 and ledger[0]["audit_action_id"] == aid and ledger[0]["previous_fee_tier"] == "standard"
    assert len(_rows(db, "admin.billing.fee_tier.assign", action_id=aid, phase="resolution")) == 1
    assert not _rows(db, "admin.billing.fee_tier.assign.intent", action_id=second.json().get("audit_action_id") or "none")


def test_ac8_a_lost_outcome_row_is_written_as_a_resolution_on_the_next_answer(actor, monkeypatch):
    db = actor.db
    vet, url = _provider(db)
    flaky = _Flaky(audit.db.audit_log)
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=flaky))

    original = flaky.insert_one

    async def lose_outcome(doc):
        if doc.get("action") == "admin.billing.fee_tier.assign" and doc.get("metadata", {}).get("phase") == "outcome":
            raise RuntimeError("synthetic: outcome row lost")
        return await original(doc)

    flaky.insert_one = lose_outcome
    key = "ac8-" + uuid.uuid4().hex[:12]
    first = actor.client.put(url, headers=_hdr(actor, key), json={"tier": "pro", "reason": "ac8"})
    assert first.status_code == 200 and first.json()["audit_outcome_recorded"] is False
    aid = first.json()["audit_action_id"]
    flaky.insert_one = original

    again = actor.client.put(url, headers=_hdr(actor, key), json={"tier": "pro", "reason": "ac8"})
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["audit_outcome_recorded"] is True and again.json()["audit_action_id"] == aid
    assert len(_rows(db, "admin.billing.fee_tier.assign", action_id=aid, phase="resolution")) == 1
    assert len(_ledger(db, vet)) == 1


# ---------------------------------------------------------------------------
# AC-9 … AC-11: the starter reset keeps the audit trail (R-487-02)

SEED_INTENT, SEED = "admin.seed.intent", "admin.seed"


@pytest.fixture
def seedable(actor, monkeypatch):
    monkeypatch.setenv("ALLOW_SEED_ROUTE", "true")
    actor.db.audit_log.insert_one({"id": "pre-existing", "action": "earlier.history", "ts": "2026-01-01T00:00:00+00:00",
                                   "metadata": {}})
    # R-487-D06: the reset removes records whose own age proves they predate it
    actor.db.horses.insert_one({"_id": ObjectId.from_datetime(datetime.now(timezone.utc) - timedelta(minutes=5)),
                                "id": "seed-horse", "name": "Reset me"})
    return actor


def test_ac9_the_reset_runs_and_its_attempt_intent_outcome_and_earlier_history_all_survive(seedable):
    db = seedable.db
    r = seedable.client.post("/api/seed", headers=seedable.headers, json={"confirm": "SEED"})
    assert r.status_code == 200, r.text
    assert db.horses.count_documents({}) == 0  # the reset ran
    assert db.audit_log.find_one({"id": "pre-existing"})  # earlier history kept
    aid = r.json()["audit_action_id"]
    assert r.json()["audit_intent_recorded"] is True
    assert len(_rows(db, "admin.seed.attempt")) == 1
    assert len(_rows(db, SEED_INTENT, action_id=aid)) == 1
    outcome = _rows(db, SEED, action_id=aid)
    assert len(outcome) == 1 and outcome[0]["outcome"] == "success"


def test_ac10_an_uncertain_reset_is_held_and_never_deletes_data_created_after_it(seedable, monkeypatch):
    """R-487-D06: the reset deletes, then the final barn write loses its
    acknowledgement; a new horse is created; the same key is held, not re-run;
    a late delete delivered afterwards removes only what existed before."""
    db = seedable.db
    _fault(monkeypatch, "barns", mode="after")
    key = "ac10-" + uuid.uuid4().hex[:12]
    first = seedable.client.post("/api/seed", headers=_hdr(seedable, key), json={"confirm": "SEED"})
    assert first.status_code == 503 and first.json()["detail"]["code"] == "admin_action_uncertain"
    aid = first.json()["detail"]["action_id"]
    assert db.horses.count_documents({}) == 0 and db.audit_log.find_one({"id": "pre-existing"})
    assert len(_rows(db, SEED_INTENT, action_id=aid)) == 1
    assert [r["outcome"] for r in _rows(db, SEED, action_id=aid)] == ["uncertain"]

    db.horses.insert_one({"id": "created-after", "name": "New"})
    held = seedable.client.post("/api/seed", headers=_hdr(seedable, key), json={"confirm": "SEED"})
    assert held.status_code == 409 and held.json()["detail"]["code"] == "admin_action_unresolved"
    assert held.json()["detail"]["action_id"] == aid
    assert db.horses.find_one({"id": "created-after"})  # preserved
    assert len(_rows(db, SEED_INTENT, action_id=aid)) == 1 and len(_rows(db, SEED, action_id=aid)) == 1


def test_ac10b_a_late_reset_delete_spares_records_created_after_the_reset_started(seedable, monkeypatch):
    db = seedable.db
    state = _fault(monkeypatch, "horses", mode="before", method="delete_many")
    r = seedable.client.post("/api/seed", headers=seedable.headers, json={"confirm": "SEED"})
    assert r.status_code == 503  # the horses delete never reached the server
    assert db.horses.find_one({"id": "seed-horse"})
    db.horses.insert_one({"id": "created-after", "name": "New"})
    (args, kwargs) = state["delayed"]
    db.horses.delete_many(*args, **kwargs)  # the lost delete finally arrives
    assert db.horses.find_one({"id": "seed-horse"}) is None
    assert db.horses.find_one({"id": "created-after"})


def test_ac11_the_reset_stays_refused_by_default_and_before_any_effect_when_audit_is_down(actor, monkeypatch):
    db = actor.db
    db.horses.insert_one({"id": "seed-horse", "name": "Keep me"})
    monkeypatch.delenv("ALLOW_SEED_ROUTE", raising=False)
    off = actor.client.post("/api/seed", headers=actor.headers, json={"confirm": "SEED"})
    assert off.status_code in (403, 404) and not _rows(db, SEED_INTENT)
    monkeypatch.setenv("ALLOW_SEED_ROUTE", "true")
    flaky = _Flaky(audit.db.audit_log)
    flaky.refuse = True
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=flaky))
    down = actor.client.post("/api/seed", headers=actor.headers, json={"confirm": "SEED"})
    assert down.status_code == 503 and down.json()["detail"]["code"] == "audit_unavailable"
    assert db.horses.count_documents({"id": "seed-horse"}) == 1  # nothing reset
    monkeypatch.setenv("APP_ENV", "production")
    prod = actor.client.post("/api/seed", headers=actor.headers, json={"confirm": "SEED"})
    assert prod.status_code == 404 and db.horses.count_documents({"id": "seed-horse"}) == 1
