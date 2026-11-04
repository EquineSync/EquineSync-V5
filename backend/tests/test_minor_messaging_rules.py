"""FD-2026-09-09-16 and FD-2026-09-09-15 — minor messaging recipient rules
and the Group Messaging "sent" state.

Founder decisions, 9 Sep 2026: guardian-only under 13, guardian-copy for 13
to 17, no direct minor messaging at launch; Group Messaging "sent" means
locally logged and held. These tests pin the rule table and the pure
rewrite in core/minor_communication.py, the real POST /messages route with
the guards in front of the rule, the Group Messaging record path in
routes/backlog.py, the page labels, and the docs.

Fake DB (the KYC harness), no Mongo, no network.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_provider_kyc_eligibility import _DB  # noqa: E402

from core import minor_communication as mc  # noqa: E402
from routes.backlog import build_router as build_backlog_router  # noqa: E402
from routes.operations import build_router as build_operations_router  # noqa: E402

TRAINER = {"id": "trainer-1", "role": "trainer", "barn_id": "barn-1", "email": "t@x.test", "full_name": "Tess"}
ADMIN = {"id": "admin-1", "role": "admin", "barn_id": "barn-1", "email": "a@x.test", "full_name": "Ada"}
TEEN = {"id": "teen-1", "role": "rider", "barn_id": "barn-1", "full_name": "Tia"}


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    captured: List[Dict[str, Any]] = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


# The people the message tests address are accounts in barn-1 (a message to a
# person needs an active member of the barn); ages still come from the profiles.
_ACCOUNTS = (("kid-1", "rider"), ("teen-1", "rider"), ("grown-1", "horse_owner"), ("mystery-1", "rider"),
             ("trainer-1", "trainer"), ("admin-1", "admin"), ("mom-1", "parent"), ("dad-1", "parent"),
             ("aunt-1", "parent"), ("uncle-1", "parent"))


def _db() -> _DB:
    db = _DB()
    db.student_profiles.rows += [
        {"id": "sp-kid", "barn_id": "barn-1", "user_id": "kid-1", "minor_status": "under_13"},
        {"id": "sp-teen", "barn_id": "barn-1", "rider_user_id": "teen-1", "birthdate": "2011-05-01"},
        {"id": "sp-adult", "barn_id": "barn-1", "user_id": "grown-1", "minor_status": "adult"},
        {"id": "sp-mystery", "barn_id": "barn-1", "user_id": "mystery-1"},
        {"id": "sp-far", "barn_id": "barn-2", "user_id": "far-kid", "minor_status": "under_13"},
    ]
    db.guardian_links.rows += [
        {"id": "gl-1", "barn_id": "barn-1", "student_profile_id": "sp-kid", "guardian_user_id": "mom-1",
         "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1},
        {"id": "gl-2", "barn_id": "barn-1", "student_profile_id": "sp-kid", "guardian_user_id": "dad-1",
         "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1},
        {"id": "gl-3", "barn_id": "barn-1", "student_profile_id": "sp-kid", "guardian_user_id": "ex-1",
         "status": "revoked"},
        {"id": "gl-4", "barn_id": "barn-1", "student_profile_id": "sp-teen", "guardian_user_id": "aunt-1",
         "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1},
        {"id": "gl-5", "barn_id": "barn-1", "student_profile_id": "sp-mystery", "guardian_user_id": "uncle-1",
         "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1},
    ]
    return db


def _messages_client(db: _DB, user: Dict[str, Any]) -> TestClient:
    seeded = {u.get("id") for u in db.users.rows}   # a test's own account for a person wins
    db.users.rows += [{"id": uid, "role": role, "barn_id": "barn-1", "full_name": uid, "account_status": "active"}
                      for uid, role in _ACCOUNTS if uid not in seeded]

    async def get_current_user():
        return dict(user)

    async def list_collection(coll, query=None, sort_field=None, limit=500):
        return await db[coll].find(query or {}, {"_id": 0}).sort(sort_field or "created_at", -1).to_list(limit)

    app = FastAPI()
    app.include_router(build_operations_router(
        db=db, get_current_user=get_current_user, list_collection=list_collection,
        clean=lambda d: {k: v for k, v in d.items() if k != "_id"}, new_id=lambda: "msg-new"), prefix="/api")
    return TestClient(app)


def _backlog_client(db: _DB, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)

    counter = {"n": 0}

    def new_id():
        counter["n"] += 1
        return f"rec-{counter['n']}"

    app = FastAPI()
    app.include_router(build_backlog_router(db=db, get_current_user=get_current_user, new_id=new_id), prefix="/api")
    return TestClient(app)


def _resolve(db: _DB, *ids: str) -> List[Dict[str, Any]]:
    return asyncio.run(mc.resolve_minor_recipients(db, barn_id="barn-1", user_ids=list(ids)))


# ---------------------------------------------------------------------------
# The rule table and the resolver
# ---------------------------------------------------------------------------

def test_rule_table_is_guardian_only_under_13_guardian_copy_13_to_17_and_fails_closed():
    assert mc.recipient_rule_for("under_13") == "guardian_only"
    assert mc.recipient_rule_for("minor_13_to_17") == "guardian_copy"
    assert mc.recipient_rule_for("adult") == "direct"
    assert mc.recipient_rule_for("unknown") == "guardian_only"
    assert mc.recipient_rule_for(None) == "guardian_only"
    assert mc.recipient_rule_for("nonsense") == "guardian_only"
    assert mc.RECIPIENT_POLICY_VERSION == "FD-2026-09-09-16"
    assert mc.RECIPIENT_RULES == ("guardian_only", "guardian_copy", "direct")


def test_resolver_finds_minors_by_user_id_in_any_barn_with_only_active_guardians():
    db = _db()
    resolved = _resolve(db, "kid-1", "teen-1", "grown-1", "mystery-1", "far-kid", "nobody", "kid-1")
    by_user = {r["user_id"]: r for r in resolved}
    # adults, unknown ids and duplicates drop; a minor in another barn is still
    # a minor (C2, FD-2026-09-20-02/03), with guardians from their own barn
    assert list(by_user) == ["kid-1", "teen-1", "mystery-1", "far-kid"]
    assert by_user["far-kid"]["rule"] == "guardian_only" and by_user["far-kid"]["guardian_user_ids"] == []
    assert by_user["kid-1"] == {"user_id": "kid-1", "student_profile_id": "sp-kid", "minor_status": "under_13",
                                "rule": "guardian_only", "guardian_user_ids": ["mom-1", "dad-1"]}  # revoked ex-1 absent
    assert by_user["teen-1"]["rule"] == "guardian_copy" and by_user["teen-1"]["minor_status"] == "minor_13_to_17"
    assert by_user["teen-1"]["guardian_user_ids"] == ["aunt-1"]
    assert by_user["mystery-1"]["rule"] == "guardian_only" and by_user["mystery-1"]["minor_status"] == "unknown"


def test_pure_rewrite_holds_under_13_copies_guardians_and_records_the_policy():
    resolved = [
        {"user_id": "kid-1", "student_profile_id": "sp-kid", "minor_status": "under_13", "rule": "guardian_only",
         "guardian_user_ids": ["mom-1", "dad-1"]},
        {"user_id": "teen-1", "student_profile_id": "sp-teen", "minor_status": "minor_13_to_17",
         "rule": "guardian_copy", "guardian_user_ids": ["aunt-1"]},
    ]
    message = {"to_user_id": "kid-1", "participant_user_ids": ["kid-1", "teen-1", "trainer-1"],
               "guardian_user_ids": ["mom-1"], "subject": "Lesson", "body": "Bring boots"}
    doc, summary = mc.apply_minor_recipient_rules(message, resolved, sender_user_id="trainer-1")
    assert doc["to_user_id"] == "mom-1"  # the under-13 addressee is replaced by a guardian
    assert doc["participant_user_ids"] == ["teen-1", "trainer-1", "mom-1", "dad-1", "aunt-1"]
    assert doc["guardian_user_ids"] == ["mom-1", "dad-1", "aunt-1"]
    assert doc["recipient_rule"] == "guardian_only"
    policy = doc["minor_recipient_policy"]
    assert policy["policy_version"] == "FD-2026-09-09-16"
    assert policy["held_from_user_ids"] == ["kid-1"] and policy["guardian_copies_added"] == ["dad-1", "aunt-1"]
    assert [(a["user_id"], a["rule"], a["role"]) for a in policy["applied"]] == [
        ("kid-1", "guardian_only", "recipient"), ("teen-1", "guardian_copy", "recipient")]
    assert summary == {"policy_version": "FD-2026-09-09-16", "recipient_rule": "guardian_only",
                       "rule_counts": {"guardian_only": 1, "guardian_copy": 1}, "held_count": 1,
                       "guardian_copies_added_count": 2, "student_profile_ids": ["sp-kid", "sp-teen"]}
    assert "subject" in doc and message["participant_user_ids"] == ["kid-1", "teen-1", "trainer-1"]  # input untouched
    # No minors: nothing changes and the summary is empty.
    same, empty = mc.apply_minor_recipient_rules(message, [], sender_user_id="trainer-1")
    assert same == message and empty == {}
    # A minor sender is never held; their guardians are copied.
    doc, summary = mc.apply_minor_recipient_rules(
        {"to_user_id": "trainer-1", "participant_user_ids": ["trainer-1"]}, [resolved[0]], sender_user_id="kid-1")
    assert doc["to_user_id"] == "trainer-1" and doc["participant_user_ids"] == ["trainer-1", "mom-1", "dad-1"]
    assert doc["minor_recipient_policy"]["held_from_user_ids"] == [] and doc["recipient_rule"] == "guardian_copy"
    assert doc["minor_recipient_policy"]["applied"][0]["role"] == "sender"


def test_recipient_list_rules_for_group_messaging_audiences():
    resolved = [
        {"user_id": "kid-1", "student_profile_id": "sp-kid", "minor_status": "under_13", "rule": "guardian_only",
         "guardian_user_ids": ["mom-1"]},
        {"user_id": "teen-1", "student_profile_id": "sp-teen", "minor_status": "minor_13_to_17",
         "rule": "guardian_copy", "guardian_user_ids": ["aunt-1", "mom-1"]},
    ]
    ids, policy = mc.apply_recipient_list_rules(["owner-9", "kid-1", "teen-1"], resolved)
    assert ids == ["owner-9", "teen-1", "mom-1", "aunt-1"]
    assert policy["held_from_user_ids"] == ["kid-1"] and policy["guardian_copies_added"] == ["mom-1", "aunt-1"]
    assert mc.apply_recipient_list_rules(["owner-9"], []) == (["owner-9"], {})


# ---------------------------------------------------------------------------
# POST /messages: the guards first, then the rule, recorded and audited
# ---------------------------------------------------------------------------

def test_direct_message_to_an_under_13_reaches_only_the_guardians(_quiet_audit):
    db = _db()
    r = _messages_client(db, TRAINER).post("/api/messages", json={
        "to_user_id": "kid-1", "subject": "Saddle fit", "body": "Please bring the new saddle",
        "participant_user_ids": ["kid-1", "mom-1"], "guardian_user_ids": ["mom-1"], "student_profile_id": "sp-kid",
    })
    assert r.status_code == 200, r.text
    row = db.messages.rows[0]
    assert row["to_user_id"] == "mom-1" and row["participant_user_ids"] == ["mom-1", "dad-1"]
    assert row["guardian_user_ids"] == ["mom-1", "dad-1"] and row["recipient_rule"] == "guardian_only"
    assert row["minor_recipient_policy"]["held_from_user_ids"] == ["kid-1"]
    assert row["minor_recipient_policy"]["guardian_copies_added"] == ["dad-1"]
    body = r.json()
    assert body["recipient_rule"] == "guardian_only" and body["to_user_id"] == "mom-1"
    for private in ("minor_recipient_policy", "guardian_user_ids", "participant_user_ids", "student_profile_id"):
        assert private not in body
    adjusted = next(a for a in _quiet_audit if a["action"] == "minor_communication.recipients_adjusted")
    assert adjusted["metadata"] == {"policy_version": "FD-2026-09-09-16", "recipient_rule": "guardian_only",
                                    "rule_counts": {"guardian_only": 1}, "held_count": 1,
                                    "guardian_copies_added_count": 1, "student_profile_ids": ["sp-kid"]}
    assert "body" not in str(adjusted["metadata"]) and "saddle" not in str(adjusted["metadata"]).lower()
    # The inbox projection hides the policy too.
    listed = _messages_client(db, TRAINER).get("/api/messages").json()
    assert listed[0]["recipient_rule"] == "guardian_only" and "minor_recipient_policy" not in listed[0]


def test_message_to_a_13_to_17_keeps_the_minor_and_copies_the_guardian(_quiet_audit):
    db = _db()
    r = _messages_client(db, TRAINER).post("/api/messages", json={
        "to_user_id": "teen-1", "subject": "Show entry", "body": "Entries close Friday",
        "participant_user_ids": ["teen-1", "aunt-1"], "guardian_user_ids": ["aunt-1"], "student_profile_id": "sp-teen",
    })
    assert r.status_code == 200, r.text
    row = db.messages.rows[0]
    assert row["to_user_id"] == "teen-1" and row["participant_user_ids"] == ["teen-1", "aunt-1"]
    assert row["recipient_rule"] == "guardian_copy"
    assert row["minor_recipient_policy"]["held_from_user_ids"] == []
    assert row["minor_recipient_policy"]["applied"][0]["rule"] == "guardian_copy"
    assert any(a["action"] == "minor_communication.recipients_adjusted" for a in _quiet_audit)


def test_the_guards_still_refuse_a_minor_without_a_guardian_before_the_rule_runs(_quiet_audit):
    db = _db()
    r = _messages_client(db, TRAINER).post("/api/messages", json={
        "to_user_id": "kid-1", "subject": "x", "body": "y", "participant_user_ids": ["kid-1"],
        "student_profile_id": "sp-kid",
    })
    assert r.status_code == 403
    assert db.messages.rows == []
    assert [a["action"] for a in _quiet_audit] == ["minor_communication.blocked"]


def test_adult_only_messages_are_untouched_and_unaudited(_quiet_audit):
    db = _db()
    r = _messages_client(db, TRAINER).post("/api/messages", json={
        "to_user_id": "grown-1", "subject": "Board", "body": "Invoice attached", "participant_user_ids": ["grown-1"],
    })
    assert r.status_code == 200, r.text
    row = db.messages.rows[0]
    assert row["to_user_id"] == "grown-1" and "minor_recipient_policy" not in row and "recipient_rule" not in row
    assert _quiet_audit == []


def test_a_minor_sender_has_their_guardians_copied_and_is_never_held(_quiet_audit):
    db = _db()
    db.messages.rows.append({"id": "m-prior", "barn_id": "barn-1", "from_user_id": "trainer-1", "to_user_id": "teen-1",
                             "participant_user_ids": ["teen-1", "aunt-1"], "guardian_user_ids": ["aunt-1"], "subject": "s", "body": "b"})
    r = _messages_client(db, TEEN).post("/api/messages", json={
        "to_user_id": "trainer-1", "subject": "Question", "body": "Can I ride Friday?",
        "participant_user_ids": ["trainer-1", "aunt-1"], "guardian_user_ids": ["aunt-1"],
    })
    assert r.status_code == 200, r.text
    row = db.messages.rows[1]
    assert row["to_user_id"] == "trainer-1" and row["participant_user_ids"] == ["trainer-1", "aunt-1"]
    applied = row["minor_recipient_policy"]["applied"][0]
    assert (applied["user_id"], applied["role"]) == ("teen-1", "sender")
    assert row["minor_recipient_policy"]["held_from_user_ids"] == []


# ---------------------------------------------------------------------------
# Group Messaging: custom audiences follow the same rule; sent is logged and held
# ---------------------------------------------------------------------------

def test_group_message_custom_audience_applies_the_rule_and_sent_is_logged_and_held():
    db = _db()
    # Founder C47: the barn admin naming minors here runs a training program in barn-1.
    db.users.rows.append({"id": "admin-1", "role": "admin", "barn_id": "barn-1", "full_name": "Ada", "account_status": "active"})
    db.training_program_runners.rows.append({"_id": "tpr:barn-1:admin-1", "barn_id": "barn-1", "user_id": "admin-1", "on": True})
    client = _backlog_client(db, ADMIN)
    r = client.post("/api/feature-modules/group-messaging/records", json={"data": {
        "subject": "Barn closed Monday", "body": "Farrier day", "audience": "custom", "channel": "in_app",
        "status": "queued", "recipient_user_ids": "owner-9, kid-1, teen-1",
    }})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["recipient_user_ids"] == ["owner-9", "teen-1", "mom-1", "dad-1", "aunt-1"]
    assert data["minor_recipient_policy"]["held_from_user_ids"] == ["kid-1"]
    assert data["minor_recipient_policy"]["guardian_copies_added"] == ["mom-1", "dad-1", "aunt-1"]
    assert "delivery_state" not in data
    record_id = r.json()["id"]
    r = client.patch(f"/api/feature-modules/group-messaging/records/{record_id}", json={"data": {"status": "sent"}})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["delivery_state"] == "logged_and_held" and data["status"] == "sent"
    assert data["recipient_user_ids"] == ["owner-9", "teen-1", "mom-1", "dad-1", "aunt-1"]  # stable on re-save
    # An audience without minors carries no policy; a non-sent record no delivery state.
    r = client.post("/api/feature-modules/group-messaging/records", json={"data": {
        "subject": "Hello owners", "body": "Welcome", "audience": "owners", "channel": "in_app", "status": "draft",
    }})
    assert r.status_code == 200, r.text
    assert "minor_recipient_policy" not in r.json()["data"] and "delivery_state" not in r.json()["data"]


def test_page_labels_say_logged_and_held_and_docs_record_both_decisions():
    page = (ROOT / "frontend" / "src" / "pages" / "GroupMessaging.jsx").read_text(encoding="utf-8")
    assert 'sent: "logged locally, held"' in page and "Log locally and hold" in page
    assert "logged locally and held until a live delivery provider is active" in page
    assert "group-message-minor-policy" in page
    assert "delivered" not in page.replace("(not delivered)", "")  # no delivery claim anywhere else on the page
    ops = (BACKEND / "routes" / "operations.py").read_text(encoding="utf-8")
    route = ops.split('@router.post("/messages")', 1)[1].split("# ---------------- Service Requests", 1)[0]
    # G1 A8: the gates, the recipient rules and the insert live in one shared
    # send path (core/provider_messaging.compose_message) that POST /messages
    # and the provider route both use; the order is pinned there.
    assert "send_message_once(db, user, payload, request" in route
    assert "compose = compose_message" in route
    assert "prepare_addressed_message(db, user, doc)" in route
    assert "return await compose_message(db, user, current, request" in route
    commands_src = (BACKEND / "core" / "communication_commands.py").read_text(encoding="utf-8")
    assert "await compose(db, user," in commands_src and "db.messages.insert_one" not in commands_src
    core_src = (BACKEND / "core" / "provider_messaging.py").read_text(encoding="utf-8")
    create = core_src.split("async def compose_message", 1)[1].split("async def recipients_for_horse", 1)[0]
    guard_at = create.index("message_guardian_minor_safeguarding_gate")
    assert guard_at < create.index("apply_message_minor_recipient_rules")
    assert create.index("apply_message_minor_recipient_rules") < create.index("db.messages.insert_one")
    doc = (ROOT / "docs" / "MINOR_MESSAGING_RULES.md").read_text(encoding="utf-8")
    for needle in ("FD-2026-09-09-15", "FD-2026-09-09-16", "guardian_only", "guardian_copy", "logged_and_held",
                   "minor_communication.recipients_adjusted", "fails closed"):
        assert needle in doc, needle
    decisions = (ROOT / "docs" / "FOUNDER_DECISIONS_2026-09-09.md").read_text(encoding="utf-8")
    assert "Built: recipient rules in `core/minor_communication.py`" in decisions


@pytest.fixture(autouse=True)
def _c47_in_effect(monkeypatch):
    """Founder C47 is behind COMMS_FEATURES, off by default; these tests describe it in effect."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")



