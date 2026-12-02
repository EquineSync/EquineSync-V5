"""RP-2. The ordinary directory serves current staff or independently related family records."""
import pytest

from core.account_memberships import compatibility_membership_from_user
from test_rider_profile import BARN, db, get, h


PAST = "2025-01-01T00:00:00+00:00"
FUTURE = "2099-01-01T00:00:00+00:00"


@pytest.fixture
def directory(db):
    # A legacy rider row can still need an age even when its canonical student is known.
    db.riders.update_one({"id": "r_adult"}, {"$unset": {"birthdate": "", "minor_status": ""}})
    for day, rider in enumerate(("r_paid", "r_adult", "r_minor"), start=1):
        db.riders.update_one({"id": rider}, {"$set": {"created_by": "trainer_rp", "created_at": f"2026-01-0{day}"}})
    db.riders.insert_one({"id": "r_foreign", "barn_id": "barn_rp_other", "full_name": "Elsewhere", "age": 31,
                          "created_by": "other_bm", "created_at": "2026-01-04"})
    return db


def rows(client, user):
    response = client.get("/api/riders", headers=h(user))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("user", ["admin_rp", "owner_rp", "manager_rp", "trainer_rp"])
def test_directory_staff_keep_barn_order_and_creator_with_practice_off(client, directory, monkeypatch, user):
    monkeypatch.delenv("TRAINING_FEATURES", raising=False)
    result = rows(client, user)
    assert [row["id"] for row in result] == ["r_minor", "r_adult", "r_paid"]
    assert [row["needs_age"] for row in result] == [False, True, False]
    assert all(row["created_by"] == "trainer_rp" for row in result)


@pytest.mark.parametrize("user", ["groom_rp", "ws_rp"])
def test_work_role_alone_gets_an_empty_directory(client, directory, user):
    assert rows(client, user) == []


@pytest.fixture(params=["groom_rp", "ws_rp"])
def working_family(directory, request):
    user = request.param
    # A staff member can separately have a parent relationship in this barn.
    # This mirrors the established target in test_guardian_target_eligibility.
    member = compatibility_membership_from_user(directory.users.find_one({"id": user}))
    member["relationship_type"] = "parent"
    directory.account_memberships.insert_one(member)
    directory.student_profiles.update_one({"id": "s_rider"}, {"$set": {"linked_user_id": user}})
    link = directory.guardian_links.find_one({"id": "gl"}, {"_id": 0})
    directory.guardian_links.insert_one({**link, "id": "gl_worker", "guardian_user_id": user})
    return user


def test_work_role_with_own_student_and_ward_gets_only_family_rows(client, working_family):
    result = rows(client, working_family)
    assert [row["id"] for row in result] == ["r_minor", "r_adult"]
    assert [row["needs_age"] for row in result] == [False, True]
    assert all("created_by" not in row for row in result)


def test_an_expired_ward_link_does_not_hide_the_work_roles_own_student(client, directory, working_family):
    directory.guardian_links.update_one({"id": "gl_worker"}, {"$set": {"expires_at": PAST}})
    assert [row["id"] for row in rows(client, working_family)] == ["r_adult"]


def test_a_directory_relationship_does_not_open_a_training_profile_in_a_work_role(client, working_family):
    responses = [get(client, rider, working_family) for rider in ("r_adult", "r_minor", "r_paid", "r_foreign", "r_absent")]
    assert [response.status_code for response in responses] == [404] * 5
    assert all(response.json() == {"detail": "Rider not found"} for response in responses)


def test_a_provider_with_a_linked_student_still_gets_an_empty_directory(client, directory):
    directory.student_profiles.update_one({"id": "s_rider"}, {"$set": {"linked_user_id": "farrier_rp"}})
    assert rows(client, "farrier_rp") == []


