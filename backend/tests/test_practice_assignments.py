"""FF-16-R002/R005/R006/R007/R010: rider practice checklists, self-reports and trainer responses.

Real app and MongoDB.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json

import pytest

from core.auth import create_token

BARN = "barn_pa"
ROLES = {"trainer_pa": "trainer", "trainer_2": "trainer", "manager_pa": "barn_manager", "rider_pa": "rider",
         "minor_pa": "rider", "guardian_pa": "parent", "stranger_pa": "parent", "other_bm": "barn_manager"}
TODAY = date.today().isoformat()
YESTERDAY = (date.today() - timedelta(days=1)).isoformat()


@pytest.fixture(autouse=True)
def _dates_now():
    """Read when each test starts, in UTC like the test barn: a long run can cross midnight, and the barn judges
    "today" in its own zone."""
    global TODAY, YESTERDAY
    today = datetime.now(timezone.utc).date()
    TODAY, YESTERDAY = today.isoformat(), (today - timedelta(days=1)).isoformat()


def h(user="trainer_pa"):
    barn = "barn_pa_other" if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    return response.json()["detail"]["code"]


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "PA", "status": "active", "timezone": "UTC"},
                         {"id": "barn_pa_other", "name": "O", "status": "active", "timezone": "UTC"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                            "barn_id": "barn_pa_other" if uid == "other_bm" else BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active",
                            "minor_status": "minor_13_to_17" if uid == "minor_pa" else "adult"})
    d.student_profiles.insert_many([
        {"id": "s_rider", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_pa"},
        {"id": "s_minor", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": "minor_pa"}])
    d.riders.insert_many([
        {"id": "r_adult", "barn_id": BARN, "full_name": "Ada", "student_profile_id": "s_rider", "minor_status": "adult", "trainer_id": "trainer_pa"},
        {"id": "r_minor", "barn_id": BARN, "full_name": "Tia", "student_profile_id": "s_minor", "minor_status": "minor_13_to_17"}])
    d.guardian_links.insert_one({"id": "gl", "barn_id": BARN, "guardian_user_id": "guardian_pa", "student_profile_id": "s_minor",
                                 "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    d.lessons.insert_one({"id": "l_minor", "barn_id": BARN, "rider_id": "r_minor", "trainer_id": "trainer_pa", "trainer_name": "T",
                          "start_time": "2026-10-20T10:00:00Z", "duration_min": 45, "completed": True})
    return d


def add(client, rider="r_adult", rid="pa-add-1", user="trainer_pa", text="Two-point position, 3 x 1 minute"):
    return client.post(f"/api/riders/{rider}/practice-items", headers=h(user), json={"request_id": rid, "text": text})


def change(client, item, rid, user="trainer_pa", **body):
    return client.patch(f"/api/practice-items/{item['id']}", headers=h(user), json={"request_id": rid, "version": item["version"], **body})


def report(client, item, rid="pa-rep-1", user="rider_pa", **body):
    return client.post(f"/api/practice-items/{item['id']}/reports", headers=h(user), json={
        "request_id": rid, "item_version": item["text_version"], "practiced_on": TODAY, **body})


def test_a_trainer_keeps_a_versioned_ordered_list(client, db):
    first = ok(add(client))
    second = ok(add(client, rid="pa-add-2", text="Sitting trot without stirrups"))
    assert (first["order"], second["order"]) == (1, 2)
    assert ok(add(client))["id"] == first["id"]  # exact replay
    assert code(add(client, text="Something else")) == "request_id_reused"
    edited = ok(change(client, first, "pa-chg-1", text="Two-point position, 3 x 2 minutes"))
    assert edited["text_version"] == 2 and edited["earlier_versions"][0]["text"] == "Two-point position, 3 x 1 minute"
    moved = ok(change(client, edited, "pa-chg-2", order=5))
    assert moved["order"] == 5 and moved["text_version"] == 2 and moved["version"] == 3  # moving is not new text
    archived = ok(change(client, moved, "pa-chg-3", status="archived"))
    assert archived["status"] == "archived"
    assert change(client, first, "pa-chg-4", text="stale").status_code == 409


def test_only_management_or_the_riders_trainer_author(client, db):
    assert add(client, user="trainer_2").status_code == 403
    assert ok(add(client, rider="r_minor", rid="pa-add-m"))["rider_id"] == "r_minor"  # taught the rider's lesson
    assert ok(add(client, rid="pa-add-mgr", user="manager_pa"))["rider_id"] == "r_adult"
    assert add(client, rid="pa-add-g", user="guardian_pa").status_code == 403
    assert add(client, rid="pa-add-o", user="other_bm").status_code == 404


def test_the_rider_reports_practice_against_an_exact_version(client, db):
    item = ok(add(client))
    rep = ok(report(client, item, note="Did three sets in the arena"))
    assert rep["kind"] == "self_report" and "Not a lesson or an assessment" in rep["label"] and rep["item_version"] == 1
    assert "reported_by_user_id" not in rep
    assert ok(report(client, item, note="Did three sets in the arena"))["id"] == rep["id"]  # exact replay
    assert code(report(client, item)) == "request_id_reused"  # same id, different body
    edited = ok(change(client, item, "pa-chg-1", text="Two-point, 3 x 2 minutes"))
    assert code(report(client, item, rid="pa-rep-2")) == "item_changed"
    view = ok(client.get("/api/my-practice/r_adult", headers=h("rider_pa")))
    assert view["self_reports"][0]["item_changed_since"] is True and view["items"][0]["text_version"] == edited["text_version"]
    staff = ok(client.get("/api/riders/r_adult/practice", headers=h()))
    assert staff["self_reports"][0]["item_changed_since"] is True


# Built when the test runs, from the per-test dates, so no value is fixed at collection.
@pytest.mark.parametrize("body", [lambda: {"practiced_on": "soon"},
                                  lambda: {"practiced_on": (date.fromisoformat(TODAY) + timedelta(days=2)).isoformat()},
                                  lambda: {"evidence": {"photo": "x.jpg"}}, lambda: {"item_version": True},
                                  lambda: {"practiced_on": YESTERDAY}])
def test_report_values_are_checked(client, db, body):
    item = ok(add(client))
    assert report(client, item, **body()).status_code in (409, 422)


def test_a_minors_guardian_reports_and_a_stranger_or_staff_cannot(client, db):
    item = ok(add(client, rider="r_minor", rid="pa-add-m"))
    assert ok(report(client, item, rid="pa-rep-g", user="guardian_pa"))["practiced_on"] == TODAY
    assert report(client, item, rid="pa-rep-s", user="stranger_pa").status_code == 404
    assert report(client, item, rid="pa-rep-t", user="trainer_pa").status_code == 403
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "revoked"}})
    assert report(client, item, rid="pa-rep-g2", user="guardian_pa").status_code == 404
    assert client.get("/api/my-practice/r_minor", headers=h("guardian_pa")).status_code == 404


def test_a_trainer_response_is_shared_only_when_chosen(client, db):
    item = ok(add(client))
    rep = ok(report(client, item))
    respond = lambda rid, **b: client.put(f"/api/practice-reports/{rep['id']}/response", headers=h(), json={"request_id": rid, **b})  # noqa: E731
    assert respond("pa-res-0", text="Good").status_code == 422  # shared must be chosen
    assert respond("pa-res-0b", text="Good", shared="yes").status_code == 422
    private = ok(respond("pa-res-1", text="Watch the heel", shared=False))
    assert private["response"]["shared"] is False
    family = ok(client.get("/api/my-practice/r_adult", headers=h("rider_pa")))
    assert family["self_reports"][0]["response"] is None
    assert code(respond("pa-res-2", text="Lovely", shared=True)) == "response_changed"
    shared = ok(respond("pa-res-3", text="Lovely", shared=True, replaces_responded_at=private["response"]["responded_at"]))
    family = ok(client.get("/api/my-practice/r_adult", headers=h("rider_pa")))
    assert family["self_reports"][0]["response"]["text"] == "Lovely" and "by_user_id" not in str(family["self_reports"][0])
    assert shared["response"]["shared"] is True
    assert client.put(f"/api/practice-reports/{rep['id']}/response", headers=h("trainer_2"),
                      json={"request_id": "pa-res-x", "text": "x", "shared": True}).status_code == 403


def test_the_timeline_keeps_kinds_apart_and_hides_archived_items_from_families(client, db):
    item = ok(add(client, rider="r_minor", rid="pa-add-m"))
    other = ok(add(client, rider="r_minor", rid="pa-add-m2", text="Old item"))
    ok(change(client, other, "pa-chg-a", status="archived"))
    ok(report(client, item, rid="pa-rep-g", user="guardian_pa"))
    family = ok(client.get("/api/my-practice/r_minor", headers=h("guardian_pa")))
    assert [i["text"] for i in family["items"]] == ["Two-point position, 3 x 1 minute"]
    assert [l["kind"] for l in family["observed_lessons"]] == ["lesson_completed_by_trainer"]
    assert family["formal_assessment"] is None and "There is no score" in family["note"]
    staff = ok(client.get("/api/riders/r_minor/practice", headers=h()))
    assert len(staff["items"]) == 2 and "earlier_versions" in staff["items"][0]


def test_writes_are_audited_and_the_switch_hides_everything(client, db, monkeypatch):
    item = ok(add(client))
    ok(report(client, item))
    actions = {r["action"] for r in db.audit_log.find({})}
    assert {"practice_item.added", "practice_report.submitted"} <= actions
    monkeypatch.setenv("TRAINING_FEATURES", "events")
    assert add(client, rid="pa-add-off").status_code == 404
    assert client.get("/api/my-practice/r_adult", headers=h("rider_pa")).status_code == 404



def test_a_minors_own_login_is_refused_and_their_guardian_keeps_the_list(client, db):
    item = ok(add(client, rider="r_minor", rid="pa-add-m"))
    assert report(client, item, rid="pa-rep-own", user="minor_pa").status_code == 403
    assert client.get("/api/my-practice/r_minor", headers=h("minor_pa")).status_code == 403
    assert ok(client.get("/api/my-practice/r_adult", headers=h("rider_pa")))["rider_id"] == "r_adult"  # an adult's own login is fine


def test_a_stale_minor_age_on_the_rider_record_refuses_the_riders_own_login_until_corrected(client, db):
    # Coming of age updates the profile and label but can leave a typed age behind; every fact must agree.
    db.riders.update_one({"id": "r_adult"}, {"$set": {"age": 15}})
    refused = client.get("/api/my-practice/r_adult", headers=h("rider_pa"))
    assert refused.status_code == 403 and "the age on their rider record" in refused.text
    db.riders.update_one({"id": "r_adult"}, {"$set": {"birthdate": "1990-01-01"}})  # a date of birth outranks a typed age
    assert ok(client.get("/api/my-practice/r_adult", headers=h("rider_pa")))["rider_id"] == "r_adult"


def test_a_guardian_without_lesson_participation_consent_sees_nothing(client, db):
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"authority_scopes": ["EVENT_SIGNUP"]}})
    assert client.get("/api/my-practice/r_minor", headers=h("guardian_pa")).status_code == 404


def test_a_guardians_contact_restriction_stops_trainer_text_to_the_minor(client, db):
    from core import minor_contact_restrictions as mcr
    db[mcr.COLLECTION].insert_one({"id": "mcr1", "barn_id": BARN, "student_profile_id": "s_minor", "guardian_user_id": "guardian_pa",
                                   "scope": "adult", "adult_user_id": "trainer_pa", "status": "active", "created_at": "2026-10-01T00:00:00+00:00"})
    assert add(client, rider="r_minor", rid="pa-add-blocked").status_code == 403


def test_lesson_authority_needs_a_standing_lesson_the_trainer_actually_teaches(client, db):
    db.lessons.update_one({"id": "l_minor"}, {"$set": {"status": "cancelled", "cancelled": True}})
    assert add(client, rider="r_minor", rid="pa-add-c").status_code == 403
    db.lessons.update_one({"id": "l_minor"}, {"$set": {"status": "scheduled", "cancelled": False, "deleted_at": "2026-10-21"}})
    assert add(client, rider="r_minor", rid="pa-add-d").status_code == 403
    db.lessons.update_one({"id": "l_minor"}, {"$unset": {"deleted_at": ""}, "$set": {"substitute_trainer_id": "trainer_2"}})
    assert add(client, rider="r_minor", rid="pa-add-s").status_code == 403
    assert ok(add(client, rider="r_minor", rid="pa-add-cover", user="trainer_2"))["rider_id"] == "r_minor"
    assert client.get("/api/riders/r_adult/practice", headers=h("trainer_2")).status_code == 403


def test_a_stale_screen_cannot_undo_an_archive(client, db):
    item = ok(add(client))
    ok(change(client, item, "pa-arch", status="archived"))
    assert change(client, item, "pa-unarch", status="active").status_code == 409


def test_a_report_replay_survives_a_later_edit(client, db):
    item = ok(add(client))
    rows = db.practice_reports.find
    scope = {"barn_id": BARN, "item_id": item["id"]}
    # The server commits the first request. Discard its response as a disconnected client would.
    report(client, item, note="Three sets")
    first, = rows(scope)
    edited = ok(change(client, item, "pa-chg-1", text="New wording"))

    recovered = ok(report(client, item, note="Three sets"))
    assert (recovered["id"], recovered["item_version"]) == (first["id"], 1)
    assert recovered["item_changed_since"] is True
    assert list(rows(scope)) == [first]

    fresh_request = "pa-rep-current"
    stale = report(client, item, rid=fresh_request, note="Four sets")
    assert stale.status_code == 409 and code(stale) == "item_changed"
    assert list(rows(scope)) == [first]

    family = ok(client.get("/api/my-practice/r_adult", headers=h("rider_pa")))
    current, = family["items"]
    assert current["text_version"] == edited["text_version"] == 2
    saved = ok(report(client, current, rid=fresh_request, note="Four sets"))
    assert saved["id"] != first["id"]
    assert {(row["id"], row["item_version"], row["note"]) for row in rows(scope)} == {
        (first["id"], 1, "Three sets"), (saved["id"], 2, "Four sets"),
    }


@pytest.mark.parametrize("body", [{"order": 0}, {"order": 10001}, {"order": True}, {"status": "deleted"}])
def test_item_changes_are_checked(client, db, body):
    item = ok(add(client))
    assert change(client, item, "pa-bad", **body).status_code == 422


def test_ids_from_another_barn_are_not_found(client, db):
    item = ok(add(client))
    rep = ok(report(client, item))
    assert change(client, item, "pa-far", user="other_bm", text="x").status_code == 404
    assert client.put(f"/api/practice-reports/{rep['id']}/response", headers=h("other_bm"),
                      json={"request_id": "pa-res-far", "text": "x", "shared": True}).status_code == 404


def test_an_adult_riders_linked_account_reports_too(client, db):
    db.riders.insert_one({"id": "r_linked", "barn_id": BARN, "full_name": "Lin", "minor_status": "adult",
                          "account_user_id": "stranger_pa", "trainer_id": "trainer_pa"})
    item = ok(add(client, rider="r_linked", rid="pa-add-l"))
    assert ok(report(client, item, rid="pa-rep-l", user="stranger_pa"))["kind"] == "self_report"


def test_observed_lessons_are_only_lessons_the_rider_actually_rode(client, db):
    db.lessons.insert_many([
        {"id": "l_deleted", "barn_id": BARN, "rider_id": "r_minor", "trainer_id": "trainer_pa", "completed": True,
         "start_time": "2026-10-19T10:00:00Z", "deleted_at": "2026-10-20"},
        {"id": "l_swapped", "barn_id": BARN, "rider_id": "r_minor", "substitute_rider_id": "r_adult", "trainer_id": "trainer_pa",
         "completed": True, "start_time": "2026-10-18T10:00:00Z"}])
    ids = [l["id"] for l in ok(client.get("/api/riders/r_minor/practice", headers=h()))["observed_lessons"]]
    assert ids == ["l_minor"]
    assert "l_swapped" in [l["id"] for l in ok(client.get("/api/riders/r_adult/practice", headers=h()))["observed_lessons"]]



def test_the_restriction_also_covers_text_edits_and_shared_responses_but_not_private_ones(client, db):
    from core import minor_contact_restrictions as mcr
    item = ok(add(client, rider="r_minor", rid="pa-add-m"))
    rep = ok(report(client, item, rid="pa-rep-g", user="guardian_pa"))
    db[mcr.COLLECTION].insert_one({"id": "mcr2", "barn_id": BARN, "student_profile_id": "s_minor", "guardian_user_id": "guardian_pa",
                                   "scope": "adult", "adult_user_id": "trainer_pa", "status": "active", "created_at": "2026-10-01T00:00:00+00:00"})
    assert change(client, item, "pa-chg-r", text="New words").status_code == 403
    respond = lambda rid, **b: client.put(f"/api/practice-reports/{rep['id']}/response", headers=h(), json={"request_id": rid, **b})  # noqa: E731
    assert respond("pa-res-r1", text="Well done", shared=True).status_code == 403
    assert ok(respond("pa-res-r2", text="Internal note", shared=False))["response"]["shared"] is False
    assert ok(change(client, item, "pa-chg-o", order=3))["order"] == 3  # no new text reaches the minor


def test_practice_is_judged_against_the_items_barn_local_day(client, db):
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "Pacific/Kiritimati"}})  # UTC+14
    item = ok(add(client))
    db.practice_items.update_one({"id": item["id"]}, {"$set": {"created_at": "2026-10-01T12:00:00+00:00"}})  # 2 Oct locally
    assert report(client, item, rid="pa-rep-early", practiced_on="2026-10-01").status_code == 422
    assert ok(report(client, item, rid="pa-rep-ok", practiced_on="2026-10-02"))["practiced_on"] == "2026-10-02"


def _admit_account_links(monkeypatch, db, *modules):
    """Visibility as it was before #684: an account link admitted the rider on the record's own label.

    #684 now stops a mislabelled minor at visible_riders (404). These tests keep practice's own
    refusal under test as the second layer, by restoring the old, looser visibility.
    """
    from core import own_lessons
    real = own_lessons.visible_riders

    async def looser(database, user):
        rows = await real(database, user)
        seen = {r["id"] for r in rows}
        linked = await database.riders.find({"barn_id": user.get("barn_id"), "account_user_id": user.get("id")}, {"_id": 0}).to_list(50)
        return rows + [r for r in linked if r["id"] not in seen]
    monkeypatch.setattr(own_lessons, "visible_riders", looser)
    for module in modules:
        monkeypatch.setattr(module, "visible_riders", looser)


@pytest.mark.parametrize("looser", [False, True])
@pytest.mark.parametrize("linked", ["stranger_pa", "minor_pa"])
def test_an_account_link_never_reaches_a_minor_whose_record_wrongly_says_adult(client, db, monkeypatch, linked, looser):
    """The rider record says adult, but the profile says minor. Whoever holds the account link, a payer
    (the governed case) or the minor themself, gets no trainer text and cannot report."""
    db.student_profiles.insert_one({"id": "s_mislabelled", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    db.riders.insert_one({"id": "r_mislabelled", "barn_id": BARN, "full_name": "Mo", "student_profile_id": "s_mislabelled",
                          "minor_status": "adult", "account_user_id": linked, "trainer_id": "trainer_pa"})
    item = ok(add(client, rider="r_mislabelled", rid="pa-add-ml", text="TRAINER TEXT"))
    if looser:  # practice's own refusal, the second layer
        _admit_account_links(monkeypatch, db)
    want = 403 if looser else 404  # #684: visible_riders itself no longer admits the link
    refused = client.get("/api/my-practice/r_mislabelled", headers=h(linked))
    assert refused.status_code == want and "TRAINER TEXT" not in refused.text
    assert report(client, item, rid="pa-rep-ml", user=linked).status_code == want


def test_an_adult_linked_by_account_still_reads_their_own_list(client, db):
    db.riders.insert_one({"id": "r_linked", "barn_id": BARN, "full_name": "Lee", "minor_status": "adult",
                          "account_user_id": "rider_pa", "trainer_id": "trainer_pa", "birthdate": "1990-01-01"})
    ok(add(client, rider="r_linked", rid="pa-add-ln", text="Adult item"))
    assert "Adult item" in client.get("/api/my-practice/r_linked", headers=h("rider_pa")).text



def test_a_verified_guardian_who_is_also_the_payer_keeps_their_wards_list(client, db):
    """Staff recorded an adult age on the rider record and linked the parent as payer; the profile still says minor."""
    db.riders.update_one({"id": "r_minor"}, {"$set": {"minor_status": "adult", "account_user_id": "guardian_pa"}})
    ok(add(client, rider="r_minor", rid="pa-add-gp", text="Heels down"))
    assert "Heels down" in client.get("/api/my-practice/r_minor", headers=h("guardian_pa")).text


@pytest.mark.parametrize("looser", [False, True])
def test_an_account_linked_rider_whose_profile_has_no_age_fails_closed_and_says_why(client, db, monkeypatch, looser):
    db.student_profiles.insert_one({"id": "s_noage", "barn_id": BARN})
    db.riders.insert_one({"id": "r_noage", "barn_id": BARN, "full_name": "Noa", "student_profile_id": "s_noage", "minor_status": "adult",
                          "age": 30, "account_user_id": "stranger_pa", "trainer_id": "trainer_pa"})
    if looser:
        _admit_account_links(monkeypatch, db)
    refused = client.get("/api/my-practice/r_noage", headers=h("stranger_pa"))
    if looser:
        assert refused.status_code == 403 and "check the rider's student profile" in refused.text
    else:
        assert refused.status_code == 404  # #684: a profile without an age is not adult, so the link does not admit


def test_a_completed_lesson_stored_without_an_offset_reads_on_the_barns_clock(client, db):
    # Schedule on the same page shows the barn's wall clock: the practice list must agree in any browser's zone.
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Denver"}})
    db.lessons.insert_one({"id": "l_wall", "barn_id": BARN, "rider_id": "r_adult", "trainer_id": "trainer_pa", "start_time": "2026-10-20T16:00:00", "completed": True})
    view = ok(client.get("/api/my-practice/r_adult", headers=h("rider_pa")))
    assert view["observed_lessons"][0]["start_time"] == "2026-10-20T16:00:00-06:00"


# FF-16-R003: a draft the trainer confirmed. The lane's sources and limits are in test_ai_practice_checklist.py.
def _draft(db, job="job_chk", user="trainer_pa", lesson="l_adult", status="draft_ready", **extra):
    db.ai_draft_jobs.insert_one({"_id": job, "id": job, "user_id": user, "barn_id": BARN, "source_type": "cited_summary", "status": status,
                                 "cited_summary_context": {"kind": "practice-checklist", "subject": lesson}, **extra})


def _save(client, rid, job="job_chk", rider="r_adult", **body):
    return client.post(f"/api/riders/{rider}/practice-items", headers=h(), json={"request_id": rid, "text": "Two-point, 3 x 1 minute", "ai_draft": {"job_id": job, "point": 0}, **body})


CITED = [{"id": "lesson:l_adult", "label": "This lesson", "kind": "lesson"}]


@pytest.fixture
def lane(db, monkeypatch):
    from core import ai_practice_checklist

    async def cited(db, reader, job_id, point):  # reading a real draft is covered in test_ai_practice_checklist.py
        return CITED
    monkeypatch.setattr(ai_practice_checklist, "_cited", cited)
    monkeypatch.setenv("AI_FEATURES", "assistant_practice_checklist")
    db.lessons.insert_one({"id": "l_adult", "barn_id": BARN, "rider_id": "r_adult", "trainer_id": "trainer_pa", "start_time": "2026-10-21T10:00:00Z"})
    return db


def test_a_confirmed_draft_carries_the_note_to_the_family_and_staff(client, lane):
    _draft(lane)
    item = ok(_save(client, "pa-ai-1"))
    assert item["ai_drafted"] is True and item["ai_note"] == "AI assisted. Trainer confirmed."
    assert "ai_draft_job_id" not in item
    family = ok(client.get("/api/my-practice/r_adult", headers=h("rider_pa")))
    assert [(i["text"], i["ai_note"]) for i in family["items"]] == [("Two-point, 3 x 1 minute", "AI assisted. Trainer confirmed.")]
    assert "ai_draft_job_id" not in json.dumps(family) and "ai_sources" not in json.dumps(family)
    staff = ok(client.get("/api/riders/r_adult/practice", headers=h()))["items"][0]
    assert staff["ai_drafted"] is True and staff["ai_sources"] == CITED  # traceable after saving, by staff
    assert item["ai_sources"] == CITED
    # Editing it keeps the note: the trainer's wording, from an AI draft.
    edited = ok(change(client, item, "pa-ai-2", text="Two-point, 5 x 1 minute"))
    assert edited["ai_note"] == item["ai_note"] and edited["ai_sources"] == CITED
    assert lane.practice_items.find_one({"id": item["id"]})["ai_draft_job_id"] == "job_chk"
    # A resend returns the same item.
    assert ok(_save(client, "pa-ai-1"))["id"] == item["id"]


def test_an_item_the_trainer_wrote_has_no_note_and_a_client_cannot_set_it(client, lane):
    item = ok(client.post("/api/riders/r_adult/practice-items", headers=h(), json={
        "request_id": "pa-ai-3", "text": "My own item", "ai_drafted": True, "ai_note": "Forged", "ai_sources": CITED}))
    assert "ai_drafted" not in item and "ai_note" not in item and "ai_sources" not in item
    stored = lane.practice_items.find_one({"id": item["id"]})
    assert "ai_drafted" not in stored and "ai_sources" not in stored


@pytest.mark.parametrize("draft, status", [
    ({"user": "trainer_2"}, 404), ({"status": "draft_processing"}, 404), ({"status": "draft_failed"}, 404),
    ({"deleted_at": "2026-11-01"}, 404), ({"lesson": "l_minor"}, 409)])
def test_a_draft_that_is_not_this_trainers_for_this_rider_is_refused(client, lane, draft, status):
    _draft(lane, **draft)
    assert _save(client, "pa-ai-4").status_code == status
    assert lane.practice_items.count_documents({}) == 0


@pytest.mark.parametrize("reference", [{"job_id": "missing"}, {"job_id": {"$ne": None}}, {}, "job_chk", 7])
def test_a_bad_draft_reference_saves_nothing(client, lane, reference):
    _draft(lane)
    response = client.post("/api/riders/r_adult/practice-items", headers=h(), json={"request_id": "pa-ai-5", "text": "x", "ai_draft": reference})
    assert response.status_code == 404
    assert lane.practice_items.count_documents({}) == 0


def test_a_draft_that_cannot_be_read_saves_nothing(client, lane, monkeypatch):
    from fastapi import HTTPException
    from core import ai_practice_checklist

    async def unreadable(db, reader, job_id, point):
        raise HTTPException(503, {"code": "ai_original_source_unavailable", "message": "Unavailable."})
    monkeypatch.setattr(ai_practice_checklist, "_cited", unreadable)
    _draft(lane)
    assert _save(client, "pa-ai-10").status_code == 503
    assert lane.practice_items.count_documents({}) == 0


def test_another_kinds_summary_is_not_a_draft(client, lane):
    _draft(lane)
    lane.ai_draft_jobs.update_one({"id": "job_chk"}, {"$set": {"cited_summary_context.kind": "lesson-prep"}})
    assert _save(client, "pa-ai-6").status_code == 404


def test_a_draft_cannot_be_saved_with_the_lane_off_or_after_the_lesson_is_cancelled(client, lane, monkeypatch):
    _draft(lane)
    monkeypatch.delenv("AI_FEATURES")
    assert _save(client, "pa-ai-7").status_code == 404
    monkeypatch.setenv("AI_FEATURES", "assistant_practice_checklist")
    lane.lessons.update_one({"id": "l_adult"}, {"$set": {"status": "cancelled"}})
    assert _save(client, "pa-ai-7").status_code in (403, 409)
    assert lane.practice_items.count_documents({}) == 0


def test_a_restricted_trainer_is_refused_even_with_a_draft(client, lane):
    _draft(lane, user="trainer_2")
    response = client.post("/api/riders/r_adult/practice-items", headers=h("trainer_2"), json={
        "request_id": "pa-ai-8", "text": "x", "ai_draft": {"job_id": "job_chk"}})
    assert response.status_code == 403


def test_the_audit_says_a_draft_was_confirmed(client, lane):
    _draft(lane)
    item = ok(_save(client, "pa-ai-9"))
    row = lane.audit_log.find_one({"action": "practice_item.added", "resource_id": item["id"]})
    assert row and row["metadata"]["ai_drafted"] is True


def test_the_menu_can_ask_whether_practice_is_on(client, db, monkeypatch):
    assert ok(client.get("/api/practice/available", headers=h()))["available"] is True
    monkeypatch.setenv("TRAINING_FEATURES", "events")
    assert client.get("/api/practice/available", headers=h()).status_code == 404


def _order(client, rider="r_adult", user="trainer_pa", **body):
    return client.put(f"/api/riders/{rider}/practice-order", headers=h(user), json=body)


def test_a_reorder_is_one_request_and_undoes_a_tie_an_older_move_left(client, db):
    a, b, c = (ok(add(client, rid=f"pa-ord-{n}", text=n)) for n in "abc")
    db.practice_items.update_one({"id": a["id"]}, {"$set": {"order": 2}})  # a tie the old two-step move could leave for good
    db.practice_items.update_one({"id": c["id"]}, {"$set": {"order": 2}})
    view = ok(_order(client, item_ids=[c["id"], a["id"], b["id"]]))
    assert [i["text"] for i in view["items"]] == ["c", "a", "b"]
    assert [i["order"] for i in view["items"]] == [1, 2, 3]
    assert [i["version"] for i in view["items"]] == [1, 1, 1]  # a reorder never refuses someone's open edit
    assert ok(_order(client, item_ids=[c["id"], a["id"], b["id"]]))["items"] == view["items"]  # the same list again changes nothing
    assert "practice_item.reordered" in {r["action"] for r in db.audit_log.find({})}
    assert ok(client.get("/api/my-practice/r_adult", headers=h("rider_pa")))["items"][0]["text"] == "c"


def test_a_reorder_needs_exactly_the_list_on_screen(client, db):
    a, b = (ok(add(client, rid=f"pa-ord2-{n}", text=n)) for n in "ab")
    assert code(_order(client, item_ids=[a["id"]])) == "item_changed"
    assert code(_order(client, item_ids=[a["id"], b["id"], "gone"])) == "item_changed"
    assert _order(client, item_ids=[a["id"], a["id"]]).status_code == 422
    assert _order(client, item_ids="nope").status_code == 422
    ok(change(client, a, "pa-ord2-x", status="archived"))
    assert code(_order(client, item_ids=[a["id"], b["id"]])) == "item_changed"  # archived since the screen was read
    ok(_order(client, item_ids=[b["id"]]))


def test_only_someone_who_keeps_the_list_can_reorder_it(client, db):
    a = ok(add(client, rid="pa-ord3-a"))
    assert _order(client, user="trainer_2", item_ids=[a["id"]]).status_code == 403
    assert _order(client, user="rider_pa", item_ids=[a["id"]]).status_code == 403
    assert _order(client, rider="r_nobody", item_ids=[a["id"]]).status_code == 404



@pytest.fixture
def media_case(client, db, monkeypatch):
    import hashlib
    import io
    from PIL import Image

    monkeypatch.setenv("TRAINING_FEATURES", "practice,practice_media")
    db.riders.update_one({"id": "r_minor"}, {"$set": {"trainer_id": "trainer_pa"}})
    db.guardian_links.update_one({"id": "gl"}, {"$addToSet": {"authority_scopes": "MEDIA_RELEASE"}})
    item = ok(add(client, rider="r_minor"))
    output = io.BytesIO()
    Image.new("RGB", (2, 2)).save(output, format="PNG")
    content = output.getvalue()
    terms = {"report_request_id": "report-with-file", "version": item["version"], "reviewer_id": "trainer_pa",
             "purpose": "private_practice_review", "policy_version": "practice-media-v1", "accepted": True,
             "sha256": hashlib.sha256(content).hexdigest(), "mime_type": "image/png", "size": len(content),
             "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()}
    return item, content, terms


def _grant(client, item, terms):
    return client.post(f"/api/practice-items/{item['id']}/media-consents", headers=h("guardian_pa"), json=terms)


def _upload(client, consent, content):
    return client.put(f"/api/practice-media/{consent}/file", headers={**h("guardian_pa"), "Content-Type": "image/png"},
                      content=content)


@pytest.mark.parametrize("loss", ["revoked", "expired", "role", "assignment", "media_scope", "lesson_scope", "policy"])
def test_private_practice_file_journey_and_live_authority(client, db, media_case, loss):
    item, content, terms = media_case
    consent = ok(_grant(client, item, terms))["consent_id"]
    assert ok(_grant(client, item, terms))["consent_id"] == consent
    wrong_file = content[:-1] + bytes([content[-1] ^ 1])
    assert _upload(client, consent, wrong_file).status_code == 422
    assert _upload(client, consent, content + b"x").status_code == 422
    assert _upload(client, consent, content).status_code == 204
    def submit(rid=terms["report_request_id"]):
        return report(client, item, rid, "guardian_pa", evidence={"consent_id": consent})

    assert submit("another-report").status_code == 404
    saved = ok(submit())
    assert ok(submit()) == saved
    url = f"/api/practice-reports/{saved['id']}/file"
    for actor in ("guardian_pa", "trainer_pa"):
        opened = client.get(url, headers=h(actor))
        assert opened.content == content and "no-store" in opened.headers["cache-control"]
    for actor in ("minor_pa", "stranger_pa", "manager_pa", "trainer_2", "other_bm"):
        denied = client.get(url, headers=h(actor))
        assert denied.status_code == 404 and denied.json() == {"detail": "Not found"}
    listing = ok(client.get("/api/riders/r_minor/practice", headers=h("manager_pa")))
    assert consent not in json.dumps(listing) and terms["sha256"] not in json.dumps(listing)
    if loss == "revoked":
        url_revoke = f"/api/practice-media/{consent}"
        assert client.delete(url_revoke, headers=h("stranger_pa")).status_code == 404
        assert client.delete(url_revoke, headers=h("guardian_pa")).status_code == 204
        assert _grant(client, item, terms).status_code == 404
    elif loss == "expired":
        db.private_practice_media.update_one({"_id": consent}, {"$set": {"expires_at": datetime(2000, 1, 1)}})
    elif loss == "policy":
        db.private_practice_media.update_one({"_id": consent}, {"$set": {"policy_version": "retired"}})
    elif loss == "role":
        db.users.update_one({"id": "trainer_pa"}, {"$set": {"role": "barn_manager"}})
    elif loss == "assignment":
        db.riders.update_one({"id": "r_minor"}, {"$set": {"trainer_id": "trainer_2"}})
    else:
        scope = "MEDIA_RELEASE" if loss == "media_scope" else "LESSON_PARTICIPATION"
        db.guardian_links.update_one({"id": "gl"}, {"$pull": {"authority_scopes": scope}})
    for actor in ("guardian_pa", "trainer_pa"):
        denied = client.get(url, headers=h(actor))
        assert denied.status_code == 404 and denied.json() == {"detail": "Not found"}
    assert submit().status_code in (403, 404)
    assert _upload(client, consent, content).status_code == 404


def test_private_practice_consent_terms_and_item_version(client, db, media_case):
    item, content, terms = media_case
    for wrong in ({"accepted": False}, {"purpose": "marketing"}, {"audience": "public"}, {"mime_type": "image/svg+xml"}):
        assert _grant(client, item, {**terms, **wrong}).status_code == 422
    assert _grant(client, item, {**terms, "reviewer_id": "trainer_2"}).status_code == 404
    consent = ok(_grant(client, item, terms))["consent_id"]
    assert _upload(client, consent, content).status_code == 204
    edited = ok(change(client, item, "edit-media-item", text="New exercise"))
    for version in (item["text_version"], edited["text_version"]):
        res = report(client, item, terms["report_request_id"], "guardian_pa", item_version=version,
                     evidence={"consent_id": consent})
        assert res.status_code in (404, 409)
    assert db.practice_reports.count_documents({}) == 0


def test_private_practice_refuses_unsigned_and_invalid_bytes(client, db, media_case, monkeypatch):
    import hashlib

    item, png, terms = media_case
    for scope in ("workflow:media_release", "student:s_minor:workflow:media_release"):
        db.guardian_workflow_consents.insert_one({"id": scope, "barn_id": BARN, "student_profile_id": "s_minor",
            "guardian_user_id": "guardian_pa", "workflow": "media_release", "status": "granted", "scope_reference": scope})
        assert report(client, item, terms["report_request_id"], "guardian_pa", evidence={"scope_reference": scope}).status_code == 422
    assert report(client, item, terms["report_request_id"], "guardian_pa", evidence={"url": "https://example.invalid/p"}).status_code == 422
    invalid_png = png + b"trailing data"
    grant = ok(_grant(client, item, {**terms, "size": len(invalid_png), "sha256": hashlib.sha256(invalid_png).hexdigest()}))
    assert _upload(client, grant["consent_id"], invalid_png).status_code == 422
    assert report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant).status_code == 404
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    assert _grant(client, item, terms).status_code == 404
    assert report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant).status_code == 422
    assert db.practice_reports.count_documents({}) == 0


def test_private_practice_grant_needs_distinct_guardian_media_authority(client, db, media_case):
    item, _, terms = media_case
    db.riders.update_one({"id": "r_minor"}, {"$set": {"account_user_id": "guardian_pa"}})
    db.guardian_links.update_one({"id": "gl"}, {"$pull": {"authority_scopes": "MEDIA_RELEASE"}})
    assert report(client, item, user="guardian_pa").status_code == 200
    assert _grant(client, item, terms).status_code == 404
    assert client.get(f"/api/practice-items/{item['id']}/media-reviewer", headers=h("guardian_pa")).status_code == 404
    assert db.private_practice_media.count_documents({}) == 0


def test_revoking_an_unbound_upload_prevents_a_first_bind(client, db, media_case):
    item, content, terms = media_case
    grant = ok(_grant(client, item, terms))
    consent = grant["consent_id"]
    assert _upload(client, consent, content).status_code == 204
    assert client.delete(f"/api/practice-media/{consent}", headers=h("guardian_pa")).status_code == 204
    assert report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant).status_code == 404
    assert db.practice_reports.count_documents({}) == 0
    assert "content" not in db.private_practice_media.find_one({"_id": consent})


def test_program_and_private_media_gates_on_the_same_rider(client, db, media_case, monkeypatch):
    from test_rider_programs import definition

    both = "practice,rider_programs,practice_media"
    monkeypatch.setenv("TRAINING_FEATURES", both)
    item, content, terms = media_case
    grant = ok(_grant(client, item, terms))
    assert _upload(client, grant["consent_id"], content).status_code == 204
    saved = ok(report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant))
    file_path = f"/api/practice-reports/{saved['id']}/file"

    program = ok(client.post("/api/rider-programs", headers=h(), json={
        "definition": definition(), "expected_version": 0, "request_id": "create-combined-program"}))
    progress_path = "/api/riders/r_minor/program"
    enrolled = ok(client.post(progress_path + "/enroll", headers=h(), json={
        **program, "level_id": "first", "expected_version": 0, "request_id": "enroll-combined-rider"}))

    def read(path, actor="guardian_pa"):
        return client.get(path, headers=h(actor))

    profile_path = "/api/riders/r_minor/profile"
    list_path = "/api/my-practice/r_minor"
    available = "/api/practice/available"
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    profile = ok(read(profile_path))
    timeline = ok(read(list_path))
    assert "rider_program" not in profile and "private_media_enabled" not in timeline
    assert [row["id"] for row in timeline["self_reports"]] == [saved["id"]]
    for private_value in (grant["consent_id"], terms["sha256"], program["program_id"], enrolled["enrollment_id"]):
        assert private_value not in json.dumps([profile, timeline])

    for flags, programs_on, media_on in (
        ("practice", False, False), ("practice,rider_programs", True, False),
        ("practice,practice_media", False, True), (both, True, True),
    ):
        monkeypatch.setenv("TRAINING_FEATURES", flags)
        assert ok(read(available, "trainer_pa")) == ({"available": True, "rider_programs": True}
                                                     if programs_on else {"available": True})
        assert ok(read(available)) == {"available": True}
        projected = ok(read(profile_path))
        direct = read(progress_path)
        if programs_on:
            progress = ok(direct)
            assert progress["can_manage"] is False and progress["current"]["id"] == enrolled["enrollment_id"]
            assert "no-store" in direct.headers["cache-control"]
            assert projected == {**profile, "rider_program": progress}
            for private_value in (grant["consent_id"], terms["sha256"]):
                assert private_value not in direct.text
        else:
            assert direct.status_code == 404 and projected == profile
        assert ok(read(list_path)) == ({**timeline, "private_media_enabled": True} if media_on else timeline)
        unsigned = report(client, item, "unsigned-report", "guardian_pa", evidence={"mime_type": "image/png"})
        assert unsigned.status_code == 422
        opened = read(file_path)
        if media_on:
            assert opened.status_code == 200 and opened.content == content
            assert "no-store" in opened.headers["cache-control"]
        else:
            assert opened.status_code == 404 and opened.json() == {"detail": "Not found"}

    mark = client.post(progress_path + "/mark", headers=h("guardian_pa"), json={
        "enrollment_id": enrolled["enrollment_id"], "expected_version": enrolled["version"],
        "request_id": "guardian-cannot-mark", "step_id": "care"})
    assert mark.status_code == 404 and mark.json() == {"detail": "Not found"}
    assert "rider_program" not in ok(read(profile_path, "manager_pa"))
    for path in (progress_path, file_path):
        denied = read(path, "manager_pa")
        assert denied.status_code == 404 and denied.json() == {"detail": "Not found"}
    for flags in ("", "rider_programs,practice_media"):
        monkeypatch.setenv("TRAINING_FEATURES", flags)
        for path in (available, profile_path, list_path, progress_path, file_path):
            assert read(path).status_code == 404

    monkeypatch.setenv("TRAINING_FEATURES", both)
    db.guardian_links.update_one({"id": "gl"}, {"$pull": {"authority_scopes": "MEDIA_RELEASE"}})
    assert read(file_path).status_code == 404
    assert ok(read(profile_path))["rider_program"]["current"]["id"] == enrolled["enrollment_id"]


@pytest.mark.parametrize("party", ["guardian_pa", "trainer_pa"])
@pytest.mark.parametrize("loss", ["withdrawn", "demoted", "roleless"])
def test_photo_uses_current_facility_membership_throughout(client, db, media_case, party, loss):
    item, content, terms = media_case
    role = ROLES[party]
    row = {"user_id": party, "account_type": "facility", "account_id": BARN,
           "membership_status": "active", "role_status": "active", "role": role}
    db.account_memberships.insert_one({**row, "id": "mirror", "source": "users_mirror"})
    db.account_memberships.insert_one({**row, "id": "explicit", "source": "invite", "is_primary": True})

    grant = ok(_grant(client, item, terms))
    consent = grant["consent_id"]
    assert _upload(client, consent, content).status_code == 204
    def submit():
        return report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant)
    saved = ok(submit())
    url = f"/api/practice-reports/{saved['id']}/file"
    assert client.get(url, headers=h("trainer_pa")).content == content

    other_terms = {**terms, "report_request_id": "still-unbound"}
    unbound = ok(_grant(client, item, other_terms))
    assert _upload(client, unbound["consent_id"], content).status_code == 204
    update = {"membership_status": "ended"} if loss == "withdrawn" else {"role": "groom" if loss == "demoted" else ""}
    db.account_memberships.update_one({"id": "explicit"}, {"$set": update})
    if loss != "withdrawn":
        db.account_memberships.insert_one({**row, "id": "later-eligible", "source": "invite"})
    assert db.users.find_one({"id": party})["role"] == role
    denied = [client.get(f"/api/practice-items/{item['id']}/media-reviewer", headers=h("guardian_pa")),
              _grant(client, item, {**terms, "report_request_id": "new-consent"}),
              _upload(client, consent, content), submit(),
              report(client, item, "still-unbound", "guardian_pa", evidence=unbound)]
    denied.extend(client.get(url, headers=h(uid)) for uid in ("guardian_pa", "trainer_pa"))
    for reply in denied:
        assert reply.status_code == 404 and reply.json() == {"detail": "Not found"}
    assert db.practice_reports.count_documents({}) == 1
    assert client.delete(f"/api/practice-media/{consent}", headers=h("guardian_pa")).status_code == 204


@pytest.mark.parametrize("disabled", ["practice", "practice_media", ""])
def test_grantor_finds_and_withdraws_bound_and_unbound_photos_while_off(client, db, media_case, monkeypatch, disabled):
    item, content, terms = media_case
    issued = []
    for rid in ("bound-photo", "unbound-photo"):
        grant = ok(_grant(client, item, {**terms, "report_request_id": rid}))
        issued.append(grant["consent_id"])
        assert _upload(client, issued[-1], content).status_code == 204
    saved = ok(report(client, item, "bound-photo", "guardian_pa", evidence={"consent_id": issued[0]}))
    file_path = f"/api/practice-reports/{saved['id']}/file"
    discover = "/api/my-practice-photo-consents"
    monkeypatch.setenv("TRAINING_FEATURES", disabled)
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "revoked"}})
    result = client.get(discover, headers=h("guardian_pa"))
    entries = ok(result)
    assert "no-store" in result.headers["cache-control"]
    assert {r["consent_id"] for r in entries} == set(issued)
    assert all(set(r) == {"consent_id", "granted_at"} for r in entries)
    db.account_memberships.insert_one({"id": "other-facility", "user_id": "guardian_pa", "source": "invite",
        "account_type": "facility", "barn_id": "barn_pa_other", "membership_status": "active", "role": "parent"})
    away = {**h("guardian_pa"), "X-Active-Barn": "barn_pa_other"}
    assert ok(client.get(discover, headers=away)) == []
    assert client.delete("/api/practice-media/" + issued[1], headers=away).status_code == 404
    for uid in ("stranger_pa", "trainer_pa", "other_bm"):
        assert ok(client.get(discover, headers=h(uid))) == []
        assert client.delete(file_path, headers=h(uid)).status_code == 404
        assert client.delete("/api/practice-media/" + issued[1], headers=h(uid)).status_code == 404
    assert client.get(file_path, headers=h("trainer_pa")).status_code == 404
    assert _upload(client, issued[1], content).status_code == 404
    for path in (file_path, "/api/practice-media/" + issued[1]):
        for _ in range(2):
            assert client.delete(path, headers=h("guardian_pa")).status_code == 204
    assert ok(client.get(discover, headers=h("guardian_pa"))) == []
    monkeypatch.setenv("TRAINING_FEATURES", "practice,practice_media")
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    db.account_memberships.delete_one({"id": "other-facility"})
    assert _grant(client, item, {**terms, "report_request_id": "new-after-reenable"}).status_code == 200
    assert client.get(file_path, headers=h("trainer_pa")).status_code == 404
    assert _upload(client, issued[1], content).status_code == 404
    assert db.private_practice_media.count_documents({"content": {"$exists": True}}) == 0


def test_refused_practice_date_releases_only_unbound_upload(client, db, media_case):
    item, content, terms = media_case
    grant = ok(_grant(client, item, terms))
    assert _upload(client, grant["consent_id"], content).status_code == 204
    refused = report(client, item, terms["report_request_id"], "guardian_pa", practiced_on=YESTERDAY, evidence=grant)
    assert refused.status_code == 422 and "before this item was added" in refused.json()["detail"]
    assert db.practice_reports.count_documents({}) == 0
    row = db.private_practice_media.find_one({"_id": grant["consent_id"]})
    assert row["revoked_at"] and "content" not in row
    assert _upload(client, grant["consent_id"], content).status_code == 404

    grant = ok(_grant(client, item, {**terms, "report_request_id": "today-photo"}))
    assert _upload(client, grant["consent_id"], content).status_code == 204
    def submit(**changes):
        return report(client, item, "today-photo", "guardian_pa", evidence=grant, **changes)
    first = ok(submit())
    assert submit(practiced_on=YESTERDAY).status_code == 409
    assert ok(submit()) == first
    assert db.practice_reports.count_documents({}) == 1
    assert client.get(f"/api/practice-reports/{first['id']}/file", headers=h("trainer_pa")).content == content


def _upload_kept(db, consent):
    row = db.private_practice_media.find_one({"_id": consent})
    return row["revoked_at"] is None and "content" in row


@pytest.mark.parametrize("cause", ["item_edit", "reviewer", "switched_off", "lesson_scope"])
def test_refused_photo_report_releases_its_own_unbound_upload(client, db, media_case, monkeypatch, cause):
    # The form starts a new attempt after any refusal, so the refused attempt's upload must not linger.
    item, content, terms = media_case
    grant = ok(_grant(client, item, terms))
    assert _upload(client, grant["consent_id"], content).status_code == 204
    if cause == "item_edit":
        ok(change(client, item, "edit-after-upload", text="New exercise"))
    elif cause == "reviewer":
        db.riders.update_one({"id": "r_minor"}, {"$set": {"trainer_id": "trainer_2"}})
    elif cause == "switched_off":
        monkeypatch.setenv("TRAINING_FEATURES", "practice")
    else:
        db.guardian_links.update_one({"id": "gl"}, {"$pull": {"authority_scopes": "LESSON_PARTICIPATION"}})
    refused = report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant)
    assert refused.status_code in ({422} if cause == "switched_off" else {403, 404})
    assert db.practice_reports.count_documents({}) == 0
    row = db.private_practice_media.find_one({"_id": grant["consent_id"]})
    assert row["revoked_at"] and "content" not in row


def test_refused_photo_report_releases_only_its_own_unbound_upload(client, db, media_case):
    item, content, terms = media_case
    other = ok(add(client, rider="r_minor", rid="pa-add-2", text="Sitting trot"))
    elsewhere = ok(_grant(client, other, {**terms, "version": other["version"]}))
    later = ok(_grant(client, item, {**terms, "report_request_id": "later-photo"}))
    saved_grant = ok(_grant(client, item, {**terms, "report_request_id": "saved-photo"}))
    for grant in (elsewhere, later, saved_grant):
        assert _upload(client, grant["consent_id"], content).status_code == 204
    # Same request id, another item's consent: refused, and the other item's upload stays.
    assert report(client, item, terms["report_request_id"], "guardian_pa", evidence=elsewhere).status_code == 404
    assert _upload_kept(db, elsewhere["consent_id"])
    # Another person sending this consent for its own request and item: refused, and the upload stays.
    assert report(client, item, "later-photo", "stranger_pa", evidence=later).status_code == 404
    assert _upload_kept(db, later["consent_id"])
    # Another request's consent: refused, and that request can still use its upload.
    assert report(client, item, "first-try", "guardian_pa", evidence=later).status_code == 404
    assert _upload_kept(db, later["consent_id"])
    ok(report(client, item, "later-photo", "guardian_pa", evidence=later))
    # A saved report's exact retry after an item edit answers with that report, and its file stays.
    saved = ok(report(client, item, "saved-photo", "guardian_pa", evidence=saved_grant))
    ok(change(client, item, "edit-after-save", text="New exercise"))
    assert ok(report(client, item, "saved-photo", "guardian_pa", evidence=saved_grant))["id"] == saved["id"]
    assert _upload_kept(db, saved_grant["consent_id"])


def test_photo_report_server_failure_keeps_its_upload_for_the_retry(client, db, media_case, monkeypatch):
    from fastapi import HTTPException
    from core import practice_assignments as pa

    item, content, terms = media_case
    grant = ok(_grant(client, item, terms))
    assert _upload(client, grant["consent_id"], content).status_code == 204

    async def unavailable(*args):
        raise HTTPException(503, "Synthetic outage after the photo check")

    def send():
        return report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant)
    with monkeypatch.context() as patch:
        patch.setattr(pa, "_barn_today", unavailable)
        assert send().status_code == 503
    assert _upload_kept(db, grant["consent_id"])
    saved = ok(send())
    assert client.get(f"/api/practice-reports/{saved['id']}/file", headers=h("trainer_pa")).content == content


def test_refused_photo_report_ignores_operator_shaped_ids(client, db, media_case):
    item, content, terms = media_case
    grant = ok(_grant(client, item, terms))
    assert _upload(client, grant["consent_id"], content).status_code == 204
    rid = terms["report_request_id"]
    assert report(client, item, rid, "guardian_pa", evidence={"consent_id": {"$ne": ""}}).status_code == 422
    assert report(client, item, {"$ne": ""}, "guardian_pa", evidence=grant).status_code == 422
    assert _upload_kept(db, grant["consent_id"])
    ok(report(client, item, rid, "guardian_pa", evidence=grant))


def test_photo_secondary_barn_reviewer_uses_first_current_local_role(client, db, media_case):
    item, content, terms = media_case
    db.users.update_one({"id": "trainer_pa"}, {"$set": {"barn_id": "barn_pa_other", "role": "groom"}})
    base = {"user_id": "trainer_pa", "source": "invite", "account_type": "facility",
            "membership_status": "active", "role_status": "active", "account_id": BARN}
    db.account_memberships.insert_many([
        {**base, "id": "elsewhere", "barn_id": "barn_pa_other", "role": "groom"},
        {**base, "id": "first-local", "role": "trainer"},
        {**base, "id": "second-local", "role": "trainer"}])
    grant = ok(_grant(client, item, terms))
    assert _upload(client, grant["consent_id"], content).status_code == 204
    saved = ok(report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant))
    path = f"/api/practice-reports/{saved['id']}/file"
    here = {**h("trainer_pa"), "X-Active-Barn": BARN}
    assert client.get(path, headers=here).content == content
    db.account_memberships.update_one({"id": "first-local"}, {"$set": {"role": "groom"}})
    assert client.get(path, headers=here).status_code == 404
    assert client.get(path, headers=h("guardian_pa")).status_code == 404


def test_grantor_can_withdraw_at_home_after_losing_access_to_issuing_barn(client, db, media_case, monkeypatch):
    item, content, terms = media_case
    grant = ok(_grant(client, item, terms))
    consent = grant["consent_id"]
    assert _upload(client, consent, content).status_code == 204
    # Home changes. While the issuing barn remains selectable, withdrawal belongs there.
    db.users.update_one({"id": "guardian_pa"}, {"$set": {"barn_id": "barn_pa_other"}})
    db.account_memberships.insert_one({"id": "previous-home", "user_id": "guardian_pa", "account_type": "facility",
        "barn_id": BARN, "source": "invite", "membership_status": "active", "role": "parent"})
    home = h("guardian_pa")
    listing = "/api/my-practice-photo-consents"
    withdrawal = "/api/practice-media/" + consent
    monkeypatch.setenv("TRAINING_FEATURES", "")
    assert ok(client.get(listing, headers=home)) == []
    assert client.delete(withdrawal, headers=home).status_code == 404
    db.account_memberships.update_one({"id": "previous-home"}, {"$set": {"membership_status": "ended"}})
    assert client.get(listing, headers={**home, "X-Active-Barn": BARN}).status_code == 403
    assert ok(client.get(listing, headers=h("other_bm"))) == []
    assert client.delete(withdrawal, headers=h("other_bm")).status_code == 404
    [entry] = ok(client.get(listing, headers=home))
    assert set(entry) == {"consent_id", "granted_at", "former_barn"} and entry["former_barn"] is True
    assert entry["consent_id"] == consent
    monkeypatch.setenv("TRAINING_FEATURES", "practice,practice_media")
    assert ok(client.get(listing, headers=home)) == [entry]  # a former barn's consent is never labelled
    monkeypatch.setenv("TRAINING_FEATURES", "")
    assert client.delete(withdrawal, headers=home).status_code == 204
    assert ok(client.get(listing, headers=home)) == []
    assert "content" not in db.private_practice_media.find_one({"_id": consent})


def _guarded_minor(db, rider_id, name, guardian):
    student = "s_" + rider_id
    db.student_profiles.insert_one({"id": student, "barn_id": BARN, "minor_status": "minor_13_to_17"})
    db.riders.insert_one({"id": rider_id, "barn_id": BARN, "full_name": name, "student_profile_id": student,
                          "minor_status": "minor_13_to_17", "trainer_id": "trainer_pa"})
    db.guardian_links.insert_one({"id": "gl_" + rider_id, "barn_id": BARN, "guardian_user_id": guardian,
                                  "student_profile_id": student, "status": "active", "consent_status": "granted",
                                  "authority_scopes": ["LESSON_PARTICIPATION", "MEDIA_RELEASE"]})


def test_consent_list_labels_only_what_the_grantor_already_sees(client, db, media_case, monkeypatch):
    item, _content, terms = media_case
    listing = "/api/my-practice-photo-consents"
    mine = ok(_grant(client, item, terms))["consent_id"]
    [entry] = ok(client.get(listing, headers=h("guardian_pa")))
    assert entry["consent_id"] == mine and isinstance(entry["granted_at"], str)
    assert {k: v for k, v in entry.items() if k not in ("consent_id", "granted_at")} == {
        "item_text": "Two-point position, 3 x 1 minute", "reviewer_name": "trainer_pa"}
    # A role the lesson workspace refuses still gets the list, with dates only.
    db.users.update_one({"id": "guardian_pa"}, {"$set": {"role": "groom"}})
    [entry] = ok(client.get(listing, headers=h("guardian_pa")))
    assert set(entry) == {"consent_id", "granted_at"}
    db.users.update_one({"id": "guardian_pa"}, {"$set": {"role": "parent"}})
    # The grantor's own rider record still types a minor's age: the family view refuses it, so it is not a
    # second rider whose list they keep, and riders are still not named.
    db.student_profiles.insert_one({"id": "s_self", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "guardian_pa"})
    db.riders.insert_one({"id": "r_self", "barn_id": BARN, "full_name": "Self", "student_profile_id": "s_self", "age": 16})
    [entry] = ok(client.get(listing, headers=h("guardian_pa")))
    assert "rider_name" not in entry and entry["item_text"] == "Two-point position, 3 x 1 minute"
    # A second rider whose practice the grantor keeps: each consent now names its rider.
    _guarded_minor(db, "r_max", "Max", "guardian_pa")
    [entry] = ok(client.get(listing, headers=h("guardian_pa")))
    assert entry["rider_name"] == "Tia" and entry["item_text"] == "Two-point position, 3 x 1 minute"
    # A name the screen would refuse is never sent: a rider falls back to "Rider", a reviewer is left out.
    for stored in ("   ", "x" * 201, None):
        db.riders.update_one({"id": "r_minor"}, {"$set": {"full_name": stored}})
        assert ok(client.get(listing, headers=h("guardian_pa")))[0]["rider_name"] == "Rider"
    db.riders.update_one({"id": "r_minor"}, {"$set": {"full_name": " Tia  Rose "}})
    assert ok(client.get(listing, headers=h("guardian_pa")))[0]["rider_name"] == "Tia Rose"
    db.users.update_one({"id": "trainer_pa"}, {"$set": {"full_name": "y" * 201}})
    assert "reviewer_name" not in ok(client.get(listing, headers=h("guardian_pa")))[0]
    db.users.update_one({"id": "trainer_pa"}, {"$set": {"full_name": "trainer_pa"}})
    db.riders.update_one({"id": "r_minor"}, {"$set": {"full_name": "Tia"}})
    # Another family in the same barn, with its own consent: neither list shows the other's.
    _guarded_minor(db, "r_cal", "Cal", "stranger_pa")
    long_text = "Walk to trot transitions on a twenty metre circle, keeping an even contact throughout"
    theirs_item = ok(add(client, rider="r_cal", rid="pa-add-cal", text=long_text))
    theirs = ok(client.post(f"/api/practice-items/{theirs_item['id']}/media-consents", headers=h("stranger_pa"),
                            json={**terms, "version": theirs_item["version"]}))["consent_id"]
    mine_now = ok(client.get(listing, headers=h("guardian_pa")))
    assert [r["consent_id"] for r in mine_now] == [mine]
    assert "Cal" not in json.dumps(mine_now) and "Walk to trot" not in json.dumps(mine_now)
    [their_entry] = ok(client.get(listing, headers=h("stranger_pa")))
    assert their_entry["consent_id"] == theirs and "rider_name" not in their_entry
    assert their_entry["item_text"] == "Walk to trot transitions on a twenty metre circle, keeping…"
    assert len(their_entry["item_text"]) <= 60 and "Tia" not in json.dumps(their_entry)
    for uid in ("trainer_pa", "manager_pa", "other_bm"):
        assert ok(client.get(listing, headers=h(uid))) == []
    # The media switch off leaves the family view open, so the labels stay.
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    [entry] = ok(client.get(listing, headers=h("guardian_pa")))
    assert entry["item_text"] == "Two-point position, 3 x 1 minute" and entry["reviewer_name"] == "trainer_pa"
    # The practice switch off: the family view is closed, so only the dates remain.
    monkeypatch.setenv("TRAINING_FEATURES", "practice_media")
    [entry] = ok(client.get(listing, headers=h("guardian_pa")))
    assert set(entry) == {"consent_id", "granted_at"}
    monkeypatch.setenv("TRAINING_FEATURES", "practice,practice_media")
    # Any failure while labelling still lists every consent with its date.
    from core import practice_media

    async def broken(*_args):
        raise RuntimeError("label read failed")
    labels = practice_media._labels
    monkeypatch.setattr(practice_media, "_labels", broken)
    [entry] = ok(client.get(listing, headers=h("guardian_pa")))
    assert set(entry) == {"consent_id", "granted_at"} and entry["consent_id"] == mine
    monkeypatch.setattr(practice_media, "_labels", labels)
    # A reviewer who is no longer a trainer here is not named; the item still is.
    db.users.update_one({"id": "trainer_pa"}, {"$set": {"role": "barn_manager"}})
    [entry] = ok(client.get(listing, headers=h("guardian_pa")))
    assert "reviewer_name" not in entry and entry["item_text"] == "Two-point position, 3 x 1 minute"
    # An archived item is no longer on the family view, so its consent keeps only its date.
    archived = ok(change(client, item, "pa-archive", user="manager_pa", status="archived"))
    assert archived["status"] == "archived"
    [entry] = ok(client.get(listing, headers=h("guardian_pa")))
    assert set(entry) == {"consent_id", "granted_at"} and entry["consent_id"] == mine
    # A guardian link that no longer stands closes the family view too.
    db.guardian_links.update_one({"id": "gl_r_cal"}, {"$set": {"status": "revoked"}})
    [their_entry] = ok(client.get(listing, headers=h("stranger_pa")))
    assert set(their_entry) == {"consent_id", "granted_at"} and their_entry["consent_id"] == theirs


@pytest.mark.parametrize("text, label", [
    ("Two-point position, 3 x 1 minute", "Two-point position, 3 x 1 minute"),
    ("x" * 60, "x" * 60),
    ("  Sitting\ttrot \n twice  ", "Sitting trot twice"),
    ("Walk to trot transitions on a twenty metre circle, keeping an even contact throughout",
     "Walk to trot transitions on a twenty metre circle, keeping…"),
    ("a " + "x" * 100, "a " + "x" * 57 + "…"),   # a word cut that would drop most of the text is a hard cut
    ("x" * 100, "x" * 59 + "…"),
])
def test_consent_label_text_is_shortened_to_sixty_characters(text, label):
    from core import practice_media
    assert practice_media._shortened(text) == label and len(label) <= 60


def test_consent_label_names_are_trimmed_and_capped():
    from core import practice_media
    assert practice_media._name(" Tia \t Rose ") == "Tia Rose"
    assert practice_media._name("n" * 200) == "n" * 200
    for refused in ("n" * 201, "   ", "", None, 7, ["Tia"]):
        assert practice_media._name(refused) is None


def test_committed_photo_report_recovers_after_lost_ack(client, db, media_case, monkeypatch):
    from fastapi import HTTPException
    from core import practice_assignments as pa

    item, content, terms = media_case
    grant = ok(_grant(client, item, terms))
    assert _upload(client, grant["consent_id"], content).status_code == 204
    actual_report = pa.report
    committed = []

    async def lose_reply(*args):
        committed.append(await actual_report(*args))
        raise HTTPException(503, "Synthetic lost acknowledgment")

    def send():
        return report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant)
    with monkeypatch.context() as patch:
        patch.setattr(pa, "report", lose_reply)
        assert send().status_code == 503
    recovered = ok(send())
    assert committed == [recovered] and db.practice_reports.count_documents({}) == 1
    assert client.get(f"/api/practice-reports/{recovered['id']}/file", headers=h("trainer_pa")).content == content


# ---- a saved report's photo after its item changes (the family's photo stays viewable)

# Each kind of change the item route takes, as the bodies sent in turn. Every one moves the item's version.
# (The trainer's page moves an item through the order route instead, which does not: see the test below.)
ITEM_CHANGES = {"text_edit": [{"text": "Sitting trot, 2 x 2 minutes"}], "move": [{"order": 7}],
                "archive": [{"status": "archived"}], "archive_then_restore": [{"status": "archived"}, {"status": "active"}]}
STAFF_VIEW, FAMILY_VIEW = "/api/riders/r_minor/practice", "/api/my-practice/r_minor"


def _change_item(client, item, kind):
    for index, body in enumerate(ITEM_CHANGES[kind]):
        item = ok(change(client, item, f"o1-{kind}-{index}", **body))
    return item


def _photo_clock(monkeypatch, moment):
    """Set the clock the photo module reads: its own checks, and the time it gives the guardian-link check.

    Stored times still count as datetimes there. No other module's clock moves.
    """
    from core import practice_media

    class Meta(type):
        def __instancecheck__(cls, value):
            return isinstance(value, datetime)

    class Clock(datetime, metaclass=Meta):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)
    monkeypatch.setattr(practice_media, "datetime", Clock)


def _revoke_link(db, link_id="gl"):
    """The write the app makes when staff revoke a guardian link (routes/student_guardians.py)."""
    now = datetime.now(timezone.utc).isoformat()
    db.guardian_links.update_one({"id": link_id}, {"$inc": {"version": 1}, "$set": {
        "status": "revoked", "revoked_at": now, "revoked_by_user_id": "manager_pa", "revocation_reason_present": False,
        "updated_at": now}})


def _saved_photo(client, item, content, terms):
    """A photo granted, uploaded and bound to a saved report, all through the API."""
    grant = ok(_grant(client, item, terms))
    assert _upload(client, grant["consent_id"], content).status_code == 204
    return grant, ok(report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant))


@pytest.mark.parametrize("kind", list(ITEM_CHANGES))
def test_saved_photo_stays_open_after_the_item_changes(client, db, media_case, monkeypatch, kind):
    item, content, terms = media_case
    grant, saved = _saved_photo(client, item, content, terms)
    assert "item_text_at_report" not in saved  # the item still reads as reported
    changed = _change_item(client, item, kind)
    assert changed["version"] == item["version"] + len(ITEM_CHANGES[kind])
    url = f"/api/practice-reports/{saved['id']}/file"
    # The reviewer the family chose, and the family, still open it. Nobody else does.
    for actor in ("trainer_pa", "guardian_pa"):
        opened = client.get(url, headers=h(actor))
        assert opened.status_code == 200 and opened.content == content and "no-store" in opened.headers["cache-control"]
    for actor in ("minor_pa", "stranger_pa", "manager_pa", "trainer_2", "other_bm"):
        denied = client.get(url, headers=h(actor))
        assert denied.status_code == 404 and denied.json() == {"detail": "Not found"}
    # Both views give the words the report was made against wherever the list no longer shows them beside it.
    reworded, off_list = changed["text"] != item["text"], changed["status"] != "active"
    assert (reworded, off_list) == (kind == "text_edit", kind == "archive")
    for path, actor in ((STAFF_VIEW, "trainer_pa"), (FAMILY_VIEW, "guardian_pa")):
        [row] = ok(client.get(path, headers=h(actor)))["self_reports"]
        assert row["id"] == saved["id"] and row["item_changed_since"] is reworded
        assert row.get("item_text_at_report") == (item["text"] if reworded or off_list else None)
    # The exact retry of the saved report (its reply was lost) answers with that report, not a refusal.
    again = ok(report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant))
    assert again["id"] == saved["id"] and db.practice_reports.count_documents({}) == 1
    # That answer is the report's row, so it carries the words under the same rule as the views.
    assert again.get("item_text_at_report") == (item["text"] if reworded or off_list else None)
    # The same request with other words is still a reused request id, and the file is untouched.
    reused = report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant, note="Other words")
    assert reused.status_code == 409 and code(reused) == "request_id_reused"
    assert client.get(url, headers=h("trainer_pa")).content == content
    # The answer to the trainer's reply is the same row, under the same rule.
    replied = ok(client.put(f"/api/practice-reports/{saved['id']}/response", headers=h(),
                            json={"request_id": f"o1-reply-{kind}", "text": "Seen, thank you", "shared": False}))
    assert replied["id"] == saved["id"] and replied["response"]["text"] == "Seen, thank you"
    assert replied.get("item_text_at_report") == (item["text"] if reworded or off_list else None)
    # The item's own version still gates everything new: no second upload, no new grant on the old version.
    assert _upload(client, grant["consent_id"], content).status_code == 404
    assert _grant(client, item, {**terms, "report_request_id": "after-the-change"}).status_code == 404
    # With the photo switch off the photo is closed and its retry is refused like any photo report.
    # The words stay with the report: the practice switch alone decides those.
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    for actor in ("trainer_pa", "guardian_pa"):
        assert client.get(url, headers=h(actor)).status_code == 404
    assert report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant).status_code == 422
    [row] = ok(client.get(FAMILY_VIEW, headers=h("guardian_pa")))["self_reports"]
    assert row.get("item_text_at_report") == (item["text"] if reworded or off_list else None)
    monkeypatch.setenv("TRAINING_FEATURES", "practice_media")
    assert client.get(url, headers=h("trainer_pa")).status_code == 404
    assert client.get(FAMILY_VIEW, headers=h("guardian_pa")).status_code == 404
    monkeypatch.setenv("TRAINING_FEATURES", "practice,practice_media")
    assert client.get(url, headers=h("guardian_pa")).content == content
    # The family can still withdraw it, and then nobody opens it.
    assert client.delete(url, headers=h("guardian_pa")).status_code == 204
    for actor in ("trainer_pa", "guardian_pa"):
        assert client.get(url, headers=h(actor)).status_code == 404


def test_a_saved_photo_reports_retry_is_for_its_own_item_only(client, db, media_case):
    """A saved report holds its consent for its own item. The same request sent to another item's address is refused
    as before, whether or not the item has changed since."""
    item, content, terms = media_case
    grant, saved = _saved_photo(client, item, content, terms)
    other = ok(add(client, rider="r_minor", rid="pa-add-other", text="Halt transitions at each marker"))

    def sent_elsewhere():
        refused = report(client, other, terms["report_request_id"], "guardian_pa", evidence=grant)
        assert refused.status_code == 404 and refused.json() == {"detail": "Not found"}
    sent_elsewhere()
    _change_item(client, item, "text_edit")
    sent_elsewhere()
    # The refusals saved nothing and left the photo as it was.
    assert db.practice_reports.count_documents({}) == 1
    assert client.get(f"/api/practice-reports/{saved['id']}/file", headers=h("guardian_pa")).content == content


def test_moving_an_item_on_the_trainers_page_leaves_its_saved_photo_open(client, db, media_case):
    """The page's Move up and Move down save the list's order, which does not move an item's version."""
    item, content, terms = media_case
    _, saved = _saved_photo(client, item, content, terms)
    other = ok(add(client, rider="r_minor", rid="pa-add-second", text="Halt transitions at each marker"))
    listed = ok(client.put("/api/riders/r_minor/practice-order", headers=h(), json={"item_ids": [other["id"], item["id"]]}))
    assert [row["id"] for row in listed["items"]] == [other["id"], item["id"]]
    assert next(row for row in listed["items"] if row["id"] == item["id"])["version"] == item["version"]
    for actor in ("trainer_pa", "guardian_pa"):
        assert client.get(f"/api/practice-reports/{saved['id']}/file", headers=h(actor)).content == content
    [row] = ok(client.get(FAMILY_VIEW, headers=h("guardian_pa")))["self_reports"]
    assert row["id"] == saved["id"] and row["item_changed_since"] is False and "item_text_at_report" not in row


