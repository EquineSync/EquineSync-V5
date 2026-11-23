"""Guardian-approved admission and existing horse grants share a single transaction."""
import pytest
from fastapi import HTTPException

from core import horse_ledger_grants, leasee_grants
from _signup_fixtures import accepted_documents
from test_guardian_account_agreements import approved_rider_invitation, setup_student
from test_invite_barn_binding import _accept, _invite, _seed_admin


def pending_email_grant(db, child_id, *, ledger=False, awaiting_agreement=False):
    horse = {"id": "lesson-horse", "barn_id": "primary", "name": "Lesson horse"}
    email = db.users.find_one({"id": child_id})["email"]
    common = dict(horse=horse, grantor={"id": "grantor"}, grantor_kind="manager",
                  grantee_user_id=None, grantee_email=email, ends_at=None, note=None, now=leasee_grants.now_utc())
    if ledger:
        row = horse_ledger_grants.new_grant(**common, category="prospective_buyer", redactions=[])
    else:
        row = leasee_grants.new_grant(**common, awaiting_agreement=awaiting_agreement)
    db.horse_access_grants.insert_one(row.copy())
    return horse, row


def test_guardian_accepted_invite_keeps_an_already_named_unsigned_lease_unchanged(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    invite, child_id, _, admin = approved_rider_invitation(client, db, monkeypatch)
    db.horses.insert_one({"id": "lesson-horse", "barn_id": "primary", "name": "Lesson horse"})
    monkeypatch.setenv("HLC_FEATURES", "lease_agreement_activation")
    granted = client.post("/api/horses/lesson-horse/leasee-grants", headers=admin, json={"user_id": child_id})
    assert granted.status_code == 200, granted.text
    query = {"id": granted.json()["grant"]["id"]}
    before = db.horse_access_grants.find_one(query)
    assert before["status"] == "pending" and before["awaiting_agreement"] and before["grantee_user_id"] == child_id

    accepted = _accept(client, invite)
    assert accepted.status_code == 200, accepted.text
    assert db.horse_access_grants.find_one(query) == before
    assert db.horses.count_documents({"id": "lesson-horse", "lessee_user_ids": child_id}) == 0


def test_guarded_invite_binds_an_unassigned_lease_only_on_commit(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    invite, child_id, _, _ = approved_rider_invitation(client, db, monkeypatch)
    horse, row = pending_email_grant(db, child_id, awaiting_agreement=True)
    db.horses.insert_one(horse)
    grant = {"id": row["id"]}
    recorded = []

    async def interrupt_after_lease(store, *_args, **_kwargs):
        pending = await store.horse_access_grants.find_one(grant)
        recorded.append(pending["grantee_user_id"])
        raise HTTPException(503, "Synthetic transaction interruption")

    with monkeypatch.context() as failure:
        failure.setattr(horse_ledger_grants, "activate_pending_grants", interrupt_after_lease)
        interrupted = _accept(client, invite)
    assert interrupted.status_code == 503
    assert db.horse_access_grants.find_one(grant)["grantee_user_id"] is None
    assert recorded == [child_id]
    assert db.invites.find_one({"id": invite.json()["id"]})["status"] == "pending"
    assert _accept(client, invite).status_code == 200
    saved = db.horse_access_grants.find_one(grant)
    assert saved["grantee_user_id"] == child_id and saved["status"] == "pending" and saved["agreement"] is None
    assert db.horses.count_documents({"id": horse["id"], "lessee_user_ids": child_id}) == 0


@pytest.mark.parametrize("ledger", [False, True], ids=["lease", "ledger"])
def test_guarded_invite_leaves_a_grant_without_a_horse_pending(client, isolated_app_database, monkeypatch, ledger):
    db = isolated_app_database
    _, guardian, profile = setup_student(db, with_account=True)
    _, admin = _seed_admin(db, "primary")
    child_id = profile["linked_user_id"]
    horse, row = pending_email_grant(db, child_id, ledger=ledger)
    db.horses.insert_one(horse)
    # The supported, non-production workspace reset clears horses and preserves pending grants.
    monkeypatch.setenv("ALLOW_SEED_ROUTE", "true")
    reset = client.post("/api/seed", headers=admin, json={"confirm": "SEED"})
    assert reset.status_code == 200, reset.text
    assert db.horses.count_documents({"id": horse["id"]}) == 0
    assert db.horse_access_grants.count_documents({"id": row["id"], "status": "pending"}) == 1
    invite = _invite(client, admin, row["grantee_email"], "rider", monkeypatch)
    assert _accept(client, invite).status_code == 403
    approval = "/api/student-profiles/student/invitation-agreements/" + invite.json()["id"]
    assert client.post(approval, headers=guardian, json=accepted_documents()).status_code == 200
    accepted = _accept(client, invite)
    assert accepted.status_code == 200, accepted.text
    saved = db.horse_access_grants.find_one({"id": row["id"]})
    assert saved["status"] == "pending" and saved["grantee_user_id"] is None
    assert db.horses.count_documents({"id": horse["id"]}) == 0
