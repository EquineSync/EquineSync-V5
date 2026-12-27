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
                                        "status": "mastered", "achieved_on": base.EARLIER, "mastered_on": base.YESTERDAY,
                                        "height_cm": 45}],
                   "note": own["note"]}
    assert "not the certifications of any riding body" in own["note"]
    text = read(client, "minor_ra", "r_minor").text
    assert "dressage" not in text and "Not ready" not in text and "secure" not in text  # no ratings, notes or not-yet


def test_a_minor_sees_an_achieved_level_as_achieved_and_never_a_level_not_yet_reached(client, family):
    """Founder C33: one Secure assessment is Achieved; the minor's own login sees that status and day only."""
    ok(record(client, "fam-ach-1", rider="r_minor", user="manager_ra", day=base.YESTERDAY))
    ok(record(client, "fam-ach-2", rider="r_minor", user="manager_ra", discipline="dressage", level=2, ratings=rate(5, "developing")))
    own = ok(read(client, "minor_ra", "r_minor"))
    assert own["levels_achieved"] == [{"discipline": "jumping", "discipline_label": "Jumping", "level": 2, "status": "achieved",
                                       "achieved_on": base.YESTERDAY, "mastered_on": None, "height_cm": 45}]
    assert "skills" not in read(client, "minor_ra", "r_minor").text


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
    ok(record(client, "fam-n-3", rider="r_adult"))  # an adult rider with no guardian: nobody else is told
    assert not list(family.notifications.find({"event_id": {"$nin": [row["id"], fixed["id"]]}}))


def _past_18(family, *guardians):
    """Ada is an adult, and these guardians are still linked to her from before she turned 18."""
    family.guardian_links.insert_many([{
        "id": f"gl_ada_{uid}", "barn_id": BARN, "guardian_user_id": uid, "student_profile_id": "s_adult", "status": "active",
        "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]} for uid in guardians])


def _who_pays_unreadable(monkeypatch):
    """Who pays can't be read until the returned restore() puts the real read back."""
    from pymongo.errors import AutoReconnect
    from core import rider_billing
    real = rider_billing.accepted_payers

    async def down(*args, **kwargs):
        raise AutoReconnect("synthetic outage")
    monkeypatch.setattr(rider_billing, "accepted_payers", down)
    return lambda: monkeypatch.setattr(rider_billing, "accepted_payers", real)


@pytest.fixture(params=["policy-off", "policy-on"])
def minors_policy(request, monkeypatch):
    """COMMS_FEATURES=minor_sender_policy routes a minor's inbox row through their guardians. An adult rider's guardians
    are told of an assessment the same way with it off or on."""
    if request.param == "policy-on":
        monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    return request.param


def _told(family, assessment):
    return sorted(n["user_id"] for n in family.notifications.find({"event_id": assessment["id"]}))


def test_an_adult_riders_guardians_are_told_of_an_assessment_until_the_rider_takes_over_the_billing(
        client, family, minors_policy):
    """Turning 18 changes only the messages between a rider and their trainer (core/rider_billing). Only the guardians
    are told of an assessment, as for a minor: a rider's own login gets no notice of one, before 18 or after."""
    _past_18(family, "guardian_ra", "stranger_ra")
    signed = ok(record(client, "fam-18-1", rider="r_adult"))
    assert _told(family, signed) == ["guardian_ra", "stranger_ra"]
    note = family.notifications.find_one({"event_id": signed["id"], "user_id": "stranger_ra"})
    assert (note["title"], note["link"]) == ("An assessment of Ada was signed", "/my-assessments/r_adult")
    assert read(client, "stranger_ra", "r_adult").status_code == 200  # the link opens for whoever is told
    base._ada_pays(family, "guardian_ra")  # one guardian still pays part
    base._ada_pays(family, "rider_ra")     # and the rider takes over the billing
    fixed = ok(base.correct(client, signed, "fam-18-2", reason="Recheck", ratings=rate(3, "developing")))
    assert _told(family, fixed) == ["guardian_ra"]
    assert read(client, "stranger_ra", "r_adult").status_code == 404
    assert _held(family) == []  # an adult rider's notice never waits for a guardian


def test_a_manager_who_is_an_adult_riders_guardian_reads_as_family_until_the_rider_takes_over_the_billing(client, family):
    """Barn staff reach every rider of the barn, so on this page only their standing as a guardian decides."""
    _past_18(family, "manager_ra")
    ok(record(client, "fam-18-6", rider="r_adult"))
    assert ok(read(client, "manager_ra", "r_adult"))["reader"] == "guardian"
    base._ada_pays(family, "rider_ra")  # the rider takes over the billing, and this guardian pays nothing
    refused = read(client, "manager_ra", "r_adult")
    assert (refused.status_code, refused.json().get("detail")) == (404, "Rider not found")


def test_when_who_pays_cannot_be_read_an_adults_guardian_is_not_told_and_the_assessment_stands(
        client, family, monkeypatch, minors_policy):
    _past_18(family, "guardian_ra")
    restore = _who_pays_unreadable(monkeypatch)
    signed = ok(record(client, "fam-18-3", rider="r_adult"))
    fixed = ok(base.correct(client, signed, "fam-18-4", reason="Recheck", ratings=rate(3, "developing")))
    assert _told(family, signed) == _told(family, fixed) == [] and _held(family) == []
    assert family.audit_log.count_documents({"action": "rider_assessment.guardian_notice_failed",
                                             "resource_id": {"$in": [signed["id"], fixed["id"]]}}) == 2
    restore()
    again = ok(base.correct(client, fixed, "fam-18-5", reason="Again", ratings=rate(3)))
    assert _told(family, again) == ["guardian_ra"]


def test_an_adult_riders_guardian_links_pass_only_while_that_guardian_acts_for_them(family, monkeypatch):
    """rider_assessments._guardian_links on its own: what every assessment and lesson notice to a guardian starts from."""
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import rider_assessments

    def links(rider="r_adult"):
        async def run():
            mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
            try:
                store = mongo[family.name]
                found = await rider_assessments._guardian_links(store, await store.riders.find_one({"id": rider}, {"_id": 0}))
                return sorted((link["id"], reason) for link, reason in found)
            finally:
                mongo.close()
        return asyncio.run(run())
    assert links() == []
    _past_18(family, "guardian_ra", "stranger_ra")
    family.guardian_links.insert_one({  # a second link of the same guardian, which doesn't stand
        "id": "gl_ada_a", "barn_id": BARN, "guardian_user_id": "guardian_ra", "student_profile_id": "s_adult",
        "status": "active", "consent_status": "revoked", "authority_scopes": ["LESSON_PARTICIPATION"]})
    second, = [reason for link, reason in links() if link == "gl_ada_a"]
    assert second is not None
    assert links() == [("gl_ada_a", second), ("gl_ada_guardian_ra", None), ("gl_ada_stranger_ra", None)]
    unread = rider_assessments.WHO_PAYS_UNREAD
    restore = _who_pays_unreadable(monkeypatch)
    # The link that doesn't stand never hides that this guardian may still have to be told.
    assert links() == [("gl_ada_a", unread), ("gl_ada_guardian_ra", unread), ("gl_ada_stranger_ra", unread)]
    assert links("r_minor") == [("gl", None)]  # a minor's guardian never waits on who pays
    restore()
    base._ada_pays(family, "guardian_ra")
    base._ada_pays(family, "rider_ra")
    assert links() == [("gl_ada_a", second), ("gl_ada_guardian_ra", None)]
    family.guardian_links.update_one({"id": "gl_ada_guardian_ra"}, {"$set": {"status": "suspended"}})
    assert links() == []  # no link of theirs stands: they are left out, not told why


def _lapse(family):
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "revoked"}})