def test_a_saved_report_holds_its_consent_only_while_every_compared_field_agrees(client, db, media_case):
    """``_held_by`` decides when a consent keeps its item terms. Start from a real saved pair; change one field."""
    from core import practice_media

    item, content, terms = media_case
    grant, saved = _saved_photo(client, item, content, terms)
    consent = db.private_practice_media.find_one({"_id": grant["consent_id"]}, {"content": 0})
    stored = db.practice_reports.find_one({"id": saved["id"]}, {"_id": 0})
    assert practice_media._held_by(consent, stored) is True
    compared = ("private_consent_id", "barn_id", "body_hash", "request_id", "reported_by_user_id", "rider_id", "item_id",
                "item_version")
    for field in compared:
        other = stored[field] + 1 if isinstance(stored[field], int) else stored[field] + "-other"
        assert practice_media._held_by(consent, {**stored, field: other}) is False, field
        assert practice_media._held_by(consent, {k: v for k, v in stored.items() if k != field}) is False, field
    assert practice_media._held_by(consent, None) is False
    # No bound mark means no hold, even against a report that carries no body hash either.
    assert practice_media._held_by({**consent, "bound_body_hash": None}, {**stored, "body_hash": None}) is False


@pytest.mark.parametrize("kind", list(ITEM_CHANGES))
def test_unbound_photo_consent_still_dies_when_the_item_changes(client, db, media_case, kind):
    item, content, terms = media_case
    bare = ok(_grant(client, item, {**terms, "report_request_id": "never-uploaded"}))
    grant = ok(_grant(client, item, terms))
    assert _upload(client, grant["consent_id"], content).status_code == 204
    changed = _change_item(client, item, kind)
    # A photo form opened before the change must not bind to the item as it now reads.
    assert _upload(client, bare["consent_id"], content).status_code == 404
    assert _upload(client, grant["consent_id"], content).status_code == 404
    # (The one never uploaded takes no report at any time; its refused upload above is what the change closes.)
    for request, consent in ((terms["report_request_id"], grant), ("never-uploaded", bare)):
        refused = report(client, changed, request, "guardian_pa", evidence=consent)
        assert refused.status_code == 404 and refused.json() == {"detail": "Not found"}
    assert db.practice_reports.count_documents({}) == 0
    # A new photo is granted against the item as it now reads, unless it is archived: that takes none.
    reviewer = client.get(f"/api/practice-items/{item['id']}/media-reviewer", headers=h("guardian_pa"))
    fresh = _grant(client, changed, {**terms, "version": changed["version"], "report_request_id": "after-the-change"})
    if changed["status"] == "active":
        assert ok(reviewer)["reviewer_id"] == "trainer_pa" and ok(fresh)["consent_id"]
    else:
        assert reviewer.status_code == 404 and fresh.status_code == 404


