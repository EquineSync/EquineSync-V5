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
    # The minor co-owner's account decides, not the adult primary's: only the minor holds a standalone one.
    world.account_memberships.delete_many({"user_id": OWNER})
    world.account_memberships.insert_one({"id": "m-teen", "user_id": TEEN, "account_type": "individual_owner", "membership_status": "active"})
    rid = asked(client)
    r = approve(client, rid, MUM)
    assert r.status_code == 200, r.text
    assert r.json()["removal"]["approved_by_user_id"] == MUM


def test_a_guardian_of_a_sole_minor_owner_approves_on_the_minors_account(client, world):
    world.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": TEEN}, "$unset": {"secondary_owner_ids": ""}})
    world.account_memberships.insert_one({"id": "m-teen", "user_id": TEEN, "account_type": "individual_owner", "membership_status": "active"})
    rid = asked(client, MUM)
    r = approve(client, rid, MUM)
    assert r.status_code == 200, r.text


def test_a_minor_with_no_account_of_their_own_blocks_the_approval_with_the_remedy(client, world):
    world.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": TEEN}, "$unset": {"secondary_owner_ids": ""}})
    rid = asked(client, MUM)
    assert approve(client, rid, MUM).status_code == 409
    assert world.custodian_removal_requests.find_one({"id": rid})["account_standing"]["basis"] != "owner account not found"


def test_an_adult_on_an_owner_record_still_approves_on_their_own_account(client, world):
    world.owners.insert_one({"id": "rec-own", "barn_id": BARN, "user_id": OWNER})
    world.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": "rec-own"}, "$unset": {"secondary_owner_ids": ""}})
    rid = asked(client)
    r = approve(client, rid, OWNER)
    assert r.status_code == 200, r.text


def test_a_guardian_approves_through_the_editor_command_the_screen_uses(client, world):
    world.account_memberships.insert_one({"id": "m-teen", "user_id": TEEN, "account_type": "individual_owner", "membership_status": "active"})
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


def test_an_adult_on_a_record_who_is_also_a_minors_guardian_stands_on_their_own_account(client, world):
    # They own the horse in their own right, so the minor co-owner's account isn't what counts.
    world.owners.insert_one({"id": "rec-own", "barn_id": BARN, "user_id": MUM})
    world.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": "rec-own"}})
    world.account_memberships.insert_one({"id": "m-mum", "user_id": MUM, "account_type": "individual_owner", "membership_status": "active"})
    rid = asked(client, MUM)
    r = approve(client, rid, MUM)
    assert r.status_code == 200, r.text


def test_a_narrowed_link_changes_no_sharing_and_a_full_one_does(client, world):
    path, body = "/api/horses/su-h1/member-sharing", {"mode": "barn"}
    full = client.put(path, headers=h(MUM), json=body)
    world.guardian_links.update_one({"id": "su-gl"}, {"$set": {"authority_scopes": ["COMMUNICATION"]}})
    narrowed = client.put(path, headers=h(MUM), json=body)
    assert full.status_code not in (403, 404), full.text
    assert narrowed.status_code in (403, 404), narrowed.text


def test_a_removed_guardian_reads_nothing_here_either(client, world, enabled, monkeypatch):  # noqa: F811
    handover(client)
    assert decide(client, OWNER, requests_for(client, OWNER)[0]["id"]).status_code == 200
    grant = world.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1"})
    world.horses.update_one({"id": "su-h1"}, {"$set": {"removed_custodian_user_ids": [MUM]}})
    paths = ("/api/horses/su-h1/ledger-access", "/api/horses/su-h1/relationships", f"/api/horses/su-h1/ledger-view?grant_id={grant['id']}")
    for path in paths:
        assert client.get(path, headers=h(MUM)).status_code in (403, 404), path
    monkeypatch.setitem(ROLES, MUM, ("parent", "barn-elsewhere"))     # and from another barn, where only a read got past
    world.users.update_one({"id": MUM}, {"$set": {"barn_id": "barn-elsewhere"}})
    world.account_memberships.delete_many({"user_id": MUM})
    for path in paths:
        assert client.get(path, headers=h(MUM)).status_code in (403, 404), path


