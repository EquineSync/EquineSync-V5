"""Reliability R1(b), lead 12 Nov 2026: no invitation route tells its sender whether an address already has an account.

Every route a signed-in person types an address into answers a known and an unknown address with the same status and
the same body (apart from the row's own id, address, name and times). The account is looked up only when the invitee
accepts, after their password is checked. Rows written before this change may still hold ``existing_user_id``; no
route returns it.

Real app and Mongo for the HTTP routes; no mail is sent (the key is blanked, so the mailer only logs).
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

from test_c103_minor_owner_writes import BARN, _headers, _seed

MANAGER = _headers("manager", "barn_manager")
KNOWN, UNKNOWN = "known-person@example.com", "nobody-here@example.com"   # EmailStr refuses .test addresses
# A row's own facts, which differ between any two invitations; everything else must match.
OWN = {"id", "email", "full_name", "created_at", "expires_at", "updated_at", "sends", "dev_accept_url",
       "invitation_id", "request_id", "receipt_id", "invite_id"}


@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")


def _seed_known(db, client):
    """The shared seed, plus an adult account at KNOWN; nobody has UNKNOWN."""
    _seed(db, client)
    db.users.insert_one({"id": "known-acct", "email": KNOWN, "full_name": "Known Person", "role": "horse_owner",
                         "barn_id": "barn_c103_b", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})


def _shared(body):
    """Everything but the row's own facts, one level down too (an editor command answers {"result": {"id": ...}})."""
    assert isinstance(body, dict), body
    return {k: (_shared(v) if isinstance(v, dict) else v) for k, v in body.items() if k not in OWN}


def _alike(known, unknown):
    assert known.status_code == unknown.status_code, (known.text, unknown.text)
    a, b = known.json(), unknown.json()
    assert set(a) == set(b), (sorted(a), sorted(b))
    assert _shared(a) == _shared(b)
    for body in (a, b):
        assert "existing_user" not in body and "existing_user_id" not in body
    return a, b


def _create(client, email):
    return client.post("/api/invites", headers=MANAGER, json={"email": email, "role": "horse_owner", "barn_id": BARN})


def test_creating_an_invitation_answers_a_known_and_an_unknown_address_alike(client, isolated_app_database):
    db = isolated_app_database
    _seed_known(db, client)
    known, unknown = _alike(_create(client, KNOWN), _create(client, UNKNOWN))
    for row in (known, unknown):   # nor is it written down for a later read to give away
        assert "existing_user_id" not in db.invites.find_one({"id": row["id"]})


def test_the_invitation_list_and_a_resend_answer_alike_and_hide_a_legacy_field(client, isolated_app_database):
    db = isolated_app_database
    _seed_known(db, client)
    known, unknown = _create(client, KNOWN).json(), _create(client, UNKNOWN).json()
    # A row written before this change still holds the account's id: no answer carries it.
    db.invites.update_one({"id": known["id"]}, {"$set": {"existing_user_id": "known-acct"}})
    rows = {row["id"]: row for row in client.get("/api/invites", headers=MANAGER).json()}
    assert set(rows[known["id"]]) == set(rows[unknown["id"]])
    assert _shared(rows[known["id"]]) == _shared(rows[unknown["id"]])
    assert all("existing_user_id" not in row and "token_hash" not in row for row in rows.values())
    # Nor after acceptance: the accept step records whether the person already had an account; the list never says.
    db.invites.update_one({"id": unknown["id"]}, {"$set": {"status": "accepted", "accepted_existing_user": True}})
    accepted = next(r for r in client.get("/api/invites", headers=MANAGER).json() if r["id"] == unknown["id"])
    assert accepted["status"] == "accepted" and "accepted_existing_user" not in accepted
    db.invites.update_one({"id": unknown["id"]}, {"$set": {"status": "pending"}, "$unset": {"accepted_existing_user": ""}})
    _alike(client.post(f"/api/invites/{known['id']}/resend", headers=MANAGER),
           client.post(f"/api/invites/{unknown['id']}/resend", headers=MANAGER))


