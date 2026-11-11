"""FD-2026-09-20-02, Requirement A: a guardian's request that an adult, or
the barn, not contact their minor electronically, honoured by the platform
before the minor recipient rule runs.

Acceptance (the directive): guardian creates and withdraws; non-guardian
create refused; restricted adult's message refused with the reason code and
an audit entry; organization-scope refusal covers every adult in the barn;
the guardian's own messages are exempt from barn-wide restrictions, but not
from one that names them.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, List

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_minor_messaging_rules import ADMIN, TRAINER, _backlog_client, _db, _messages_client  # noqa: E402
from core import minor_contact_restrictions as mcr  # noqa: E402
from routes.minor_contact_restrictions import build_router  # noqa: E402

AUNT = {"id": "aunt-1", "role": "parent", "barn_id": "barn-1", "email": "aunt@x.test", "full_name": "Aunt"}
STRANGER_PARENT = {"id": "other-parent", "role": "parent", "barn_id": "barn-1", "full_name": "Other"}
FAR_TRAINER = {"id": "trainer-far", "role": "trainer", "barn_id": "barn-2", "full_name": "Far"}
TEEN_MESSAGE = {
    "to_user_id": "teen-1", "subject": "Show entry", "body": "Entries close Friday",
    "participant_user_ids": ["teen-1", "aunt-1"], "guardian_user_ids": ["aunt-1"], "student_profile_id": "sp-teen",
}


@pytest.fixture(autouse=True)
def policy_unit_storage_seam(monkeypatch):
    """Keep these existing FakeDB cases as policy/router units only.

    The fake has no Mongo sessions or BSON identities. It cannot demonstrate
    atomicity, canonical JWT context or authority fences. Those execute on
    actual loopback Mongo in test_guardian_authority_fences.py. Production
    mutate() retains its transaction-required, no-fallback behavior.
    """
    async def apply_policy(db, *, actor, barn_id, student_id, apply, **kwargs):
        student = await db.student_profiles.find_one({'id': student_id, 'barn_id': barn_id})
        return await apply(db, student)
    async def storage_fence(*args, **kwargs):
        return None
    monkeypatch.setattr('core.student_contact_authority.mutate', apply_policy)
    monkeypatch.setattr('core.student_contact_authority.fence', storage_fence)


def _capture(monkeypatch) -> List[Dict[str, Any]]:
    captured: List[Dict[str, Any]] = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


def _seed(db):
    db.users.rows += [dict(TRAINER), dict(ADMIN), dict(AUNT), dict(STRANGER_PARENT), dict(FAR_TRAINER),
                      {"id": "teen-1", "role": "rider", "barn_id": "barn-1", "full_name": "Tia"}]
    return db


def _client(db, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)

    counter = {"n": 0}

    def new_id():
        counter["n"] += 1
        return f"mcr-{counter['n']}"

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user, new_id=new_id), prefix="/api")
    return TestClient(app)


def _restrict(db, scope="adult", adult_user_id="trainer-1"):
    body = {"student_profile_id": "sp-teen", "scope": scope, "reason": "Please stop."}
    if scope == "adult":
        body["adult_user_id"] = adult_user_id
    r = _client(db, AUNT).post("/api/minor-contact-restrictions", json=body)
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------- record

def test_guardian_creates_and_withdraws_and_admins_read_without_the_reason(monkeypatch):
    captured = _capture(monkeypatch)
    db = _seed(_db())
    created = _restrict(db)
    assert created["status"] == "active" and created["scope"] == "adult" and created["adult_user_id"] == "trainer-1"
    assert created["reason"] == "Please stop." and created["barn_id"] == "barn-1"
    assert db.minor_contact_restrictions.rows[0]["guardian_user_id"] == "aunt-1"

    mine = _client(db, AUNT).get("/api/minor-contact-restrictions").json()
    assert mine["role"] == "guardian" and [i["id"] for i in mine["items"]] == [created["id"]]
    assert mine["items"][0]["reason"] == "Please stop."
    assert [s["id"] for s in mine["students"]] == ["sp-teen"]
    assert {a["id"] for a in mine["adults"]} >= {"trainer-1", "admin-1"} and "aunt-1" not in {a["id"] for a in mine["adults"]}

    seen_by_admin = _client(db, ADMIN).get("/api/minor-contact-restrictions").json()
    assert seen_by_admin["role"] == "admin" and seen_by_admin["items"][0]["id"] == created["id"]
    assert "reason" not in seen_by_admin["items"][0]

    # a second identical request is the same row, not a duplicate
    assert _restrict(db)["id"] == created["id"]

    withdrawn = _client(db, AUNT).post(f"/api/minor-contact-restrictions/{created['id']}/withdraw").json()
    assert withdrawn["status"] == "withdrawn" and withdrawn["withdrawn_by"] == "aunt-1" and withdrawn["withdrawn_at"]
    assert len(db.minor_contact_restrictions.rows) == 1  # never deleted; a state change
    assert [c["action"] for c in captured] == ["minor_contact_restriction.created", "minor_contact_restriction.withdrawn"]
    assert "reason" not in captured[0]["metadata"] and captured[0]["metadata"]["student_profile_id"] == "sp-teen"


def test_only_an_active_guardian_of_that_student_may_create_or_withdraw(monkeypatch):
    _capture(monkeypatch)
    db = _seed(_db())
    for user in (STRANGER_PARENT, ADMIN, TRAINER):
        r = _client(db, user).post("/api/minor-contact-restrictions",
                                   json={"student_profile_id": "sp-teen", "scope": "adult", "adult_user_id": "trainer-1"})
        assert r.status_code == 403, (user["id"], r.text)
    assert db.minor_contact_restrictions.rows == []
    created = _restrict(db)
    for user in (STRANGER_PARENT, ADMIN):
        assert _client(db, user).post(f"/api/minor-contact-restrictions/{created['id']}/withdraw").status_code == 403
    assert db.minor_contact_restrictions.rows[0]["status"] == "active"
    # a guardian of a different student cannot reach this one
    assert _client(db, {"id": "mom-1", "role": "parent", "barn_id": "barn-1"}).post(
        f"/api/minor-contact-restrictions/{created['id']}/withdraw").status_code == 403
    # validation
    assert _client(db, AUNT).post("/api/minor-contact-restrictions",
                                  json={"student_profile_id": "sp-teen", "scope": "adult"}).status_code == 422
    assert _client(db, AUNT).post("/api/minor-contact-restrictions",
                                  json={"student_profile_id": "sp-teen", "scope": "adult", "adult_user_id": "aunt-1"}).status_code == 422
    assert _client(db, AUNT).post("/api/minor-contact-restrictions",
                                  json={"student_profile_id": "sp-teen", "scope": "adult", "adult_user_id": "ghost"}).status_code == 404


# ---------------------------------------------------------------- enforcement

def test_restricted_adults_message_is_refused_with_the_reason_code_and_audited(monkeypatch):
    captured = _capture(monkeypatch)
    db = _seed(_db())
    _restrict(db, adult_user_id="trainer-1")
    r = _messages_client(db, TRAINER).post("/api/messages", json=TEEN_MESSAGE)
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "guardian_contact_restriction"
    assert "off-platform" in r.json()["detail"]["message"] and "Please stop." not in r.text
    assert db.messages.rows == []
    blocked = [c for c in captured if c["action"] == "minor_communication.blocked"]
    assert blocked and blocked[-1]["metadata"]["reason"] == "guardian_contact_restriction"
    assert blocked[-1]["metadata"]["student_profile_id"] == "sp-teen" and blocked[-1]["metadata"]["scope"] == "adult"
    assert "body" not in blocked[-1]["metadata"] and "reason_text" not in blocked[-1]["metadata"]
    # an unrestricted adult in the same barn (C47: a barn admin who runs a training program) still reaches the
    # teen with the guardian copied
    db.training_program_runners.rows.append({"_id": "tpr:barn-1:admin-1", "barn_id": "barn-1", "user_id": "admin-1", "on": True})
    ok = _messages_client(db, ADMIN).post("/api/messages", json=TEEN_MESSAGE)
    assert ok.status_code == 200, ok.text
    assert db.messages.rows[0]["recipient_rule"] == "guardian_copy"


def test_organization_scope_covers_every_adult_in_the_barn_and_no_one_outside_it(monkeypatch):
    _capture(monkeypatch)
    db = _seed(_db())
    _restrict(db, scope="organization")
    # Founder C47: the barn admin runs a training program here; the groom may not message a minor at all, which
    # is refused first (the sender, then the guardian rules), so it never reaches the stop-contact request.
    db.training_program_runners.rows.append({"_id": "tpr:barn-1:admin-1", "barn_id": "barn-1", "user_id": "admin-1", "on": True})
    for adult in (TRAINER, ADMIN):
        r = _messages_client(db, adult).post("/api/messages", json=TEEN_MESSAGE)
        assert r.status_code == 403 and r.json()["detail"]["scope"] == "organization", (adult["id"], r.text)
    groom = _messages_client(db, {"id": "groom-9", "role": "groom", "barn_id": "barn-1", "full_name": "G"}).post("/api/messages", json=TEEN_MESSAGE)
    assert groom.status_code == 403 and groom.json()["detail"]["code"] == "MINOR_MESSAGING_NOT_PERMITTED", groom.text
    assert db.messages.rows == []
    # an adult in another barn is outside the organization scope: the enforcement
    # function lets the resolved pair through (the BN5-C guardian gate, which is
    # barn-scoped, still decides separately whether such a message may exist)
    import asyncio
    from core import minor_communication as mc
    resolved = asyncio.run(mc.resolve_minor_recipients(db, barn_id="barn-2", user_ids=["teen-1"]))
    assert resolved and resolved[0]["student_profile_id"] == "sp-teen"
    asyncio.run(mcr.enforce_for_sender(db, actor_user=FAR_TRAINER, resolved=resolved))  # no exception
    # withdrawal lifts it at once
    rid = db.minor_contact_restrictions.rows[0]["id"]
    _client(db, AUNT).post(f"/api/minor-contact-restrictions/{rid}/withdraw")
    assert _messages_client(db, TRAINER).post("/api/messages", json=TEEN_MESSAGE).status_code == 200


def test_the_guardians_own_messages_and_a_group_audience_are_handled(monkeypatch):
    _capture(monkeypatch)
    db = _seed(_db())
    _restrict(db, scope="organization")
    db.messages.rows.append({"id": "m-prior", "barn_id": "barn-1", "from_user_id": "teen-1", "to_user_id": "aunt-1", "subject": "s", "body": "b"})
    # Founder C47: only a trainer, or management who runs a training program, messages a minor; their guardian
    # does not do so through barn messaging (C49 Q3 strict).
    mine = _messages_client(db, AUNT).post("/api/messages", json={**TEEN_MESSAGE, "participant_user_ids": ["teen-1"]})
    assert mine.status_code == 403 and mine.json()["detail"]["code"] == "MINOR_MESSAGING_NOT_PERMITTED", mine.text
    # Group Messaging custom audience: the same refusal before the audience rule
    r = _backlog_client(db, TRAINER).post("/api/feature-modules/group-messaging/records", json={
        "data": {"title": "Barn news", "recipient_user_ids": ["teen-1"], "status": "draft"}})
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "guardian_contact_restriction"


def test_refusal_runs_before_the_minor_rule_so_guardian_copy_is_no_workaround(monkeypatch):
    _capture(monkeypatch)
    db = _seed(_db())
    _restrict(db, adult_user_id="trainer-1")
    # naming every guardian in the recipient list changes nothing
    r = _messages_client(db, TRAINER).post("/api/messages", json={
        **TEEN_MESSAGE, "participant_user_ids": ["teen-1", "aunt-1", "mom-1"], "guardian_user_ids": ["aunt-1", "mom-1"]})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "guardian_contact_restriction"


def test_retention_names_the_collection_as_safeguarding_evidence():
    from core import retention
    assert "minor_contact_restrictions" in retention.SAFEGUARDING_RECORD_COLLECTIONS
    assert "minor_contact_restrictions" not in retention.LEGAL_RECORD_COLLECTIONS
    doc = (BACKEND.parent / "docs" / "DATA_RETENTION_JOB.md").read_text(encoding="utf-8")
    assert "minor_contact_restrictions" in doc and "never" in doc
    server = (BACKEND / "server.py").read_text(encoding="utf-8")
    assert "build_minor_contact_restrictions_router(" in server


def test_a_restriction_naming_a_co_guardian_still_binds_them(monkeypatch):
    """Found 27 Oct 2026: the guardian exemption skipped every restriction when the
    sender was any guardian of the student, so a trainer who is also a guardian
    reached the child despite the other guardian's restriction naming them."""
    _capture(monkeypatch)
    db = _seed(_db())
    db.guardian_links.rows.append({"id": "gl-trainer", "barn_id": "barn-1", "student_profile_id": "sp-teen",
                                   "guardian_user_id": "trainer-1", "status": "active", "relationship": "parent"})
    _restrict(db, scope="adult", adult_user_id="trainer-1")
    r = _messages_client(db, TRAINER).post("/api/messages", json={**TEEN_MESSAGE,
                                                                  "participant_user_ids": ["teen-1", "trainer-1"]})
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "guardian_contact_restriction"


