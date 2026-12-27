"""FF-16-R008 slice 2: recording rider assessments against the approved rubric (founder 2026-10-31T10:23Z).

Real app and MongoDB.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_ra"
ROLES = {"trainer_ra": "trainer", "trainer_teach": "trainer", "trainer_free": "trainer", "manager_ra": "barn_manager",
         "owner_ra": "barn_owner", "guardian_ra": "parent", "rider_ra": "rider", "groom_ra": "groom",
         "platform_ra": "barn_manager", "other_bm": "barn_manager"}
TODAY = YESTERDAY = EARLIER = ""


@pytest.fixture(autouse=True)
def _dates_now():
    """Read when each test starts, in UTC like the test barn."""
    global TODAY, YESTERDAY, EARLIER
    today = datetime.now(timezone.utc).date()
    TODAY, YESTERDAY, EARLIER = (today - timedelta(days=n) for n in (0, 1, 2))
    TODAY, YESTERDAY, EARLIER = TODAY.isoformat(), YESTERDAY.isoformat(), EARLIER.isoformat()


def h(user="trainer_ra"):
    barn = "barn_ra_other" if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    return response.json()["detail"]["code"]


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "assessments")
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "RA", "status": "active", "timezone": "UTC"},
                         {"id": "barn_ra_other", "name": "O", "status": "active", "timezone": "UTC"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                            "barn_id": "barn_ra_other" if uid == "other_bm" else BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active", "minor_status": "adult",
                            **({"platform_role": "super_admin"} if uid == "platform_ra" else {})})
    d.student_profiles.insert_many([
        {"id": "s_adult", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_ra"},
        {"id": "s_minor", "barn_id": BARN, "minor_status": "minor_13_to_17"}])
    d.riders.insert_many([
        {"id": "r_adult", "barn_id": BARN, "full_name": "Ada", "student_profile_id": "s_adult", "minor_status": "adult",
         "trainer_id": "trainer_ra", "account_user_id": "rider_ra"},
        {"id": "r_minor", "barn_id": BARN, "full_name": "Tia", "student_profile_id": "s_minor", "minor_status": "minor_13_to_17"},
        {"id": "r_unlinked", "barn_id": BARN, "full_name": "Uma", "minor_status": "minor_13_to_17", "trainer_id": "trainer_ra"},
        {"id": "r_self", "barn_id": BARN, "full_name": "Tra", "minor_status": "adult", "trainer_id": "trainer_ra",
         "account_user_id": "trainer_ra"}])
    d.guardian_links.insert_one({"id": "gl", "barn_id": BARN, "guardian_user_id": "guardian_ra", "student_profile_id": "s_minor",
                                 "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    d.horses.insert_many([{"id": "h_one", "barn_id": BARN, "name": "Bay"}, {"id": "h_two", "barn_id": BARN, "name": "Grey"},
                          {"id": "h_away", "barn_id": "barn_ra_other", "name": "Away"}])
    d.lessons.insert_many([
        {"id": "l_minor", "barn_id": BARN, "rider_id": "r_minor", "trainer_id": "trainer_teach", "start_time": f"{YESTERDAY}T10:00:00Z"},
        {"id": "l_adult", "barn_id": BARN, "rider_id": "r_adult", "trainer_id": "trainer_ra", "start_time": f"{YESTERDAY}T10:00:00Z"}])
    return d


def rate(n, rating="secure", **notes):
    return [{"index": i, "rating": rating, **({"note": notes[str(i)]} if str(i) in notes else {})} for i in range(n)]


SIZES = {("jumping", 2): 3, ("dressage", 2): 5, ("cross_country", 2): 3, ("eventing", 2): 5, ("dressage", 3): 5,
         ("flatwork", 1): 4}


def record(client, rid, rider="r_adult", user="trainer_ra", discipline="jumping", level=2, day=None, horse="h_one", ratings=None,
           **extra):
    body = {"request_id": rid, "discipline": discipline, "level": level, "date": day or TODAY, "horse_id": horse,
            "ratings": ratings if ratings is not None else rate(SIZES.get((discipline, level), 3)), **extra}
    return client.post(f"/api/riders/{rider}/assessments", headers=h(user), json=body)


def correct(client, row, rid, user="trainer_ra", **body):
    return client.post(f"/api/rider-assessments/{row['id']}/corrections", headers=h(user),
                       json={"request_id": rid, "version": row["version"], **body})


def standing(client, rider="r_adult", user="manager_ra"):
    return {(s["discipline"], s["level"]): s for s in ok(client.get(f"/api/riders/{rider}/assessments", headers=h(user)))["standing"]}


def test_without_the_switch_nothing_answers(client, db, monkeypatch):
    monkeypatch.delenv("TRAINING_FEATURES")
    assert record(client, "ra-off-1").status_code == 404
    assert client.get("/api/riders/r_adult/assessments", headers=h()).status_code == 404
    assert client.post("/api/rider-assessments/x/corrections", headers=h(), json={}).status_code == 404


def test_a_signed_record_keeps_the_rubric_and_heights_of_its_day_and_replays_once(client, db):
    row = ok(record(client, "ra-rec-1", ratings=rate(3, "developing", **{"1": "Drifted left"}), lesson_id="l_adult", day=YESTERDAY))
    assert row["version"] == 1 and row["lineage_id"] == row["id"] and row["corrects_id"] is None and row["current"]
    assert row["rubric_version"] == "rider-rubric-2026-10-31-v2" and row["settings_version"] == 0 and row["height_cm"] == 45
    assert row["criteria"][0] == {"index": 0, "text": "Small grid and cross-poles (45 cm)", "rating": "developing", "note": None}
    assert row["criteria"][1]["note"] == "Drifted left" and row["all_secure"] is False
    assert row["assessor_user_id"] == "trainer_ra" and row["assessor_basis"] == "trainer_of_record" and row["signed_at"]
    assert ok(record(client, "ra-rec-1", ratings=rate(3, "developing", **{"1": "Drifted left"}), lesson_id="l_adult",
                     day=YESTERDAY))["id"] == row["id"]
    assert code(record(client, "ra-rec-1")) == "request_id_reused"
    assert db.rider_assessments.count_documents({}) == 1
    # A later height change leaves the signed record as it was.
    ok(client.put("/api/rider-rubric/settings", headers=h("manager_ra"),
                  json={"request_id": "ra-set-1", "version": 0, "heights": {"jumping": {"2": 50, "3": 75, "4": 90, "5": 105}}}))
    later = ok(record(client, "ra-rec-2"))
    assert later["height_cm"] == 50 and later["settings_version"] == 1 and "50 cm" in later["criteria"][0]["text"]
    kept = ok(client.get("/api/riders/r_adult/assessments", headers=h()))["assessments"]
    assert next(a for a in kept if a["id"] == row["id"])["criteria"][0]["text"] == "Small grid and cross-poles (45 cm)"


def skill_statuses(s):
    return [k["status"] for k in s["skills"]]


def test_a_skill_is_achieved_on_one_secure_assessment_and_mastered_on_a_second_day(client, db):
    """Founder C33 (2 Nov): Achieved = Secure on one assessment; Mastered = Secure on two on different days."""
    ok(record(client, "ra-two-1", day=EARLIER))
    s = standing(client)[("jumping", 2)]
    assert s["status"] == "achieved" and s["achieved_on"] == EARLIER and s["mastered"] is False and s["mastered_on"] is None
    assert skill_statuses(s) == ["achieved"] * 3 and s["skills"][0]["text"].startswith("Small grid")
    ok(record(client, "ra-two-2", day=EARLIER, user="manager_ra", horse="h_two"))  # same day, another assessor and horse
    s = standing(client)[("jumping", 2)]
    assert s["status"] == "achieved" and skill_statuses(s) == ["achieved"] * 3  # two on one day count once
    ok(record(client, "ra-two-3", day=YESTERDAY, ratings=rate(3, "secure")[:2] + [{"index": 2, "rating": "developing"}]))
    s = standing(client)[("jumping", 2)]
    assert skill_statuses(s) == ["mastered", "mastered", "achieved"] and s["skills"][0]["mastered_on"] == YESTERDAY
    assert s["status"] == "achieved" and s["mastered"] is False  # a level is Mastered only when every skill is
    ok(record(client, "ra-two-4", day=TODAY, user="manager_ra"))
    s = standing(client)[("jumping", 2)]
    assert s["status"] == "mastered" and s["mastered_on"] == TODAY and s["achieved_on"] == EARLIER and s["assessments"] == 4
    assert s["skills"][2] == {"index": 2, "text": s["skills"][2]["text"], "status": "mastered",
                              "achieved_on": EARLIER, "mastered_on": TODAY}
    ok(record(client, "ra-two-5", ratings=rate(3, "not_shown")))
    assert standing(client)[("jumping", 2)]["status"] == "mastered"  # a later not-yet day takes nothing away
    assert ("jumping", 3) not in standing(client)  # no levels are inferred


@pytest.mark.parametrize("a,b,same", [(50, 50, True), (45, 50, False), (50.9, 50, False), (50.0, 50, False), ("50", 50, False),
                                       (True, 1, False), (None, None, False)],
                         ids=["equal", "different", "fraction", "float", "string", "bool", "none"])
def test_heights_match_only_as_equal_whole_centimetres(a, b, same):
    from core.rider_assessments import _same_height
    assert _same_height(a, b) is same and _same_height(b, a) is same


def test_a_changed_height_starts_that_levels_skills_over(client, db):
    """Founder C39 (2 Nov): "Start over". Secure at 45 cm does not count toward 50 cm."""
    ok(record(client, "ra-ht-1", day=EARLIER))
    ok(record(client, "ra-ht-2", day=YESTERDAY))
    s = standing(client)[("jumping", 2)]
    assert s["status"] == "mastered" and s["height_cm"] == 45
    ok(client.put("/api/rider-rubric/settings", headers=h("manager_ra"),
                  json={"request_id": "ra-ht-set", "version": 0, "heights": {"jumping": {"2": 50, "3": 75, "4": 90, "5": 105}}}))
    s = standing(client)[("jumping", 2)]
    assert s["status"] == "not_yet" and s["height_cm"] == 50 and s["assessments"] == 0 and s["skills"] == []
    ok(record(client, "ra-ht-3", day=TODAY))  # at 50 cm
    s = standing(client)[("jumping", 2)]
    assert s["status"] == "achieved" and s["achieved_on"] == TODAY and skill_statuses(s) == ["achieved"] * 3
    assert "50 cm" in s["skills"][0]["text"]
    ok(record(client, "ra-ht-4", day=YESTERDAY))  # a day before the change keeps that day's 45 cm
    assert standing(client)[("jumping", 2)]["status"] == "achieved"  # so it is not a second day at 50 cm
    assert len(ok(client.get("/api/riders/r_adult/assessments", headers=h()))["assessments"]) == 4  # every record kept
    ok(record(client, "ra-ht-5", discipline="flatwork", level=1, day=EARLIER))
    ok(record(client, "ra-ht-6", discipline="flatwork", level=1, day=TODAY))
    flat = standing(client)[("flatwork", 1)]
    assert flat["status"] == "mastered" and "height_cm" not in flat  # a level with no height is not affected
    # Back to 45 cm: the records at 45 count again and the one at 50 does not (built as derived; founder to confirm).
    ok(client.put("/api/rider-rubric/settings", headers=h("manager_ra"),
                  json={"request_id": "ra-ht-back", "version": 1, "heights": {"jumping": {"2": 45, "3": 75, "4": 90, "5": 105}}}))
    s = standing(client)[("jumping", 2)]
    assert s["status"] == "mastered" and s["height_cm"] == 45 and s["assessments"] == 3


def test_an_eventing_phase_is_judged_at_its_own_levels_height(client, db):
    ok(record(client, "ra-evh-own", discipline="eventing", day=EARLIER))
    for discipline in ("jumping", "cross_country", "dressage"):
        ok(record(client, f"ra-evh-{discipline}", discipline=discipline, level=2, day=EARLIER))
    assert standing(client)[("eventing", 2)]["status"] == "achieved"
    heights = {"jumping": {"2": 45, "3": 75, "4": 90, "5": 105}, "cross_country": {"2": 60, "3": 75, "4": 90, "5": 105}}
    ok(client.put("/api/rider-rubric/settings", headers=h("manager_ra"),
                  json={"request_id": "ra-evh-set", "version": 0, "heights": heights}))  # cross-country 2 now 60 cm
    ev = standing(client)[("eventing", 2)]
    assert ev["status"] == "not_yet" and ev["phases_not_yet_achieved"] == ["cross_country"]


def test_a_level_is_achieved_when_each_skill_is_secure_once_across_assessments(client, db):
    ok(record(client, "ra-acr-0", ratings=rate(3, "developing"), day=EARLIER))
    s = standing(client)[("jumping", 2)]
    assert s["status"] == "not_yet" and skill_statuses(s) == ["not_yet"] * 3 and s["achieved_on"] is None
    ok(record(client, "ra-acr-1", day=YESTERDAY, ratings=[{"index": 0, "rating": "secure"}, {"index": 1, "rating": "developing"},
                                                          {"index": 2, "rating": "not_shown"}]))
    assert standing(client)[("jumping", 2)]["status"] == "not_yet"  # one skill Achieved is not the level
    ok(record(client, "ra-acr-2", day=TODAY, ratings=[{"index": 0, "rating": "developing"}, {"index": 1, "rating": "secure"},
                                                      {"index": 2, "rating": "secure"}]))
    s = standing(client)[("jumping", 2)]
    assert s["status"] == "achieved" and s["achieved_on"] == TODAY and skill_statuses(s) == ["achieved"] * 3


@pytest.mark.parametrize("change", [
    {"ratings": rate(2)}, {"ratings": rate(4)}, {"ratings": [{"index": 0, "rating": "secure"}] * 3},
    {"ratings": [{"index": 0, "rating": "secure"}, {"index": 1, "rating": "great"}, {"index": 2, "rating": "secure"}]},
    {"ratings": [{"index": 0, "rating": "secure", "score": 3}, {"index": 1, "rating": "secure"}, {"index": 2, "rating": "secure"}]},
    {"ratings": rate(3, **{"0": "x" * 281})}, {"discipline": "polo"}, {"level": 6}, {"level": "2"},
    {"day": "2999-01-01"}, {"day": "31/10/2026"}, {"horse": "h_away"}, {"horse": "h_none"},
    {"lesson_id": "l_minor"},  # another rider's lesson
    {"lesson_id": "l_adult"},  # the right lesson on the wrong day (it was yesterday)
    {"colour": "blue"},
])
def test_an_assessment_that_does_not_say_one_thing_is_refused(client, db, change):
    assert record(client, "ra-bad-1", **change).status_code == 422
    assert db.rider_assessments.count_documents({}) == 0


def test_a_discipline_the_barn_switched_off_is_not_assessed(client, db):
    ok(client.put("/api/rider-rubric/settings", headers=h("manager_ra"),
                  json={"request_id": "ra-off-2", "version": 0, "disciplines_off": ["jumping", "eventing"]}))
    assert code(record(client, "ra-off-3")) == "discipline_off"


@pytest.mark.parametrize("user,status", [("guardian_ra", 403), ("rider_ra", 403), ("groom_ra", 403), ("trainer_free", 403),
                                         ("platform_ra", 403), ("other_bm", 404)])
def test_only_assessors_assess_or_read(client, db, user, status):
    assert record(client, "ra-who-1", user=user).status_code == status
    assert client.get("/api/riders/r_adult/assessments", headers=h(user)).status_code == status
    assert db.rider_assessments.count_documents({}) == 0


def test_management_and_the_trainer_of_record_assess_but_not_themselves(client, db):
    assert ok(record(client, "ra-mgr-1", user="owner_ra"))["assessor_basis"] == "management"
    assert ok(record(client, "ra-mgr-2", user="manager_ra"))["assessor_basis"] == "management"
    assert record(client, "ra-self-1", rider="r_self").status_code == 403  # a trainer's own rider record


def test_a_named_staff_trainer_assesses_adults_and_only_trainers_are_named(client, db):
    assert record(client, "ra-nm-1", user="trainer_free").status_code == 403
    for bad in (["groom_ra"], ["guardian_ra"], ["other_bm"], ["nobody"], ["trainer_free", "trainer_free"], "trainer_free"):
        assert client.put("/api/rider-rubric/settings", headers=h("manager_ra"),
                          json={"request_id": "ra-nm-bad", "version": 0, "assessor_user_ids": bad}).status_code == 422
    named = ok(client.put("/api/rider-rubric/settings", headers=h("manager_ra"),
                          json={"request_id": "ra-nm-2", "version": 0, "assessor_user_ids": ["trainer_free"]}))
    assert named["assessor_user_ids"] == ["trainer_free"] and named["history"][0]["assessor_user_ids"] == []
    assert ok(record(client, "ra-nm-3", user="trainer_free"))["assessor_basis"] == "named_assessor"
    assert record(client, "ra-nm-4", user="trainer_free", rider="r_minor", lesson_id=None).status_code == 403  # not their minor
    # A named trainer who has since left blocks nothing else, and assesses no one.
    db.users.update_one({"id": "trainer_free"}, {"$set": {"role": "groom"}})
    ok(client.put("/api/rider-rubric/settings", headers=h("manager_ra"),
                  json={"request_id": "ra-nm-5", "version": 1, "disciplines_off": ["western"]}))
    assert record(client, "ra-nm-6", user="trainer_free").status_code == 403


def test_a_minor_is_assessed_by_their_trainer_only_while_a_guardian_link_stands(client, db):
    row = ok(record(client, "ra-min-1", rider="r_minor", user="trainer_teach", day=YESTERDAY, lesson_id="l_minor"))
    assert row["assessor_basis"] == "trainer_of_record"
    assert ok(record(client, "ra-min-2", rider="r_minor", user="manager_ra"))["assessor_basis"] == "management"
    assert record(client, "ra-min-3", rider="r_minor", user="trainer_ra").status_code == 403  # does not teach this minor
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "revoked"}})
    assert code(record(client, "ra-min-4", rider="r_minor", user="trainer_teach")) == "guardian_link_required"
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active", "authority_scopes": ["EVENT_SIGNUP"]}})
    assert code(record(client, "ra-min-5", rider="r_minor", user="manager_ra")) == "guardian_link_required"
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"authority_scopes": ["LESSON_PARTICIPATION"], "consent_status": "pending"}})
    assert code(record(client, "ra-min-7", rider="r_minor", user="manager_ra")) == "guardian_link_required"
    assert code(record(client, "ra-min-6", rider="r_unlinked")) == "guardian_link_required"  # no student profile at all


def test_a_correction_is_a_new_version_with_a_reason_and_the_earlier_one_is_kept(client, db):
    first = ok(record(client, "ra-cor-1", day=EARLIER))
    ok(record(client, "ra-cor-2", day=YESTERDAY))
    assert standing(client)[("jumping", 2)]["status"] == "mastered"
    assert correct(client, first, "ra-cor-3", ratings=rate(3)).status_code == 422  # a reason is required
    assert code(correct(client, first, "ra-cor-4", reason="Typo", ratings=rate(3))) == "no_change"
    ok(client.put("/api/rider-rubric/settings", headers=h("manager_ra"),
                  json={"request_id": "ra-cor-name", "version": 0, "assessor_user_ids": ["trainer_free"]}))
    # A trainer who may assess this rider still corrects only their own record.
    assert correct(client, first, "ra-cor-5", user="trainer_free", reason="x", ratings=rate(3, "developing")).status_code == 403
    fixed = ok(correct(client, first, "ra-cor-6", reason="Third fence was refused, not jumped",
                       ratings=rate(3)[:2] + [{"index": 2, "rating": "developing", "note": "Refusal at 3"}]))
    assert fixed["version"] == 2 and fixed["lineage_id"] == first["id"] and fixed["corrects_id"] == first["id"]
    assert fixed["correction_reason"] == "Third fence was refused, not jumped" and fixed["all_secure"] is False
    assert fixed["criteria"][0]["text"] == first["criteria"][0]["text"] and fixed["date"] == EARLIER
    assert ok(correct(client, first, "ra-cor-6", reason="Third fence was refused, not jumped",
                      ratings=rate(3)[:2] + [{"index": 2, "rating": "developing", "note": "Refusal at 3"}]))["id"] == fixed["id"]
    assert code(correct(client, first, "ra-cor-7", reason="Again", ratings=rate(3, "not_shown"))) == "assessment_changed"
    stale = correct(client, {**fixed, "version": 1}, "ra-cor-7b", reason="Read before the correction", ratings=rate(3, "not_shown"))
    assert code(stale) == "assessment_changed"  # the current record, but the version this screen last read is older
    rows = ok(client.get("/api/riders/r_adult/assessments", headers=h()))["assessments"]
    assert {(a["version"], a["current"]) for a in rows if a["lineage_id"] == first["id"]} == {(1, False), (2, True)}
    s = standing(client)[("jumping", 2)]  # derived from current records only: the third skill is Secure on one day now
    assert s["status"] == "achieved" and skill_statuses(s) == ["mastered", "mastered", "achieved"]
    again = ok(correct(client, fixed, "ra-cor-8", user="manager_ra", reason="Video review: it was jumped", ratings=rate(3)))
    assert again["version"] == 3 and again["assessor_basis"] == "management"
    assert standing(client)[("jumping", 2)]["status"] == "mastered"
    assert db.rider_assessments.find_one({"id": first["id"]})["superseded_by_id"] == fixed["id"]


def test_two_corrections_of_one_version_leave_one_new_version(client, db):
    first = ok(record(client, "ra-race-0"))
    bodies = [("ra-race-a", "developing"), ("ra-race-b", "not_shown")]
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(lambda b: correct(client, first, b[0], reason="Race", ratings=rate(3, b[1])).status_code, bodies))
    assert codes == [200, 409]
    assert sorted(r["version"] for r in db.rider_assessments.find({"lineage_id": first["id"]})) == [1, 2]


def test_eventing_needs_its_three_phases_at_that_status_at_that_level_or_above(client, db):
    for rid, day in (("ra-ev-1", EARLIER), ("ra-ev-2", TODAY)):
        ok(record(client, rid, discipline="eventing", day=day))
    ev = standing(client)[("eventing", 2)]
    assert ev["status"] == "not_yet" and ev["phases_not_yet_achieved"] == ["dressage", "jumping", "cross_country"]
    assert skill_statuses(ev) == ["mastered"] * 5  # its own event-craft skills stand
    for discipline, level in (("dressage", 3), ("jumping", 2), ("cross_country", 2)):  # dressage above the level counts
        ok(record(client, f"ra-ev-{discipline}-0", discipline=discipline, level=level, day=YESTERDAY))
    ev = standing(client)[("eventing", 2)]
    assert ev["status"] == "achieved" and ev["achieved_on"] == YESTERDAY and ev["phases_not_yet_achieved"] == []
    assert ev["phases_not_yet_mastered"] == ["dressage", "jumping", "cross_country"] and ev["mastered"] is False
    for discipline, level in (("dressage", 3), ("jumping", 2), ("cross_country", 2)):
        ok(record(client, f"ra-ev-{discipline}-1", discipline=discipline, level=level, day=EARLIER))
    ev = standing(client)[("eventing", 2)]
    assert ev["status"] == "mastered" and ev["phases_not_yet_mastered"] == [] and ev["mastered_on"] == TODAY
    assert ev["achieved_on"] == EARLIER  # every phase and its own skills first stood on that day
    assert ("dressage", 2) not in standing(client)  # holding level 3 records nothing at level 2


def test_an_eventing_phase_counts_from_its_earliest_level_at_or_above_and_never_below(client, db):
    ok(record(client, "ra-evp-own", discipline="eventing", day=EARLIER))
    for discipline in ("jumping", "cross_country"):
        ok(record(client, f"ra-evp-{discipline}", discipline=discipline, level=2, day=EARLIER))
    from core import rider_rubric as rr
    size = {lv: len(c) for lv, c in next(d for d in rr.DISCIPLINES if d["key"] == "dressage")["levels"].items()}
    ok(record(client, "ra-evp-d1", discipline="dressage", level=1, day=EARLIER, ratings=rate(size[1])))  # below: never counts
    ev = standing(client)[("eventing", 2)]
    assert ev["status"] == "not_yet" and ev["phases_not_yet_achieved"] == ["dressage"]
    ok(record(client, "ra-evp-d3", discipline="dressage", level=3, day=YESTERDAY, ratings=rate(size[3])))
    ok(record(client, "ra-evp-d4", discipline="dressage", level=4, day=TODAY, ratings=rate(size[4])))
    ev = standing(client)[("eventing", 2)]
    # The earliest of the levels at or above: not the highest level's day, nor the last one recorded (both TODAY).
    assert ev["status"] == "achieved" and ev["achieved_on"] == YESTERDAY


def test_family_never_assess_whatever_staff_role_they_also_hold(client, db):
    """Review finding: the rule is by identity, not role (a barn manager whose child rides at the barn)."""
    db.users.update_one({"id": "guardian_ra"}, {"$set": {"role": "barn_manager"}})
    ROLES["guardian_ra"] = "barn_manager"
    try:
        assert record(client, "ra-fam-1", rider="r_minor", user="guardian_ra").status_code == 403
        db.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "pending"}})  # a pending link is still family
        assert record(client, "ra-fam-2", rider="r_minor", user="guardian_ra").status_code == 403
        # A former guardian is still a parent, while someone else's link keeps the minor assessable.
        db.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "revoked"}})
        db.guardian_links.insert_one({"id": "gl2", "barn_id": BARN, "guardian_user_id": "groom_ra", "student_profile_id": "s_minor",
                                      "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
        assert record(client, "ra-fam-2b", rider="r_minor", user="guardian_ra").status_code == 403
        assert ok(record(client, "ra-fam-2c", rider="r_minor", user="owner_ra"))["assessor_basis"] == "management"
    finally:
        ROLES["guardian_ra"] = "parent"
    db.student_profiles.update_one({"id": "s_adult"}, {"$set": {"linked_user_id": "manager_ra"}})
    db.riders.update_one({"id": "r_adult"}, {"$unset": {"account_user_id": ""}})
    assert record(client, "ra-fam-3", user="manager_ra").status_code == 403  # their own student profile
    db.student_profiles.update_one({"id": "s_adult"}, {"$set": {"linked_user_id": "rider_ra"}})
    db.users.update_one({"id": "owner_ra"}, {"$set": {"student_profile_id": "s_adult"}})
    assert record(client, "ra-fam-4", user="owner_ra").status_code == 403
    db.users.update_one({"id": "owner_ra"}, {"$unset": {"student_profile_id": ""}})
    db.student_profiles.update_one({"id": "s_adult"}, {"$set": {"user_id": "owner_ra"}})  # the profile's own-login field
    assert record(client, "ra-fam-4b", user="owner_ra").status_code == 403
    assert ok(record(client, "ra-fam-5", user="manager_ra"))["assessor_basis"] == "management"
    assert db.rider_assessments.count_documents({}) == 2


def test_a_replay_answers_only_its_assessor_and_is_audited_once(client, db):
    row = ok(record(client, "ra-rep-1"))
    assert ok(record(client, "ra-rep-1"))["id"] == row["id"]
    assert record(client, "ra-rep-1", user="groom_ra").status_code == 403  # not an assessor: refused before any replay
    assert code(record(client, "ra-rep-1", user="manager_ra")) == "request_id_reused"  # another assessor's request
    assert db.audit_log.count_documents({"action": "rider_assessment.signed", "resource_id": row["id"]}) == 1
    fixed = ok(correct(client, row, "ra-rep-2", reason="Note added", ratings=rate(3, **{"0": "Tidy"})))
    assert ok(correct(client, row, "ra-rep-2", reason="Note added", ratings=rate(3, **{"0": "Tidy"})))["id"] == fixed["id"]
    assert db.audit_log.count_documents({"action": "rider_assessment.corrected", "resource_id": fixed["id"]}) == 1


def test_a_correction_checks_only_what_it_changes(client, db):
    row = ok(record(client, "ra-chg-1", lesson_id="l_adult", day=YESTERDAY))
    db.horses.update_one({"id": "h_one"}, {"$set": {"deleted_at": "2026-10-31T00:00:00Z"}})
    db.lessons.update_one({"id": "l_adult"}, {"$set": {"status": "cancelled"}})
    # A correction form that resends every field unchanged is still only a ratings change.
    fixed = ok(correct(client, row, "ra-chg-2", reason="Rating slip", ratings=rate(3, "developing"),
                       horse_id="h_one", lesson_id="l_adult", date=YESTERDAY))
    assert fixed["horse_id"] == "h_one" and fixed["lesson_id"] == "l_adult" and fixed["date"] == YESTERDAY
    fixed = ok(correct(client, fixed, "ra-chg-2b", reason="Second look", ratings=rate(3, "not_shown")))
    assert correct(client, fixed, "ra-chg-3", reason="Wrong horse", horse_id="h_away", ratings=rate(3, "developing")).status_code == 422
    assert correct(client, fixed, "ra-chg-4", reason="Wrong day", date=EARLIER, ratings=rate(3, "developing")).status_code == 422
    moved = ok(correct(client, fixed, "ra-chg-5", reason="Not that lesson", lesson_id=None, date=EARLIER, horse_id="h_two",
                       ratings=rate(3, "developing")))
    assert (moved["date"], moved["horse_id"], moved["lesson_id"]) == (EARLIER, "h_two", None)


def test_the_heights_are_those_in_force_on_the_day_assessed(client, db):
    ok(client.put("/api/rider-rubric/settings", headers=h("manager_ra"),
                  json={"request_id": "ra-day-1", "version": 0, "heights": {"jumping": {"2": 50, "3": 75, "4": 90, "5": 105}}}))
    before = ok(record(client, "ra-day-2", day=YESTERDAY))  # recorded today, jumped yesterday at the old height
    assert before["height_cm"] == 45 and before["settings_version"] == 0 and "45 cm" in before["criteria"][0]["text"]
    assert ok(record(client, "ra-day-3"))["height_cm"] == 50
    # Moving the record to a day with other heights would leave it disagreeing with its own day.
    assert code(correct(client, before, "ra-day-4", reason="Was today", date=TODAY, ratings=rate(3))) == "settings_differ_that_day"
    assert ok(correct(client, before, "ra-day-5", reason="Was the day before", date=EARLIER, ratings=rate(3)))["date"] == EARLIER


def test_two_corrections_landing_together_meet_the_one_version_rule(client, db, monkeypatch):
    """Drives the unique (lineage_id, version) index itself: another v2 lands after this correction's checks."""
    from core import rider_assessments as ra
    first = ok(record(client, "ra-uix-0"))
    real = ra._evidence

    async def racing(*args, **kwargs):
        db.rider_assessments.insert_one({"id": "ras_other", "lineage_id": first["id"], "version": 2, "barn_id": BARN,
                                         "rider_id": "r_adult", "create_request_id": "ra-uix-other", "create_body_hash": "x"})
        return await real(*args, **kwargs)
    monkeypatch.setattr(ra, "_evidence", racing)
    assert code(correct(client, first, "ra-uix-1", reason="Late", ratings=rate(3, "developing"))) == "assessment_changed"
    assert sorted(r["version"] for r in db.rider_assessments.find({"lineage_id": first["id"]})) == [1, 2]