def _held(family):
    return list(family.rider_assessment_held_notices.find({}))


def test_management_corrects_a_lapsed_minors_record_and_the_notice_waits_for_a_verified_link(client, family):
    """Founder C34 (2 Nov): management may correct; the correction is logged; the guardian notice is held and sent
    once a link is verified again; new assessments still need a current verified link."""
    row = ok(record(client, "fam-lap-1", rider="r_minor", user="manager_ra"))
    taught = ok(record(client, "fam-lap-2", rider="r_minor", user="trainer_teach", day=base.YESTERDAY))
    assert len(_notices(family)) == 2
    _lapse(family)
    stale = base.correct(client, taught, "fam-lap-3", user="trainer_teach", reason="Recheck", ratings=rate(3, "developing"))
    assert stale.status_code == 409 and base.code(stale) == "guardian_link_required"  # only management may
    assert base.code(record(client, "fam-lap-4", rider="r_minor", user="manager_ra")) == "guardian_link_required"  # new: still not
    fixed = ok(base.correct(client, row, "fam-lap-5", user="manager_ra", reason="Wrong horse noted", ratings=rate(3, "developing")))
    assert fixed["version"] == 2 and fixed["guardian_link_lapsed"] is True and fixed["assessor_basis"] == "management"
    logged = family.audit_log.find_one({"action": "rider_assessment.corrected", "resource_id": fixed["id"]})
    assert logged and logged["metadata"]["guardian_link_lapsed"] is True
    assert family.audit_log.find_one({"action": "rider_assessment.guardian_notice_held", "resource_id": fixed["id"]})
    assert len(_notices(family)) == 2 and [h["assessment_id"] for h in _held(family)] == [fixed["id"]]  # held, not sent
    again = ok(base.correct(client, fixed, "fam-lap-6", user="manager_ra", reason="And the date", ratings=rate(3, "not_shown")))
    assert [h["assessment_id"] for h in _held(family)] == [again["id"]]  # one held notice per record: the latest
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    assert len(_notices(family)) == 2 and _held(family)[0]["released_at"] is None  # still no verified link
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})  # verified again (a path with no hook)
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    told = [n for n in _notices(family) if n["event_id"] == again["id"]]
    assert len(told) == 1 and told[0]["title"] == "An assessment of Tia was corrected"
    assert _held(family)[0]["released_at"] and not [n for n in _notices(family) if n["event_id"] == fixed["id"]]
    assert family.audit_log.find_one({"action": "rider_assessment.guardian_notice_released", "resource_id": again["id"]})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    assert len([n for n in _notices(family) if n["event_id"] == again["id"]]) == 1  # told once
    plain = ok(base.correct(client, again, "fam-lap-7", user="manager_ra", reason="Verified now", ratings=rate(3)))
    assert "guardian_link_lapsed" not in plain and len([n for n in _notices(family) if n["event_id"] == plain["id"]]) == 1


