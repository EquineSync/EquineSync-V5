"""FF-16-R008 slice 3: what a rider's family reads of their assessments (founder 2026-10-31T10:23Z, rubric v2).

An adult rider reads their own full record; a minor's verified guardian reads the minor's full record; a
minor's own login reads the levels achieved only; the account that pays for an adult rider reads nothing.

Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from core.auth import create_token
from test_rider_assessments import BARN, ROLES, _dates_now, db, ok, rate, record  # noqa: F401  (shared fixtures)
import test_rider_assessments as base

FAMILY = {"payer_ra": "parent", "minor_ra": "rider", "stranger_ra": "parent"}


def fh(user):
    role = FAMILY.get(user) or ROLES[user]
    return {"Authorization": f"Bearer {create_token(user, role, BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def family(db):  # noqa: F811
    for uid, role in FAMILY.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "minor_13_to_17" if uid == "minor_ra" else "adult"})
    # The adult rider's own login is their student profile's; the account that pays is someone else.
    db.riders.update_one({"id": "r_adult"}, {"$set": {"account_user_id": "payer_ra"}})
    db.student_profiles.update_one({"id": "s_minor"}, {"$set": {"linked_user_id": "minor_ra"}})
    return db


def read(client, user, rider):
    return client.get(f"/api/my-assessments/{rider}", headers=fh(user))


def _two_days(client, rider, user, discipline="jumping", level=2, **extra):
    for rid, day in ((f"fam-{rider}-{discipline}-1", base.EARLIER), (f"fam-{rider}-{discipline}-2", base.YESTERDAY)):
        ok(record(client, rid, rider=rider, user=user, discipline=discipline, level=level, day=day, **extra))


def test_without_the_switch_nothing_answers(client, family, monkeypatch):
    monkeypatch.delenv("TRAINING_FEATURES")
    assert read(client, "rider_ra", "r_adult").status_code == 404


def test_an_adult_rider_reads_their_full_record_and_their_payer_reads_nothing(client, family):
    _two_days(client, "r_adult", "trainer_ra")
    ok(record(client, "fam-notyet", rider="r_adult", discipline="flatwork", level=1,
              ratings=rate(4, "developing", **{"2": "Circles drift"})))
    mine = ok(read(client, "rider_ra", "r_adult"))
    assert mine["reader"] == "rider" and len(mine["assessments"]) == 3
    assert {(s["discipline"], s["level"], s["achieved"]) for s in mine["standing"]} == {("jumping", 2, True), ("flatwork", 1, False)}
    assert any(c.get("note") == "Circles drift" for a in mine["assessments"] for c in a["criteria"])
    assert mine["assessments"][0]["assessor_name"] == "trainer_ra"
    # The lesson workspace does let the payer reach the rider; the assessments still say nothing (founder, 31 Oct).
    from core.own_lessons import visible_riders
    import asyncio
    import motor.motor_asyncio
    import os
    async def reach():
        client_ = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            payer = await client_[family.name].users.find_one({"id": "payer_ra"}, {"_id": 0})
            return [r["id"] for r in await visible_riders(client_[family.name], {**payer, "barn_id": BARN})]
        finally:
            client_.close()
    assert "r_adult" in asyncio.run(reach())
    assert read(client, "payer_ra", "r_adult").status_code == 404
    assert read(client, "stranger_ra", "r_adult").status_code == 404


def test_a_minors_guardian_reads_the_full_record_and_the_minor_reads_levels_achieved_only(client, family):
    _two_days(client, "r_minor", "manager_ra")
    ok(record(client, "fam-min-notyet", rider="r_minor", user="manager_ra", discipline="dressage", level=2,
              ratings=rate(5, "not_shown", **{"0": "Not ready for a test"})))
    guardian = ok(read(client, "guardian_ra", "r_minor"))
    assert guardian["reader"] == "guardian" and len(guardian["assessments"]) == 3
    assert ("dressage", 2, False) in {(s["discipline"], s["level"], s["achieved"]) for s in guardian["standing"]}
    own = ok(read(client, "minor_ra", "r_minor"))
    assert own == {"rider_id": "r_minor", "reader": "rider",
                   "levels_achieved": [{"discipline": "jumping", "discipline_label": "Jumping", "level": 2,
                                        "achieved_on": base.YESTERDAY}],
                   "note": own["note"]}
    assert "not the certifications of any riding body" in own["note"]
    text = read(client, "minor_ra", "r_minor").text
    assert "dressage" not in text and "Not ready" not in text and "secure" not in text  # no ratings, notes or not-yet


def test_a_guardian_reads_only_while_their_link_is_verified(client, family):
    _two_days(client, "r_minor", "manager_ra")
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"consent_status": "pending"}})
    assert read(client, "guardian_ra", "r_minor").status_code == 404
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"consent_status": "granted", "status": "revoked"}})
    assert read(client, "guardian_ra", "r_minor").status_code == 404


def test_a_minor_whose_record_says_adult_is_still_read_as_a_minor(client, family):
    """Every recorded fact must say adult (rider_access): a mislabelled rider row fails closed."""
    _two_days(client, "r_minor", "manager_ra")
    ok(record(client, "fam-mis-notyet", rider="r_minor", user="manager_ra", discipline="dressage", level=2, ratings=rate(5, "developing")))
    family.riders.update_one({"id": "r_minor"}, {"$set": {"minor_status": "adult"}})
    own = ok(read(client, "minor_ra", "r_minor"))
    assert "assessments" not in own and [lv["discipline"] for lv in own["levels_achieved"]] == ["jumping"]


def test_staff_do_not_read_through_the_family_route(client, family):
    _two_days(client, "r_adult", "trainer_ra")
    assert read(client, "trainer_ra", "r_adult").status_code in (403, 404)
    staff = ok(client.get("/api/riders/r_adult/assessments", headers=fh("trainer_ra")))
    assert staff["reader"] == "staff" and staff["assessments"][0]["assessor_name"] == "trainer_ra"


def test_reaching_a_minor_is_not_enough_to_read_them(client, family, monkeypatch):
    """Defence in depth: if the lesson workspace ever let someone reach a minor who is neither the minor nor
    their verified guardian (a payer, a stale link), the assessments still answer 404."""
    from core import own_lessons
    _two_days(client, "r_minor", "manager_ra")
    minor = family.riders.find_one({"id": "r_minor"}, {"_id": 0})

    async def too_generous(db_, user):
        return [minor]
    monkeypatch.setattr(own_lessons, "visible_riders", too_generous)
    assert read(client, "stranger_ra", "r_minor").status_code == 404
    assert read(client, "payer_ra", "r_minor").status_code == 404
    assert ok(read(client, "guardian_ra", "r_minor"))["reader"] == "guardian"
    for change in ({"status": "pending"}, {"status": "revoked"}, {"status": "active", "consent_status": "pending"}):
        family.guardian_links.update_one({"id": "gl"}, {"$set": change})  # a stale link, reached anyway
        assert read(client, "guardian_ra", "r_minor").status_code == 404


def test_a_payer_never_becomes_the_riders_own_login(client, family):
    """Review finding: a user record naming the rider's profile counts as own only while the profile names no one else."""
    _two_days(client, "r_adult", "trainer_ra")
    family.users.update_one({"id": "payer_ra"}, {"$set": {"student_profile_id": "s_adult"}})  # s_adult is rider_ra's
    assert read(client, "payer_ra", "r_adult").status_code == 404
    family.student_profiles.update_one({"id": "s_minor"}, {"$unset": {"linked_user_id": ""}})
    family.users.update_one({"id": "minor_ra"}, {"$set": {"student_profile_id": "s_minor"}})  # own through the login
    assert list(ok(read(client, "minor_ra", "r_minor"))) == ["rider_id", "reader", "levels_achieved", "note"]


