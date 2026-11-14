"""Local ASGI source binding with in-memory collections; no runtime/provider calls."""
from copy import deepcopy
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError
from test_provider_kyc_eligibility import _DB
from routes.operations import build_router

MANAGER = {"id": "manager", "full_name": "Barn Manager", "role": "barn_manager", "barn_id": "barn-1"}

@pytest.fixture(autouse=True)
def no_audit_transport(monkeypatch):
    async def noop(**kwargs): pass
    monkeypatch.setattr("core.audit.record", noop)


def world(actor=None):
    db = _DB(); actor = dict(actor or MANAGER)
    # Founder C47: the manager who messages a minor's people here runs a training program in barn-1.
    db.training_program_runners.rows = [{"_id": "tpr:barn-1:manager", "barn_id": "barn-1", "user_id": "manager", "on": True}]
    db.users.rows = [dict(MANAGER),
        {"id": "owner", "full_name": "Alex Owner", "role": "horse_owner", "barn_id": "barn-1", "email": "private@example.invalid"},
        {"id": "trainer", "full_name": "Tess Trainer", "role": "trainer", "barn_id": "barn-1"},
        {"id": "groom", "full_name": "Care Groom", "role": "groom", "barn_id": "barn-1"},
        {"id": "unassigned", "full_name": "Other Groom", "role": "groom", "barn_id": "barn-1"},
        {"id": "unrelated", "full_name": "Unrelated Owner", "role": "horse_owner", "barn_id": "barn-1"},
        {"id": "foreign", "full_name": "Foreign Person", "role": "horse_owner", "barn_id": "barn-2"}]
    db.horses.rows = [
        {"id": "horse", "name": "Juniper", "barn_id": "barn-1", "owner_id": "owner", "trainer_id": "trainer"},
        {"id": "second", "name": "Birch", "barn_id": "barn-1", "owner_id": "unrelated", "trainer_id": "other-trainer"},
        {"id": "foreign-horse", "name": "Foreign horse", "barn_id": "barn-2", "owner_id": "foreign"},
        {"id": "removed", "name": "Removed horse", "barn_id": "barn-1", "owner_id": "owner", "removed_custodian_user_ids": ["manager"]}]
    db.tasks.rows = [
        {"id": "open", "barn_id": "barn-1", "linked_horse_ids": ["horse"], "assignee_user_id": "groom", "status": "scheduled"},
        {"id": "old", "barn_id": "barn-1", "linked_horse_ids": ["horse"], "assignee_user_id": "unassigned", "status": "completed"}]
    async def current(): return dict(actor)
    async def read(collection, query, sort_field=None):
        return await db[collection].find(query).to_list(500)
    count = iter(range(100))
    app = FastAPI(); app.include_router(build_router(db=db, get_current_user=current, list_collection=read, clean=lambda doc: doc, new_id=lambda: f"message-{next(count)}"), prefix="/api")
    coll = db.message_send_commands
    original_insert = coll.insert_one
    async def atomic_insert(doc):
        if any(row.get("_id") == doc.get("_id") for row in coll.rows): raise DuplicateKeyError("test unique command index")
        return await original_insert(doc)
    coll.insert_one = atomic_insert
    return db, TestClient(app)


def preview(client):
    result = client.get("/api/messages/recipients", params={"horse_id": "horse"})
    assert result.status_code == 200, result.text
    return result.json()


def send_body(scope, selected=None, **extra):
    return {"request_id": "care-message-1", "horse_id": "horse", "selected_recipient_ids": selected or ["owner"],
            "recipient_context_version": scope["context_version"], "subject": "Care check", "body": "Synthetic care message", **extra}


def test_current_care_contacts_are_not_a_barn_or_cross_barn_directory():
    db, client = world(); result = preview(client)
    assert {item["user_id"] for item in result["contacts"]} == {"owner", "trainer", "groom"}
    assert result["horse"]["name"] == "Juniper"
    assert client.get("/api/messages/recipients", params={"horse_id": "horse"}).headers["cache-control"] == "no-store, private"
    assert "private@example.invalid" not in str(result)
    assert db.messages.rows == [] and db.written == set()


@pytest.mark.parametrize("horse_id", ["foreign-horse", "removed", "missing"])
def test_hidden_horse_contexts_are_indistinguishable(horse_id):
    _db, client = world(); result = client.get("/api/messages/recipients", params={"horse_id": horse_id})
    assert result.status_code == 404
    assert result.json()["detail"] == "This communication context is unavailable."


