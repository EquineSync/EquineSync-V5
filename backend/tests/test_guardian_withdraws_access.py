"""A minor owner's verified guardian may withdraw what they may authorize (founder C104; lead, 4 Nov 2026): revoking a
ledger grant and acting on a custodian removal, through the route and through the editor command the screen uses. The
FD-27 list still reaches them, and they don't decide a transfer of care they're part of.

Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from test_provider_succession import BARN, NEXT, OWNER, ROLES, decide, enabled, h, handover, requests_for, seed  # noqa: F401

MUM, TEEN, COACH, NEW_COACH, OTHER_PARENT, STAFF = "su-mum", "su-teen", "su-coach", "su-coach2", "su-other-parent", "su-staff"
REMOVALS = "/api/horses/su-h1/custodian-removals"


@pytest.fixture
def world(isolated_app_database, monkeypatch):
    for uid, role in ((TEEN, "rider"), (MUM, "parent"), (COACH, "trainer"), (NEW_COACH, "trainer"), (OTHER_PARENT, "parent"),
                       (STAFF, "admin")):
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
    path = "/api/horses/su-h1/member-sharing"
    full = client.put(path, headers=h(MUM), json={"health": True})
    assert full.status_code == 200, full.text
    groups = client.get(path, headers=h(MUM)).json()["groups"]
    assert next(g for g in groups if g["key"] == "health")["shared"] is True
    world.guardian_links.update_one({"id": "su-gl"}, {"$set": {"authority_scopes": ["COMMUNICATION"]}})
    assert client.put(path, headers=h(MUM), json={"health": False}).status_code in (403, 404)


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
    assert client.post(f"{REMOVALS}/{rid}/cancel", headers=h(MUM), json={}).status_code == 403


def test_the_opener_the_owner_removed_cant_take_it_back(client, world):
    rid = asked(client, MUM)
    world.horses.update_one({"id": "su-h1"}, {"$set": {"removed_custodian_user_ids": [MUM]}})
    assert client.post(f"{REMOVALS}/{rid}/cancel", headers=h(MUM), json={}).status_code in (403, 404)


def on_a_record(world, uid):
    world.owners.insert_one({"id": "rec-own", "barn_id": BARN, "user_id": uid})
    world.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": "rec-own"}, "$unset": {"secondary_owner_ids": ""}})


def test_a_sole_owner_on_a_record_may_take_the_horse_on_themselves(client, world):
    on_a_record(world, OWNER)
    rid = asked(client)
    r = approve(client, rid, OWNER, successor=OWNER)
    assert r.status_code != 403 or "another owner decides" not in r.text, r.text


def test_an_owner_on_a_record_who_is_the_custodian_leaving_can_still_cancel(client, world):
    on_a_record(world, COACH)
    world.account_memberships.insert_one({"id": "m-c", "user_id": COACH, "account_type": "individual_owner", "membership_status": "active"})
    world.horses.update_one({"id": "su-h1"}, {"$set": {"trainer_id": COACH}})
    rid = world.custodian_removal_requests.insert_one({"id": "rm-1", "horse_id": "su-h1", "barn_id": BARN, "status": "pending_owner_approval",
                                                       "target_user_id": COACH, "target_role": "trainer", "history": []}) and "rm-1"
    r = client.post(f"{REMOVALS}/{rid}/cancel", headers=h(COACH), json={})
    assert r.status_code == 200, r.text


def test_an_owner_on_a_record_on_the_removed_list_is_still_an_owner(client, world):
    on_a_record(world, OWNER)
    world.horses.update_one({"id": "su-h1"}, {"$set": {"removed_custodian_user_ids": [OWNER]}})
    assert client.get("/api/horses/su-h1/relationships", headers=h(OWNER)).status_code == 200


def test_an_adult_on_a_record_writes_sharing_no_more_than_they_read_it(client, world):
    on_a_record(world, OWNER)
    assert client.put("/api/horses/su-h1/member-sharing", headers=h(OWNER), json={"health": True}).status_code in (403, 404)


def test_a_removed_lessee_keeps_their_own_signed_lease(client, world):
    world.horse_access_grants.insert_one({"id": "lease-2", "barn_id": BARN, "horse_id": "su-h1", "grant_type": "lessee", "grantee_user_id": MUM,
                                          "status": "active", "scope": ["read"], "granted_by_user_id": OWNER})
    world.horses.update_one({"id": "su-h1"}, {"$set": {"removed_custodian_user_ids": [MUM]}})
    assert client.get("/api/horses/su-h1/leasee-grants/lease-2/signed-copy", headers=h(MUM)).status_code != 403


def editor_cancel(client, by, rid, request_id):
    adapter = "care_editor_access_ledger"
    source = client.get(f"/api/editor-sources/{adapter}", params={"subject_id": "su-h1"}, headers=h(by))
    assert source.status_code == 200, source.text
    return client.post(f"/api/editor-commands/{adapter}/cancel_removal", headers=h(by), json={
        "request_id": request_id, "base_version": source.json()["source_version"],
        "context": {"subject_id": "su-h1", "record_id": None, "source_version": "everyday-editor:v1"},
        "data": {"removal_id": rid, "reason": "No longer needed"}})


def test_a_cancel_through_the_editor_tells_the_other_owners_and_a_lost_notice_stays_recoverable(client, world):
    rid = asked(client)
    r = editor_cancel(client, OWNER, rid, "editor-cancel-1")
    assert r.status_code == 200, r.text
    told = {n["user_id"] for n in world.notifications.find({"event_type": "custodian_removal.cancelled"})}
    assert told and told <= {TEEN, MUM}, told                         # the minor co-owner's side, and nobody else


@pytest.mark.parametrize("others,final", [(["su-second"], False), ([], True)])
def test_a_cancel_holds_its_final_proof_back_while_an_owner_is_to_be_told(monkeypatch, others, final):
    # Proof on the row before the notice would let a retry report completed with nobody told (founder C98).
    import asyncio

    from core import horse_ledger_grants as hlg
    seen = {}

    async def claim(_db, _row, _updates, **kwargs):
        seen.update(kwargs)

    async def noted(**_kwargs):
        return None

    class Rows:
        async def find_one(self, *_a):
            return {"id": "rm"}
    monkeypatch.setattr(hlg, "_claim_removal", claim)
    monkeypatch.setattr(hlg.audit, "record", noted)
    async def told(_db, _horse, _uid):
        return others
    monkeypatch.setattr(hlg, "other_owner_ids", told)
    asyncio.run(hlg.cancel_removal({hlg.REMOVAL_COLLECTION: Rows()}, row={"id": "rm"}, actor={"id": OWNER}, reason=None, horse={"id": "su-h1"}))
    assert (seen["final_result"] is not None) is final


def test_an_owner_record_is_told_through_its_own_people_and_not_a_payer(client, world):
    world.owners.insert_one({"id": "rec-own", "barn_id": BARN, "user_ids": [OWNER, NEW_COACH], "account_user_id": OTHER_PARENT})
    world.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": "rec-own"}, "$unset": {"secondary_owner_ids": ""}})
    rid = asked(client)
    assert client.post(f"{REMOVALS}/{rid}/cancel", headers=h(OWNER), json={}).status_code == 200
    told = {n["user_id"] for n in world.notifications.find({"event_type": "custodian_removal.cancelled"})}
    assert told == {NEW_COACH}, told


def test_the_list_of_owners_holds_a_records_people_and_never_its_payer():
    import asyncio

    from core import horse_ledger_grants as hlg

    class Owners:
        def find(self, *_a):
            return self

        async def to_list(self, _n):
            return [{"id": "rec-own", "user_ids": ["person-a", "person-b"], "account_user_id": "payer"}]

    class Db:
        owners = Owners()
    people = asyncio.run(hlg.other_owner_ids(Db(), {"id": "h", "owner_id": "rec-own", "secondary_owner_ids": ["direct"]}, "person-a"))
    assert sorted(people) == ["direct", "person-b"]


def test_staff_who_opened_a_transfer_naming_themselves_may_take_it_back(client, world, monkeypatch):
    monkeypatch.setitem(ROLES, "su-mgr", ("barn_manager", BARN))
    world.users.insert_one({"id": "su-mgr", "email": "mgr@example.test", "full_name": "Mgr", "role": "barn_manager", "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
    r = client.post(REMOVALS, headers=h("su-mgr"), json={"target_user_id": COACH, "reason": "Moving to another program", "successor_user_id": "su-mgr"})
    assert r.status_code == 200, r.text
    rid = r.json()["removal"]["id"]
    assert client.post(f"{REMOVALS}/{rid}/cancel", headers=h("su-mgr"), json={}).status_code == 200


def test_a_guardian_who_opened_it_naming_themselves_may_take_it_back_too(client, world):
    world.guardian_links.update_one({"id": "su-gl"}, {"$set": {"guardian_user_id": NEW_COACH}})
    r = client.post(REMOVALS, headers=h(NEW_COACH), json={"target_user_id": COACH, "reason": "Moving to another program", "successor_user_id": NEW_COACH})
    assert r.status_code == 200, r.text
    rid = r.json()["removal"]["id"]
    assert editor_cancel(client, NEW_COACH, rid, "opener-cancel-1").status_code == 200


def test_staff_who_opened_it_take_it_back_through_the_screen(client, world, monkeypatch):
    monkeypatch.setitem(ROLES, "su-mgr", ("barn_manager", BARN))
    world.users.insert_one({"id": "su-mgr", "email": "mgr@example.test", "full_name": "Mgr", "role": "barn_manager", "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
    r = client.post(REMOVALS, headers=h("su-mgr"), json={"target_user_id": COACH, "reason": "Moving to another program", "successor_user_id": "su-mgr"})
    assert r.status_code == 200, r.text
    assert editor_cancel(client, "su-mgr", r.json()["removal"]["id"], "staff-cancel-1").status_code == 200


def test_an_owner_on_a_record_isnt_offered_for_removal_and_the_screen_refuses_before_the_receipt(client, world):
    world.owners.insert_one({"id": "rec-own", "barn_id": BARN, "user_id": COACH})
    world.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": ["rec-own"]}})
    listed = client.get("/api/horses/su-h1/ledger-access", headers=h(OWNER)).json()
    assert COACH not in [t["id"] for t in listed["custodian_candidates"]["targets"]]
    adapter = "care_editor_access_ledger"
    source = client.get(f"/api/editor-sources/{adapter}", params={"subject_id": "su-h1"}, headers=h(OWNER))
    r = client.post(f"/api/editor-commands/{adapter}/request_removal", headers=h(OWNER), json={
        "request_id": "owner-target-1", "base_version": source.json()["source_version"],
        "context": {"subject_id": "su-h1", "record_id": None, "source_version": "everyday-editor:v1"},
        "data": {"target_user_id": COACH, "reason": "Moving to another program"}})
    assert r.status_code == 409 and "owns this horse" in r.text
    assert client.get(f"/api/editor-commands/{adapter}/request_removal/owner-target-1", headers=h(OWNER)).status_code == 404


def test_an_approval_doesnt_put_someone_who_came_to_own_the_horse_on_a_record_on_the_list(client, world):
    rid = asked(client)
    world.owners.insert_one({"id": "rec-own", "barn_id": BARN, "user_id": COACH})
    world.horses.update_one({"id": "su-h1"}, {"$addToSet": {"secondary_owner_ids": "rec-own"}})
    r = approve(client, rid, OWNER)
    assert r.status_code == 409, r.text                       # stale: they hold no custody to remove now
    assert COACH not in (world.horses.find_one({"id": "su-h1"}).get("removed_custodian_user_ids") or [])
    assert world.horses.find_one({"id": "su-h1"})["trainer_id"] == COACH


def test_a_part_done_approval_keeps_someone_who_came_to_own_the_horse_off_the_list(client, world):
    rid = asked(client)
    world.owners.insert_one({"id": "rec-own", "barn_id": BARN, "user_id": COACH})
    world.horses.update_one({"id": "su-h1"}, {"$addToSet": {"secondary_owner_ids": "rec-own"}})
    world.custodian_removal_requests.update_one({"id": rid}, {"$set": {"status": "approving", "successor_user_id": NEW_COACH, "account_standing": {},
                                                                        "approved_by_user_id": OWNER}})
    approve(client, rid, OWNER)
    assert COACH not in (world.horses.find_one({"id": "su-h1"}).get("removed_custodian_user_ids") or [])


def test_an_owner_on_a_record_sees_the_handover_they_are_told_about(client, world, enabled):  # noqa: F811
    world.owners.insert_one({"id": "rec-own", "barn_id": BARN, "user_id": OTHER_PARENT})
    world.horses.update_one({"id": "su-h1"}, {"$addToSet": {"secondary_owner_ids": "rec-own"}})
    handover(client)
    assert requests_for(client, OTHER_PARENT), "told, and it's in their list"


def test_a_minor_on_a_record_reads_the_handover_they_are_told_about_and_is_sent_to_a_guardian(client, world, enabled):  # noqa: F811
    world.owners.insert_one({"id": "rec-teen", "barn_id": BARN, "user_id": TEEN})
    world.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": ["rec-teen"]}})
    handover(client)
    rows = requests_for(client, TEEN)
    assert rows
    r = decide(client, TEEN, rows[0]["id"])
    assert r.status_code == 403 and "guardian" in r.json()["detail"]


def test_a_request_outlasts_its_owner_moving_onto_a_record(client, world, enabled):  # noqa: F811
    handover(client)
    world.owners.insert_one({"id": "rec-own", "barn_id": BARN, "user_id": OWNER})
    world.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": "rec-own"}})
    assert requests_for(client, OWNER)


def test_a_malformed_target_isnt_read_as_a_query(client, world):
    adapter = "care_editor_access_ledger"
    world.owners.insert_one({"id": "rec-own", "barn_id": BARN, "user_id": NEW_COACH})
    world.horses.update_one({"id": "su-h1"}, {"$addToSet": {"secondary_owner_ids": "rec-own"}})
    source = client.get(f"/api/editor-sources/{adapter}", params={"subject_id": "su-h1"}, headers=h(OWNER))
    r = client.post(f"/api/editor-commands/{adapter}/request_removal", headers=h(OWNER), json={
        "request_id": "malformed-1", "base_version": source.json()["source_version"],
        "context": {"subject_id": "su-h1", "record_id": None, "source_version": "everyday-editor:v1"},
        "data": {"target_user_id": {"$exists": True}, "reason": "Moving to another program"}})
    assert r.status_code == 422, r.text


def test_an_owner_on_a_record_cant_be_named_for_removal(client, world):
    world.owners.insert_one({"id": "rec-own", "barn_id": BARN, "user_id": COACH})
    world.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": ["rec-own"]}})
    r = client.post(REMOVALS, headers=h(OWNER), json={"target_user_id": COACH, "reason": "Moving to another program"})
    assert r.status_code == 409 and "owns this horse" in r.text


def test_a_cancels_saved_notices_can_be_repaired(client, world):
    # The repair route exists for this action: an unknown attempt is its own 404, not an unrouted path.
    r = client.get("/api/editor-commands/care_editor_access_ledger/cancel_removal/no-such-attempt/local-notices", headers=h(OWNER))
    assert r.status_code == 404 and "Saved access action unavailable" in r.text


def test_a_recused_guardians_cancel_leaves_no_pending_receipt(client, world):
    world.guardian_links.update_one({"id": "su-gl"}, {"$set": {"guardian_user_id": COACH}})
    rid = asked(client)
    r = editor_cancel(client, COACH, rid, "recused-cancel-1")
    assert r.status_code == 403 and "another owner decides" in r.text
    adapter = "care_editor_access_ledger"
    assert client.get(f"/api/editor-commands/{adapter}/cancel_removal/recused-cancel-1", headers=h(COACH)).status_code == 404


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


def test_a_link_made_through_the_product_gives_the_guardian_the_owners_say_however_it_was_asked_for(client, world):
    # Founder, 6 Sep 2026: a guardian keeps access to all parts of a minor's account. A narrower link is a fixture, never a family.
    assert client.get("/api/horses/su-h1/ledger-access", headers=h(OTHER_PARENT)).status_code == 403
    r = client.post("/api/student-profiles/su-sp/guardian-links", headers=h(STAFF),
                    json={"guardian_user_id": OTHER_PARENT, "authority_scopes": ["COMMUNICATION"]})
    assert r.status_code == 200, r.text
    seen = client.get("/api/horses/su-h1/ledger-access", headers=h(OTHER_PARENT))
    assert seen.status_code == 200 and seen.json()["owner_controls"] is True, seen.text
