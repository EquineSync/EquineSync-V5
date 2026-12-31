"""Two staff readings of the barn's rider rows: the barn leads' list of records whose own marks stop a booking
(GET /safety-stops/record-flags), and the plan's lesson participants count (GET /billing/usage). A person withheld from
a student isn't listed or counted that student's rider rows; everyone else's answer is as before. Real app and MongoDB
(the world of test_safety_stop_record_flags.py)."""
from core import safeguarding
from test_safety_stop_record_flags import BARN, EXPECTED, db, h  # noqa: F401 - db is a fixture

FLAGS = "/api/safety-stops/record-flags"


def withhold(d, person):
    """A row that withholds this person from Ada's student."""
    d[safeguarding.REPORTS_COLLECTION].insert_one({
        "id": f"sg-{person}", "barn_id": BARN, "student_profile_id": "sp_ada", "about_user_id": person,
        "guardian_notice_exception": True, "status": "open"})


def flags(client, who, role):
    listed = client.get(FLAGS, headers=h(who, role))
    assert listed.status_code == 200, listed.text
    return listed.json()["flags"]


def ada(d):
    """Ada's student: a profile with a login, the seed's rider row r_stop on the profile, and a row naming the login."""
    d.student_profiles.insert_one({"id": "sp_ada", "barn_id": BARN, "display_name": "Ada", "user_id": "ada",
                                   "minor_status": "minor_13_to_17"})
    d.riders.update_one({"id": "r_stop"}, {"$set": {"student_profile_id": "sp_ada"}})
    d.riders.insert_one({"id": "r_ada_login", "barn_id": BARN, "full_name": "Ada", "user_id": "ada",
                         "safety_stop_active": True, "status": "active"})


def test_a_lead_withheld_from_a_student_isnt_listed_their_rider_rows(client, db):  # noqa: F811
    ada(db)
    assert {f["subject_id"] for f in flags(client, "trainer_rf", "trainer")} >= {"r_stop", "r_ada_login"}
    withhold(db, "trainer_rf")
    withheld = flags(client, "trainer_rf", "trainer")
    assert withheld == [f for f in EXPECTED if f["subject_id"] != "r_stop"]
    assert {f["subject_id"] for f in flags(client, "manager_rf", "barn_manager")} >= {"r_stop", "r_ada_login"}


def participants(client, who, role):
    usage = client.get("/api/billing/usage", headers=h(who, role))
    assert usage.status_code == 200, usage.text
    return usage.json()["usage"]["lesson_participants"]["used"]


def test_a_manager_withheld_from_a_student_counts_the_lesson_participants_without_their_rider_rows(  # noqa: F811
        client, db):
    ada(db)
    everyone = db.riders.count_documents({"barn_id": BARN})
    assert participants(client, "manager_rf", "barn_manager") == everyone
    withhold(db, "manager_rf")
    assert participants(client, "manager_rf", "barn_manager") == everyone - 2   # r_stop and r_ada_login
