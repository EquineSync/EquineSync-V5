"""Management's rider/student links, their staff-only provenance and the affected guardians' notices (#1751)."""
import pytest

from core import in_app_notices
from core.auth import create_token
from test_lesson_booking_requests import BARN, db, ok
from test_student_profile_tie_writes import FAR, tie_db

PATH = "/api/rider-profile-links"
ROLE = {"admin_t": "admin", "manager_br": "barn_manager", "owner_t": "barn_owner", "trainer_br": "trainer",
        "guardian_br": "parent", "groom_t": "groom", "rider_br": "rider"}
RIDER = "Riley Rider"
BARN_NAME = "Orchard School"
KIND = "rider.student_profile_link"


def headers(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLE[uid], BARN)}


def link(client, child, *, uid="manager_br", version=0, key="synthetic-link-1", rider="riley"):
    return client.put(f"{PATH}/{rider}", headers=headers(uid), json={
        "student_profile_id": child, "expected_version": version, "request_id": key})


def add_guardian(store, uid, child, **extra):
    store.users.update_one({"id": uid}, {"$setOnInsert": {"id": uid, "email": uid + "@example.test", "role": "parent",
        "barn_id": BARN, "account_status": "active", "minor_status": "adult"}}, upsert=True)
    store.guardian_links.insert_one({"id": uid + "-" + child, "barn_id": BARN, "guardian_user_id": uid,
        "student_profile_id": child, "status": "active", "authority_scopes": ["COMMUNICATION"], **extra})


@pytest.fixture
def setup_links(tie_db):
    store = tie_db
    store.barns.update_one({"id": BARN}, {"$set": {"name": BARN_NAME}})
    store.riders.insert_one({"barn_id": BARN, "id": "riley", "full_name": RIDER, "created_by": "trainer_br",
        "created_at": "2026-01-01T00:00:00Z", "goals": "Private goals", "emergency_contact": "Private number"})
    for child, name in (("child-a", "Avery Student"), ("child-b", "Blair Student")):
        store.student_profiles.insert_one({"id": child, "display_name": name, "barn_id": BARN,
            "minor_status": "minor_13_to_17", "notes": "Private notes", "birthdate": "2011-04-03"})
    add_guardian(store, "guardian-a", "child-a")
    add_guardian(store, "guardian-b", "child-b")
    add_guardian(store, "guardian-both", "child-a")
    add_guardian(store, "guardian-both", "child-b")
    return store


def notices(store):
    return {r["user_id"]: r["summary"] for r in store.notifications.find({"event_type": KIND})}


def row(client, uid="manager_br", rider="riley"):
    rows = ok(client.get(PATH, headers=headers(uid)))["items"]
    return next(r for r in rows if r["id"] == rider)


@pytest.mark.parametrize("uid", ["admin_t", "owner_t", "manager_br"])
def test_management_sets_the_tie_and_only_current_guardians_get_fixed_words(client, setup_links, uid):
    store = setup_links
    add_guardian(store, "lapsed", "child-a", expires_at="2001-01-01T00:00:00Z")
    add_guardian(store, "disputed", "child-a", disputed=True)
    add_guardian(store, "withheld", "child-a")
    store.safeguarding_reports.insert_one({"student_profile_id": "child-a", "about_user_id": "withheld",
        "guardian_notice_exception": True, "status": "open"})
    add_guardian(store, "disabled", "child-a")
    store.users.update_one({"id": "disabled"}, {"$set": {"disabled": True}})
    add_guardian(store, "missing-account", "child-a")
    store.users.delete_one({"id": "missing-account"})
    result = ok(link(client, "child-a", uid=uid))
    assert result["version"] == 1
    assert store.riders.find_one({"id": "riley"})["student_profile_id"] == "child-a"
    assert notices(store) == {user: f"{BARN_NAME} linked the rider record {RIDER} to your child’s profile."
                              for user in ("guardian-a", "guardian-both")}
    view = row(client, "trainer_br")
    assert view["profile"] == {"id": "child-a", "name": "Avery Student"}
    assert view["last_change"]["by"] == "Name " + uid
    assert view["last_change"]["at"] and view["last_change"]["action"] == "set"


def test_change_notice_respects_each_relationship_and_cross_profile_withholding(client, setup_links):
    store = setup_links
    ok(link(client, "child-a"))
    store.notifications.delete_many({})
    for child in ("child-a", "child-b"):
        add_guardian(store, "blocked-on-one", child)
    store.safeguarding_reports.insert_one({"student_profile_id": "child-a", "guardian_notice_exception": True,
        "about_user_id": "blocked-on-one", "status": "closed", "outcome": "substantiated", "guardian_restored_at": None})
    change = ok(link(client, "child-b", key="synthetic-link-2", version=1))
    assert change["version"] == 2
    assert notices(store) == {
        "guardian-a": f"{BARN_NAME} removed the link between the rider record {RIDER} and your child’s profile.",
        "guardian-b": f"{BARN_NAME} linked the rider record {RIDER} to your child’s profile.",
        "guardian-both": f"{BARN_NAME} changed the student profile link for the rider record {RIDER}."}
    ok(link(client, "child-b", key="synthetic-link-2", version=1))
    assert store.notifications.count_documents({"event_type": KIND}) == 3
    assert row(client)["last_change"]["action"] == "change"