def test_a_co_guardian_is_still_exempt_from_a_barn_wide_restriction(monkeypatch):
    _capture(monkeypatch)
    db = _seed(_db())
    db.guardian_links.rows.append({"id": "gl-trainer", "barn_id": "barn-1", "student_profile_id": "sp-teen",
                                   "guardian_user_id": "trainer-1", "status": "active", "relationship": "parent"})
    _restrict(db, scope="organization")
    import asyncio
    hits = asyncio.run(mcr.find_violations(
        db, actor_user=dict(TRAINER), resolved=[{"student_profile_id": "sp-teen", "user_id": "teen-1"}]))
    assert hits == [], "family stays exempt from a barn-wide restriction"


def test_the_named_co_guardian_cannot_withdraw_the_restriction_on_them(monkeypatch):
    _capture(monkeypatch)
    db = _seed(_db())
    db.guardian_links.rows.append({"id": "gl-trainer", "barn_id": "barn-1", "student_profile_id": "sp-teen",
                                   "guardian_user_id": "trainer-1", "status": "active", "relationship": "parent"})
    created = _restrict(db, scope="adult", adult_user_id="trainer-1")
    r = _client(db, TRAINER).post(f"/api/minor-contact-restrictions/{created['id']}/withdraw", json={})
    assert r.status_code == 403, r.text
    assert db.minor_contact_restrictions.rows[0]["status"] == "active"