def test_a_removed_guardian_changes_no_lease(client, world):
    world.horse_access_grants.insert_one({"id": "lease-1", "barn_id": BARN, "horse_id": "su-h1", "grant_type": "lessee",
                                          "grantee_user_id": NEXT, "status": "active", "scope": ["read"], "granted_by_user_id": OWNER})
    world.horses.update_one({"id": "su-h1"}, {"$set": {"removed_custodian_user_ids": [MUM]}})
    r = client.post("/api/horses/su-h1/leasee-grants/lease-1/revoke", headers=h(MUM), json={"reason": "No longer needed"})
    assert r.status_code == 403, r.text
    assert world.horse_access_grants.find_one({"id": "lease-1"})["status"] == "active"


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
    r = approve(client, rid, NEW_COACH)
    assert r.status_code == 403 and "another owner decides" in r.text
    assert world.custodian_removal_requests.find_one({"id": rid})["status"] != "approved"


def test_a_guardian_who_is_the_custodian_leaving_can_neither_approve_nor_cancel_it(client, world):
    world.guardian_links.update_one({"id": "su-gl"}, {"$set": {"guardian_user_id": COACH}})
    rid = asked(client)
    for r in (approve(client, rid, COACH), client.post(f"{REMOVALS}/{rid}/cancel", headers=h(COACH), json={})):
        assert r.status_code == 403 and "another owner decides" in r.text
    assert world.custodian_removal_requests.find_one({"id": rid})["status"] != "cancelled"


def test_the_opener_whose_link_was_narrowed_cant_take_it_back(client, world):
    rid = asked(client, MUM)
    world.guardian_links.update_one({"id": "su-gl"}, {"$set": {"authority_scopes": ["COMMUNICATION"]}})
    world.horses.update_one({"id": "su-h1"}, {"$set": {"removed_custodian_user_ids": [MUM]}})
    assert client.post(f"{REMOVALS}/{rid}/cancel", headers=h(MUM), json={}).status_code == 403


def test_every_other_owner_is_told_a_transfer_was_cancelled(client, world):
    rid = asked(client, MUM)
    r = client.post(f"{REMOVALS}/{rid}/cancel", headers=h(OWNER), json={})
    assert r.status_code == 200, r.text
    assert world.notifications.find_one({"event_type": "custodian_removal.cancelled"}), "the other owner is told"


def test_a_recused_guardian_leaves_no_pending_receipt_through_the_editor(client, world):
    world.guardian_links.update_one({"id": "su-gl"}, {"$set": {"guardian_user_id": NEW_COACH}})
    rid = asked(client)
    adapter = "care_editor_access_ledger"
    source = client.get(f"/api/editor-sources/{adapter}", params={"subject_id": "su-h1"}, headers=h(NEW_COACH))
    assert source.status_code == 200, source.text
    r = client.post(f"/api/editor-commands/{adapter}/approve_removal", headers=h(NEW_COACH), json={
        "request_id": "recused-approve-1", "base_version": source.json()["source_version"],
        "context": {"subject_id": "su-h1", "record_id": None, "source_version": "everyday-editor:v1"},
        "data": {"removal_id": rid, "successor_user_id": NEW_COACH}})
    assert r.status_code == 403 and "another owner decides" in r.text
    assert client.get(f"/api/editor-commands/{adapter}/approve_removal/recused-approve-1", headers=h(NEW_COACH)).status_code == 404


def test_a_parent_who_is_nobodys_guardian_here_does_nothing(client, world):
    rid = asked(client)
    assert approve(client, rid, OTHER_PARENT).status_code in (403, 404)


def test_a_minor_owner_still_does_not_withdraw(client, world):
    rid = asked(client)
    assert approve(client, rid, TEEN).status_code == 403