@pytest.mark.parametrize("actor,expected", [
    ({"id": "trainer", "role": "trainer", "barn_id": "barn-1"}, {"horse"}),
    ({"id": "groom", "role": "groom", "barn_id": "barn-1"}, {"horse"}),
    ({"id": "unassigned", "role": "groom", "barn_id": "barn-1"}, set()),
])
def test_staff_contexts_use_current_trainer_or_open_care_assignments(actor, expected):
    _db, client = world(actor)
    result = client.get("/api/messages/recipient-contexts")
    assert result.status_code == 200
    assert {row["id"] for row in result.json()["horses"]} == expected


@pytest.mark.parametrize("role", ["horse_owner", "rider", "parent", "service_provider", "veterinarian"])
def test_new_operational_picker_does_not_expand_other_role_or_provider_authority(role):
    _db, client = world({"id": "other", "role": role, "barn_id": "barn-1"})
    assert client.get("/api/messages/recipient-contexts").status_code == 403
    assert client.get("/api/messages/recipients", params={"horse_id": "horse"}).status_code == 403


def test_active_second_barn_membership_supplies_context_role_and_inactive_membership_does_not():
    db, client = world()
    db.users.rows += [{"id": "second-manager", "full_name": "Second Manager", "role": "horse_owner", "barn_id": "barn-2"}]
    db.account_memberships.rows = [{"user_id": "second-manager", "membership_status": "active", "account_type": "facility", "barn_id": "barn-1", "role": "barn_manager"}]
    assert next(item for item in preview(client)["contacts"] if item["user_id"] == "second-manager")["role"] == "barn_manager"
    db.account_memberships.rows[0]["membership_status"] = "revoked"
    assert "second-manager" not in {item["user_id"] for item in preview(client)["contacts"]}


def test_changed_relationship_or_forged_selection_cannot_send_and_retains_no_message():
    db, client = world(); scope = preview(client)
    assert client.post("/api/messages", json=send_body(scope, ["unrelated"])).status_code == 409
    db.horses.rows[0]["owner_id"] = "unrelated"
    assert client.post("/api/messages", json=send_body(scope, request_id="care-message-2")).status_code == 409
    assert db.messages.rows == []


def test_explicit_selected_send_uses_current_eligible_ids_and_existing_receipt_without_duplicate():
    db, client = world(); scope = preview(client); body = send_body(scope)
    first = client.post("/api/messages", json=body)
    assert first.status_code == 200, first.text
    assert first.json()["to_user_id"] == "owner" and first.json()["from_user_id"] == "manager"
    assert first.json()["horse_id"] == "horse"
    replay = client.post("/api/messages", json=body)
    assert replay.status_code == 200, replay.text
    assert len(db.messages.rows) == 1
    assert db.messages.rows[0]["participant_user_ids"] == ["manager", "owner"]
    assert "selected_recipient_ids" not in first.json()