def test_a_named_restriction_with_no_recorded_guardian_still_binds_a_guardian_sender(monkeypatch):
    import asyncio
    _capture(monkeypatch)
    db = _seed(_db())
    db.guardian_links.rows.append({"id": "gl-trainer", "barn_id": "barn-1", "student_profile_id": "sp-teen",
                                   "guardian_user_id": "trainer-1", "status": "active", "relationship": "parent"})
    db.minor_contact_restrictions.rows.append({"id": "legacy-1", "student_profile_id": "sp-teen", "scope": "adult",
                                               "adult_user_id": "trainer-1", "barn_id": "barn-1", "status": "active"})
    hits = asyncio.run(mcr.find_violations(
        db, actor_user=dict(TRAINER), resolved=[{"student_profile_id": "sp-teen", "user_id": "teen-1"}]))
    assert [h["id"] for h in hits] == ["legacy-1"], "fails closed when the requesting guardian is unknown"


@pytest.fixture(autouse=True)
def _c47_in_effect(monkeypatch):
    """Founder C47 is behind COMMS_FEATURES, off by default; these tests describe it in effect."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")



# ---- The same tests as on main, with C47 off (COMMS_FEATURES unset, the production default).

def test_restricted_adults_message_is_refused_with_the_reason_code_and_audited_with_c47_off(monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)   # main's expectation: C47 off
    captured = _capture(monkeypatch)
    db = _seed(_db())
    _restrict(db, adult_user_id="trainer-1")
    r = _messages_client(db, TRAINER).post("/api/messages", json=TEEN_MESSAGE)
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "guardian_contact_restriction"
    assert "off-platform" in r.json()["detail"]["message"] and "Please stop." not in r.text
    assert db.messages.rows == []
    blocked = [c for c in captured if c["action"] == "minor_communication.blocked"]
    assert blocked and blocked[-1]["metadata"]["reason"] == "guardian_contact_restriction"
    assert blocked[-1]["metadata"]["student_profile_id"] == "sp-teen" and blocked[-1]["metadata"]["scope"] == "adult"
    assert "body" not in blocked[-1]["metadata"] and "reason_text" not in blocked[-1]["metadata"]
    # an unrestricted adult in the same barn still reaches the teen with the guardian copied
    ok = _messages_client(db, ADMIN).post("/api/messages", json=TEEN_MESSAGE)
    assert ok.status_code == 200, ok.text
    assert db.messages.rows[0]["recipient_rule"] == "guardian_copy"


def test_organization_scope_covers_every_adult_in_the_barn_and_no_one_outside_it_with_c47_off(monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)   # main's expectation: C47 off
    _capture(monkeypatch)
    db = _seed(_db())
    _restrict(db, scope="organization")
    for adult in (TRAINER, ADMIN, {"id": "groom-9", "role": "groom", "barn_id": "barn-1", "full_name": "G"}):
        r = _messages_client(db, adult).post("/api/messages", json=TEEN_MESSAGE)
        assert r.status_code == 403 and r.json()["detail"]["scope"] == "organization", (adult["id"], r.text)
    assert db.messages.rows == []
    # an adult in another barn is outside the organization scope: the enforcement
    # function lets the resolved pair through (the BN5-C guardian gate, which is
    # barn-scoped, still decides separately whether such a message may exist)
    import asyncio
    from core import minor_communication as mc
    resolved = asyncio.run(mc.resolve_minor_recipients(db, barn_id="barn-2", user_ids=["teen-1"]))
    assert resolved and resolved[0]["student_profile_id"] == "sp-teen"
    asyncio.run(mcr.enforce_for_sender(db, actor_user=FAR_TRAINER, resolved=resolved))  # no exception
    # withdrawal lifts it at once
    rid = db.minor_contact_restrictions.rows[0]["id"]
    _client(db, AUNT).post(f"/api/minor-contact-restrictions/{rid}/withdraw")
    assert _messages_client(db, TRAINER).post("/api/messages", json=TEEN_MESSAGE).status_code == 200


def test_the_guardians_own_messages_and_a_group_audience_are_handled_with_c47_off(monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)   # main's expectation: C47 off
    _capture(monkeypatch)
    db = _seed(_db())
    _restrict(db, scope="organization")
    db.messages.rows.append({"id": "m-prior", "barn_id": "barn-1", "from_user_id": "teen-1", "to_user_id": "aunt-1", "subject": "s", "body": "b"})
    mine = _messages_client(db, AUNT).post("/api/messages", json={**TEEN_MESSAGE, "participant_user_ids": ["teen-1"]})
    assert mine.status_code == 200, mine.text
    # Group Messaging custom audience: the same refusal before the audience rule
    r = _backlog_client(db, TRAINER).post("/api/feature-modules/group-messaging/records", json={
        "data": {"title": "Barn news", "recipient_user_ids": ["teen-1"], "status": "draft"}})
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "guardian_contact_restriction"