def test_a_trainer_who_works_here_through_a_membership_can_be_named_and_assess(client, db):
    """Review L8 (31 Oct): a trainer whose home barn is elsewhere but who is an active trainer here (FD-50)
    is named like any other trainer; a membership in another role, or one that ended, is not."""
    def person(uid, role, status="active"):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": "groom", "barn_id": "barn_ra_other",
                             "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
        db.account_memberships.insert_one({"id": f"am_{uid}", "compatibility_key": f"invite:{BARN}:{uid}:{role}", "user_id": uid,
                                           "source": "invite", "account_type": "facility", "account_id": BARN, "barn_id": BARN,
                                           "role": role, "membership_status": status, "is_primary": False})
    person("tr_away", "trainer")
    person("groom_away", "groom")
    person("tr_ended", "trainer", status="ended")
    person("tr_cased", "Trainer")  # a role spelled otherwise would be refused when they assess
    db.users.insert_one({"id": "tr_platform", "email": "tr_platform@example.test", "full_name": "tr_platform", "role": "trainer",
                         "barn_id": BARN, "platform_role": "super_admin", "email_verified": True, "account_status": "active"})
    db.users.insert_one({"id": "tr_off", "email": "tr_off@example.test", "full_name": "tr_off", "role": "trainer", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "disabled": True, "minor_status": "adult"})
    db.users.insert_one({"id": "tr_susp", "email": "tr_susp@example.test", "full_name": "tr_susp", "role": "trainer", "barn_id": BARN,
                         "email_verified": True, "account_status": "suspended", "minor_status": "adult"})
    put = lambda rid, ids, version=0: client.put("/api/rider-rubric/settings", headers=h("manager_ra"),
                                                 json={"request_id": rid, "version": version, "assessor_user_ids": ids})
    for rid, bad in (("ra-mem-1", ["groom_away"]), ("ra-mem-2", ["tr_ended"]), ("ra-mem-3", ["tr_off"]), ("ra-mem-3b", ["tr_susp"]), ("ra-mem-3c", ["tr_cased"]), ("ra-mem-3d", ["tr_platform"])):
        assert put(rid, bad).status_code == 422
    assert ok(put("ra-mem-4", ["tr_away"]))["assessor_user_ids"] == ["tr_away"]
    away = {"Authorization": f"Bearer {create_token('tr_away', 'groom', 'barn_ra_other')}", "Content-Type": "application/json",
            "X-Active-Barn": BARN}
    body = {"request_id": "ra-mem-5", "discipline": "jumping", "level": 2, "date": TODAY, "horse_id": "h_one", "ratings": rate(3)}
    assert ok(client.post("/api/riders/r_adult/assessments", headers=away, json=body))["assessor_basis"] == "named_assessor"