def test_remove_and_retry_keep_one_notice_per_guardian_and_original_provenance(client, setup_links):
    store = setup_links
    ok(link(client, "child-b"))
    store.notifications.delete_many({})
    ok(link(client, None, key="synthetic-remove", version=1))
    ok(link(client, None, key="synthetic-remove", version=1))
    assert row(client)["profile"] is None
    assert row(client)["last_change"]["action"] == "remove"
    assert set(notices(store)) == {"guardian-b", "guardian-both"}
    assert store.notifications.count_documents({"event_type": KIND}) == 2
    ok(link(client, "child-b"))  # old successful request cannot reapply the link
    assert store.riders.find_one({"id": "riley"}).get("student_profile_id") is None


def test_unchanged_selection_stale_version_and_key_reuse_do_not_change_the_link(client, setup_links):
    store = setup_links
    ok(link(client, "child-a"))
    assert link(client, "child-b").status_code == 409
    assert link(client, None, key="stale-link-input", version=0).status_code == 409
    before = row(client)
    ok(link(client, "child-a", key="same-link-input", version=1))
    assert row(client) == before
    assert store.notifications.count_documents({"event_type": KIND}) == 2


@pytest.mark.parametrize("uid", ["trainer_br", "groom_t", "guardian_br", "rider_br"])
def test_only_management_can_choose_or_remove_a_profile(client, setup_links, uid):
    setup_links.riders.update_one({"id": "riley"}, {"$set": {"student_profile_id": "child-a"}})
    assert client.get(PATH + "/students", headers=headers(uid)).status_code == 403
    assert link(client, None, uid=uid).status_code == 403
    assert setup_links.riders.find_one({"id": "riley"})["student_profile_id"] == "child-a"
    assert setup_links.notifications.count_documents({"event_type": KIND}) == 0


@pytest.mark.parametrize("uid", ["groom_t", "guardian_br", "rider_br"])
def test_no_staff_link_directory_for_other_roles(client, setup_links, uid):
    assert client.get(PATH, headers=headers(uid)).status_code == 403


def test_picker_projects_only_current_local_names_and_pages_past_the_first_result(client, setup_links):
    store = setup_links
    options = []
    after = None
    while True:
        answer = ok(client.get(PATH + "/students", headers=headers("manager_br"), params={
            "limit": 2, **({"after": after} if after else {})}))
        options.extend(answer["items"])
        after = answer["next_after"]
        if not after:
            break
        assert len(options) <= 12
    assert {"id": "child-b", "name": "Blair Student"} in options
    assert all(set(item) == {"id", "name"} for item in options)
    assert len({item["id"] for item in options}) == len(options)
    assert not {"s_far", "s_deleted", "s_archived", "s_inactive"} & {item["id"] for item in options}
    for wrong in ("s_far", "s_archived", "missing"):
        response = link(client, wrong, key="invalid-" + wrong)
        assert response.status_code == 422 and "this barn" in response.text
    assert store.notifications.count_documents({"event_type": KIND}) == 0


def test_legacy_link_has_no_guessed_maker_and_staff_view_has_no_financial_or_family_details(client, setup_links):
    setup_links.riders.update_one({"id": "riley"}, {"$set": {"student_profile_id": "child-a"}})
    view = row(client, "trainer_br")
    assert view == {"id": "riley", "name": RIDER, "profile": {"id": "child-a", "name": "Avery Student"},
                    "version": 0, "last_change": None}


def test_a_notice_failure_rolls_back_the_tie_and_retry_completes_once(client, setup_links, monkeypatch):
    async def fail(*args, **kwargs):
        from pymongo.errors import OperationFailure
        raise OperationFailure("synthetic unavailable notice collection")
    with monkeypatch.context() as p:
        p.setattr(in_app_notices, "update_one", fail)
        response = link(client, "child-a")
    assert response.status_code == 503
    assert setup_links.riders.find_one({"id": "riley"}).get("student_profile_id") is None
    assert not notices(setup_links)
    ok(link(client, "child-a"))
    assert len(notices(setup_links)) == 2