def make_minor(db, status="minor_13_to_17"):
    owner = next(row for row in db.users.rows if row["id"] == "owner")
    owner.update({"role": "rider", "minor_status": status, "student_profile_id": "student"})
    db.student_profiles.rows = [{"id": "student", "barn_id": "barn-1", "user_id": "owner", "minor_status": status}]
    db.users.rows += [{"id": "guardian", "full_name": "Active Guardian", "role": "parent", "barn_id": "barn-1"}]
    db.guardian_links.rows = [{"id": "link", "barn_id": "barn-1", "student_profile_id": "student", "guardian_user_id": "guardian", "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1}]


@pytest.mark.parametrize("status,expected", [("minor_13_to_17", {"manager", "owner", "guardian"}), ("under_13", {"manager", "guardian"})])
def test_required_guardians_are_visible_and_actual_send_keeps_the_existing_age_routing(status, expected):
    db, client = world(); make_minor(db, status)
    scope = preview(client); owner = next(row for row in scope["contacts"] if row["user_id"] == "owner")
    assert owner["required_guardians"][0]["name"] == "Active Guardian"
    assert "recipient_ids" not in owner and "student_profile_ids" not in owner
    response = client.post("/api/messages", json=send_body(scope))
    assert response.status_code == 200, response.text
    assert set(db.messages.rows[0]["participant_user_ids"]) == expected
    assert db.messages.rows[0]["guardian_user_ids"] == ["guardian"]


def test_guardian_withdrawal_and_stop_contact_remove_candidate_without_disclosing_reason():
    db, client = world(); make_minor(db)
    scope = preview(client)
    db.minor_contact_restrictions.rows = [{"id": "stop", "student_profile_id": "student", "guardian_user_id": "guardian", "scope": "adult", "adult_user_id": "manager", "status": "active", "barn_id": "barn-1", "reason": "PRIVATE REASON"}]
    current = preview(client)
    assert "owner" not in {item["user_id"] for item in current["contacts"]}
    assert "PRIVATE REASON" not in str(current)
    assert client.post("/api/messages", json=send_body(scope)).status_code == 409
    db.minor_contact_restrictions.rows.clear(); db.guardian_links.rows[0]["status"] = "revoked"
    assert "owner" not in {item["user_id"] for item in preview(client)["contacts"]}
    assert db.messages.rows == []


def test_unknown_age_keeps_the_existing_stronger_safeguarding_hold():
    db, client = world(); make_minor(db, "unknown")
    assert "owner" not in {item["user_id"] for item in preview(client)["contacts"]}
    assert db.messages.rows == []


def test_selected_contacts_without_horse_cannot_fall_back_to_a_barnwide_message():
    db, client = world()
    response = client.post("/api/messages", json={"subject": "Hi", "body": "Held", "selected_recipient_ids": ["owner"]})
    assert response.status_code == 422
    assert db.messages.rows == []


def test_horse_search_uses_literal_authorized_names_and_selected_context_is_not_lost_past_page_bound():
    import re
    db, client = world()
    original_find = db.horses.find
    def search_find(query=None, projection=None):
        query = dict(query or {}); name = query.pop("name", None)
        result = original_find(query, projection)
        if name: result.rows = [row for row in result.rows if re.search(name["$regex"], row.get("name", ""), re.I)]
        return result
    db.horses.find = search_find
    assert {row["id"] for row in client.get("/api/messages/recipient-contexts", params={"q": "juni"}).json()["horses"]} == {"horse"}
    assert client.get("/api/messages/recipient-contexts", params={"q": "Juniper.*"}).json()["horses"] == []
    db.horses.rows = [{"id": f"earlier-{n}", "name": f"Other {n}", "barn_id": "barn-1"} for n in range(205)] + db.horses.rows
    assert client.get("/api/messages/recipient-contexts").json()["truncated"] is True
    assert preview(client)["horse"]["id"] == "horse"


def test_disabled_people_and_archived_current_work_do_not_create_contacts():
    db, client = world()
    next(row for row in db.users.rows if row["id"] == "owner")["disabled"] = True
    db.tasks.rows[0]["archived_at"] = "2026-10-19T00:00:00Z"
    assert {row["user_id"] for row in preview(client)["contacts"]} == {"trainer"}
    db.horses.rows[0]["archived_at"] = "2026-10-19T00:00:00Z"
    assert client.get("/api/messages/recipients", params={"horse_id": "horse"}).status_code == 404


def test_barn_owner_uses_existing_operational_role_and_raw_forged_targets_are_overridden():
    db, client = world({"id": "manager", "role": "barn_owner", "barn_id": "barn-1"})
    scope = preview(client)
    response = client.post("/api/messages", json=send_body(scope, to_user_id="foreign", participant_user_ids=["foreign"], from_user_id="foreign"))
    assert response.status_code == 200, response.text
    assert response.json()["from_user_id"] == "manager" and response.json()["to_user_id"] == "owner"
    assert "foreign" not in db.messages.rows[0]["participant_user_ids"]


def test_legacy_general_send_receipt_fingerprint_does_not_gain_new_mode_defaults():
    from core.communication_commands import fingerprint
    db, client = world()
    response = client.post("/api/messages", json={"request_id": "legacy-message-1", "subject": "General", "body": "Existing behavior"})
    assert response.status_code == 200, response.text
    old_shape = {"to_role": None, "to_user_id": None, "subject": "General", "body": "Existing behavior", "visibility": "staff_only", "student_profile_id": None, "student_profile_ids": None, "participant_user_ids": None, "guardian_user_ids": None, "attachment_ids": None}
    assert db.message_send_commands.rows[0]["fingerprint"] == fingerprint(old_shape)


def test_multi_contact_and_guardian_threads_are_not_unaddressed_barn_notices():
    from core.barn_scope import message_visibility_clause, message_visible_to
    from test_provider_kyc_eligibility import _matches
    db, client = world(); make_minor(db)
    response = client.post("/api/messages", json=send_body(preview(client), ["owner", "trainer"]))
    assert response.status_code == 200, response.text
    message = db.messages.rows[0]
    assert message["to_user_id"] and message["to_role"] is None
    for uid, role in [("owner", "rider"), ("guardian", "parent"), ("trainer", "trainer")]:
        reader = {"id": uid, "role": role}
        assert message_visible_to(reader, message)
        assert _matches(message, message_visibility_clause(reader))
    for uid, role in [("groom", "groom"), ("unassigned", "trainer"), ("unrelated", "horse_owner")]:
        reader = {"id": uid, "role": role}
        assert not message_visible_to(reader, message)
        assert not _matches(message, message_visibility_clause(reader))


def test_guardian_only_self_delivery_is_held_instead_of_creating_a_barn_notice():
    db, client = world(); make_minor(db, "under_13")
    db.guardian_links.rows[0]["guardian_user_id"] = "manager"
    response = client.post("/api/messages", json=send_body(preview(client)))
    assert response.status_code == 409, response.text
    assert not db.messages.rows


@pytest.mark.parametrize("revocation", ["horse_custodian_removed", "facility_membership_revoked", "only_other_facility_membership", "trainer_role_changed"])
def test_explicit_recipient_revocation_dominates_stale_horse_and_home_profile(revocation):
    db, client = world(); old = preview(client)
    assert "trainer" in {contact["user_id"] for contact in old["contacts"]}
    if revocation == "horse_custodian_removed":
        db.horses.rows[0]["removed_custodian_user_ids"] = ["trainer"]
    else:
        db.account_memberships.rows = [{"user_id": "trainer", "membership_status": "active" if revocation != "facility_membership_revoked" else "revoked", "account_type": "facility", "barn_id": "barn-2" if revocation == "only_other_facility_membership" else "barn-1", "role": "horse_owner" if revocation == "trainer_role_changed" else "trainer"}]
    fresh = preview(client)
    assert "trainer" not in {contact["user_id"] for contact in fresh["contacts"]}
    assert fresh["context_version"] != old["context_version"]
    assert client.post("/api/messages", json=send_body(old, ["trainer"])).status_code == 409
    assert client.post("/api/messages", json=send_body(fresh, ["trainer"], request_id="forged-after-revocation")).status_code == 409
    assert db.messages.rows == []


def test_active_canonical_membership_retains_current_role_without_home_profile_grant():
    db, client = world()
    trainer = next(row for row in db.users.rows if row["id"] == "trainer")
    trainer.update({"barn_id": "barn-2", "role": "horse_owner"})
    db.account_memberships.rows = [{"user_id": "trainer", "membership_status": "active", "account_type": "facility", "barn_id": "barn-1", "role": "trainer"}]
    scope = preview(client)
    assert next(contact for contact in scope["contacts"] if contact["user_id"] == "trainer")["role"] == "trainer"
    assert client.post("/api/messages", json=send_body(scope, ["trainer"])).status_code == 200


@pytest.mark.parametrize("empty", [None, "", "   "], ids=["null", "empty", "spaces"])
def test_a_membership_with_no_role_is_no_contact_and_never_carries_the_home_role(empty):
    """The route offers no contact for a person whose only row in this barn has no role. (This held before the
    rule in members() too: the route leaves such a person out before members() decides; the function test below is
    what pins the rule.)"""
    db, client = world()
    trainer = next(row for row in db.users.rows if row["id"] == "trainer")
    trainer.update({"barn_id": "barn-2", "role": "barn_manager"})
    db.account_memberships.rows = [{"user_id": "trainer", "membership_status": "active", "account_type": "facility",
                                    "barn_id": "barn-1", "role": empty}]
    # Named on the horse's open care, so the row is read at all (unnamed people are found only through a care role).
    db.tasks.rows.append({"id": "trainer-task", "barn_id": "barn-1", "linked_horse_ids": ["horse"],
                               "assignee_user_id": "trainer", "status": "scheduled"})
    contacts = {contact["user_id"]: contact for contact in preview(client)["contacts"]}
    assert "trainer" not in contacts, contacts.get("trainer")


@pytest.mark.parametrize("empty", [None, "", "   "], ids=["null", "empty", "spaces"])
def test_members_never_gives_a_role_less_membership_the_home_role(empty):
    """Lead, 13 Nov 2026 (#1465's rule): members() decides who a named person is in this barn. A membership with no
    role used to come back with the person's HOME role (``membership.get("role") or row.get("role")``); now the person
    is not a member here at all."""
    import asyncio
    from core import message_recipients as recipients
    db, _client = world()
    trainer = next(row for row in db.users.rows if row["id"] == "trainer")
    trainer.update({"barn_id": "barn-2", "role": "barn_manager"})
    db.account_memberships.rows = [{"user_id": "trainer", "membership_status": "active", "account_type": "facility",
                                    "barn_id": "barn-1", "role": empty}]
    found = asyncio.run(recipients.members(db, "barn-1", named_ids=["trainer"], care_roles=[]))
    assert "trainer" not in found, found.get("trainer")
    db.account_memberships.rows[0]["role"] = " trainer "
    found = asyncio.run(recipients.members(db, "barn-1", named_ids=["trainer"], care_roles=[]))
    assert found["trainer"]["role"] == "trainer"                      # the role held here, never barn_manager


def test_private_workspace_mirror_and_pending_membership_never_grant_facility_contact():
    db, client = world()
    next(row for row in db.users.rows if row["id"] == "owner")["workspace"] = "private"
    db.account_memberships.rows = [{"user_id": "trainer", "membership_status": "active", "role_status": "pending_review", "account_type": "facility", "barn_id": "barn-1", "role": "trainer"}]
    assert {contact["user_id"] for contact in preview(client)["contacts"]} == {"groom"}


@pytest.mark.parametrize("membership", [
    {"membership_status": "revoked", "role": "barn_manager", "barn_id": "barn-1"},
    {"membership_status": "active", "role": "horse_owner", "barn_id": "barn-1"},
    {"membership_status": "active", "role": "barn_manager", "barn_id": "barn-2"},
])
def test_stale_sender_home_role_cannot_override_explicit_membership_authority(membership):
    db, client = world(); old = preview(client)
    db.account_memberships.rows = [{"user_id": "manager", "account_type": "facility", **membership}]
    assert client.get("/api/messages/recipient-contexts").status_code == 403
    assert client.get("/api/messages/recipients", params={"horse_id": "horse"}).status_code == 403
    assert client.post("/api/messages", json=send_body(old)).status_code == 403
    assert not db.messages.rows


@pytest.mark.parametrize("status", ["minor_13_to_17", "under_13"])
def test_a_sender_who_may_not_message_minors_reaches_a_minor_owner_through_the_guardian(status):
    """Founder C47: a manager who runs no training program is offered the minor owner's guardian instead; the
    contact sends to the guardian, and the minor is never named (so the C47 refusal never fires)."""
    db, client = world(); make_minor(db, status)
    db.training_program_runners.rows = []                 # this manager runs no training program
    scope = preview(client)
    owner = next(row for row in scope["contacts"] if row["user_id"] == "owner")
    assert owner["through_guardian"] is True and [g["name"] for g in owner["required_guardians"]] == ["Active Guardian"]
    response = client.post("/api/messages", json=send_body(scope))
    assert response.status_code == 200, response.text
    row = db.messages.rows[0]
    assert set(row["participant_user_ids"]) == {"manager", "guardian"} and row["to_user_id"] == "guardian"
    assert row["guardian_user_ids"] == ["guardian"]


def test_an_eligible_sender_still_messages_the_minor_owner_directly():
    db, client = world(); make_minor(db)
    owner = next(row for row in preview(client)["contacts"] if row["user_id"] == "owner")
    assert owner["through_guardian"] is False


@pytest.fixture(autouse=True)
def _c47_in_effect(monkeypatch):
    """Founder C47 is behind COMMS_FEATURES, off by default; these tests describe it in effect."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")


def test_with_c47_off_a_contact_keeps_mains_shape_and_c47_on_adds_through_guardian(monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    _db, client = world()
    assert all("through_guardian" not in item for item in preview(client)["contacts"])
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    assert all(item["through_guardian"] is False for item in preview(client)["contacts"])