def test_photo_bound_by_a_report_that_never_saved_is_not_held(client, db, media_case, monkeypatch):
    from fastapi import HTTPException
    from core import practice_media

    item, content, terms = media_case
    grant = ok(_grant(client, item, terms))
    assert _upload(client, grant["consent_id"], content).status_code == 204
    bind = practice_media.bind_report

    async def bind_then_fail(*args):
        await bind(*args)
        raise HTTPException(503, "Synthetic failure between the bind and the report's insert")

    def send():
        return report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant)
    with monkeypatch.context() as patch:
        patch.setattr(practice_media, "bind_report", bind_then_fail)
        assert send().status_code == 503
    assert db.private_practice_media.find_one({"_id": grant["consent_id"]})["bound_body_hash"]
    assert db.practice_reports.count_documents({}) == 0
    ok(change(client, item, "move-after-bind", order=7))
    # Bound, but no saved report holds it: the item's version still decides.
    assert send().status_code == 404
    assert _upload(client, grant["consent_id"], content).status_code == 404
    assert db.practice_reports.count_documents({}) == 0


@pytest.mark.parametrize("kind", ["text_edit", "archive"])
@pytest.mark.parametrize("loss", ["revoked", "expired", "role", "assignment", "media_scope", "lesson_scope", "link"])
def test_saved_photo_after_an_item_change_still_needs_live_authority(client, db, media_case, monkeypatch, loss, kind):
    item, content, terms = media_case
    grant, saved = _saved_photo(client, item, content, terms)
    _change_item(client, item, kind)
    url = f"/api/practice-reports/{saved['id']}/file"
    assert client.get(url, headers=h("trainer_pa")).content == content
    if loss == "revoked":
        assert client.delete(f"/api/practice-media/{grant['consent_id']}", headers=h("guardian_pa")).status_code == 204
    elif loss == "expired":
        # Time passes to the end the family chose. A second before it, the photo still opens.
        expiry = db.private_practice_media.find_one({"_id": grant["consent_id"]})["expires_at"].replace(tzinfo=timezone.utc)
        _photo_clock(monkeypatch, expiry - timedelta(seconds=1))
        assert client.get(url, headers=h("trainer_pa")).content == content
        _photo_clock(monkeypatch, expiry + timedelta(seconds=1))
    elif loss == "role":
        db.users.update_one({"id": "trainer_pa"}, {"$set": {"role": "barn_manager"}})
    elif loss == "assignment":
        db.riders.update_one({"id": "r_minor"}, {"$set": {"trainer_id": "trainer_2"}})
    elif loss == "link":
        _revoke_link(db)
    else:
        scope = "MEDIA_RELEASE" if loss == "media_scope" else "LESSON_PARTICIPATION"
        db.guardian_links.update_one({"id": "gl"}, {"$pull": {"authority_scopes": scope}})
    for actor in ("guardian_pa", "trainer_pa", "trainer_2"):
        denied = client.get(url, headers=h(actor))
        assert denied.status_code == 404 and denied.json() == {"detail": "Not found"}