@pytest.mark.parametrize("keyed", [False, True], ids=["direct", "quick-add"])
def test_creating_an_already_linked_rider_records_maker_and_notices(client, setup_links, keyed):
    hdr = headers("manager_br")
    if keyed:
        hdr["X-Editor-Request-ID"] = "guardian-notice-create-once"
    body = {"full_name": "New Rider", "age": 15, "student_profile_id": "child-a"}
    new = ok(client.post("/api/riders", headers=hdr, json=body))
    if keyed:
        assert ok(client.post("/api/riders", headers=hdr, json=body))["id"] == new["id"]
    assert setup_links.notifications.count_documents({"event_type": KIND}) == 2
    assert row(client, "trainer_br", new["id"])["last_change"]["by"] == "Name manager_br"


def test_quick_add_recovers_notices_from_the_official_record_after_acknowledgement_loss(client, setup_links):
    hdr = {**headers("manager_br"), "X-Editor-Request-ID": "linked-rider-lost-ack"}
    body = {"full_name": "Quick Rider", "age": 15, "student_profile_id": "child-b"}
    created = ok(client.post("/api/riders", headers=hdr, json=body))
    receipts = setup_links.quick_add_command_receipts
    receipts.update_one({"request_id": "linked-rider-lost-ack"}, {"$set": {"state": "pending"}, "$unset": {"result": ""}})
    ok(client.post("/api/riders", headers=hdr, json=body))
    receipt = receipts.find_one({"request_id": "linked-rider-lost-ack"})
    assert receipt["reconciled_from_domain_proof"] is True and receipt["result"] == {"id": created["id"]}
    assert setup_links.riders.count_documents({"full_name": "Quick Rider"}) == 1
    assert setup_links.notifications.count_documents({"event_type": KIND}) == 2
    assert row(client, rider=created["id"])["last_change"]["by"] == "Name manager_br"


def test_directory_never_pairs_an_old_link_with_a_newer_version(client, setup_links, monkeypatch):
    from core import rider_profile_links
    from core.db import db as motor
    ok(link(client, "child-a"))
    original = rider_profile_links._page
    async def concurrent(*args, **kwargs):
        rows = await original(*args, **kwargs)
        actor = await motor.users.find_one({"id": "manager_br"})
        await rider_profile_links.write(motor, actor, "riley", "child-b", expected=1, request_id="racing-directory")
        return rows
    with monkeypatch.context() as patch:
        patch.setattr(rider_profile_links, "_page", concurrent)
        shown = row(client)
    assert (shown["profile"]["id"], shown["version"]) == ("child-a", 1)
    assert row(client)["version"] == 2


@pytest.mark.parametrize("enabled", [True, False], ids=["guardian-safeguard-on", "historic-switch-off"])
def test_existing_guardian_later_known_to_be_a_minor_still_receives_ward_notices(client, setup_links, monkeypatch, enabled):
    monkeypatch.setenv("HLC_FEATURES", "guardian_never_minor" if enabled else "")
    setup_links.student_profiles.insert_one({"id": "teen-guardian", "barn_id": BARN,
        "linked_user_id": "guardian-a", "minor_status": "minor_13_to_17"})
    add_guardian(setup_links, "their-own-guardian", "teen-guardian")
    ok(link(client, "child-a"))
    # #1248 preserves ward notices for an existing guardian, including when the switch is on.
    assert set(notices(setup_links)) == {"guardian-a", "guardian-both"}


def test_a_guardian_hold_effective_during_link_change_precedes_its_notice(client, setup_links, monkeypatch):
    from core import rider_profile_links, safeguarding
    from core.db import db as motor
    tell = rider_profile_links._notices
    opened = []
    async def file_before_first_profile_fence(store, barn, rider, before, after, revision, stamp):
        if after == "child-a" and not opened:
            reporter = await motor.users.find_one({"id": "trainer_br"})
            held = await safeguarding.create_report(motor, reporter, details="Synthetic protected report",
                about_user_id="guardian-a", about_description=None, student_profile_id="child-a", anonymous=True, evidence_urls=[])
            opened.append(held["id"])
        return await tell(store, barn, rider, before, after, revision, stamp)
    monkeypatch.setattr(rider_profile_links, "_notices", file_before_first_profile_fence)
    ok(link(client, "child-a"))
    assert len(opened) == 1 and setup_links.safeguarding_reports.find_one({"id": opened[0]})["guardian_notice_exception"]
    assert set(notices(setup_links)) == {"guardian-both"}


def test_unkeyed_create_with_a_lost_confirmation_asks_to_check_the_official_record(client, setup_links, monkeypatch):
    from core import quick_add_commands
    from pymongo.errors import AutoReconnect
    original = quick_add_commands.insert_record
    async def unavailable(*args, **kwargs):
        await original(*args, **kwargs)
        raise AutoReconnect("Synthetic unavailable write acknowledgement")
    monkeypatch.setattr(quick_add_commands, "insert_record", unavailable)
    created = client.post("/api/riders", headers=headers("manager_br"), json={
        "full_name": "Ordinary rider", "age": 15, "student_profile_id": "child-b"})
    assert created.status_code == 503
    assert "check the rider records before creating another" in created.json()["detail"].lower()