def test_the_link_check_never_returns_the_account_id(client, isolated_app_database):
    """/invites/verify answers whoever holds the link: in production only the invitee (the sender gets the link only
    outside production, as dev_accept_url). It keeps one recipient-only signal, birthdate_required, which tells the
    accept page to ask a new account its date of birth; it never returns the stored account id or the token hash."""
    db = isolated_app_database
    _seed_known(db, client)
    known, unknown = _create(client, KNOWN).json(), _create(client, UNKNOWN).json()
    db.invites.update_one({"id": known["id"]}, {"$set": {"existing_user_id": "known-acct"}})   # a legacy row
    db.invites.update_one({"id": known["id"]}, {"$set": {
        "signup_consent": {"ip": "192.0.2.17"},
        "guardian_legal_request": {"student_id": "synthetic-child", "receipt": {"accepted_by_user_id": "synthetic-guardian"}},
    }})
    answers = []
    for row in (known, unknown):
        token = row["dev_accept_url"].split("token=", 1)[1]
        answer = client.get(f"/api/invites/verify?token={token}")
        assert answer.status_code == 200, answer.text
        assert "signup_consent" not in answer.json() and "guardian_legal_request" not in answer.json()
        answers.append(answer.json())
    a, b = answers
    assert set(a) == set(b)
    for body in (a, b):
        assert "existing_user_id" not in body and "existing_user" not in body and "token_hash" not in body
    assert {k for k in _shared(a) if _shared(a)[k] != _shared(b).get(k)} <= {"birthdate_required"}


def test_a_guardian_invitation_answers_alike_new_or_reused(client, isolated_app_database):
    db = isolated_app_database
    _seed_known(db, client)

    def invite(email):
        return client.post("/api/student-profiles/stu_minor/guardian-invites", headers=MANAGER,
                           json={"email": email, "relationship": "parent"})

    first = _alike(invite(KNOWN), invite(UNKNOWN))
    db.invites.update_one({"id": first[0]["id"]}, {"$set": {"existing_user_id": "known-acct"}})   # a legacy row
    again = _alike(invite(KNOWN), invite(UNKNOWN))                                           # the reuse path
    assert [row["id"] for row in again] == [row["id"] for row in first]
    assert "existing_user_id" not in db.invites.find_one({"id": first[1]["id"]})


def test_the_onboarding_staff_list_answers_alike(client, isolated_app_database):
    db = isolated_app_database
    _seed_known(db, client)

    def add(email):
        return client.post("/api/staff-invites", headers=MANAGER, json={"email": email, "role": "groom"})

    _alike(add(KNOWN), add(UNKNOWN))
    # A second entry for the same address is the barn's own duplicate, refused alike either way.
    _alike(add(KNOWN), add(UNKNOWN))
    assert add(KNOWN).status_code == 409


def test_the_staff_csv_preview_says_nothing_about_an_existing_account():
    from test_csv_import_expansion import FakeDb, _app, _commit, _preview
    db = FakeDb()
    db.users.rows.append({"id": "u9", "email": "member@example.test"})
    client = _app(db)
    preview = _preview(client, "staff", "email,full_name,role\nnew@example.test,New,groom\nmember@example.test,Member,groom\n")
    new, member = preview["row_reviews"]
    assert (new["status"], new["messages"]) == (member["status"], member["messages"]) == ("ready", [])
    _commit(client, "staff", preview["rows"])
    assert all("existing_user_id" not in row for row in db.invites.rows)