def test_each_familys_saved_photo_stays_its_own_after_item_changes(client, db, media_case):
    item, content, terms = media_case
    _, saved = _saved_photo(client, item, content, terms)
    # Another family in the same barn, with the same trainer as its reviewer.
    _guarded_minor(db, "r_cal", "Cal", "stranger_pa")
    cal_item = ok(add(client, rider="r_cal", rid="pa-add-cal", text="Halt transitions at each marker"))
    cal_grant = ok(client.post(f"/api/practice-items/{cal_item['id']}/media-consents", headers=h("stranger_pa"),
                               json={**terms, "version": cal_item["version"], "report_request_id": "cal-report"}))
    assert client.put(f"/api/practice-media/{cal_grant['consent_id']}/file", content=content,
                      headers={**h("stranger_pa"), "Content-Type": "image/png"}).status_code == 204
    cal_saved = ok(report(client, cal_item, "cal-report", "stranger_pa", evidence=cal_grant))
    ok(change(client, item, "tia-edit", text="Sitting trot, 2 x 2 minutes"))
    ok(change(client, cal_item, "cal-archive", status="archived"))
    mine, theirs = (f"/api/practice-reports/{row['id']}/file" for row in (saved, cal_saved))
    assert client.get(mine, headers=h("guardian_pa")).content == content
    assert client.get(theirs, headers=h("stranger_pa")).content == content
    for url in (mine, theirs):
        assert client.get(url, headers=h("trainer_pa")).content == content
    for url, other in ((mine, "stranger_pa"), (theirs, "guardian_pa")):
        denied = client.get(url, headers=h(other))
        assert denied.status_code == 404 and denied.json() == {"detail": "Not found"}
        assert client.delete(url, headers=h(other)).status_code == 404
    # Each family's view carries the words of its own report only.
    [own] = ok(client.get(FAMILY_VIEW, headers=h("guardian_pa")))["self_reports"]
    [cal] = ok(client.get("/api/my-practice/r_cal", headers=h("stranger_pa")))["self_reports"]
    assert own["item_text_at_report"] == item["text"] and cal["item_text_at_report"] == cal_item["text"]
    assert client.get("/api/my-practice/r_cal", headers=h("guardian_pa")).status_code == 404
    assert client.get(FAMILY_VIEW, headers=h("stranger_pa")).status_code == 404


