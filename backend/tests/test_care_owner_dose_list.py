"""Founder, 8 Nov 2026 (item 10): the owner's care page lists the medication given, with "who (name and profile type),
name of medication or supplement, dose size, timestamp, and any notes (if added)". Read from the task path
(core.care_dose_list), behind CARE_OWNER_DOSE_LIST_ENABLED; an active lessee is not offered it (not answered).
Fake DB, no network, no Mongo.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core import care_dose_list, care_note_release
from test_owner_side_lessee import LESSEE, _leased
from test_owner_sees_everything import MANAGER, OWNER, REMOVED_TRAINER, _client, _db

PATH = "/api/horse-ledger/h-bella/medications-given"
GROOM = {"id": "groom-1", "role": "groom", "barn_id": "barn-1", "email": "gina@x.test", "full_name": "Gina Groom"}
VISITOR = {"id": "vis-1", "role": "horse_owner", "barn_id": "barn-2", "email": "vic@x.test", "full_name": "Vic Visiting"}
NO_NAME = {"id": "anon-1", "role": "groom", "barn_id": "barn-1", "email": "secret@x.test"}


def _at(hours_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()


def _dose(db, cid, *, outcome="done", hours_ago=2.0, notes=None, reason=None, by="groom-1", horse="h-bella",
          event_type=None, category="medication", payload=None, voided=False, corrected=False, **event_extra):
    event_type = event_type or ("task.skipped" if outcome in ("skipped", "refused") else "task.completed")
    when = _at(hours_ago)
    db.task_events.rows.append({
        "id": f"ev-{cid}", "tenant_id": "default", "barn_id": "barn-1", "event_type": event_type,
        "task_id": f"task-{cid}", "category": category, "actor_user_id": by, "subject_horse_ids": [horse],
        "occurred_at": when, **event_extra,
        "payload_snapshot": {"title": "Evening bute", "priority": "normal", "scheduled_at": when,
                             "payload": payload if payload is not None else
                             {"med_name": "Bute", "dose": 2, "unit": "g", "route": "oral"},
                             "outcome": outcome, "completion_id": cid, "notes": notes, "completed_at": when}})
    db.task_completions.rows.append({
        "id": cid, "tenant_id": "default", "barn_id": "barn-1", "task_id": f"task-{cid}", "completed_by_user_id": by,
        "completed_at": when, "outcome": "done" if corrected else outcome, "notes": notes,
        "payload_actual": {"reason": reason} if reason else {}, "voided": voided,
        **({"corrected_at": when, "original_outcome": outcome} if corrected else {})})


def _world(*doses, **kwargs):
    db = _db()
    db.users.rows += [dict(GROOM), dict(VISITOR), dict(NO_NAME)]
    for cid in doses:
        _dose(db, cid, **kwargs)
    return db


def _items(db, user):
    r = _client(db, user).get(PATH)
    assert r.status_code == 200, r.text
    return {row["id"]: row for row in r.json()["items"]}


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setenv(care_dose_list.ENV, "1")
    monkeypatch.delenv("CARE_NOTES_RELEASE_FROM", raising=False)  # the notes release is off unless a test sets it
    monkeypatch.delenv(care_note_release.REVIEW_ENV, raising=False)


def test_the_switch_starts_off_and_answers_404_for_everyone(monkeypatch):
    monkeypatch.delenv(care_dose_list.ENV)
    db = _world("c1")
    for user in (OWNER, MANAGER):
        assert _client(db, user).get(PATH).status_code == 404
    assert care_dose_list.enabled({}) is False


def test_the_owner_sees_who_what_how_much_when_and_the_note():
    row = _items(_world("c1", notes="Took it in applesauce"), OWNER)["c1"]
    assert row["medication"] == "Bute" and row["dose"] == "2" and row["unit"] == "g" and row["route"] == "oral"
    assert row["given_by"] == {"name": "Gina Groom", "profile_type": "Groom"}
    assert row["outcome"] == "done" and row["corrected"] is False and row["time_known"] is True
    assert row["given_at"] and row["recorded_at"] and row["notes"] == "Took it in applesauce"


def test_a_supplement_or_untitled_dose_falls_back_to_the_task_title():
    db = _world()
    _dose(db, "c1", payload={"dose": "1 scoop"})
    row = _items(db, OWNER)["c1"]
    assert row["medication"] == "Evening bute" and row["dose"] == "1 scoop" and row["unit"] is None


def test_a_refusal_is_listed_with_its_dose_and_its_typed_text_waits_for_the_notes_release():
    db = _world()
    _dose(db, "c1", outcome="refused", reason="Spat it out", notes="PRIVATE note")
    row = _items(db, OWNER)["c1"]
    assert row["outcome"] == "refused" and row["medication"] == "Bute" and row["dose"] == "2"
    assert "notes" not in row and "reason" not in row and "notes_state" not in row
    assert "PRIVATE" not in str(row) and "Spat" not in str(row)


def test_after_the_release_a_current_refusal_shows_its_note_and_a_legacy_one_is_under_review(monkeypatch):
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", _at(5))
    db = _world()
    _dose(db, "new", outcome="refused", notes="Spat it out", hours_ago=1)
    _dose(db, "old", outcome="refused", notes="PRIVATE legacy", hours_ago=30)
    rows = _items(db, OWNER)
    assert rows["new"]["notes"] == "Spat it out"
    assert rows["old"].get("notes_state") == care_note_release.UNDER_REVIEW and "PRIVATE" not in str(rows["old"])


def test_a_reason_is_staff_only_because_neither_the_release_nor_the_barns_review_reads_it(monkeypatch):
    # The Medications screen's refusal carries reason "Horse refused" on the completion, never on the event: an owner
    # would otherwise see a review placeholder the barn has no item to clear, or a reason nobody reviewed.
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", _at(50))
    db = _world()
    _dose(db, "legacy", outcome="refused", reason="PRIVATE Horse refused", hours_ago=60)
    _dose(db, "current", outcome="refused", reason="PRIVATE spat it out", hours_ago=1)
    _dose(db, "issue", outcome="issue", reason="PRIVATE typed by an API client")
    rows = _items(db, OWNER)
    assert "PRIVATE" not in str(rows) and not any("notes_state" in r for r in rows.values())
    assert _items(db, MANAGER)["legacy"]["reason"] == "PRIVATE Horse refused"


def test_a_note_the_barn_kept_as_a_staff_note_never_reaches_the_owner(monkeypatch):
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", _at(5))
    monkeypatch.setenv(care_note_release.REVIEW_ENV, "1")
    db = _world()
    _dose(db, "c1", outcome="refused", notes="PRIVATE kept", hours_ago=30,
          **{care_note_release.REVIEW_FIELD: {"state": "moved"}})
    row = _items(db, OWNER)["c1"]
    assert "PRIVATE" not in str(row) and "notes_state" not in row
    assert _items(db, MANAGER)["c1"]["notes"] == "PRIVATE kept"  # staff keep it


def test_staff_read_every_dose_with_its_text():
    db = _world()
    _dose(db, "c1", outcome="refused", reason="Spat it out", notes="Try again at 8")
    row = _items(db, MANAGER)["c1"]
    assert row["reason"] == "Spat it out" and row["notes"] == "Try again at 8"


def test_a_voided_dose_is_left_out_and_a_corrected_one_shows_its_outcome_now():
    db = _world()
    _dose(db, "void", voided=True)
    _dose(db, "fixed", outcome="refused", corrected=True)
    rows = _items(db, OWNER)
    assert "void" not in rows
    assert rows["fixed"]["outcome"] == "done" and rows["fixed"]["corrected"] is True


def test_a_partial_dose_is_listed_as_partial():
    db = _world()
    _dose(db, "c1", outcome="partial", event_type="task.partial_recorded")
    assert _items(db, OWNER)["c1"]["outcome"] == "partial"


def test_only_this_horses_medication_in_the_window_newest_first():
    db = _world()
    _dose(db, "recent", hours_ago=1)
    _dose(db, "earlier", hours_ago=10)
    _dose(db, "too-old", hours_ago=24 * 31)
    _dose(db, "other-horse", horse="h-other")
    _dose(db, "feed", category="feed")
    r = _client(db, OWNER).get(PATH)
    assert [row["id"] for row in r.json()["items"]] == ["recent", "earlier"]
    assert [row["id"] for row in _client(db, OWNER).get(PATH, params={"days": 40}).json()["items"]] == [
        "recent", "earlier", "too-old"]
    one = _client(db, OWNER).get(PATH, params={"limit": 1}).json()
    assert [row["id"] for row in one["items"]] == ["recent"] and one["more"] is True
    assert "more" not in r.json() and "more" not in _client(db, OWNER).get(PATH, params={"limit": 2}).json()


def test_a_dose_synced_late_is_placed_when_it_was_given():
    db = _world()
    _dose(db, "late", hours_ago=0.5)
    db.task_events.rows[-1]["payload_snapshot"]["completed_at"] = _at(20)  # given 20h ago, sent just now
    _dose(db, "mid", hours_ago=5)
    assert [row["id"] for row in _client(db, OWNER).get(PATH).json()["items"]] == ["mid", "late"]


def test_a_giver_working_here_by_membership_is_named_by_their_role_here_and_an_email_is_never_a_name():
    db = _world()
    db.account_memberships.rows.append({"_id": 1, "user_id": "vis-1", "barn_id": "barn-1", "account_type": "facility",
                                        "membership_status": "active", "role": "trainer", "source": "invite"})
    _dose(db, "by-visitor", by="vis-1")
    _dose(db, "by-anon", by="anon-1")
    rows = _items(db, OWNER)
    assert rows["by-visitor"]["given_by"] == {"name": "Vic Visiting", "profile_type": "Trainer"}
    assert rows["by-anon"]["given_by"] == {"name": None, "profile_type": "Groom"}
    assert "secret@x.test" not in str(rows)


def test_the_profile_type_is_the_signup_type_for_the_role_held_else_the_roles_name_else_none():
    db = _world()
    db.users.rows += [{"id": "fm-1", "role": "barn_owner", "barn_id": "barn-1", "full_name": "Fran",
                       "profile_type": "equine_facility_manager"},
                      {"id": "other-1", "role": "horse_owner", "barn_id": "barn-1", "full_name": "Pat",
                       "profile_type": "other"},
                      {"id": "moved-1", "role": "groom", "barn_id": "barn-1", "full_name": "Moe",
                       "profile_type": "equine_facility_manager"},
                      {"id": "odd-1", "role": "super_admin", "barn_id": "barn-1", "full_name": "Ozzie"}]
    for cid, by in (("fm", "fm-1"), ("moved", "moved-1"), ("odd", "odd-1"), ("other", "other-1")):
        _dose(db, cid, by=by)
    rows = _items(db, OWNER)
    assert rows["fm"]["given_by"]["profile_type"] == "Equine Facility Manager"
    assert rows["moved"]["given_by"]["profile_type"] == "Groom"  # the signup type no longer matches the role held
    assert rows["odd"]["given_by"] == {"name": "Ozzie", "profile_type": None}
    assert rows["other"]["given_by"]["profile_type"] == "Horse Owner"  # not the signup type "Other"


def test_a_community_help_dose_names_the_member_on_its_report_not_the_approver():
    db = _world()
    _dose(db, "ch", by="mgr-1")
    db.community_help_reports.rows.append({"id": "rep-1", "barn_id": "barn-1", "completion_id": "ch",
                                           "reported_by_user_id": "groom-1", "status": "approved"})
    assert _items(db, OWNER)["ch"]["given_by"]["name"] == "Gina Groom"


def test_a_report_staff_overtook_never_credits_the_member():
    db = _world()
    for cid, extra in (("superseded", {"status": "superseded_by_staff"}),
                       ("lost-race", {"status": "approved", "superseded_by_staff_completion": True}),
                       ("pending", {"status": "pending_community_review"})):
        _dose(db, cid, by="mgr-1")
        db.community_help_reports.rows.append({"id": f"rep-{cid}", "barn_id": "barn-1", "completion_id": cid,
                                               "reported_by_user_id": "groom-1", **extra})
    _dose(db, "twice", by="mgr-1")
    for i in (1, 2):
        db.community_help_reports.rows.append({"id": f"rep-twice-{i}", "barn_id": "barn-1", "completion_id": "twice",
                                               "reported_by_user_id": f"groom-{i}", "status": "approved"})
    rows = _items(db, OWNER)
    assert {cid: rows[cid]["given_by"]["profile_type"] for cid in rows} == {
        cid: "Barn Manager" for cid in ("superseded", "lost-race", "pending", "twice")}


def test_a_reporter_named_only_in_the_completions_payload_is_not_believed():
    db = _world()
    db.users.rows.append({"id": "elsewhere-1", "role": "groom", "barn_id": "barn-9", "full_name": "PRIVATE Elsewhere"})
    _dose(db, "forged", by="groom-1")
    db.task_completions.rows[-1]["payload_actual"] = {"community_help": {"reported_by_user_id": "elsewhere-1"}}
    _dose(db, "other-barn-report", by="groom-1")
    db.community_help_reports.rows.append({"id": "rep-9", "barn_id": "barn-9", "completion_id": "other-barn-report",
                                           "reported_by_user_id": "elsewhere-1", "status": "approved"})
    rows = _items(db, OWNER)
    assert rows["forged"]["given_by"]["name"] == "Gina Groom"
    assert rows["other-barn-report"]["given_by"]["name"] == "Gina Groom"
    assert "PRIVATE" not in str(rows)


def test_someone_who_is_not_of_this_barn_is_never_named():
    db = _world()
    db.users.rows.append({"id": "elsewhere-1", "role": "groom", "barn_id": "barn-9", "full_name": "PRIVATE Elsewhere"})
    _dose(db, "c1", by="elsewhere-1")
    assert _items(db, OWNER)["c1"]["given_by"] == {"name": None, "profile_type": None}


def test_the_report_names_match_community_help():
    from core.community_help import REPORT_APPROVED, REPORTS_COLLECTION
    assert care_dose_list.REPORTS_COLLECTION == REPORTS_COLLECTION
    assert care_dose_list.REPORT_APPROVED == REPORT_APPROVED


def test_a_dose_that_is_not_a_finite_number_is_not_shown_as_one():
    db = _world()
    _dose(db, "nan", payload={"med_name": "Bute", "dose": float("nan"), "unit": "g"})
    _dose(db, "inf", payload={"med_name": "Bute", "dose": float("inf"), "unit": "g"})
    rows = _items(db, OWNER)
    assert rows["nan"]["dose"] is None and rows["inf"]["dose"] is None


def test_a_lessee_is_not_offered_the_list():
    db = _leased(_world("c1"), "h-bella")
    r = _client(db, LESSEE).get(PATH)
    assert r.status_code == 403 and "not offered to a lessee" in r.text


def test_a_role_the_check_gate_admits_but_that_is_not_barn_staff_is_refused():
    for role in ("vet", "staff"):
        person = {"id": f"{role}-1", "role": role, "barn_id": "barn-1", "full_name": "Val"}
        db = _world()
        db.users.rows.append(dict(person))
        _dose(db, "c1", notes="PRIVATE note")
        r = _client(db, person).get(PATH)
        assert r.status_code == 403 and "PRIVATE" not in r.text, role


def test_a_vet_who_owns_the_horse_reads_it_as_its_owner():
    vet_owner = {"id": "owner-1", "role": "vet", "barn_id": "barn-1", "full_name": "Olive"}  # owner-1 owns Bella
    db = _world()
    _dose(db, "c1", outcome="refused", reason="PRIVATE reason", notes="PRIVATE legacy")
    row = _items(db, vet_owner)["c1"]  # 200: the owner's view, not the staff one
    assert row["outcome"] == "refused" and "PRIVATE" not in str(row)
    stranger = {**vet_owner, "id": "vet-9"}
    assert _client(db, stranger).get(PATH).status_code == 403


def test_more_says_the_read_stopped_short_only_when_it_did(monkeypatch):
    monkeypatch.setattr(care_dose_list, "READ_LIMIT", 3)
    db = _world()
    for i in range(3):
        _dose(db, f"c{i}", hours_ago=i + 1)
    assert "more" not in _client(db, OWNER).get(PATH).json()  # exactly the cap, all read
    _dose(db, "c3", hours_ago=10)
    assert _client(db, OWNER).get(PATH).json()["more"] is True


def test_someone_who_speaks_for_the_horse_reads_the_owner_view(monkeypatch):
    async def speaks(db, user, horse, barn_id):
        return user["id"] == LESSEE["id"]
    monkeypatch.setattr("core.care_item_instructions.speaks_for_horse", speaks)
    db = _world()
    db.users.rows.append(dict(LESSEE))
    _dose(db, "c1", outcome="refused", reason="PRIVATE")
    rows = _items(db, LESSEE)
    assert rows["c1"]["outcome"] == "refused" and "PRIVATE" not in str(rows)


def test_a_removed_custodian_and_another_barn_get_404():
    db = _world("c1")
    assert _client(db, REMOVED_TRAINER).get(PATH).status_code == 404
    outsider = {**MANAGER, "id": "mgr-9", "barn_id": "barn-2"}
    assert _client(db, outsider).get(PATH).status_code == 404



# ---------------- supplements given at feed time (lead, 8 Nov 2026) ----------------

FEED = {"meal": "morning", "supplements": "1 scoop biotin", "hay_lbs": 10}


def test_a_feed_that_named_supplements_lists_them_with_the_feed_and_who_recorded_it():
    db = _world()
    _dose(db, "feed-1", category="feed", payload=dict(FEED), notes="Ate it all")
    row = _items(db, OWNER)["feed-1"]
    assert row["kind"] == "supplement" and row["medication"] == "1 scoop biotin" and row["with_feed"] == "morning"
    assert row["dose"] is None and row["outcome"] == "done" and row["notes"] == "Ate it all"
    assert row["given_by"] == {"name": "Gina Groom", "profile_type": "Groom"}


def test_a_feed_with_no_supplements_is_not_listed_and_a_skipped_one_says_so():
    db = _world()
    _dose(db, "plain", category="feed", payload={"meal": "evening", "hay_lbs": 10})
    _dose(db, "blank", category="feed", payload={"meal": "evening", "supplements": "   "})
    _dose(db, "skipped", category="feed", outcome="skipped", payload=dict(FEED))
    rows = _items(db, OWNER)
    assert "plain" not in rows and "blank" not in rows
    assert rows["skipped"]["outcome"] == "skipped" and rows["skipped"]["kind"] == "supplement"


def test_medication_rows_say_they_are_medication():
    assert _items(_world("c1"), OWNER)["c1"]["kind"] == "medication"


def test_a_vet_who_owns_through_an_owner_record_reads_it_as_its_owner():
    db = _world()
    db.horses.rows[0]["primary_owner_id"] = "own-rec-1"
    db.owners.rows.append({"id": "own-rec-1", "barn_id": "barn-1", "user_id": "vet-7"})
    vet = {"id": "vet-7", "role": "vet", "barn_id": "barn-1", "full_name": "Vic Vet"}
    db.users.rows.append(dict(vet))
    _dose(db, "c1", outcome="refused", reason="PRIVATE reason", notes="PRIVATE legacy")
    row = _items(db, vet)["c1"]
    assert row["outcome"] == "refused" and "PRIVATE" not in str(row)   # as its owner, not as staff



def test_the_owner_side_reads_a_supplements_text_only_on_a_given_feed():
    db = _world()
    _dose(db, "given", category="feed", payload=dict(FEED))
    _dose(db, "skipped", category="feed", outcome="skipped", payload={**FEED, "supplements": "PRIVATE barn stock"})
    _dose(db, "part", category="feed", outcome="partial", event_type="task.partial_recorded",
          payload={**FEED, "supplements": "PRIVATE barn stock"})
    rows = _items(db, OWNER)
    assert rows["given"]["medication"] == "1 scoop biotin"
    assert rows["skipped"]["medication"] == rows["part"]["medication"] == "Supplements" and "PRIVATE" not in str(rows)
    assert _items(db, MANAGER)["skipped"]["medication"] == "PRIVATE barn stock"   # staff read it


def test_supplements_named_as_a_list_are_joined():
    db = _world()
    _dose(db, "listed", category="feed", payload={"meal": "midday", "supplements": ["Biotin", " ", "Electrolytes", 3]})
    assert _items(db, OWNER)["listed"]["medication"] == "Biotin, Electrolytes"


def test_a_blank_feed_at_the_page_edge_does_not_say_more():
    db = _world()
    _dose(db, "dose", hours_ago=1)
    _dose(db, "blank", category="feed", hours_ago=2, payload={"meal": "evening", "supplements": "   "})
    page = _client(db, OWNER).get(PATH, params={"limit": 1}).json()
    assert [r["id"] for r in page["items"]] == ["dose"] and "more" not in page