@pytest.mark.requires_mongo
def test_the_editor_commands_answer_alike(_require_mongo):
    from test_onboarding_recovery_commands import actor, body, run_db, setup_app
    from test_workspace_editor_commands import command, source

    async def check(db):
        user = actor()
        await db.users.insert_many([{"id": "acct", "email": KNOWN, "full_name": "Known"},
                                    {"id": "acct2", "email": f"staff-{KNOWN}", "full_name": "Known staff"}])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as c:
            answers = []
            for n, email in enumerate((KNOWN, UNKNOWN)):
                version = await source(c, "workspace_invite", user["barn_id"])
                answers.append(await c.post("/editor-commands/workspace_invite/create", json=command(
                    "workspace_invite", user["barn_id"], {"email": email, "role": "horse_owner"}, version, request=f"workspace-request-{n}")))
            _alike(*answers)
            staff = [await c.post("/onboarding/commands/staff-invite",
                                  json=body({"email": f"staff-{email}", "role": "groom"}, request_id=f"request-000{n + 1}"))
                     for n, email in enumerate((KNOWN, UNKNOWN))]
            _alike(*staff)
            assert all(r.status_code == 200 for r in answers + staff), [r.text for r in answers + staff]
            rows = [row async for row in db.invites.find({})]
            assert len(rows) == 4 and all("existing_user_id" not in row for row in rows)
    run_db(check)


def test_the_shared_projection_drops_the_token_hash_and_the_account_id():
    from core.invitation_operations import RESPONSE_PROJECTION
    assert RESPONSE_PROJECTION == {"_id": 0, "token_hash": 0, "existing_user_id": 0, "accepted_existing_user": 0,
                                   "held_for_guardian": 0, "signup_consent": 0, "guardian_legal_request": 0}


@pytest.mark.requires_mongo
def test_the_editor_source_version_holds_only_what_the_sender_may_see(_require_mongo):
    """The sender receives a hash of the barn's invitation rows (source_version). The hidden fields are left out of
    it, so a sender who rebuilds a row can't test the hash for them; resend's own version check reads the same way,
    so a row written before this change still resends."""
    from test_onboarding_recovery_commands import actor, run_db, setup_app
    from test_workspace_editor_commands import command, source

    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as c:
            made = await c.post("/editor-commands/workspace_invite/create", json=command(
                "workspace_invite", user["barn_id"], {"email": UNKNOWN, "role": "horse_owner"},
                await source(c, "workspace_invite", user["barn_id"]), request="workspace-request-v1"))
            assert made.status_code == 200, made.text
            before = await source(c, "workspace_invite_action", user["barn_id"])
            await db.invites.update_many({}, {"$set": {"existing_user_id": "known-acct", "accepted_existing_user": True}})
            assert await source(c, "workspace_invite_action", user["barn_id"]) == before
            await db.invites.update_many({}, {"$set": {"existing_user_id": None, "accepted_existing_user": False}})
            assert await source(c, "workspace_invite_action", user["barn_id"]) == before
            target = made.json()["result"]["id"]
            resent = await c.post("/editor-commands/workspace_invite_action/resend", json=command(
                "workspace_invite_action", user["barn_id"], {"target_id": target}, before, request="workspace-request-v2"))
            assert resent.status_code == 200 and resent.json()["state"] == "completed", resent.text
    run_db(check)


def test_a_barn_reader_of_the_audit_log_never_learns_whether_the_person_had_an_account():
    from core.audit_barn_view import shown
    row = {"action": "invite.accepted", "resource_type": "invite", "resource_id": "inv-1",
           "metadata": {"role": "horse_owner", "existing_user": True}}
    barn_reader = {"id": "m1", "role": "barn_manager", "barn_id": "barn-1"}
    platform_reader = {"id": "p1", "role": "horse_owner", "platform_role": "super_admin", "barn_id": "hq"}
    assert shown(row, barn_reader)["metadata"] == {"role": "horse_owner"}
    assert shown(row, platform_reader)["metadata"] == {"role": "horse_owner", "existing_user": True}
    assert row["metadata"] == {"role": "horse_owner", "existing_user": True}   # the stored row is unchanged