def test_known_preinsert_notice_failure_releases_quick_add_claim_for_same_key(client, setup_links, monkeypatch):
    from pymongo.errors import OperationFailure
    async def fail(*args, **kwargs):
        raise OperationFailure("Synthetic failure before rider insert")
    hdr = {**headers("manager_br"), "X-Editor-Request-ID": "link-preinsert-claim"}
    body = {"full_name": "Recoverable rider", "age": 15, "student_profile_id": "child-a"}
    with monkeypatch.context() as patch:
        patch.setattr(in_app_notices, "update_one", fail)
        result = client.post("/api/riders", headers=hdr, json=body)
    assert result.status_code == 503
    assert setup_links.riders.count_documents({"full_name": "Recoverable rider"}) == 0
    assert setup_links.quick_add_command_receipts.count_documents({"request_id": "link-preinsert-claim"}) == 0
    ok(client.post("/api/riders", headers=hdr, json=body))
    assert setup_links.riders.count_documents({"full_name": "Recoverable rider"}) == 1
    assert setup_links.notifications.count_documents({"event_type": KIND}) == 2


def test_a_no_leads_report_retries_its_fence_and_official_report_proof_together(client, setup_links, monkeypatch):
    from core import safeguarding, access_editor_commands
    from pymongo.errors import OperationFailure
    setup_links.users.delete_many({"role": {"$in": ["admin", "barn_manager"]}})
    original = safeguarding.final_insert
    seen = []
    async def lose_first_insert(db, collection, doc, *, session=None):
        seen.append(bool(session and session.in_transaction))
        token = access_editor_commands.CURRENT.set({"_id": "held-test-command"})
        try:
            await original(db, collection, doc, session=session)
        finally:
            access_editor_commands.CURRENT.reset(token)
        if seen == [True]:
            raise OperationFailure("Synthetic transient insertion failure", code=112,
                                   details={"errorLabels": ["TransientTransactionError"]})
    monkeypatch.setattr(safeguarding, "final_insert", lose_first_insert)
    response = client.post("/api/safeguarding/reports", headers=headers("trainer_br"), json={
        "details": "Synthetic no-lead report", "student_profile_id": "child-a", "about_user_id": "guardian-a"})
    assert response.status_code == 201
    assert seen == [True, True]
    reports = list(setup_links.safeguarding_reports.find({}))
    assert len(reports) == 1 and reports[0]["guardian_notice_exception"]
    assert reports[0]["access_command_proofs"]["held-test-command"]["result"]["id"] == reports[0]["id"]
    assert setup_links.student_guardian_admission_fences.count_documents({}) == 1
    assert setup_links.notifications.count_documents({"event_type": "safeguarding.report_opened"}) == 0


@pytest.mark.parametrize("current,legacy,shown", [
    (None, "Legacy Alex", "Legacy Alex"), ("   ", "  Legacy Alex  ", "Legacy Alex"),
    ("  Current Alex  ", "Earlier Alex", "Current Alex"), ("   ", "   ", "Name not recorded")])
def test_old_and_current_profile_names_agree_in_the_picker_and_on_the_record(client, setup_links, current, legacy, shown):
    profile = {"id": "old-format", "barn_id": BARN, "full_name": legacy, "notes": "Do not project"}
    if current is not None:
        profile["display_name"] = current
    setup_links.student_profiles.insert_one(profile)
    setup_links.riders.update_one({"id": "riley"}, {"$set": {"student_profile_id": "old-format"}})
    choices = ok(client.get(PATH + "/students", headers=headers("manager_br")))["items"]
    option = next(p for p in choices if p["id"] == "old-format")
    assert option == {"id": "old-format", "name": shown}
    assert row(client, "trainer_br")["profile"] == option


@pytest.mark.parametrize("stored, expected", [("   ", "Name not recorded"), ("  Riley Lane  ", "Riley Lane")])
def test_rider_directory_displays_a_name_for_the_created_reference(client, setup_links, stored, expected):
    manager = headers("manager_br")
    rider = ok(client.post("/api/riders", headers=manager, json={"full_name": stored, "age": 15}))
    assert row(client, "manager_br", rider["id"])["name"] == expected
    focused = ok(client.get(PATH, headers=headers("trainer_br"), params={"rider_id": rider["id"]}))
    assert [(entry["id"], entry["name"]) for entry in focused["items"]] == [(rider["id"], expected)]
