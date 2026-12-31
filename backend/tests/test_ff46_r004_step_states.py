"""FF-46-R004 follow-up: where each step of an accepted place stands (core/service_openings.step_states), read on
GET /service-openings/{id} from each step's own workflow and scoped to the opening's barn. Nothing is stored: the
place's pending_steps never change. Real app, normal JWT, test DB."""
from datetime import date, datetime, timedelta, timezone

import pytest

from tests.test_service_openings import (BARN, MANAGER, MGR, OTHER, OWNER, answer, enabled, headers, interest,  # noqa: F401
                                         offer, opening, seed)

PAYER, GUARDIAN, KID = "so-payer", "so-guardian", "so-kid"
BOARD, LESSON, CARE = "boarding_facility_services_agreement", "lesson_program_agreement", "emergency_vet_authorization"
GUARDIAN_STEPS = ["agreement", "guardian", "payer"]


def world(db):
    seed(db)
    db.users.update_one({"id": MANAGER}, {"$set": {"minor_status": "adult"}})
    for uid, role, minor in ((PAYER, "horse_owner", "adult"), (GUARDIAN, "parent", "adult"),
                             (KID, "rider", "minor_13_to_17")):
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(), "minor_status": minor,
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    return db


def place(client, service="board", **links):
    oid = opening(client, service=service).json()["id"]
    iid = interest(client, oid, **links).json()["id"]
    assert offer(client, oid, iid).status_code == 200
    assert answer(client, oid, iid).status_code == 200
    return oid, iid


def states(client, oid, h=None):
    r = client.get(f"/api/service-openings/{oid}", headers=h or MGR())
    assert r.status_code == 200, r.text
    [row] = [i for i in r.json()["others"] if i["state"] == "accepted_pending_steps"]
    return {s["step"]: s["state"] for s in row["step_states"]}, row


def template(db, tid, kind, version=1, status="active", barn=BARN):
    db.document_templates.insert_one({"id": tid, "barn_id": barn, "document_type": kind, "display_name": kind.title(),
                                      "version": version, "status": status, "required_for_roles": ["horse_owner"],
                                      "requires_guardian_signature": False, "expires_after_days": None,
                                      "created_at": "2026-09-01T00:00:00+00:00"})


def signed(db, rid, tid, kind, **over):
    db.document_requests.insert_one({"id": rid, "barn_id": BARN, "template_id": tid, "document_type": kind,
                                     "subject_user_id": OWNER, "subject_student_profile_id": None,
                                     "status": "completed", "local_status": "completed", "expires_at": None,
                                     "provider_status_changed_at": "2026-10-01T00:00:00+00:00",
                                     "updated_at": "2026-10-01T00:00:00+00:00", **over})


def responsibility(client, accept=True, **subject):
    terms = {"payer_user_id": PAYER, "source_reference": "synthetic-terms-ref", "source_version": "v1",
             "reviewed_terms": "Synthetic adult payer accepts the services named here.",
             "effective_from": date.today().isoformat(), "issuer_review_confirmed": True, **subject}
    made = client.post("/api/billing/responsibilities", headers=MGR(), json=terms)
    assert made.status_code == 200, made.text
    if accept:
        took = client.post(f"/api/billing/responsibilities/{made.json()['id']}/accept",
                           headers=headers(PAYER, "horse_owner"), json={"version": 1, "accept_responsibility": True})
        assert took.status_code == 200, took.text
    return made.json()["id"]


YESTERDAY = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()


@pytest.mark.parametrize("over,want", [
    ({}, "done"),
    ({"local_status": "sent", "status": "sent"}, "waiting"),               # sent, not signed yet
    ({"subject_user_id": "someone-else"}, "waiting"),                      # someone else's agreement
    ({"expires_at": YESTERDAY}, "waiting"),                                # past its own expiry: fails closed
    ({"guardian_envelope_of": "doc-parent"}, "waiting"),                   # a guardian's copy counts only via its request
    ({"barn_id": OTHER, "template_id": "tpl-far"}, "waiting"),            # another barn's agreement, on its own template
    ({"document_type": CARE, "template_id": "tpl-care"}, "waiting"),      # a care consent is not the boarding agreement
])
def test_a_board_place_needs_the_persons_own_boarding_agreement(client, isolated_app_database, enabled, over, want):
    db = world(isolated_app_database)
    oid, _ = place(client, horse_id="so-h1", user_id=OWNER)
    assert states(client, oid)[0] == {"agreement": "waiting", "guardian": "waiting", "payer": "waiting"}
    template(db, "tpl-board", BOARD)
    template(db, "tpl-care", CARE)
    template(db, "tpl-far", BOARD, barn=OTHER)
    signed(db, "doc-1", "tpl-board", BOARD, **over)
    assert states(client, oid)[0]["agreement"] == want


