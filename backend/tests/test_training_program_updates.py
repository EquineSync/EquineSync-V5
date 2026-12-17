"""FF-13-R006/R007/R009: owner updates from program work, truthful delivery, goal links. Real app and MongoDB."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_pu"
ROLES = {"trainer_pu": "trainer", "trainer_2": "trainer", "manager_pu": "barn_manager", "owner_pu": "horse_owner",
         "owner_b": "horse_owner", "other_bm": "barn_manager"}
TERMS = {"name": "Weekly program", "discipline": "Hunter", "commitment": {"sessions_per_week": 2, "days": ["mon", "wed"]},
         "update_cadence": "after_each_session", "exception_policy": "Missed sessions are made up the same week."}
_today = date.today()
MON = _today - timedelta(days=_today.weekday() + 14)
DAY = MON.isoformat()


@pytest.fixture(autouse=True)
def _dates_now():
    """Read when each test starts, in UTC like the test barns: a long run can cross midnight, and the barn
    judges "today" in its own zone."""
    global _today, MON, DAY
    _today = datetime.now(timezone.utc).date()
    MON = _today - timedelta(days=_today.weekday() + 14)
    DAY = MON.isoformat()


def h(user="trainer_pu"):
    barn = "barn_pu_other" if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    return response.json()["detail"]["code"]


@pytest.fixture
def done(client, isolated_app_database, monkeypatch):
    """A completed session with an accepted brief update and private notes."""
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    monkeypatch.delenv("COMMS_FEATURES", raising=False)  # owner-update email off unless a test turns it on
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "PU", "status": "active", "timezone": "UTC"},
                         {"id": "barn_pu_other", "name": "O", "status": "active", "timezone": "UTC"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": f"Name {uid}", "role": role,
                            "barn_id": "barn_pu_other" if uid == "other_bm" else BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active", "minor_status": "adult"})
    d.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Apple", "owner_id": "owner_pu"},
                          {"id": "h2", "barn_id": BARN, "name": "Berry", "owner_id": "owner_b"}])
    d.training_plans.insert_many([
        {"id": "plan_h1", "barn_id": BARN, "data": {"horse_id": "h1", "goal": "Lengthen stride", "trainer_user_id": "trainer_pu"}},
        {"id": "plan_h1_other", "barn_id": BARN, "data": {"horse_id": "h1", "goal": "Another trainer's plan", "trainer_user_id": "trainer_2"}},
        {"id": "plan_h2", "barn_id": BARN, "data": {"horse_id": "h2", "goal": "Other horse", "trainer_user_id": "trainer_pu"}}])
    prog = ok(client.post("/api/training-programs", headers=h(), json={"request_id": "pu-prog", **TERMS}))
    enr = ok(client.post("/api/training-enrollments", headers=h(), json={"request_id": "pu-enr", "program_id": prog["id"], "horse_id": "h1",
             "terms_version": 1, "effective_from": DAY, "effective_to": (_today + timedelta(days=60)).isoformat()}))
    ok(client.post(f"/api/training-enrollments/{enr['id']}/decision", headers=h("owner_pu"),
                   json={"request_id": "pu-dec", "version": enr["version"], "decision": "accept", "terms_version": 1}))
    [item] = ok(client.post(f"/api/training-enrollments/{enr['id']}/work", headers=h(), json={"request_id": "pu-plan", "date": DAY}))["items"]
    item = ok(client.post(f"/api/training-work/{item['id']}/complete", headers=h(), json={
        "request_id": "pu-done", "version": item["version"], "performer_user_id": "trainer_pu",
        "segments": [{"category": "ride", "measured_minutes": 30}], "notes": "PRIVATE: bucked twice"}))
    return ok(client.post(f"/api/training-work/{item['id']}/brief-update", headers=h(),
                          json={"request_id": "pu-brief", "version": item["version"], "decision": "accept"}))


def preview(client, item, user="trainer_pu"):
    return client.get(f"/api/training-work/{item['id']}/owner-update/preview", headers=h(user))


def publish(client, item, version, rid="pu-pub-1", user="trainer_pu"):
    return client.post(f"/api/training-work/{item['id']}/owner-update", headers=h(user), json={"request_id": rid, "preview_version": version})


def test_preview_shows_the_exact_text_and_audience_and_never_the_notes(client, done):
    view = ok(preview(client, done))
    assert view["text"] == f"{DAY}: ride 30 min." and [a["user_id"] for a in view["audience"]] == ["owner_pu"]
    assert view["will_send_notice"] is False and view["cadence"] == "after_each_session"
    assert "PRIVATE" not in str(view)


def test_publishing_the_previewed_version_makes_it_readable_to_owners_only(client, done):
    shown = ok(preview(client, done))
    published = ok(publish(client, done, shown["preview_version"]))
    assert published["delivery"] == {"state": "published", "visible_in_app": True, "notice": "not_sent",
                                     "note": "Readable in EquineSync. No notice was sent."}
    assert "not a promise of delivery" in published["cadence_note"] and published["revision"] == 1
    assert ok(publish(client, done, shown["preview_version"]))["id"] == published["id"]  # exact replay
    assert code(publish(client, done, shown["preview_version"], rid="pu-pub-2")) == "already_published"
    owners = ok(client.get("/api/horses/h1/training-updates", headers=h("owner_pu")))["items"]
    assert [u["text"] for u in owners] == [f"{DAY}: ride 30 min."] and "audience_user_ids" not in owners[0]
    assert "PRIVATE" not in str(owners) and "published_by_user_id" not in owners[0]
    assert client.get("/api/horses/h1/training-updates", headers=h("owner_b")).status_code == 404
    assert client.get("/api/horses/h1/training-updates", headers=h("other_bm")).status_code == 404


def test_a_changed_audience_or_update_needs_a_new_preview(client, done, isolated_app_database):
    shown = ok(preview(client, done))
    isolated_app_database.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "owner_b"}})
    assert code(publish(client, done, shown["preview_version"])) == "preview_changed"
    assert client.get("/api/horses/h1/training-updates", headers=h("owner_pu")).status_code == 404  # a former owner reads nothing


def test_declined_stale_or_unfinished_updates_are_never_published(client, done, isolated_app_database):
    isolated_app_database.training_program_work.update_one({"id": done["id"]}, {"$set": {"completion.brief_update.stale": True}})
    assert code(preview(client, done)) == "update_stale"
    isolated_app_database.training_program_work.update_one({"id": done["id"]}, {"$set": {"completion.brief_update.state": "declined",
                                                                                     "completion.brief_update.stale": False}})
    assert code(preview(client, done)) == "no_accepted_update"
    isolated_app_database.training_program_work.update_one({"id": done["id"]}, {"$set": {"state": "open"}})
    assert code(preview(client, done)) == "not_completed"


def test_only_management_or_the_programs_trainer_publish(client, done):
    assert preview(client, done, user="trainer_2").status_code == 403
    assert preview(client, done, user="owner_pu").status_code == 403


def test_goals_link_only_to_plans_for_the_same_horse(client, done):
    linked = ok(client.post(f"/api/training-work/{done['id']}/goals", headers=h(),
                            json={"request_id": "pu-goal-1", "version": done["version"], "goal_ids": ["plan_h1"]}))
    assert [(g["goal_id"], g["goal"], g["linked_by_user_id"]) for g in linked["goal_links"]] == [("plan_h1", "Lengthen stride", "trainer_pu")]
    other = client.post(f"/api/training-work/{done['id']}/goals", headers=h(),
                        json={"request_id": "pu-goal-2", "version": linked["version"], "goal_ids": ["plan_h2"]})
    assert other.status_code == 422
    assert client.post(f"/api/training-work/{done['id']}/goals", headers=h(),
                       json={"request_id": "pu-goal-3", "version": linked["version"], "goal_ids": "plan_h1"}).status_code == 422


def test_publishing_is_audited_and_the_switch_hides_it(client, done, isolated_app_database, monkeypatch):
    ok(publish(client, done, ok(preview(client, done))["preview_version"]))
    row = isolated_app_database.audit_log.find_one({"action": "training_owner_update.published"})
    assert row and row["metadata"]["notice"] == "not_sent"
    monkeypatch.setenv("TRAINING_FEATURES", "events")
    assert preview(client, done).status_code == 404



def act(client, item, path, rid, **body):
    return client.post(f"/api/training-work/{item['id']}/{path}", headers=h(), json={"request_id": rid, "version": item["version"], **body})


def test_a_correction_after_publishing_flags_the_owners_copy_until_it_is_republished(client, done):
    first = ok(publish(client, done, ok(preview(client, done))["preview_version"]))
    assert code(preview(client, done)) == "already_published"
    fixed = ok(act(client, done, "correction", "pu-fix", field="segments", value=[{"category": "lunge", "measured_minutes": 20}],
                   reason="It was a lunge"))
    [copy] = ok(client.get("/api/horses/h1/training-updates", headers=h("owner_pu")))["items"]
    assert copy["text"] == f"{DAY}: ride 30 min." and copy["changed_since_shared"] is True
    redone = ok(act(client, fixed, "brief-update", "pu-brief-2", decision="accept"))
    second = ok(publish(client, redone, ok(preview(client, redone))["preview_version"], rid="pu-pub-2"))
    assert second["revision"] == 2 and second["corrected"] is True
    [current] = ok(client.get("/api/horses/h1/training-updates", headers=h("owner_pu")))["items"]
    assert current["text"] == f"{DAY}: lunge 20 min." and current["changed_since_shared"] is False
    staff = ok(client.get("/api/horses/h1/training-updates", headers=h()))["items"]
    assert sorted(i["revision"] for i in staff) == [1, 2] and first["id"] in [i["id"] for i in staff]


def test_a_new_owner_does_not_inherit_updates_written_for_the_previous_one(client, done, isolated_app_database):
    ok(publish(client, done, ok(preview(client, done))["preview_version"]))
    isolated_app_database.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "owner_b"}})
    assert ok(client.get("/api/horses/h1/training-updates", headers=h("owner_b")))["items"] == []


def test_management_publishes_and_another_trainer_cannot(client, done):
    version = ok(preview(client, done, user="manager_pu"))["preview_version"]
    assert publish(client, done, version, rid="pu-pub-x", user="trainer_2").status_code == 403
    assert ok(publish(client, done, version, rid="pu-pub-m", user="manager_pu"))["revision"] == 1


def test_goal_links_keep_their_history_and_only_permitted_plans(client, done):
    linked = ok(client.post(f"/api/training-work/{done['id']}/goals", headers=h(),
                            json={"request_id": "pu-goal-1", "version": done["version"], "goal_ids": ["plan_h1"]}))
    assert client.post(f"/api/training-work/{done['id']}/goals", headers=h(),
                       json={"request_id": "pu-goal-o", "version": linked["version"], "goal_ids": ["plan_h1", "plan_h1_other"]}).status_code == 422
    both = ok(client.post(f"/api/training-work/{done['id']}/goals", headers=h("manager_pu"),
                          json={"request_id": "pu-goal-2", "version": linked["version"], "goal_ids": ["plan_h1", "plan_h1_other"]}))
    kept = next(g for g in both["goal_links"] if g["goal_id"] == "plan_h1")
    assert kept["linked_by_user_id"] == "trainer_pu"  # an unchanged link keeps who linked it
    cleared = ok(client.post(f"/api/training-work/{done['id']}/goals", headers=h("manager_pu"),
                             json={"request_id": "pu-goal-3", "version": both["version"], "goal_ids": []}))
    assert cleared["goal_links"] == [] and [e["goal_ids"] for e in cleared["goal_link_history"]] == [["plan_h1"], ["plan_h1", "plan_h1_other"], []]


EMAIL_ON = "owner_update_email,dispatch_ledger"


@pytest.fixture
def sends(monkeypatch):
    """Communications sends training owner updates (its own capability, set when its sender ships)."""
    from core import owner_update_email
    monkeypatch.setattr(owner_update_email, "TRAINING_UPDATES_AVAILABLE", True, raising=False)


def test_with_owner_update_email_on_the_record_says_owners_are_told_as_they_chose(client, done, sends, isolated_app_database, monkeypatch):
    """QR-029 (2 Oct), lead ruling 31 Oct: while Communications' routine owner-update email is on, each owner is
    told by email as they chose. The record never claims delivery."""
    monkeypatch.setenv("COMMS_FEATURES", EMAIL_ON)
    shown = ok(preview(client, done))
    assert shown["will_send_notice"] is True and shown["notice"] == "per_reader_choice"
    assert "told by email as they chose" in shown["note"] and "never the text" in shown["note"]
    published = ok(publish(client, done, shown["preview_version"]))
    assert published["delivery"]["notice"] == "per_reader_choice" and "delivered" not in str(published["delivery"]).lower()
    assert published["delivery"]["note"] == "Readable in EquineSync. Owners are told by email as each chose; this does not record that anyone read it."
    owners = ok(client.get("/api/horses/h1/training-updates", headers=h("owner_pu")))["items"]
    assert owners[0]["delivery"]["notice"] == "per_reader_choice"
    row = isolated_app_database.audit_log.find_one({"action": "training_owner_update.published"})
    assert row["metadata"]["notice"] == "per_reader_choice"
    # Fixed when published: switching email off later does not rewrite what the record said.
    monkeypatch.setenv("COMMS_FEATURES", "")
    assert ok(client.get("/api/horses/h1/training-updates", headers=h("owner_pu")))["items"][0]["delivery"]["notice"] == "per_reader_choice"


def test_the_switches_alone_never_say_owners_are_told_until_communications_sends(client, done, monkeypatch):
    """Review finding: with the email switches on but no training sender yet, the record says no notice."""
    from core import owner_update_email
    monkeypatch.setattr(owner_update_email, "TRAINING_UPDATES_AVAILABLE", False, raising=False)  # holds after Communications ships
    monkeypatch.setenv("COMMS_FEATURES", EMAIL_ON)
    shown = ok(preview(client, done))
    assert shown["will_send_notice"] is False and "notice" not in shown and "No notice is sent" in shown["note"]
    assert ok(publish(client, done, shown["preview_version"]))["delivery"]["notice"] == "not_sent"


@pytest.mark.parametrize("features", ["owner_update_email", "dispatch_ledger"])
def test_only_both_comms_switches_turn_notices_on(client, done, sends, monkeypatch, features):
    monkeypatch.setenv("COMMS_FEATURES", features)
    assert ok(preview(client, done))["will_send_notice"] is False


@pytest.mark.parametrize("before,after", [("", EMAIL_ON), (EMAIL_ON, "")])
def test_a_switch_change_between_preview_and_publish_asks_for_a_new_preview(client, done, sends, monkeypatch, before, after):
    monkeypatch.setenv("COMMS_FEATURES", before)
    shown = ok(preview(client, done))
    monkeypatch.setenv("COMMS_FEATURES", after)
    assert code(publish(client, done, shown["preview_version"])) == "preview_changed"
    again = ok(preview(client, done))
    assert again["preview_version"] != shown["preview_version"]
    want = "per_reader_choice" if after else "not_sent"
    assert ok(publish(client, done, again["preview_version"]))["delivery"]["notice"] == want


def test_each_revision_keeps_the_notice_in_force_when_it_was_published(client, done, sends, isolated_app_database, monkeypatch):
    first = ok(publish(client, done, ok(preview(client, done))["preview_version"]))
    assert first["delivery"]["notice"] == "not_sent"
    isolated_app_database.training_program_work.update_one(
        {"id": done["id"]}, {"$set": {"completion.brief_update.decided_at": "2026-10-31T23:00:00+00:00"}})  # decided again
    monkeypatch.setenv("COMMS_FEATURES", EMAIL_ON)
    second = ok(publish(client, done, ok(preview(client, done))["preview_version"], rid="pu-pub-rev2"))
    assert second["revision"] == 2 and second["delivery"]["notice"] == "per_reader_choice"
    stored = {r["revision"]: r["delivery"]["notice"] for r in isolated_app_database.training_owner_updates.find({})}
    assert stored == {1: "not_sent", 2: "per_reader_choice"}


def test_staff_preview_and_preview_changed_identify_the_reaccepted_decision(client, done):
    original = ok(preview(client, done))
    path = f"/api/training-work/{done['id']}"
    # The manager corrects only the notes, so the suggested brief has the same words.
    corrected = ok(client.post(path + "/correction", headers=h("manager_pu"), json={
        "request_id": "second-operator-notes", "version": done["version"], "field": "notes",
        "reason": "Clarify the session notes", "value": "Updated private notes."}))
    updated = ok(client.post(path + "/brief-update", headers=h("manager_pu"), json={
        "request_id": "second-operator-accept", "version": corrected["version"], "decision": "accept"}))
    decision = updated["completion"]["brief_update"]
    assert decision["decided_by_user_id"] == "manager_pu"
    assert decision["decided_at"] != done["completion"]["brief_update"]["decided_at"]
    fresh = ok(preview(client, done))
    conflict = publish(client, done, original["preview_version"])
    assert conflict.status_code == 409 and code(conflict) == "preview_changed"
    current = conflict.json()["detail"]["current"]
    assert original["text"] == fresh["text"] == current["text"]
    assert original["preview_version"] != fresh["preview_version"] == current["preview_version"]
    assert fresh.get("brief_decided_at") == decision["decided_at"]
    assert current.get("brief_decided_at") == decision["decided_at"]
    assert original.get("brief_decided_at") == done["completion"]["brief_update"]["decided_at"]