def test_a_birth_date_on_any_record_makes_a_minor(client, family):
    _two_days(client, "r_adult", "trainer_ra")
    family.riders.update_one({"id": "r_adult"}, {"$set": {"birthdate": "2012-05-01"}})
    own = ok(read(client, "rider_ra", "r_adult"))
    assert "assessments" not in own and own["levels_achieved"][0]["discipline"] == "jumping"
    family.riders.update_one({"id": "r_adult"}, {"$unset": {"birthdate": ""}})
    family.users.update_one({"id": "rider_ra"}, {"$set": {"minor_status": "minor_13_to_17"}})  # the reader's own login
    assert "assessments" not in ok(read(client, "rider_ra", "r_adult"))



def _notices(db, guardian="guardian_ra"):
    return list(db.notifications.find({"user_id": guardian, "event_type": {"$regex": "^rider_assessment\\."}}))


def test_a_minors_guardian_is_told_once_per_signed_version_with_none_of_the_assessment(client, family):
    row = ok(record(client, "fam-n-1", rider="r_minor", user="manager_ra", ratings=rate(3, "developing", **{"0": "Drifted"})))
    ok(record(client, "fam-n-1", rider="r_minor", user="manager_ra", ratings=rate(3, "developing", **{"0": "Drifted"})))  # replay
    notes = _notices(family)
    assert len(notes) == 1 and notes[0]["_id"] == f"rider-assessment-signed-{row['id']}-guardian_ra"
    assert notes[0]["title"] == "An assessment of Tia was signed" and notes[0]["link"] == "/my-assessments/r_minor"
    shown = f"{notes[0]['title']} {notes[0]['summary']}".lower()
    assert all(word not in shown for word in ("jumping", "level", "developing", "drifted", "secure"))
    fixed = ok(base.correct(client, row, "fam-n-2", user="manager_ra", reason="Recheck", ratings=rate(3)))
    notes = _notices(family)
    assert len(notes) == 2 and {n["event_id"] for n in notes} == {row["id"], fixed["id"]}
    assert any(n["title"] == "An assessment of Tia was corrected" for n in notes)
    ok(record(client, "fam-n-3", rider="r_adult"))
    assert not list(family.notifications.find({"event_id": {"$nin": [row["id"], fixed["id"]]}}))  # an adult's family is not told