# ---- The same tests as on main, with C47 off (COMMS_FEATURES unset, the production default).

def test_group_message_custom_audience_applies_the_rule_and_sent_is_logged_and_held_with_c47_off(monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)   # main's expectation: C47 off
    db = _db()
    client = _backlog_client(db, ADMIN)
    r = client.post("/api/feature-modules/group-messaging/records", json={"data": {
        "subject": "Barn closed Monday", "body": "Farrier day", "audience": "custom", "channel": "in_app",
        "status": "queued", "recipient_user_ids": "owner-9, kid-1, teen-1",
    }})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["recipient_user_ids"] == ["owner-9", "teen-1", "mom-1", "dad-1", "aunt-1"]
    assert data["minor_recipient_policy"]["held_from_user_ids"] == ["kid-1"]
    assert data["minor_recipient_policy"]["guardian_copies_added"] == ["mom-1", "dad-1", "aunt-1"]
    assert "delivery_state" not in data
    record_id = r.json()["id"]
    r = client.patch(f"/api/feature-modules/group-messaging/records/{record_id}", json={"data": {"status": "sent"}})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["delivery_state"] == "logged_and_held" and data["status"] == "sent"
    assert data["recipient_user_ids"] == ["owner-9", "teen-1", "mom-1", "dad-1", "aunt-1"]  # stable on re-save
    # An audience without minors carries no policy; a non-sent record no delivery state.
    r = client.post("/api/feature-modules/group-messaging/records", json={"data": {
        "subject": "Hello owners", "body": "Welcome", "audience": "owners", "channel": "in_app", "status": "draft",
    }})
    assert r.status_code == 200, r.text
    assert "minor_recipient_policy" not in r.json()["data"] and "delivery_state" not in r.json()["data"]