def test_report_row_gives_the_words_as_reported_only_where_they_are_stored(client, db):
    item = ok(add(client))
    saved = ok(report(client, item))
    views = (("/api/riders/r_adult/practice", "trainer_pa"), ("/api/my-practice/r_adult", "rider_pa"))

    def rows():
        found = [ok(client.get(path, headers=h(actor)))["self_reports"] for path, actor in views]
        assert all(len(listed) == 1 and listed[0]["id"] == saved["id"] for listed in found)
        return [listed[0] for listed in found]
    assert all("item_text_at_report" not in row and row["item_changed_since"] is False for row in rows())
    ok(change(client, item, "pa-reword", text="Sitting trot, 2 x 2 minutes"))
    assert all(row["item_text_at_report"] == item["text"] and row["item_changed_since"] is True for row in rows())
    # Every report is stored with its words. A row without them (none is written today) keeps the row it has now.
    db.practice_reports.update_one({"id": saved["id"]}, {"$unset": {"item_text_at_report": ""}})
    assert all("item_text_at_report" not in row and row["item_changed_since"] is True for row in rows())


def test_held_consent_is_labelled_with_the_words_its_photo_was_reported_on(client, db, media_case, monkeypatch, caplog):
    from fastapi import HTTPException
    from core import practice_media

    item, content, terms = media_case
    listing = "/api/my-practice-photo-consents"
    held, saved = _saved_photo(client, item, content, terms)
    loose = ok(_grant(client, item, {**terms, "report_request_id": "never-reported"}))
    # Bound by a report whose insert then failed: no saved report holds it.
    orphan = ok(_grant(client, item, {**terms, "report_request_id": "bound-not-saved"}))
    assert _upload(client, orphan["consent_id"], content).status_code == 204
    bind = practice_media.bind_report

    async def bind_then_fail(*args):
        await bind(*args)
        raise HTTPException(503, "Synthetic failure between the bind and the report's insert")
    with monkeypatch.context() as patch:
        patch.setattr(practice_media, "bind_report", bind_then_fail)
        assert report(client, item, "bound-not-saved", "guardian_pa", evidence=orphan).status_code == 503
    assert db.private_practice_media.find_one({"_id": orphan["consent_id"]})["bound_body_hash"]
    # A second item with long words, reported with a photo of its own.
    long_item = ok(add(client, rider="r_minor", rid="label-long",
                       text="Walk to trot transitions on a twenty metre circle, keeping an even contact throughout"))
    long_held, _ = _saved_photo(client, long_item, content,
                                {**terms, "version": long_item["version"], "report_request_id": "long-report"})
    shortened = "Walk to trot transitions on a twenty metre circle, keeping…"
    ids = [held["consent_id"], loose["consent_id"], orphan["consent_id"], long_held["consent_id"]]

    def texts():
        rows = {row["consent_id"]: row for row in ok(client.get(listing, headers=h("guardian_pa")))}
        assert sorted(rows) == sorted(ids)
        return [rows[consent].get("item_text") for consent in ids]
    as_reported = item["text"]
    assert texts() == [as_reported, as_reported, as_reported, shortened]
    # Reworded: the held consent keeps the words its photo was reported on. The others follow the item.
    reworded = ok(change(client, item, "label-reword", text="Sitting trot, 2 x 2 minutes"))
    assert texts() == [as_reported, reworded["text"], reworded["text"], shortened]
    # Those are the words the family's practice view shows with that report.
    [shown] = [r for r in ok(client.get(FAMILY_VIEW, headers=h("guardian_pa")))["self_reports"] if r["id"] == saved["id"]]
    assert shown["item_text_at_report"] == as_reported
    [row] = [r for r in ok(client.get(listing, headers=h("guardian_pa"))) if r["consent_id"] == held["consent_id"]]
    assert row["reviewer_name"] == "trainer_pa"
    # A held consent whose report was stored without its words keeps only its date. It does not fall back to
    # what the item reads now. (No write path stores a report without its words; this pins the rule.)
    db.practice_reports.update_one({"id": saved["id"]}, {"$unset": {"item_text_at_report": ""}})
    assert texts() == [None, reworded["text"], reworded["text"], shortened]
    db.practice_reports.update_one({"id": saved["id"]}, {"$set": {"item_text_at_report": as_reported}})
    assert texts() == [as_reported, reworded["text"], reworded["text"], shortened]
    # Archived: the family view still shows each report with its words, so a held consent keeps its label,
    # shortened like any other. A consent no report holds is left with its date.
    ok(change(client, reworded, "label-archive", status="archived"))
    ok(change(client, long_item, "label-archive-long", status="archived"))
    assert texts() == [as_reported, None, None, shortened]
    # The switch and the rider rule still decide whether anything is named.
    monkeypatch.setenv("TRAINING_FEATURES", "practice_media")
    assert texts() == [None] * 4
    monkeypatch.setenv("TRAINING_FEATURES", "practice,practice_media")
    assert texts() == [as_reported, None, None, shortened]
    _revoke_link(db)
    assert texts() == [None] * 4
    # None of the lists above was the answer to a label failure, which also gives dates only, and logs.
    failure = "photo consent labels unavailable"
    assert failure not in caplog.text

    async def no_labels(*args):
        raise RuntimeError("stand-in for a label failure")
    monkeypatch.setattr(practice_media, "_labels", no_labels)
    assert texts() == [None] * 4 and failure in caplog.text


