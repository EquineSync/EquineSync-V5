"""Private recovery copies of barn walk notes and voice transcripts withhold young riders' names on the server
before they are stored (core/recovery_intake_redaction, lead's option A, 1 Nov 2026). Uses the private-recovery
harness of test_input_recovery: no Mongo, no provider."""
import json

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core import ai_minor_names
from core import input_recovery as recovery
from test_input_recovery import MANAGER, Collection, Db, client, config, encrypted, open_draft, put  # noqa: F401  (config: autouse keys)

MINOR = {"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11}
TEXT = "Mia Lowe left the arena gate open. Fly spray is low."
REDACTED = "the rider left the arena gate open. Fly spray is low."


class Riders(Collection):
    async def count_documents(self, query, **kwargs):
        return len([row for row in self.rows if self.matches(row, query)])


def setup(riders=(MINOR,)):
    db = Db()
    db["riders"] = Riders()
    db["riders"].rows = [dict(r) for r in riders]
    db["users"].rows = [{**MANAGER, "email_verified": True}]
    db["barns"].rows = [{"id": "barn", "status": "active"}]
    c, db, actor = client(db)
    return c, db


def stored(db, opened):
    row = next(r for r in db[recovery.COLLECTION].rows if r["draft_id"] == opened["draft_id"])
    snap = row["snapshot"]
    plain = AESGCM(recovery.unb64(opened["key_b64"])).decrypt(
        recovery.unb64(snap["nonce_b64"]), recovery.unb64(snap["ciphertext_b64"]),
        recovery.canonical({**opened["binding"], "revision": snap["revision"]}))
    return row, snap, json.loads(plain)


def intake(source_type="barn_walk", text=TEXT, prompt="Mia asked me to log these", pending=None):
    return {"sourceType": source_type, "sourceText": text, "prompt": prompt, "attachment": None, "pendingCreate": pending}


def test_a_walk_draft_is_stored_with_young_riders_names_withheld_and_restores_so():
    c, db = setup()
    opened = open_draft(c, "ai_intake")
    assert put(c, opened, encrypted(opened, intake())).status_code == 200
    row, _, payload = stored(db, opened)
    assert payload["sourceText"] == REDACTED and payload["prompt"] == "the rider asked me to log these"
    assert row["intake_redaction"] is True
    reopened = open_draft(c, "ai_intake")  # what a restore reads
    snap = reopened["snapshot"]
    restored = AESGCM(recovery.unb64(reopened["key_b64"])).decrypt(recovery.unb64(snap["nonce_b64"]), recovery.unb64(snap["ciphertext_b64"]),
                                                                   recovery.canonical({**reopened["binding"], "revision": snap["revision"]}))
    assert json.loads(restored)["sourceText"] == REDACTED


def test_every_re_encryption_takes_a_fresh_nonce_never_the_clients():
    c, db = setup()
    opened = open_draft(c, "ai_intake")
    first_body = encrypted(opened, intake(), write_id="write-1")
    assert put(c, opened, first_body).status_code == 200
    _, first, first_payload = stored(db, opened)
    second_body = encrypted(opened, intake(), revision=1, write_id="write-2")
    assert put(c, opened, second_body).status_code == 200
    _, second, second_payload = stored(db, opened)
    assert first["nonce_b64"] != second["nonce_b64"] and first["ciphertext_b64"] != second["ciphertext_b64"]
    assert first["nonce_b64"] != first_body["nonce_b64"] and second["nonce_b64"] != second_body["nonce_b64"]
    assert first_payload["sourceText"] == second_payload["sourceText"] == REDACTED  # both decrypt


def test_a_draft_that_was_a_walk_stays_redacted_after_switching_type():
    c, db = setup()
    opened = open_draft(c, "ai_intake")
    assert put(c, opened, encrypted(opened, intake("voice_transcript"), write_id="write-1")).status_code == 200
    assert put(c, opened, encrypted(opened, intake("invoice"), revision=1, write_id="write-2")).status_code == 200
    _, _, payload = stored(db, opened)
    assert payload["sourceType"] == "invoice" and payload["sourceText"] == REDACTED  # typed under the redacted type


def test_other_source_types_are_stored_exactly_as_the_client_sent_them():
    c, db = setup()
    opened = open_draft(c, "ai_intake")
    body = encrypted(opened, intake("invoice"))
    assert put(c, opened, body).status_code == 200
    row, snap, payload = stored(db, opened)
    assert snap["nonce_b64"] == body["nonce_b64"] and snap["ciphertext_b64"] == body["ciphertext_b64"]
    assert payload["sourceText"] == TEXT and "intake_redaction" not in row


def test_a_completed_walk_draft_does_not_make_the_next_draft_on_the_same_row_redacted():
    """The AI page reopens the same recovery row for its next draft: the completion marker ends the stickiness."""
    c, db = setup()
    opened = open_draft(c, "ai_intake")
    assert put(c, opened, encrypted(opened, intake(), write_id="write-1")).status_code == 200
    assert put(c, opened, encrypted(opened, {"_recovery_completed": True}, revision=1, write_id="write-2")).status_code == 200
    row = next(r for r in db[recovery.COLLECTION].rows if r["draft_id"] == opened["draft_id"])
    assert row["intake_redaction"] is False
    again = open_draft(c, "ai_intake")
    assert again["draft_id"] == opened["draft_id"]  # the same row, reused
    body = encrypted(again, intake("invoice", text="Invoice for Mia Lowe's lessons", prompt=""), write_id="write-3")
    assert put(c, again, body).status_code == 200
    _, snap, payload = stored(db, again)
    assert snap["ciphertext_b64"] == body["ciphertext_b64"] and payload["sourceText"] == "Invoice for Mia Lowe's lessons"


def test_a_source_type_is_read_as_the_ai_routes_read_it():
    c, db = setup()
    opened = open_draft(c, "ai_intake")
    assert put(c, opened, encrypted(opened, intake(" Barn_Walk "))).status_code == 200
    _, _, payload = stored(db, opened)
    assert payload["sourceText"] == REDACTED


def test_the_open_response_names_the_write_a_redacted_copy_came_from():
    """The browser recognises its own write after a lost response by this id: the redacted ciphertext is the server's."""
    c, db = setup()
    opened = open_draft(c, "ai_intake")
    assert opened["snapshot_write_id"] is None
    body = encrypted(opened, intake(), write_id="write-lost-response")
    assert put(c, opened, body).status_code == 200
    reopened = open_draft(c, "ai_intake")
    assert reopened["snapshot"]["ciphertext_b64"] != body["ciphertext_b64"]
    assert reopened["snapshot_write_id"] == "write-lost-response" and reopened["snapshot"]["revision"] == 1


def test_pending_create_text_is_redacted_but_its_identifiers_are_kept():
    c, db = setup()
    opened = open_draft(c, "ai_intake")
    pending = {"state": "unknown", "source_id": None, "started_at": "2026-11-01T06:00:00Z", "request_id": "walk-request-Mia-1",
               "label": "Mia's walk"}
    assert put(c, opened, encrypted(opened, intake(pending=pending))).status_code == 200
    _, _, payload = stored(db, opened)
    assert payload["pendingCreate"]["request_id"] == "walk-request-Mia-1"  # an identifier, never rewritten
    assert payload["pendingCreate"]["label"] == "the rider's walk"


def test_an_exact_retry_of_a_save_still_replays():
    c, db = setup()
    opened = open_draft(c, "ai_intake")
    body = encrypted(opened, intake())
    assert put(c, opened, body).status_code == 200
    again = put(c, opened, body)
    assert again.status_code == 200 and again.json()["replayed"] is True


@pytest.mark.parametrize("cause", ["too_many_riders", "too_long", "read_error"])
def test_when_the_names_cannot_be_withheld_nothing_is_stored(monkeypatch, cause):
    c, db = setup()
    opened = open_draft(c, "ai_intake")
    if cause == "too_many_riders":
        monkeypatch.setattr(ai_minor_names, "MAX_RIDERS", 0)
        payload = intake()
    elif cause == "too_long":
        payload = intake(prompt=("Mia " * 300)[:1199])  # 1199 characters, far over 1200 once redacted
    else:
        async def broken(*args, **kwargs):
            raise RuntimeError("riders unavailable")
        monkeypatch.setattr(db["riders"], "count_documents", broken)
        payload = intake()
    refused = put(c, opened, encrypted(opened, payload))
    assert refused.status_code == 422 and "recovery_redaction_unavailable" in refused.text
    row = next(r for r in db[recovery.COLLECTION].rows if r["draft_id"] == opened["draft_id"])
    assert row["revision"] == 0 and row["snapshot"] is None  # no raw text was stored


def test_a_workflow_redacts_walk_sources_and_their_attempts_and_leaves_others():
    c, db = setup()
    db["ai_workflows"].rows = [{"_id": "wf1", "id": "wf1", "user_id": "manager", "barn_id": "barn",
                                "sources": [{"id": "slot-walk", "client_id": "walk", "source_type": "barn_walk"},
                                            {"id": "slot-inv", "client_id": "inv", "source_type": "invoice"}]}]
    opened = open_draft(c, "ai_workflow", record_id="new", source_version="ai-workflow-v1")

    def attempt(slot, text, rid):
        return {"request_id": rid, "action": "generate",
                "body": {"request_id": rid, "action": "generate",
                         "payload": {"source_slot_id": slot, "expected_source_version": "v", "source_text": text}}}
    payload = {"workflowId": "wf1", "title": "Walk", "edits": {}, "selectedUnitIds": [],
               "sources": [{"client_id": "walk", "label": "Walk", "source_type": "barn_walk", "source_text": TEXT, "prompt": "Mia asked"},
                           {"client_id": "inv", "label": "Invoice", "source_type": "invoice", "source_text": "Invoice for Mia's lessons", "prompt": ""}],
               "attempts": {"generate:slot-walk": attempt("slot-walk", TEXT, "generate_walk_1"),
                            "generate:slot-inv": attempt("slot-inv", "Invoice for Mia's lessons", "generate_inv_1")}}
    saved = put(c, opened, encrypted(opened, payload))
    assert saved.status_code == 200, saved.text
    row, _, out = stored(db, opened)
    walk, inv = out["sources"]
    assert walk["source_text"] == REDACTED and walk["prompt"] == "the rider asked"
    assert inv["source_text"] == "Invoice for Mia's lessons"  # another type: its retry hash must not change
    assert out["attempts"]["generate:slot-walk"]["body"]["payload"]["source_text"] == REDACTED
    assert out["attempts"]["generate:slot-inv"]["body"]["payload"]["source_text"] == "Invoice for Mia's lessons"
    assert row["intake_redaction_sources"] == ["walk"]


def test_a_workflow_walk_source_without_a_client_id_is_redacted_and_absent_fields_stay_absent():
    c, db = setup()
    db["ai_workflows"].rows = [{"_id": "wf2", "id": "wf2", "user_id": "manager", "barn_id": "barn",
                                "sources": [{"id": "slot-walk", "client_id": "", "source_type": "barn_walk"}]}]
    opened = open_draft(c, "ai_workflow", record_id="new", source_version="ai-workflow-v1")
    retry = {"request_id": "generate_walk_2", "action": "generate",
             "body": {"request_id": "generate_walk_2", "action": "generate",
                      "payload": {"source_slot_id": "slot-walk", "expected_source_version": "v", "source_text": TEXT}}}
    payload = {"workflowId": "wf2", "title": "Walk", "edits": {}, "selectedUnitIds": [],
               "sources": [{"label": "Walk", "source_type": "barn_walk", "source_text": TEXT, "prompt": ""}],
               "attempts": {"generate:slot-walk": retry}}
    saved = put(c, opened, encrypted(opened, payload))
    assert saved.status_code == 200, saved.text
    _, _, out = stored(db, opened)
    assert out["sources"][0]["source_text"] == REDACTED
    inner = out["attempts"]["generate:slot-walk"]["body"]["payload"]
    assert inner["source_text"] == REDACTED and "prompt" not in inner  # never adds a field the command lacked


def test_the_founders_count_marks_a_barn_it_could_not_check(monkeypatch):
    import asyncio
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import intake_recovery_raw_drafts_count as counter
    c, db = setup()
    opened = open_draft(c, "ai_intake")
    assert put(c, opened, encrypted(opened, intake())).status_code == 200
    monkeypatch.setattr(ai_minor_names, "MAX_RIDERS", 0)
    result = asyncio.run(counter.count(db))
    assert result["totals"]["in_scope"] == 1 and result["totals"]["unchecked"] == 1
    assert result["totals"]["holding_a_young_riders_name"] == 0 and result["totals"]["already_withheld"] == 0


def test_the_founders_count_finds_raw_drafts_saved_before_the_change(monkeypatch):
    """backend/scripts/intake_recovery_raw_drafts_count.py: counts only, no text, names or person ids."""
    import asyncio
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import intake_recovery_raw_drafts_count as counter
    from core import recovery_intake_redaction as redaction
    c, db = setup()
    old = open_draft(c, "ai_intake")

    async def unchanged(db_, user, row, payload):  # a draft saved before the change: stored raw
        return payload, None, False
    original = redaction.redact_snapshot
    monkeypatch.setattr(redaction, "redact_snapshot", unchanged)
    assert put(c, old, encrypted(old, intake())).status_code == 200
    monkeypatch.setattr(redaction, "redact_snapshot", original)  # not undo(): that would drop the keyring setup too
    result = asyncio.run(counter.count(db))
    assert result["totals"]["in_scope"] == 1 and result["totals"]["holding_a_young_riders_name"] == 1
    assert "Mia" not in json.dumps(result) and "manager" not in json.dumps(result)
    assert put(c, old, encrypted(old, intake(), revision=1, write_id="write-2")).status_code == 200  # saved again: withheld
    after = asyncio.run(counter.count(db))
    assert after["totals"]["holding_a_young_riders_name"] == 0 and after["totals"]["already_withheld"] == 1
