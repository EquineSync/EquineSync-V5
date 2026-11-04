"""A minor owner's verified guardian may withdraw what they may authorize (founder C104; lead, 4 Nov 2026): revoking a
ledger grant and acting on a custodian removal, through the route and through the editor command the screen uses. The
FD-27 list still reaches them, and they don't decide a transfer of care they're part of.

Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from test_provider_succession import BARN, NEXT, OWNER, ROLES, decide, enabled, h, handover, requests_for, seed  # noqa: F401

MUM, TEEN, COACH, NEW_COACH, OTHER_PARENT = "su-mum", "su-teen", "su-coach", "su-coach2", "su-other-parent"
REMOVALS = "/api/horses/su-h1/custodian-removals"


@pytest.fixture
def world(isolated_app_database, monkeypatch):
    for uid, role in ((TEEN, "rider"), (MUM, "parent"), (COACH, "trainer"), (NEW_COACH, "trainer"), (OTHER_PARENT, "parent")):
        monkeypatch.setitem(ROLES, uid, (role, BARN))
    db = seed(isolated_app_database)
    db.users.update_one({"id": TEEN}, {"$set": {"minor_status": "minor_13_to_17", "student_profile_id": "su-sp"}})
    db.student_profiles.insert_one({"id": "su-sp", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": TEEN})
    db.guardian_links.insert_one({"id": "su-gl", "guardian_user_id": MUM, "student_profile_id": "su-sp", "barn_id": BARN,
                                  "status": "active", "authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]})
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": [TEEN], "trainer_id": COACH}})
    db.account_memberships.insert_one({"id": "m-own", "user_id": OWNER, "account_type": "individual_owner", "membership_status": "active"})
    return db


def asked(client, by=OWNER):
    r = client.post(REMOVALS, headers=h(by), json={"target_user_id": COACH, "reason": "Moving to another program"})
    assert r.status_code == 200, r.text
    return r.json()["removal"]["id"]


def approve(client, rid, by, successor=NEW_COACH):
    return client.post(f"{REMOVALS}/{rid}/approve", headers=h(by), json={"successor_user_id": successor})


def revoke(client, grant_id, by):
    return client.post(f"/api/horses/su-h1/ledger-access/{grant_id}/revoke", headers=h(by), json={"reason": "No longer needed"})


def test_a_guardian_withdraws_a_grant_they_gave(client, world, enabled):  # noqa: F811
    handover(client)
    assert decide(client, MUM, requests_for(client, MUM)[0]["id"]).status_code == 200
    grant = world.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1"})
    r = revoke(client, grant["id"], MUM)
    assert r.status_code == 200, r.text
    assert world.horse_access_grants.find_one({"id": grant["id"]})["status"] == "revoked"


def test_a_guardian_approves_a_transfer_of_care_and_the_owners_standing_counts(client, world):
    rid = asked(client)
    r = approve(client, rid, MUM)
    assert r.status_code == 200, r.text
    assert r.json()["removal"]["approved_by_user_id"] == MUM


def test_a_guardian_approves_through_the_editor_command_the_screen_uses(client, world):
    rid = asked(client)
    adapter = "care_editor_access_ledger"
    source = client.get(f"/api/editor-sources/{adapter}", params={"subject_id": "su-h1"}, headers=h(MUM))
    assert source.status_code == 200, source.text
    version = source.json()["source_version"]
    r = client.post(f"/api/editor-commands/{adapter}/approve_removal", headers=h(MUM), json={
        "request_id": "guardian-approves-1", "base_version": version,
        "context": {"subject_id": "su-h1", "record_id": None, "source_version": "everyday-editor:v1"},
        "data": {"removal_id": rid, "successor_user_id": NEW_COACH}})
    assert r.status_code == 200, r.text
    assert world.custodian_removal_requests.find_one({"id": rid})["status"] == "approved"


def test_a_guardian_opens_and_cancels_a_removal(client, world):
    rid = asked(client, MUM)
    r = client.post(f"{REMOVALS}/{rid}/cancel", headers=h(MUM), json={})
    assert r.status_code == 200, r.text


def test_a_removed_guardian_withdraws_nothing(client, world, enabled):  # noqa: F811
    handover(client)
    assert decide(client, OWNER, requests_for(client, OWNER)[0]["id"]).status_code == 200
    grant = world.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1"})
    rid = asked(client)
    world.horses.update_one({"id": "su-h1"}, {"$set": {"removed_custodian_user_ids": [MUM]}})
    assert revoke(client, grant["id"], MUM).status_code in (403, 404)
    assert approve(client, rid, MUM).status_code in (403, 404)
    assert world.horse_access_grants.find_one({"id": grant["id"]})["status"] == "active"


def test_a_link_narrowed_to_leave_out_access_neither_gives_nor_withdraws(client, world, enabled):  # noqa: F811
    # Lead, 4 Nov 2026: withdrawing follows giving, and someone narrowing a link is respected.
    handover(client)
    assert decide(client, OWNER, requests_for(client, OWNER)[0]["id"]).status_code == 200
    grant = world.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1"})
    rid = asked(client)
    world.guardian_links.update_one({"id": "su-gl"}, {"$set": {"authority_scopes": ["COMMUNICATION"]}})
    assert revoke(client, grant["id"], MUM).status_code in (403, 404)
    assert approve(client, rid, MUM).status_code in (403, 404)
    assert client.post(REMOVALS, headers=h(MUM), json={"target_user_id": COACH, "reason": "Not this link's to ask"}).status_code in (403, 404)
    assert world.horse_access_grants.find_one({"id": grant["id"]})["status"] == "active"


def test_a_narrowed_link_doesnt_decide_a_handover(client, world, enabled):  # noqa: F811
    world.guardian_links.update_one({"id": "su-gl"}, {"$set": {"authority_scopes": ["COMMUNICATION"]}})
    handover(client)
    row = requests_for(client, OWNER)[0]
    assert decide(client, MUM, row["id"]).status_code in (403, 404)
    assert requests_for(client, OWNER)[0]["status"] == "pending"


def test_a_guardian_does_not_decide_a_transfer_they_are_part_of(client, world):
    world.guardian_links.update_one({"id": "su-gl"}, {"$set": {"guardian_user_id": NEW_COACH}})
    rid = asked(client)
    assert approve(client, rid, NEW_COACH).status_code == 403
    assert world.custodian_removal_requests.find_one({"id": rid})["status"] != "approved"


def test_a_parent_who_is_nobodys_guardian_here_does_nothing(client, world):
    rid = asked(client)
    assert approve(client, rid, OTHER_PARENT).status_code in (403, 404)


def test_a_minor_owner_still_does_not_withdraw(client, world):
    rid = asked(client)
    assert approve(client, rid, TEEN).status_code == 403