def test_a_guardian_whose_link_forbids_contact_is_skipped_and_the_skip_audited(client, family):
    family.guardian_links.insert_one({"id": "gl_restricted", "barn_id": BARN, "guardian_user_id": "stranger_ra",
                                      "student_profile_id": "s_minor", "status": "active", "consent_status": "granted",
                                      "authority_scopes": ["LESSON_PARTICIPATION"], "restricted_scopes": ["LESSON_PARTICIPATION"]})
    row = ok(record(client, "fam-r-1", rider="r_minor", user="manager_ra"))
    assert len(_notices(family)) == 1 and _notices(family, "stranger_ra") == []
    skipped = list(family.audit_log.find({"action": "rider_assessment.guardian_notice_skipped", "resource_id": row["id"]}))
    assert len(skipped) == 1 and skipped[0]["metadata"]["guardian_user_id"] == "stranger_ra"


def test_a_notice_that_cannot_be_written_never_undoes_the_signature_and_a_replay_makes_it_good(client, family, monkeypatch):
    from core import training_events as te
    real_new = te._new
    monkeypatch.setattr(te, "_new", lambda prefix: "ras_blocked" if prefix == "ras" else real_new(prefix))
    # A planted row holds the notice's id under a unique index, so the notice's write fails.
    family.notifications.create_index("id", unique=True, name="test_block_notice")
    family.notifications.insert_one({"_id": "planted", "id": "rider-assessment-signed-ras_blocked-guardian_ra"})
    row = ok(record(client, "fam-f-1", rider="r_minor", user="manager_ra"))
    assert row["id"] == "ras_blocked" and family.rider_assessments.count_documents({"id": "ras_blocked"}) == 1
    assert family.audit_log.count_documents({"action": "rider_assessment.guardian_notice_failed", "resource_id": "ras_blocked"}) == 1
    assert _notices(family) == []
    family.notifications.delete_many({})
    family.notifications.drop_index("test_block_notice")
    ok(record(client, "fam-f-1", rider="r_minor", user="manager_ra"))  # the client retries
    assert [n["event_id"] for n in _notices(family)] == ["ras_blocked"]