@pytest.fixture
def primary_owner_photo(request, monkeypatch):
    """Seed the ordinary signed journey in the barn used by the legacy tenancy fallback."""
    from core.tenancy import PRIMARY_BARN_ID

    monkeypatch.setattr(request.module, "BARN", PRIMARY_BARN_ID)
    monkeypatch.setitem(ROLES, "guardian_pa", "horse_owner")
    db = request.getfixturevalue("db")
    item, content, terms = request.getfixturevalue("media_case")
    return db, item, content, terms


@pytest.mark.parametrize("mirror_role", [None, "horse_owner", "parent"], ids=["no-mirror", "old-owner-mirror", "stale-parent-mirror"])
def test_primary_photo_requires_stored_facility_standing(primary_owner_photo, client, mirror_role):
    db, item, content, terms = primary_owner_photo
    guardian = {"id": "guardian_pa"}
    if mirror_role:
        db.account_memberships.insert_one({"id": "primary-mirror", "user_id": "guardian_pa", "barn_id": BARN,
            "source": "users_mirror", "account_type": "facility", "membership_status": "active", "role": "horse_owner"})
    # The same owner really belongs to primary first. Establish a valid consent
    # and report so a reviewer's later read must also recheck the guardian.
    grant = ok(_grant(client, item, terms))
    assert _upload(client, grant["consent_id"], content).status_code == 204
    def submit():
        return report(client, item, terms["report_request_id"], "guardian_pa", evidence=grant)
    saved = ok(submit())
    path = f"/api/practice-reports/{saved['id']}/file"
    assert client.get(path, headers=h("trainer_pa")).content == content

    db.users.update_one(guardian, {"$unset": {"barn_id": "", "workspace": ""}})
    if mirror_role:
        db.account_memberships.update_one({"user_id": "guardian_pa"}, {"$set": {"role": mirror_role}})
    for reply in (client.get(f"/api/practice-items/{item['id']}/media-reviewer", headers=h("guardian_pa")),
                  _grant(client, item, {**terms, "report_request_id": "standalone-grant"}),
                  _upload(client, grant["consent_id"], content), submit(),
                  client.get(path, headers=h("guardian_pa")), client.get(path, headers=h("trainer_pa"))):
        assert reply.status_code == 404 and reply.json() == {"detail": "Not found"}

    # An independently recorded facility role still controls this particular barn.
    # Every membership row needs its own id: am_id_unique is a unique, non-sparse index.
    row = db.account_memberships.insert_one({"id": "primary-invite", "user_id": "guardian_pa", "barn_id": BARN,
        "source": "invite", "account_type": "facility", "membership_status": "active", "role": "horse_owner"})
    assert ok(_grant(client, item, terms)) == grant
    assert client.get(path, headers=h("trainer_pa")).content == content
    db.account_memberships.update_one({"_id": row.inserted_id}, {"$set": {"role": "groom"}})
    assert client.get(path, headers=h("trainer_pa")).status_code == 404