@pytest.mark.parametrize(("authority", "expected"), [
    pytest.param({"expires_at": FUTURE}, ["r_minor"], id="current"),
    pytest.param({"expires_at": PAST}, [], id="active-past-expiry"),
    pytest.param({"suspended_at": PAST}, [], id="active-suspension-date"),
    pytest.param({"suspended": True}, [], id="active-suspension-flag"),
    pytest.param({"disputed": True}, [], id="active-dispute"),
    pytest.param({"status": "revoked", "revoked_at": PAST}, [], id="revoked"),
])
def test_ordinary_directory_requires_current_guardian_authority_without_lesson_consent(client, directory, authority, expected):
    # Older verified links can carry communication authority alone. This general
    # read requires neither LESSON_PARTICIPATION nor granted lesson consent.
    directory.guardian_links.update_one({"id": "gl"}, {
        "$set": {"authority_scopes": ["COMMUNICATION"], **authority}, "$unset": {"consent_status": ""},
    })
    assert [row["id"] for row in rows(client, "guardian_rp")] == expected


@pytest.mark.parametrize(("legacy_expiry", "current_expiry", "expected"), [
    pytest.param(PAST, FUTURE, ["r_minor"], id="invalid-first-valid-later"),
    pytest.param(FUTURE, PAST, ["r_minor"], id="valid-first-invalid-later"),
    pytest.param(PAST, PAST, [], id="all-invalid"),
])
def test_directory_considers_each_guardian_link_before_counting_a_student_once(client, directory, legacy_expiry, current_expiry, expected):
    # A proven legacy row without barn_id can coexist with an explicit same-barn
    # link. Keep their identities and insertion order constant and swap validity.
    directory.guardian_links.update_one({"id": "gl"}, {
        "$unset": {"barn_id": ""}, "$set": {"migration_verified_barn_id": BARN, "expires_at": legacy_expiry},
    })
    directory.guardian_links.insert_one({"id": "gl_scoped", "guardian_user_id": "guardian_rp", "student_profile_id": "s_minor",
                                         "status": "active", "barn_id": BARN, "authority_scopes": ["COMMUNICATION"],
                                         "expires_at": current_expiry})
    assert [row["id"] for row in rows(client, "guardian_rp")] == expected


@pytest.mark.parametrize(("provenance", "expected"), [
    pytest.param({}, [], id="unproved"),
    pytest.param({"migration_verified_barn_id": "barn_rp_other"}, [], id="wrong-barn-proof"),
    pytest.param({"migration_verified_barn_id": BARN}, ["r_minor"], id="proven-here"),
])
def test_legacy_directory_guardians_need_proof_of_this_barn(client, directory, provenance, expected):
    directory.guardian_links.update_one({"id": "gl"}, {"$unset": {"barn_id": ""}})
    if provenance:
        directory.guardian_links.update_one({"id": "gl"}, {"$set": provenance})
    assert [row["id"] for row in rows(client, "guardian_rp")] == expected


def test_expired_ward_authority_preserves_independent_self_and_adult_account_directory_rows(client, directory):
    # This older own-student tie is on the user's side. The work-role cases
    # above exercise the opposite, canonical student-to-user link.
    directory.student_profiles.update_one({"id": "s_rider"}, {"$unset": {"linked_user_id": ""}})
    directory.users.update_one({"id": "payer_rp"}, {"$set": {"student_profile_id": "s_rider"}})
    directory.guardian_links.update_one({"id": "gl"}, {"$set": {"guardian_user_id": "payer_rp", "expires_at": PAST}})
    result = rows(client, "payer_rp")
    assert [row["id"] for row in result] == ["r_adult", "r_paid"]
    assert all("created_by" not in row for row in result)


def test_an_aged_out_ward_can_still_be_seen_through_an_independent_adult_account_link(client, directory):
    # The age-out writer ends guardianship by setting status to revoked. The
    # payer relationship on this same adult rider is a separate source of access.
    directory.student_profiles.insert_one({"id": "s_former", "barn_id": BARN, "minor_status": "adult"})
    directory.riders.update_one({"id": "r_paid"}, {"$set": {"student_profile_id": "s_former"}})
    directory.guardian_links.insert_one({"id": "gl_former", "barn_id": BARN, "student_profile_id": "s_former",
                                         "guardian_user_id": "payer_rp", "status": "revoked", "revoked_at": PAST,
                                         "revoked_reason": "minor_reached_18"})
    assert [row["id"] for row in rows(client, "payer_rp")] == ["r_paid"]