def test_a_legacy_trainer_with_no_barn_on_record_is_named_in_the_primary_barn(db):
    """Review L3 (#856): a record with no barn_id belongs to the primary barn, as get_current_user resolves it."""
    import asyncio, os
    import motor.motor_asyncio
    from fastapi import HTTPException
    from core import rider_rubric as rr
    from core.tenancy import PRIMARY_BARN_ID
    db.users.insert_one({"id": "tr_legacy", "email": "tr_legacy@example.test", "full_name": "tr_legacy", "role": "trainer",
                         "email_verified": True, "account_status": "active"})

    async def check(barn):
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await rr._require_staff_trainers(client[db.name], barn, ["tr_legacy"])
            return True
        except HTTPException:
            return False
        finally:
            client.close()
    assert asyncio.run(check(PRIMARY_BARN_ID)) is True
    assert asyncio.run(check(BARN)) is False  # and nowhere else without a membership


def test_anyone_who_pays_for_the_rider_never_assesses_them(client, db):
    """Review L7 (#830): "May not: a payer or account holder", by any current payer link, not only the account link."""
    n = iter(range(100))

    def blocked(user):  # 403 refused as family; anything else must be a signed record (200), never another error
        response = record(client, f"ra-pay-{next(n)}", user=user)
        assert response.status_code in (200, 403), response.status_code
        if response.status_code == 403:
            assert "anyone who pays for them" in str(response.json().get("detail")), response.json()
        return response.status_code == 403
    db.billing_responsibilities.insert_one({"id": "br_1", "barn_id": BARN, "payer_user_id": "manager_ra", "rider_id": "r_adult",
                                            "status": "active", "effective_through": None})
    assert blocked("manager_ra")  # open-ended, as the route stores it
    for change in ({"status": "revoked"}, {"status": "active", "effective_through": "2020-01-01"},
                   {"effective_through": None, "barn_id": "barn_ra_other"}, {"barn_id": BARN, "rider_id": "r_minor"}):
        db.billing_responsibilities.update_one({"id": "br_1"}, {"$set": change})
        assert not blocked("manager_ra"), change  # no longer bars
    db.billing_responsibilities.delete_one({"id": "br_1"})
    db.billing_responsibilities.insert_one({"id": "br_2", "barn_id": BARN, "payer_user_id": "owner_ra", "student_profile_id": "s_adult",
                                            "status": "pending", "effective_through": "2999-12-31"})
    assert blocked("owner_ra")  # by student profile, while pending, before its end date
    db.billing_responsibilities.delete_one({"id": "br_2"})

    db.trainer_billing_agreements.insert_one({"id": "tba_1", "barn_id": BARN, "status": "active", "versions": [
        {"version": 1, "payer_user_id": "manager_ra", "beneficiary": {"kind": "rider", "id": "r_adult"}, "status": "accepted"}]})
    assert blocked("manager_ra")  # pays the rider's trainer through an agreement
    for change in ({"versions.0.status": "declined"}, {"versions.0.status": "pending", "versions.0.beneficiary.kind": "horse"},
                   {"versions.0.beneficiary": {"kind": "student", "id": "s_adult"}, "status": "revoked"}):
        db.trainer_billing_agreements.update_one({"id": "tba_1"}, {"$set": change})
        assert not blocked("manager_ra"), change
    db.trainer_billing_agreements.update_one({"id": "tba_1"}, {"$set": {"status": "active"}})
    assert blocked("manager_ra")  # a pending version for the rider's student profile
    db.trainer_billing_agreements.update_one({"id": "tba_1"}, {"$set": {"versions.0.effective_through": "2020-01-01"}})
    assert not blocked("manager_ra")  # ended
    db.trainer_billing_agreements.delete_one({"id": "tba_1"})

    db.trainer_package_purchases.insert_one({"id": "tpp_pay", "barn_id": BARN, "purchased_by_user_id": "owner_ra", "rider_id": "r_adult",
                                             "status": "active"})
    assert blocked("owner_ra")  # bought a package for the rider
    assert client.get("/api/riders/r_adult/assessments", headers=h("owner_ra")).status_code == 403
    for status in ("failed", "refunded", "depleted"):
        db.trainer_package_purchases.update_one({"id": "tpp_pay"}, {"$set": {"status": status}})
        assert not blocked("owner_ra"), status
    db.trainer_package_purchases.update_one({"id": "tpp_pay"}, {"$set": {"status": "pending"}})
    assert blocked("owner_ra")  # a checkout still pending
    db.trainer_package_purchases.update_one({"id": "tpp_pay"}, {"$set": {"rider_id": "r_minor"}})
    assert not blocked("owner_ra")  # a package for another rider


def _ada_pays(db, payer):
    db.billing_responsibilities.insert_one({
        "id": f"br_{payer}", "barn_id": BARN, "payer_user_id": payer, "rider_id": "r_adult", "student_profile_id": None,
        "horse_id": None, "status": "active", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01",
        "effective_through": None})


def test_an_adult_riders_guardian_reads_their_assessments_until_the_rider_takes_over_the_billing(client, db):
    db.guardian_links.insert_one({"id": "gl_ada", "barn_id": BARN, "guardian_user_id": "guardian_ra", "student_profile_id": "s_adult",
                                  "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    ok(record(client, "ra-ada-g1"))
    read = lambda user: client.get("/api/my-assessments/r_adult", headers=h(user))
    assert ok(read("guardian_ra"))["reader"] == "guardian"
    _ada_pays(db, "rider_ra")  # her own login accepts paying for herself; holding the account alone never counted
    assert read("guardian_ra").status_code == 404
    assert ok(read("rider_ra"))["reader"] == "rider"
    _ada_pays(db, "guardian_ra")  # a guardian who still pays part keeps their place
    assert ok(read("guardian_ra"))["reader"] == "guardian"