def test_an_agreement_signed_on_a_superseded_version_is_not_done(client, isolated_app_database, enabled):
    """As Paperwork Review reads it: once the barn moves to a new version, the old signature is a gap there and here."""
    db = world(isolated_app_database)
    oid, _ = place(client, horse_id="so-h1", user_id=OWNER)
    template(db, "tpl-board-1", BOARD, version=1, status="retired")
    template(db, "tpl-board-2", BOARD, version=2)
    signed(db, "doc-1", "tpl-board-1", BOARD)
    assert states(client, oid)[0]["agreement"] == "waiting"
    signed(db, "doc-2", "tpl-board-2", BOARD)
    assert states(client, oid)[0]["agreement"] == "done"


def test_a_lesson_place_counts_the_riders_student_profile_but_not_someone_elses_agreement(
        client, isolated_app_database, enabled):
    db = world(isolated_app_database)
    db.student_profiles.insert_one({"id": "so-sp", "barn_id": BARN, "full_name": "Kid", "birthdate": "2011-05-01",
                                    "minor_status": "minor_13_17", "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    db.riders.insert_one({"id": "so-r-sp", "barn_id": BARN, "minor_status": "minor_13_to_17", "student_profile_id": "so-sp"})
    oid, _ = place(client, service="lesson", rider_id="so-r-sp")
    template(db, "tpl-lesson", LESSON)
    signed(db, "doc-other", "tpl-lesson", LESSON, subject_user_id="someone-else", subject_student_profile_id="so-sp")
    assert states(client, oid)[0]["agreement"] == "waiting"         # it names another person: never the rider's
    signed(db, "doc-1", "tpl-lesson", LESSON, subject_user_id=None, subject_student_profile_id="so-sp")
    assert states(client, oid)[0]["agreement"] == "done"


@pytest.mark.parametrize("service", ["training", "rehab", "other"])
def test_a_care_consent_or_any_other_agreement_never_clears_a_place_with_no_agreement_type(
        client, isolated_app_database, enabled, service):
    db = world(isolated_app_database)
    oid, _ = place(client, service=service, horse_id="so-h1", user_id=OWNER)
    for kind in (CARE, BOARD, LESSON):
        template(db, "tpl-" + kind, kind)
        signed(db, "doc-" + kind, "tpl-" + kind, kind)
    assert states(client, oid)[0]["agreement"] == "confirm"


def test_the_guardian_step_is_done_once_the_rider_and_any_person_are_recorded_adults(client, isolated_app_database, enabled):
    db = world(isolated_app_database)
    alone, _ = place(client, horse_id="so-h1", rider_id="so-r-unknown")
    with_person, _ = place(client, horse_id="so-h1", rider_id="so-r-unknown", user_id=OWNER)
    no_rider, _ = place(client, horse_id="so-h1")
    for oid in (alone, with_person, no_rider):
        assert states(client, oid)[0]["guardian"] == "waiting"
    db.riders.update_one({"id": "so-r-unknown"}, {"$set": {"minor_status": "adult"}})   # staff record the rider's age
    assert states(client, alone)[0]["guardian"] == "done"
    assert states(client, with_person)[0]["guardian"] == "waiting"   # the person's age is still not recorded
    assert states(client, no_rider)[0]["guardian"] == "waiting"      # no rider: nothing says a guardian isn't needed


def _kid_with_guardian(client, db):
    db.student_profiles.insert_one({"id": "so-sp", "barn_id": BARN, "full_name": "Kid", "birthdate": "2011-05-01",
                                    "minor_status": "minor_13_17", "user_id": KID, "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    db.riders.insert_one({"id": "so-r-kid", "barn_id": BARN, "minor_status": "minor_13_to_17", "student_profile_id": "so-sp"})
    linked = client.post("/api/student-profiles/so-sp/guardian-links", headers=MGR(),
                         json={"guardian_user_id": GUARDIAN, "relationship": "parent", "is_primary": True})
    return linked


def test_the_guardian_step_is_done_by_a_guardian_whose_link_stands(client, isolated_app_database, enabled):
    db = world(isolated_app_database)
    linked = _kid_with_guardian(client, db)
    assert linked.status_code in (200, 201), linked.text
    oid, _ = place(client, service="lesson", rider_id="so-r-kid")
    assert states(client, oid)[0]["guardian"] == "done"
    db.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "suspended"}})
    assert states(client, oid)[0]["guardian"] == "waiting"           # the guardian's own account no longer stands
    db.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "active"}})
    assert states(client, oid)[0]["guardian"] == "done"
    db.guardian_links.update_many({"student_profile_id": "so-sp"}, {"$set": {"status": "revoked"}})
    assert states(client, oid)[0]["guardian"] == "waiting"           # the link was revoked