def _ada_pays(db, payer):
    db.billing_responsibilities.insert_one({
        "id": f"br_{payer}", "barn_id": BARN, "payer_user_id": payer, "rider_id": "r_adult", "student_profile_id": None,
        "horse_id": None, "status": "active", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01",
        "effective_through": None})


def test_an_adult_riders_guardian_reads_and_reports_until_the_rider_takes_over_the_billing(client, db):
    db.guardian_links.insert_one({"id": "gl_ada", "barn_id": BARN, "guardian_user_id": "guardian_pa", "student_profile_id": "s_rider",
                                  "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    item = ok(add(client))
    assert [i["text"] for i in ok(client.get("/api/my-practice/r_adult", headers=h("guardian_pa")))["items"]] == [item["text"]]
    ok(report(client, item, rid="pa-rep-ada-g", user="guardian_pa"))
    _ada_pays(db, "rider_pa")  # her own login accepts paying for herself
    assert client.get("/api/my-practice/r_adult", headers=h("guardian_pa")).status_code == 404
    assert report(client, item, rid="pa-rep-ada-g2", user="guardian_pa").status_code == 404
    assert ok(client.get("/api/my-practice/r_adult", headers=h("rider_pa")))["items"]
    _ada_pays(db, "guardian_pa")  # a guardian who still pays part keeps their place
    assert ok(client.get("/api/my-practice/r_adult", headers=h("guardian_pa")))["items"]