def test_a_held_notice_is_sent_when_a_link_restriction_is_lifted(client, family):
    row = ok(record(client, "fam-lift-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    fixed = ok(base.correct(client, row, "fam-lift-2", user="manager_ra", reason="Recheck", ratings=rate(3, "developing")))
    assert _held(family) and not [n for n in _notices(family) if n["event_id"] == fixed["id"]]
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active", "restricted_scopes": ["LESSON_PARTICIPATION"]}})
    lifted = client.post("/api/student-profiles/s_minor/guardian-links/gl/restrict/lift", headers=fh("manager_ra"),
                         json={"reason": "Custody order reviewed"})
    assert lifted.status_code == 200, lifted.text
    assert len([n for n in _notices(family) if n["event_id"] == fixed["id"]]) == 1 and _held(family)[0]["released_at"]


def test_a_held_notice_is_sent_by_the_next_record_once_a_link_is_verified(client, family):
    row = ok(record(client, "fam-next-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    fixed = ok(base.correct(client, row, "fam-next-2", user="manager_ra", reason="Recheck", ratings=rate(3, "developing")))
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    ok(record(client, "fam-next-3", rider="r_minor", user="manager_ra", day=base.YESTERDAY))
    assert len([n for n in _notices(family) if n["event_id"] == fixed["id"]]) == 1 and _held(family)[0]["released_at"]


def test_a_held_notice_is_sent_when_a_new_guardian_link_is_made(client, family):
    row = ok(record(client, "fam-new-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    fixed = ok(base.correct(client, row, "fam-new-2", user="manager_ra", reason="Recheck", ratings=rate(3, "developing")))
    made = client.post("/api/student-profiles/s_minor/guardian-links", headers=fh("manager_ra"),
                       json={"guardian_user_id": "guardian_ra", "relationship": "parent"})
    assert made.status_code == 200, made.text
    assert len([n for n in _notices(family) if n["event_id"] == fixed["id"]]) == 1 and _held(family)[0]["released_at"]


def test_a_replayed_older_correction_never_brings_back_an_earlier_held_version(client, family):
    row = ok(record(client, "fam-rep-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    body = {"reason": "First", "ratings": rate(3, "developing")}
    v2 = ok(base.correct(client, row, "fam-rep-2", user="manager_ra", **body))
    v3 = ok(base.correct(client, v2, "fam-rep-3", user="manager_ra", reason="Second", ratings=rate(3, "not_shown")))
    assert ok(base.correct(client, row, "fam-rep-2", user="manager_ra", **body))["id"] == v2["id"]  # a replay of v2's request
    assert [(h["assessment_id"], h["version"]) for h in _held(family)] == [(v3["id"], 3)]


def test_a_held_version_superseded_by_a_told_correction_is_closed_not_sent(client, family):
    row = ok(record(client, "fam-sup-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    v2 = ok(base.correct(client, row, "fam-sup-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})  # verified again, no hook ran
    v3 = ok(base.correct(client, v2, "fam-sup-3", user="manager_ra", reason="Told", ratings=rate(3, "not_shown")))
    assert "guardian_link_lapsed" not in v3
    told = {n["event_id"] for n in _notices(family)}
    assert v3["id"] in told and v2["id"] not in told  # the guardian hears of the current record, once
    held = _held(family)[0]
    assert held["released_at"] and held["outcome"] == "superseded"


def test_a_later_correction_never_told_is_the_one_sent_when_the_held_row_is_released(client, family, monkeypatch):
    from core import rider_assessments
    row = ok(record(client, "fam-unt-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    v2 = ok(base.correct(client, row, "fam-unt-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    real_hold = rider_assessments._hold

    async def lost(*args, **kwargs):  # v3's hold never lands (a failed notice step, no retry)
        return False
    monkeypatch.setattr(rider_assessments, "_hold", lost)
    v3 = ok(base.correct(client, v2, "fam-unt-3", user="manager_ra", reason="Lost", ratings=rate(3, "not_shown")))
    monkeypatch.setattr(rider_assessments, "_hold", real_hold)
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    told = [n["event_id"] for n in _notices(family) if n["event_id"] in (v2["id"], v3["id"])]
    assert told == [v3["id"]] and _held(family)[0]["outcome"] == "superseded"  # the current record, told once


def test_a_reinstated_guardian_is_told_once_their_account_is_active(client, family):
    """The account-reinstatement hook (Reliability's reactivate_user calls this, lead 2 Nov)."""
    import asyncio
    import motor.motor_asyncio
    import os
    from core import rider_assessments

    def release(guardian="guardian_ra"):
        async def go():
            c = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
            try:
                return await rider_assessments.release_held_notices_for_guardian(  # the reactivating platform admin
                    c[family.name], {"id": "platform_ra", "role": "admin", "platform_role": "super_admin"}, guardian)
            finally:
                c.close()
        return asyncio.run(go())
    row = ok(record(client, "fam-rein-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    fixed = ok(base.correct(client, row, "fam-rein-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.users.update_one({"id": "guardian_ra"}, {"$set": {"account_status": "suspended"}})
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    assert _held(family)[0]["state"] == "waiting_no_guardian"
    assert release() == 0 and fixed["id"] not in {n["event_id"] for n in _notices(family)}  # still suspended: nothing
    family.users.update_one({"id": "guardian_ra"}, {"$set": {"account_status": "active"}})  # reactivated
    family.guardian_links.update_one({"id": "gl"}, {"$unset": {"barn_id": ""}})
    assert release() == 0  # a link with no barn and no proof of its barn never stands, so it tells no one
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"migration_verified_barn_id": BARN}})  # a proven legacy link
    assert release("stranger_ra") == 0  # someone else's reactivation never releases this student's notices
    assert fixed["id"] not in {n["event_id"] for n in _notices(family)}
    assert release() == 1
    assert [n["event_id"] for n in _notices(family) if n["event_id"] == fixed["id"]] == [fixed["id"]]
    assert release() == 0 and len([n for n in _notices(family) if n["event_id"] == fixed["id"]]) == 1  # a retry: nothing new


def test_a_release_that_still_reaches_no_one_writes_no_skip_audit_per_read(client, family):
    row = ok(record(client, "fam-quiet-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    fixed = ok(base.correct(client, row, "fam-quiet-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.users.update_one({"id": "guardian_ra"}, {"$set": {"account_status": "suspended"}})
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    skips = lambda: family.audit_log.count_documents({"action": "rider_assessment.guardian_notice_skipped",  # noqa: E731
                                                      "resource_id": fixed["id"]})
    before = skips()
    for _ in range(2):
        ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    held = _held(family)[0]  # lead (2 Nov): a link stands but no guardian can be told: parked, never closed
    assert skips() == before and held["released_at"] is None and held["state"] == "waiting_no_guardian"
    assert fixed["id"] not in {n["event_id"] for n in _notices(family)}
    family.users.update_one({"id": "guardian_ra"}, {"$set": {"account_status": "active"}})  # reinstated
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    assert _held(family)[0]["released_at"] is None  # a read never looks at a parked row again
    lifted = client.post("/api/student-profiles/s_minor/guardian-links/gl/restrict/lift", headers=fh("manager_ra"),
                         json={"reason": "Account reinstated"})  # a link trigger does
    assert lifted.status_code == 200, lifted.text
    assert [n["event_id"] for n in _notices(family) if n["event_id"] == fixed["id"]] == [fixed["id"]]
    released = _held(family)[0]
    assert released["outcome"] == "sent" and "state" not in released and "waiting_since" not in released


def test_a_later_held_correction_unparks_its_record(client, family):
    row = ok(record(client, "fam-unpark-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    v2 = ok(base.correct(client, row, "fam-unpark-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.users.update_one({"id": "guardian_ra"}, {"$set": {"account_status": "suspended"}})
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    assert _held(family)[0]["state"] == "waiting_no_guardian"
    _lapse(family)
    v3 = ok(base.correct(client, v2, "fam-unpark-3", user="manager_ra", reason="Again", ratings=rate(3, "not_shown")))
    held = _held(family)[0]
    assert held["assessment_id"] == v3["id"] and "state" not in held and "waiting_since" not in held
    family.users.update_one({"id": "guardian_ra"}, {"$set": {"account_status": "active"}})
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))  # a read sees it again, and sends it
    released = _held(family)[0]
    assert released["outcome"] == "sent" and "state" not in released and v3["id"] in {n["event_id"] for n in _notices(family)}


def _protected_report(family, about="guardian_ra"):
    family.safeguarding_reports.insert_one({"id": "sg_1", "barn_id": BARN, "student_profile_id": "s_minor", "status": "open",
                                            "guardian_notice_exception": True, "about_user_id": about})


@pytest.mark.parametrize("outcome,sends", [("substantiated", False), ("referred_externally", False), ("withdrawn", True),
                                           ("unsubstantiated", True)])
def test_only_a_clearing_report_close_sends_the_parked_notice(client, family, outcome, sends):
    """Founder C48 (2 Nov, "Only if cleared"): only an unsubstantiated or withdrawn close lets the guardian back in."""
    _protected_report(family)
    row = ok(record(client, "fam-cls-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    fixed = ok(base.correct(client, row, "fam-cls-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    assert _held(family)[0]["state"] == "waiting_no_guardian"
    family.safeguarding_reports.update_one({"id": "sg_1"}, {"$set": {"reported_by_user_id": "owner_ra"}})
    closed = client.post("/api/safeguarding/reports/sg_1/close", headers=fh("manager_ra"), json={"outcome": outcome, "note": "Done"})
    assert closed.status_code == 200, closed.text
    told = fixed["id"] in {n["event_id"] for n in _notices(family)}
    assert told is sends and (_held(family)[0]["released_at"] is not None) is sends


def _close_report(family, outcome, **extra):
    family.safeguarding_reports.update_one({"id": "sg_1"}, {"$set": {"status": "closed", "outcome": outcome, **extra}})


@pytest.mark.parametrize("outcome", ["substantiated", "referred_externally"])
def test_a_guardian_a_substantiated_or_referred_report_names_stays_withheld(client, family, outcome):
    """Founder C48: closed but not cleared keeps the guardian out (safeguarding.notice_cases, Comms #962)."""
    _protected_report(family)
    _close_report(family, outcome)
    row = ok(record(client, "fam-c48-1", rider="r_minor", user="manager_ra"))  # a new notice
    assert row["id"] not in {n["event_id"] for n in _notices(family)}
    _lapse(family)
    fixed = ok(base.correct(client, row, "fam-c48-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active", "restricted_scopes": ["EVENT_SIGNUP"]}})
    lifted = client.post("/api/student-profiles/s_minor/guardian-links/gl/restrict/lift", headers=fh("manager_ra"),
                         json={"reason": "Reviewed"})  # a link trigger, after the report closed
    assert lifted.status_code == 200, lifted.text
    assert fixed["id"] not in {n["event_id"] for n in _notices(family)} and _held(family)[0]["released_at"] is None


@pytest.mark.parametrize("cleared", ["withdrawn", "unsubstantiated", "restored"])
def test_a_cleared_or_restored_guardian_is_told_again(client, family, cleared):
    _protected_report(family)
    if cleared == "restored":
        _close_report(family, "substantiated", guardian_restored_at="2026-11-02T12:00:00+00:00")  # a lead restored them
    else:
        _close_report(family, cleared)
    row = ok(record(client, "fam-clr-1", rider="r_minor", user="manager_ra"))
    assert row["id"] in {n["event_id"] for n in _notices(family)}


def test_when_the_closed_report_read_fails_no_one_is_told(client, family, monkeypatch):
    from core import safeguarding

    async def down(*args, **kwargs):
        raise RuntimeError("reports unreadable")
    monkeypatch.setattr(safeguarding, "notice_cases", down)   # C48: the one read that decides open and closed reports
    row = ok(record(client, "fam-c48d-1", rider="r_minor", user="manager_ra"))
    assert row["id"] not in {n["event_id"] for n in _notices(family)}
    failed = family.audit_log.find_one({"action": "rider_assessment.guardian_notice_failed", "resource_id": row["id"]})
    assert failed and failed["metadata"]["stage"] == "guardian_notice_exceptions"


def test_a_guardian_an_open_protected_report_names_is_never_told(client, family):
    """HLF-115 (lead review of #935): neither an ordinary notice nor a released one reaches that guardian."""
    _protected_report(family)
    row = ok(record(client, "fam-sg-1", rider="r_minor", user="manager_ra"))
    assert row["id"] not in {n["event_id"] for n in _notices(family)}
    # C48 (lead review): filed under the report, with no guardian or student id, not as an assessment skip.
    held = family.audit_log.find_one({"action": "safeguarding.guardian_notice_held"})
    assert held and held["resource_id"] == "sg_1" and held["metadata"] == {"held": 1}
    assert not family.audit_log.find_one({"action": "rider_assessment.guardian_notice_skipped", "resource_id": row["id"]})
    _lapse(family)
    fixed = ok(base.correct(client, row, "fam-sg-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    held = _held(family)[0]
    assert held["state"] == "waiting_no_guardian" and fixed["id"] not in {n["event_id"] for n in _notices(family)}
    family.safeguarding_reports.update_one({"id": "sg_1"}, {"$set": {"reported_by_user_id": "owner_ra"}})
    closed = client.post("/api/safeguarding/reports/sg_1/close", headers=fh("manager_ra"),
                         json={"outcome": "unsubstantiated", "note": "Reviewed"})
    assert closed.status_code == 200, closed.text  # the report closing looks at the parked row again
    assert [n["event_id"] for n in _notices(family) if n["event_id"] == fixed["id"]] == [fixed["id"]]
    assert _held(family)[0]["outcome"] == "sent"


@pytest.mark.parametrize("unsound", [{"disputed": True}, {"suspended": True}, {"restricted_scopes": ["EVENT_SIGNUP"]},
                                     {"expires_at": "not a date"}], ids=["disputed", "suspended", "other-scope", "bad-expiry"])
def test_a_link_that_does_not_stand_releases_nothing_and_takes_no_new_record(client, family, unsound):
    row = ok(record(client, "fam-uns-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    fixed = ok(base.correct(client, row, "fam-uns-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active", **unsound}})  # reactivated, but not sound
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    assert _held(family)[0]["released_at"] is None and fixed["id"] not in {n["event_id"] for n in _notices(family)}
    assert base.code(record(client, "fam-uns-3", rider="r_minor", user="manager_ra")) == "guardian_link_required"


def test_a_guardian_whose_own_link_does_not_stand_is_not_told_while_another_is(client, family):
    family.guardian_links.insert_one({"id": "gl_two", "barn_id": BARN, "guardian_user_id": "stranger_ra", "student_profile_id": "s_minor",
                                      "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"],
                                      "restricted_scopes": ["EVENT_SIGNUP"]})  # restricted elsewhere: it does not stand
    row = ok(record(client, "fam-own-1", rider="r_minor", user="manager_ra"))
    assert row["id"] in {n["event_id"] for n in _notices(family)}  # the sound guardian is told
    assert not _notices(family, "stranger_ra")


def test_when_the_protected_report_check_fails_no_one_is_told_and_the_lapsed_notice_still_waits(client, family, monkeypatch):
    from core import safeguarding

    async def down(*args, **kwargs):
        raise RuntimeError("reports unreadable")
    row = ok(record(client, "fam-down-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    readable_cases = safeguarding.notice_cases
    # C48: the withheld set and the cases are one read. The release tolerates it failing (its audit row then names
    # no guardian), so the retry below really reaches notify_guardians with fresh=False.
    monkeypatch.setattr(safeguarding, "notice_cases", down)
    signed = ok(record(client, "fam-down-0", rider="r_adult"))  # an adult: no guardian path at all, unaffected
    assert signed["version"] == 1
    fixed = ok(base.correct(client, row, "fam-down-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    assert [h["assessment_id"] for h in _held(family)] == [fixed["id"]]  # held although the check failed
    failed = family.audit_log.find_one({"action": "rider_assessment.guardian_notice_failed", "resource_id": fixed["id"]})
    assert failed and failed["metadata"]["stage"] == "guardian_notice_exceptions"
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    held = _held(family)[0]
    assert held["released_at"] is None and fixed["id"] not in {n["event_id"] for n in _notices(family)}  # waits, untold
    assert family.audit_log.count_documents({"action": "rider_assessment.guardian_notice_failed",
                                             "resource_id": fixed["id"]}) == 1  # the retry wrote no second one
    monkeypatch.setattr(safeguarding, "notice_cases", readable_cases)
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    assert [n["event_id"] for n in _notices(family) if n["event_id"] == fixed["id"]] == [fixed["id"]]  # told once readable


def test_a_siblings_guardian_never_counts_for_this_rider(client, family):
    row = ok(record(client, "fam-sib-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    fixed = ok(base.correct(client, row, "fam-sib-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.student_profiles.insert_one({"id": "s_sib", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    family.guardian_links.insert_one({"id": "gl_sib", "barn_id": BARN, "guardian_user_id": "stranger_ra", "student_profile_id": "s_sib",
                                      "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    assert _held(family)[0]["released_at"] is None
    assert not _notices(family, "stranger_ra") and fixed["id"] not in {n["event_id"] for n in _notices(family)}


@pytest.mark.parametrize("field", ["date", "horse_id", "lesson_id"])
def test_a_lapsed_correction_changes_ratings_and_notes_only(client, family, field):
    """Lead ruling under C34 (2 Nov): a new day, horse or lesson would be a new assessment, which needs a verified link."""
    # Values are read at run time, never in the parametrize ids.
    change = {"date": {"date": base.YESTERDAY}, "horse_id": {"horse_id": "h_two"}, "lesson_id": {"lesson_id": None}}[field]
    with_lesson = {"lesson_id": "l_minor", "day": base.YESTERDAY} if field == "lesson_id" else {}  # the minor's lesson
    row = ok(record(client, "fam-ro-1", rider="r_minor", user="manager_ra", **with_lesson))
    _lapse(family)
    refused = base.correct(client, row, "fam-ro-2", user="manager_ra", reason="Moved", ratings=rate(3, "developing"), **change)
    assert refused.status_code == 409 and base.code(refused) == "lapsed_correction_ratings_only"
    assert ok(base.correct(client, row, "fam-ro-3", user="manager_ra", reason="Ratings",
                           ratings=rate(3, "developing", **{"0": "Rushed"})))["version"] == 2


def test_a_held_notice_is_sent_when_an_archived_profile_is_made_current_and_a_reopened_row_drops_its_outcome(client, family):
    row = ok(record(client, "fam-arch-1", rider="r_minor", user="manager_ra"))
    family.student_profiles.update_one({"id": "s_minor"}, {"$set": {"status": "archived"}})
    fixed = ok(base.correct(client, row, "fam-arch-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    assert fixed["guardian_link_lapsed"] is True and _held(family)
    made = client.patch("/api/student-profiles/s_minor/status", headers=fh("manager_ra"), json={"status": "draft"})
    assert made.status_code == 200, made.text
    assert [n["event_id"] for n in _notices(family) if n["event_id"] == fixed["id"]] == [fixed["id"]]
    assert _held(family)[0]["outcome"] == "sent"
    _lapse(family)
    ok(base.correct(client, fixed, "fam-arch-3", user="manager_ra", reason="Again", ratings=rate(3, "not_shown")))
    reopened = _held(family)[0]
    assert reopened["released_at"] is None and "outcome" not in reopened and "state" not in reopened


def test_a_held_notice_for_a_rider_who_is_now_an_adult_is_closed(client, family):
    row = ok(record(client, "fam-adult-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    fixed = ok(base.correct(client, row, "fam-adult-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.riders.update_one({"id": "r_minor"}, {"$set": {"minor_status": "adult"}})
    family.student_profiles.update_one({"id": "s_minor"}, {"$set": {"minor_status": "adult"}})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    held = _held(family)[0]
    assert held["released_at"] and held["outcome"] == "rider_adult" and fixed["id"] not in {n["event_id"] for n in _notices(family)}


def _tia_pays(family, payer):
    family.billing_responsibilities.insert_one({
        "id": f"br_{payer}", "barn_id": BARN, "payer_user_id": payer, "rider_id": "r_minor", "student_profile_id": None,
        "horse_id": None, "status": "active", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01",
        "effective_through": None})


@pytest.mark.parametrize("taken_over", [False, True])
def test_a_notice_held_before_18_goes_to_a_guardian_who_still_acts_for_the_rider(client, family, monkeypatch, taken_over):
    """It waited for a verified link. Verified again after the rider turned 18, that guardian is told, unless the rider has
    taken over the billing: then the notice is closed. While who pays can't be read, it goes on waiting."""
    row = ok(record(client, "fam-18-h1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    fixed = ok(base.correct(client, row, "fam-18-h2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    for collection, wanted in ((family.riders, "r_minor"), (family.student_profiles, "s_minor")):
        collection.update_one({"id": wanted}, {"$set": {"minor_status": "adult"}})
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    if taken_over:
        _tia_pays(family, "minor_ra")
    restore = _who_pays_unreadable(monkeypatch)
    look = lambda: ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    look()
    held, = _held(family)
    assert held["released_at"] is None and _told(family, fixed) == []
    restore()
    look()
    look()
    held, = _held(family)
    assert held["released_at"] and held["outcome"] == ("rider_adult" if taken_over else "sent")
    assert _told(family, fixed) == ([] if taken_over else ["guardian_ra"])


def test_a_release_that_fails_never_fails_the_guardian_link_change_and_another_barns_rows_wait(client, family, monkeypatch):
    from core import rider_assessments
    row = ok(record(client, "fam-fail-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    ok(base.correct(client, row, "fam-fail-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.rider_assessment_held_notices.insert_one({"_id": "elsewhere", "assessment_id": row["id"], "rider_id": "r_minor",
                                                     "barn_id": "barn_ra_other", "version": 9, "released_at": None})

    async def broken(*args, **kwargs):
        raise RuntimeError("release down")
    working = rider_assessments.release_held_notices_for_student
    monkeypatch.setattr(rider_assessments, "release_held_notices_for_student", broken)
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active", "restricted_scopes": ["LESSON_PARTICIPATION"]}})
    lifted = client.post("/api/student-profiles/s_minor/guardian-links/gl/restrict/lift", headers=fh("manager_ra"),
                         json={"reason": "Reviewed"})
    assert lifted.status_code == 200, lifted.text
    monkeypatch.setattr(rider_assessments, "release_held_notices_for_student", working)
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))  # the lazy release catches up
    rows = {h["_id"]: h for h in _held(family)}
    assert rows["elsewhere"]["released_at"] is None and all(h["released_at"] for k, h in rows.items() if k != "elsewhere")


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
    # A planted row holds the notice's id under the collection's own unique index (notifications.NOTIFICATION_ID_INDEX,
    # built at startup; built here too in case this database was emptied), so the notice's write fails.
    from notifications import NOTIFICATION_ID_INDEX
    family.notifications.create_index("id", unique=True, name=NOTIFICATION_ID_INDEX)
    family.notifications.insert_one({"_id": "planted", "id": "rider-assessment-signed-ras_blocked-guardian_ra"})
    try:
        row = ok(record(client, "fam-f-1", rider="r_minor", user="manager_ra"))
        assert row["id"] == "ras_blocked" and family.rider_assessments.count_documents({"id": "ras_blocked"}) == 1
        assert family.audit_log.count_documents({"action": "rider_assessment.guardian_notice_failed", "resource_id": "ras_blocked"}) == 1
        assert _notices(family) == []
    finally:  # the unique index stays: the app builds and keeps it
        family.notifications.delete_many({})
    ok(record(client, "fam-f-1", rider="r_minor", user="manager_ra"))  # the client retries
    assert [n["event_id"] for n in _notices(family)] == ["ras_blocked"]


GUARDIAN_LINK = {"barn_id": BARN, "student_profile_id": "s_minor", "status": "active", "consent_status": "granted",
                 "authority_scopes": ["LESSON_PARTICIPATION"]}


def test_staff_keep_their_family_rights_and_only_as_family(client, family):
    """Lead, 31 Oct (b): the relation proven directly, whatever the barn role; never the staff view."""
    family.guardian_links.insert_one({**GUARDIAN_LINK, "id": "gl_mgr", "guardian_user_id": "manager_ra"})
    family.student_profiles.insert_one({"id": "s_tf", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "trainer_free"})
    family.riders.insert_one({"id": "r_tf", "barn_id": BARN, "full_name": "Tess", "student_profile_id": "s_tf", "minor_status": "adult",
                              "trainer_id": "trainer_ra"})
    family.guardian_links.insert_one({**GUARDIAN_LINK, "id": "gl_teach", "guardian_user_id": "trainer_teach", "status": "pending"})
    row = ok(record(client, "fam-s-1", rider="r_minor", user="owner_ra", ratings=rate(3, "developing", **{"1": "Rushed"})))
    ok(record(client, "fam-s-2", rider="r_tf", user="trainer_ra"))
    # 1. A manager who is a verified guardian reads the full family record, and is told of the signature.
    mine = ok(read(client, "manager_ra", "r_minor"))
    assert mine["reader"] == "guardian" and mine["assessments"][0]["criteria"][1]["note"] == "Rushed"
    assert [n["event_id"] for n in _notices(family, "manager_ra")] == [row["id"]]  # the notice and the record agree
    # 2. A staff trainer who rides reads their own view.
    assert ok(read(client, "trainer_free", "r_tf"))["reader"] == "rider"
    # 3. A pending guardian link reads nothing, and is told nothing.
    assert read(client, "trainer_teach", "r_minor").status_code == 404 and _notices(family, "trainer_teach") == []
    # 4. The staff route still refuses family by identity: no staff view, no assessing their own child.
    assert client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")).status_code == 403
    assert record(client, "fam-s-3", rider="r_minor", user="manager_ra").status_code == 403
    assert client.get("/api/riders/r_tf/assessments", headers=fh("trainer_free")).status_code == 403
    # Staff with no family relation read nothing here.
    assert read(client, "groom_ra", "r_minor").status_code == 404


def test_a_guardian_who_could_not_open_the_record_is_not_told(client, family):
    family.users.update_many({"id": {"$in": ["stranger_ra", "payer_ra"]}}, {"$set": {"account_status": "active"}})
    family.guardian_links.insert_many([
        {**GUARDIAN_LINK, "id": "gl_off", "guardian_user_id": "payer_ra"},
        {**GUARDIAN_LINK, "id": "gl_quiet", "guardian_user_id": "stranger_ra", "restricted_workflows": ["messaging"]},
        {**GUARDIAN_LINK, "id": "gl_ghost", "guardian_user_id": "nobody_ra"}])
    family.users.update_one({"id": "payer_ra"}, {"$set": {"account_status": "disabled"}})
    row = ok(record(client, "fam-c-1", rider="r_minor", user="manager_ra"))
    ok(record(client, "fam-c-1", rider="r_minor", user="manager_ra"))  # a replay audits no skip again
    assert [n["user_id"] for n in family.notifications.find({"event_id": row["id"]})] == ["guardian_ra"]
    skips = {a["metadata"]["guardian_user_id"]: a["metadata"]["reason"]
             for a in family.audit_log.find({"action": "rider_assessment.guardian_notice_skipped", "resource_id": row["id"]})}
    assert skips == {"payer_ra": "account_unavailable", "stranger_ra": "communication_restricted", "nobody_ra": "account_unavailable"}
    assert family.audit_log.count_documents({"action": "rider_assessment.guardian_notice_skipped", "resource_id": row["id"]}) == 3


def test_with_two_links_for_one_guardian_the_notice_follows_the_read(client, family):
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"suspended_at": "2026-10-30T00:00:00Z"}})
    family.guardian_links.insert_one({**GUARDIAN_LINK, "id": "gl_second", "guardian_user_id": "guardian_ra"})
    row = ok(record(client, "fam-d-1", rider="r_minor", user="manager_ra"))
    told = bool(list(family.notifications.find({"event_id": row["id"], "user_id": "guardian_ra"})))
    assert told == (read(client, "guardian_ra", "r_minor").status_code == 200)


def test_a_notice_step_that_fails_keeps_the_signatures_audit(client, family, monkeypatch):
    """Review finding: the signing audit is written first, and the notice step never raises."""
    from core import rider_assessments as ra

    async def broken(*args, **kwargs):
        raise RuntimeError("database away")
    monkeypatch.setattr(ra, "_notify", broken)
    row = ok(record(client, "fam-x-1", rider="r_minor", user="manager_ra"))
    assert family.audit_log.count_documents({"action": "rider_assessment.signed", "resource_id": row["id"]}) == 1
    failed = family.audit_log.find_one({"action": "rider_assessment.guardian_notice_failed", "resource_id": row["id"]})
    assert failed and failed["metadata"]["stage"] == "recipients"



def test_the_staff_family_path_keeps_the_workspaces_own_limits(client, family):
    family.guardian_links.insert_one({**GUARDIAN_LINK, "id": "gl_mgr", "guardian_user_id": "manager_ra"})
    ok(record(client, "fam-l-1", rider="r_minor", user="owner_ra"))
    assert ok(read(client, "manager_ra", "r_minor"))["reader"] == "guardian"
    family.riders.update_one({"id": "r_minor"}, {"$set": {"status": "archived"}})
    assert read(client, "manager_ra", "r_minor").status_code == 404
    family.riders.update_one({"id": "r_minor"}, {"$unset": {"status": ""}})
    family.barns.update_one({"id": BARN}, {"$set": {"status": "disabled"}})
    assert read(client, "manager_ra", "r_minor").status_code == 403


def test_own_login_is_proven_the_same_way_on_both_paths(client, family):
    """Review findings: a profile's user_id is no reading identity, and a profile no longer in use is no one's."""
    ok(record(client, "fam-o-1", rider="r_adult"))
    family.student_profiles.update_one({"id": "s_adult"}, {"$set": {"user_id": "groom_ra"}})
    assert read(client, "groom_ra", "r_adult").status_code == 404
    family.student_profiles.insert_one({"id": "s_tf", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "trainer_free",
                                        "status": "archived"})
    family.riders.insert_one({"id": "r_tf", "barn_id": BARN, "full_name": "Tess", "student_profile_id": "s_tf", "minor_status": "adult"})
    assert read(client, "trainer_free", "r_tf").status_code == 404


def test_a_guardian_whose_login_is_switched_off_is_not_told(client, family):
    family.users.update_one({"id": "guardian_ra"}, {"$set": {"disabled": True}})
    row = ok(record(client, "fam-dis-1", rider="r_minor", user="manager_ra"))
    assert not list(family.notifications.find({"event_id": row["id"]}))



def test_a_protected_reports_held_and_released_notices_are_hidden_from_its_reporter(client, family):
    """C48 (lead review): the held and released rows of a guardian a report withholds are safeguarding rows
    under that report, so /audit-logs never tells its reporter that the guardian stayed withheld, or when the
    guardian was let back in. An uninvolved lead still reads them."""
    _protected_report(family)
    family.safeguarding_reports.update_one({"id": "sg_1"}, {"$set": {"reported_by_user_id": "manager_ra"}})
    row = ok(record(client, "fam-sgr-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    ok(base.correct(client, row, "fam-sgr-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    closed = client.post("/api/safeguarding/reports/sg_1/close", headers=fh("platform_ra"), json={"outcome": "withdrawn", "note": "Done"})
    assert closed.status_code == 200, closed.text
    released = family.audit_log.find_one({"action": "safeguarding.guardian_notice_released"})
    assert released and released["resource_id"] == "sg_1" and set(released["metadata"]) == {"outcome", "guardians"}
    assert "guardian_ra" not in str(released) and "s_minor" not in str(released)

    def notice_rows(user):
        r = client.get("/api/audit-logs", headers=fh(user), params={"limit": 200})
        assert r.status_code == 200, r.text
        return {i["action"] for i in r.json()["items"]
                if i["action"].startswith("safeguarding.guardian_notice") or i.get("metadata", {}).get("reason") == "guardian_notice_exception"}
    assert notice_rows("manager_ra") == set()
    assert notice_rows("platform_ra") == {"safeguarding.guardian_notice_held", "safeguarding.guardian_notice_released"}


def _case_rows(client, headers):
    """The notice rows of a protected-report case this reader is served by /audit-logs."""
    r = client.get("/api/audit-logs", headers=headers, params={"limit": 200})
    assert r.status_code == 200, r.text
    return {i["action"] for i in r.json()["items"]
            if i["action"].startswith("safeguarding.guardian_notice") or "guardian_ra" in str(i.get("metadata"))}


def _uninvolved_admin(family):
    family.users.insert_one({"id": "admin_case", "email": "admin_case@example.test", "full_name": "admin_case", "role": "admin",
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult"})
    return {"Authorization": f"Bearer {create_token('admin_case', 'admin', BARN)}", "Content-Type": "application/json"}


def test_a_cases_notice_rows_reach_no_party_to_it_in_the_audit_log_or_the_export(client, family):
    """C48 (lead ruling): every notice row about a guardian in a protected-report case is a system row under the
    case (the oldest report's id). Neither the reporter who signs the assessments nor the filer of a newer report
    about the same guardian reads them, in /audit-logs or in their account export; an uninvolved admin does."""
    _protected_report(family)
    family.safeguarding_reports.update_one({"id": "sg_1"}, {"$set": {"reported_by_user_id": "manager_ra",
                                                                     "created_at": "2026-10-01T00:00:00+00:00"}})
    family.safeguarding_reports.insert_one({"id": "sg_2", "barn_id": BARN, "student_profile_id": "s_minor", "status": "open",
                                            "guardian_notice_exception": True, "about_user_id": "guardian_ra",
                                            "reported_by_user_id": "platform_ra", "created_at": "2026-10-02T00:00:00+00:00"})
    ok(record(client, "fam-case-1", rider="r_minor", user="manager_ra"))
    held = family.audit_log.find_one({"action": "safeguarding.guardian_notice_held"})
    assert held and held["resource_id"] == "sg_1" and not held.get("actor_user_id") and held["metadata"] == {"held": 1}
    admin = _uninvolved_admin(family)
    assert _case_rows(client, fh("manager_ra")) == set()           # the reporter, who also signed
    assert _case_rows(client, fh("platform_ra")) == set()          # the filer of the newer report in the same case
    assert "safeguarding.guardian_notice_held" in _case_rows(client, admin)
    exported = client.get("/api/account/export", headers=fh("manager_ra"))
    assert exported.status_code == 200, exported.text
    assert not [a for a in exported.json()["audit_log_about_me"]
                if a["action"].startswith("safeguarding.guardian_notice") or "guardian_ra" in str(a.get("metadata"))]


def test_a_release_after_a_link_is_verified_again_is_a_case_row(client, family):
    """C48 (lead ruling): a release with no report behind it (a link verified again) that reaches a guardian in a
    case is still a case row, so it never names the guardian on the assessment row."""
    _protected_report(family)
    row = ok(record(client, "fam-cl-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    ok(base.correct(client, row, "fam-cl-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.safeguarding_reports.update_one({"id": "sg_1"}, {"$set": {"status": "closed", "outcome": "withdrawn"}})
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})            # verified again
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))                # the lazy release
    released = family.audit_log.find_one({"action": "safeguarding.guardian_notice_released", "resource_id": "sg_1"})
    assert released and not released.get("actor_user_id") and "guardian_ra" not in str(released)
    assert not [a for a in family.audit_log.find({"action": "rider_assessment.guardian_notice_released"})
                if "guardian_ra" in str(a.get("metadata"))]


def test_the_full_withhold_then_restore_sequence_leaves_the_reporter_who_signs_nothing_to_read(client, family):
    """C48 (lead review): substantiated close, withheld, /restore-guardian, release, case row. The reporter, who
    also signs the assessments, reads none of it in /audit-logs or their export, and their export still holds the
    rows they wrote themselves (their report_opened)."""
    opened = client.post("/api/safeguarding/reports", headers=fh("manager_ra"), json={
        "details": "The guardian shouted at the rider after the lesson and grabbed an arm.", "about_user_id": "guardian_ra",
        "student_profile_id": "s_minor"})
    assert opened.status_code == 201 and opened.json()["guardian_notice_exception"] is True, opened.text
    rid = opened.json()["id"]
    row = ok(record(client, "fam-seq-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    ok(base.correct(client, row, "fam-seq-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))       # parked: still withheld
    assert client.post(f"/api/safeguarding/reports/{rid}/close", headers=fh("platform_ra"),
                       json={"outcome": "substantiated", "note": "Done"}).status_code == 200
    assert client.post(f"/api/safeguarding/reports/{rid}/restore-guardian", headers=fh("platform_ra")).status_code == 200
    released = family.audit_log.find_one({"action": "safeguarding.guardian_notice_released", "resource_id": rid})
    assert released and not released.get("actor_user_id")
    assert _case_rows(client, fh("manager_ra")) == set()
    logs = client.get("/api/audit-logs", headers=fh("manager_ra"), params={"limit": 200}).json()["items"]
    assert not [i for i in logs if i["action"].startswith("safeguarding.") and i.get("resource_id") == rid]   # restore, close too
    exported = client.get("/api/account/export", headers=fh("manager_ra"))
    assert exported.status_code == 200, exported.text
    mine = exported.json()["audit_log_about_me"]
    assert any(a["action"] == "safeguarding.report_opened" and a.get("resource_id") == rid for a in mine)   # their own
    assert not [a for a in mine if a["action"].startswith("safeguarding.guardian_notice")
                or a["action"] in ("safeguarding.guardian_restored", "safeguarding.report_closed")]


def test_the_admin_portal_serves_no_case_rows_to_a_platform_admin_who_is_party_to_the_case(client, family):
    """C48 (lead review): platform_ra (super_admin) filed a report in the case; the admin portal's audit list,
    audit detail and facility page leave the case's rows out for them, while an uninvolved platform admin sees them."""
    from privileged_session_support import establish_privileged_session
    _protected_report(family)
    family.safeguarding_reports.update_one({"id": "sg_1"}, {"$set": {"created_at": "2026-10-01T00:00:00+00:00"}})
    family.safeguarding_reports.insert_one({"id": "sg_2", "barn_id": BARN, "student_profile_id": "s_minor", "status": "open",
                                            "guardian_notice_exception": True, "about_user_id": "guardian_ra",
                                            "reported_by_user_id": "platform_ra", "created_at": "2026-10-02T00:00:00+00:00"})
    ok(record(client, "fam-adm-1", rider="r_minor", user="manager_ra"))
    held = family.audit_log.find_one({"action": "safeguarding.guardian_notice_held"})
    assert held and held["resource_id"] == "sg_1"
    family.users.insert_one({"id": "padmin_x", "email": "padmin_x@example.test", "full_name": "padmin_x", "role": "barn_manager",
                             "barn_id": "other_barn_x", "platform_role": "super_admin", "email_verified": True,
                             "account_status": "active", "role_status": "active", "minor_status": "adult"})
    party = {"Authorization": f"Bearer {establish_privileged_session(family, 'platform_ra', role='barn_manager', barn_id=BARN)}"}
    outsider = {"Authorization": f"Bearer {establish_privileged_session(family, 'padmin_x', role='barn_manager', barn_id='other_barn_x')}"}

    def listed(headers):
        r = client.get("/api/admin/portal/audit-logs", headers=headers, params={"action_prefix": "safeguarding.", "limit": 100})
        assert r.status_code == 200, r.text
        return {i["action"] for i in r.json()["items"]}
    assert "safeguarding.guardian_notice_held" not in listed(party)
    assert "safeguarding.guardian_notice_held" in listed(outsider)
    ref = f"al_{held['_id']}"
    assert client.get(f"/api/admin/portal/audit-logs/{ref}", headers=party).status_code == 404
    assert client.get(f"/api/admin/portal/audit-logs/{ref}", headers=outsider).status_code == 200
    def facility_actions(headers):
        r = client.get(f"/api/admin/portal/facilities/{BARN}", headers=headers)
        assert r.status_code == 200, r.text
        return {a.get("action") for a in r.json()["recent_activity"]}
    assert "safeguarding.guardian_notice_held" not in facility_actions(party)
    assert "safeguarding.guardian_notice_held" in facility_actions(outsider)


def test_a_release_whose_case_read_fails_writes_a_system_row_naming_no_one(client, family, monkeypatch):
    """C48 (lead review): if the release's own case read fails while the notice step's read succeeds and tells a
    restored guardian, the release row is a system row with a count only, so it is no one's own row in an export."""
    from core import safeguarding
    _protected_report(family)
    row = ok(record(client, "fam-rf-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    ok(base.correct(client, row, "fam-rf-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.safeguarding_reports.update_one({"id": "sg_1"}, {"$set": {"status": "closed", "outcome": "withdrawn"}})
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    readable, calls = safeguarding.notice_cases, {"n": 0}

    async def first_read_fails(db, student_profile_id):
        calls["n"] += 1
        if calls["n"] == 1:             # the release's own read; the notice step's read that follows works
            raise RuntimeError("reports unreadable")
        return await readable(db, student_profile_id)
    monkeypatch.setattr(safeguarding, "notice_cases", first_read_fails)
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    released = family.audit_log.find_one({"action": "rider_assessment.guardian_notice_released"})
    assert released and not released.get("actor_user_id") and released["metadata"]["guardians"] == 1
    assert "guardian_ra" not in str(released)
    mine = client.get("/api/account/export", headers=fh("manager_ra")).json()["audit_log_about_me"]
    assert not [a for a in mine if a["action"].endswith("guardian_notice_released")]   # the release is no one's own row


def test_a_failed_notice_write_for_a_case_guardian_is_a_case_row(client, family):
    """C48 (lead review): a guardian in a case (here cleared, so told) whose notice cannot be written gets a system
    safeguarding.guardian_notice_failed row under the case with a count, never an assessment row naming them."""
    _protected_report(family)
    family.safeguarding_reports.update_one({"id": "sg_1"}, {"$set": {"status": "closed", "outcome": "withdrawn"}})
    # Any training notice for guardian_ra now collides on a unique index, so writing it fails.
    family.notifications.insert_one({"_id": "existing-training-notice", "user_id": "guardian_ra", "category": "training"})
    family.notifications.create_index([("user_id", 1), ("category", 1)], unique=True, name="test_one_training_notice",
                                      partialFilterExpression={"category": "training"})
    try:
        ok(record(client, "fam-nf-1", rider="r_minor", user="manager_ra"))
    finally:  # a test database keeps its indexes between tests: this one would block every later training notice
        family.notifications.drop_index("test_one_training_notice")
    failed = family.audit_log.find_one({"action": "safeguarding.guardian_notice_failed"})
    assert failed and failed["resource_id"] == "sg_1" and failed["metadata"] == {"failed": 1} and not failed.get("actor_user_id")
    assert not [a for a in family.audit_log.find({"action": "rider_assessment.guardian_notice_failed"})
                if "guardian_ra" in str(a.get("metadata"))]