def test_a_board_place_needs_a_payer_for_the_horse_its_invoices_carry(client, isolated_app_database, enabled):
    db = world(isolated_app_database)
    oid, _ = place(client, horse_id="so-h1", rider_id="so-r-adult")
    responsibility(client, rider_id="so-r-adult")                    # the rider's lesson payer
    assert states(client, oid)[0]["payer"] == "waiting"              # is not the horse's: board invoices name the horse
    pending = responsibility(client, accept=False, horse_id="so-h1")
    assert states(client, oid)[0]["payer"] == "payer_to_accept"
    took = client.post(f"/api/billing/responsibilities/{pending}/accept", headers=headers(PAYER, "horse_owner"),
                       json={"version": 1, "accept_responsibility": True})
    assert took.status_code == 200, took.text
    assert states(client, oid)[0]["payer"] == "done"
    db.users.update_one({"id": PAYER}, {"$set": {"account_status": "suspended"}})
    assert states(client, oid)[0]["payer"] == "waiting"              # an invoice couldn't reach this payer now


def test_a_lesson_place_needs_a_payer_for_the_rider_not_the_horse(client, isolated_app_database, enabled):
    world(isolated_app_database)
    oid, _ = place(client, service="lesson", horse_id="so-h1", rider_id="so-r-adult")
    responsibility(client, horse_id="so-h1")
    assert states(client, oid)[0]["payer"] == "waiting"
    revoked = responsibility(client, rider_id="so-r-adult")
    assert states(client, oid)[0]["payer"] == "done"
    gone = client.post(f"/api/billing/responsibilities/{revoked}/revoke", headers=MGR(),
                       json={"version": 1, "reason": "Synthetic payer change"})
    assert gone.status_code == 200, gone.text
    assert states(client, oid)[0]["payer"] == "waiting"


def test_other_names_one_subject_or_none(client, isolated_app_database, enabled):
    """For other, the subject the interest names: one alone. A horse and a rider name no single subject: fails closed."""
    world(isolated_app_database)
    horse_only, _ = place(client, service="other", horse_id="so-h1")
    both, _ = place(client, service="other", horse_id="so-h1", rider_id="so-r-adult")
    responsibility(client, horse_id="so-h1")
    responsibility(client, rider_id="so-r-adult")
    assert states(client, horse_only)[0]["payer"] == "done"
    assert states(client, both)[0]["payer"] == "waiting"


def test_states_are_read_not_stored_and_only_the_opening_read_carries_them(client, isolated_app_database, enabled):
    db = world(isolated_app_database)
    oid = opening(client, capacity=2).json()["id"]
    kept = interest(client, oid, horse_id="so-h1", user_id=OWNER).json()["id"]
    turned = interest(client, oid, contact_name="Synthetic Second").json()["id"]
    offer(client, oid, kept)
    answer(client, oid, kept)
    offer(client, oid, turned)
    answer(client, oid, turned, accepted=False)
    before = db.service_opening_interests.find_one({"id": kept}, {"_id": 0})
    template(db, "tpl-board", BOARD)
    signed(db, "doc-1", "tpl-board", BOARD)
    got, row = states(client, oid)
    assert got["agreement"] == "done"
    assert row["acceptance"]["pending_steps"] == GUARDIAN_STEPS        # the stored steps are as accepted
    assert db.service_opening_interests.find_one({"id": kept}, {"_id": 0}) == before
    others = client.get(f"/api/service-openings/{oid}", headers=MGR()).json()["others"]
    assert [i["step_states"] for i in others if i["id"] == turned] == [None]
    listed = client.get("/api/service-openings", headers=MGR()).json()["items"]
    assert all("step_states" not in i for o in listed for i in o["others"])


def test_another_barn_reads_nothing(client, isolated_app_database, enabled):
    world(isolated_app_database)
    oid, _ = place(client, horse_id="so-h1", user_id=OWNER)
    far = client.get(f"/api/service-openings/{oid}", headers=headers("so-other-manager", "barn_manager", OTHER))
    assert far.status_code == 404
