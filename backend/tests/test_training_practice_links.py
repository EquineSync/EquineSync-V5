"""FF-13-R009 C2 and C5: a completed program session links to practice items on the practice lists its trainer keeps
(staff only), and an owner update shows the session's linked goals for the horse, fixed when it is previewed and
published. Real app and MongoDB, with test_training_program_updates' completed session."""
import pytest

import test_training_program_updates as tpu
from test_training_program_updates import (  # noqa: F401  (done is a fixture)
    BARN, code, done, h, ok, preview, publish)

WORK = "training_program_work"
REFUSED = "Every practice item must be a current item on a practice list this session's trainer keeps."


@pytest.fixture
def practice(client, done, isolated_app_database, monkeypatch):
    """Practice lists on. trainer_pu keeps r_own's list (its trainer) and r_taught's (teaches its lesson); trainer_2 keeps
    r_other's, and r_cancelled's (trainer_pu's only lesson with that rider was cancelled). Items are added the app's way."""
    monkeypatch.setenv("TRAINING_FEATURES", "programs,practice")
    d = isolated_app_database
    d.riders.insert_many([
        {"id": "r_own", "barn_id": BARN, "full_name": "Ola", "minor_status": "adult", "trainer_id": "trainer_pu"},
        {"id": "r_taught", "barn_id": BARN, "full_name": "Tam", "minor_status": "adult", "trainer_id": "trainer_2"},
        {"id": "r_other", "barn_id": BARN, "full_name": "Oto", "minor_status": "adult", "trainer_id": "trainer_2"},
        {"id": "r_cancelled", "barn_id": BARN, "full_name": "Cal", "minor_status": "adult", "trainer_id": "trainer_2"}])
    d.lessons.insert_many([
        {"id": "l_taught", "barn_id": BARN, "rider_id": "r_taught", "trainer_id": "trainer_pu",
         "start_time": "2026-11-02T10:00:00Z", "duration_min": 45},
        {"id": "l_cancelled", "barn_id": BARN, "rider_id": "r_cancelled", "trainer_id": "trainer_pu",
         "start_time": "2026-11-03T10:00:00Z", "duration_min": 45, "status": "cancelled"}])
    items = {}
    for key, rider, user in (("own", "r_own", "trainer_pu"), ("taught", "r_taught", "trainer_pu"),
                             ("other", "r_other", "trainer_2"), ("cancelled", "r_cancelled", "trainer_2"),
                             ("archived", "r_own", "trainer_pu")):
        items[key] = ok(client.post(f"/api/riders/{rider}/practice-items", headers=h(user),
                                    json={"request_id": f"plink-add-{key}", "text": f"Item {key}"}))
    archived = items["archived"]
    items["archived"] = ok(client.patch(f"/api/practice-items/{archived['id']}", headers=h(), json={
        "request_id": "plink-archive", "version": archived["version"], "status": "archived"}))
    return items


def link(client, row, rid, user="trainer_pu", goals=(), items=None):
    body = {"request_id": rid, "version": row["version"], "goal_ids": list(goals)}
    if items is not None:
        body["practice_item_ids"] = [item["id"] for item in items]
    return client.post(f"/api/training-work/{row['id']}/goals", headers=h(user), json=body)


def options(client, row, user="trainer_pu"):
    return client.get(f"/api/training-work/{row['id']}/practice-options", headers=h(user))


def shown_preview(client, row):
    """The preview as the current app asks for it: it shows the goal line."""
    return client.get(f"/api/training-work/{row['id']}/owner-update/preview?goals=shown", headers=h())


def shown_publish(client, row, version, rid="pg-pub"):
    return client.post(f"/api/training-work/{row['id']}/owner-update", headers=h(),
                       json={"request_id": rid, "preview_version": version, "goals_shown": True})


def ids(links, key="item_id"):
    return sorted(link[key] for link in links)


def test_the_sessions_trainer_is_offered_and_links_items_on_lists_they_keep(client, done, practice):
    offered = ok(options(client, done))
    assert offered["available"] is True and offered["more"] is False
    assert sorted((i["rider_name"], i["text"]) for i in offered["items"]) == [("Ola", "Item own"), ("Tam", "Item taught")]
    assert ok(options(client, done, "manager_pu"))["items"] == offered["items"]  # management is offered the same lists
    linked = ok(link(client, done, "plink-1", items=[practice["own"], practice["taught"]]))
    assert sorted((p["item_id"], p["rider_id"], p["text"], p["linked_by_user_id"]) for p in linked["practice_links"]) == sorted([
        (practice["own"]["id"], "r_own", "Item own", "trainer_pu"), (practice["taught"]["id"], "r_taught", "Item taught", "trainer_pu")])
    # No goal was ever linked: the work record reads as main's has always read it, with no goal links.
    assert linked["goal_links"] is None and linked["goal_link_history"] is None
    assert [e["item_ids"] for e in linked["practice_link_history"]] == [ids([practice["own"], practice["taught"]], "id")]
    again = ok(link(client, done, "plink-1", items=[practice["own"], practice["taught"]]))  # the same request, sent again
    assert again["version"] == linked["version"] and len(again["practice_link_history"]) == 1


@pytest.mark.parametrize("key", ["other", "cancelled", "archived"])
@pytest.mark.parametrize("user", ["trainer_pu", "manager_pu"])
def test_an_item_the_sessions_trainer_does_not_keep_is_refused(client, done, practice, key, user, isolated_app_database):
    refused = link(client, done, f"plink-{key}", user=user, items=[practice["own"], practice[key]])
    assert refused.status_code == 422 and refused.json()["detail"] == REFUSED
    assert "practice_links" not in isolated_app_database[WORK].find_one({"id": done["id"]})


def test_only_the_sessions_trainer_or_management_read_the_options(client, done, practice):
    assert options(client, done, "trainer_2").status_code == 403
    assert options(client, done, "owner_pu").status_code == 403
    assert options(client, done, "other_bm").status_code == 404
    assert link(client, done, "plink-t2", user="trainer_2", items=[practice["other"]]).status_code == 403


def test_saving_goals_without_practice_ids_keeps_the_practice_links(client, done, practice):
    linked = ok(link(client, done, "plink-1", items=[practice["own"]]))
    goals = ok(link(client, linked, "plink-2", goals=["plan_h1"]))  # an older app sends goal_ids only
    assert ids(goals["practice_links"]) == [practice["own"]["id"]] and ids(goals["goal_links"], "goal_id") == ["plan_h1"]
    same = link(client, goals, "plink-3", goals=["plan_h1"], items=[practice["own"]])
    assert same.status_code == 409 and code(same) == "no_change"
    assert same.json()["detail"]["message"] == "Those goals and practice items are already linked."
    old_same = link(client, goals, "plink-4", goals=["plan_h1"])
    assert old_same.status_code == 409 and old_same.json()["detail"]["message"] == "Those goals are already linked."
    cleared = ok(link(client, goals, "plink-5", goals=["plan_h1"], items=[]))
    assert cleared["practice_links"] == [] and ids(cleared["goal_links"], "goal_id") == ["plan_h1"]
    assert [e["item_ids"] for e in cleared["practice_link_history"]] == [[practice["own"]["id"]], []]
    assert len(cleared["goal_link_history"]) == 1  # saving practice links alone adds no goal history


def test_an_unchanged_link_keeps_who_linked_it(client, done, practice):
    linked = ok(link(client, done, "plink-1", items=[practice["own"]]))
    both = ok(link(client, linked, "plink-2", user="manager_pu", items=[practice["own"], practice["taught"]]))
    by = {p["item_id"]: p["linked_by_user_id"] for p in both["practice_links"]}
    assert by == {practice["own"]["id"]: "trainer_pu", practice["taught"]["id"]: "manager_pu"}


def test_practice_links_need_the_practice_switch(client, done, practice, monkeypatch, isolated_app_database):
    linked = ok(link(client, done, "plink-1", items=[practice["own"]]))
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    assert ok(options(client, done)) == {"available": False, "items": [], "more": False}
    refused = link(client, linked, "plink-2", items=[practice["own"], practice["taught"]])
    assert refused.status_code == 422 and refused.json()["detail"] == REFUSED
    goals = ok(link(client, linked, "plink-3", goals=["plan_h1"]))
    assert "practice_links" not in goals  # not shown while practice lists are off, and kept
    assert ids(isolated_app_database[WORK].find_one({"id": done["id"]})["practice_links"]) == [practice["own"]["id"]]
    monkeypatch.setenv("TRAINING_FEATURES", "programs,practice")
    settled = ok(client.get(f"/api/training-work/queue?date={tpu.DAY}", headers=h()))["settled_for_this_day"]
    assert [ids(r["practice_links"]) for r in settled if r["id"] == done["id"]] == [[practice["own"]["id"]]]


def test_an_owner_update_shows_the_linked_goals_for_the_horse_as_published(client, done, isolated_app_database):
    d = isolated_app_database
    d.training_plans.insert_one({"id": "plan_h1_b", "barn_id": BARN, "data": {
        "horse_id": "h1", "goal": "  Steady\n  contact ", "trainer_user_id": "trainer_pu"}})
    linked = ok(link(client, done, "pgoal-1", goals=["plan_h1", "plan_h1_b"]))
    shown = ok(shown_preview(client, linked))
    assert shown["goals"] == ["Lengthen stride", "Steady contact"]
    published = ok(shown_publish(client, linked, shown["preview_version"]))
    assert published["goals"] == shown["goals"]
    [item] = ok(client.get("/api/horses/h1/training-updates", headers=h("owner_pu")))["items"]
    assert item["goals"] == shown["goals"]
    d.training_plans.update_one({"id": "plan_h1"}, {"$set": {"archived_at": "2026-12-01T00:00:00Z"}})
    [kept] = ok(client.get("/api/horses/h1/training-updates", headers=h("owner_pu")))["items"]
    assert kept["goals"] == shown["goals"]  # fixed when published, like its text


def test_an_archived_plan_is_left_out_and_an_update_without_goals_shows_none(client, done, isolated_app_database):
    linked = ok(link(client, done, "pgoal-1", goals=["plan_h1"]))
    isolated_app_database.training_plans.update_one({"id": "plan_h1"}, {"$set": {"archived_at": "2026-12-01T00:00:00Z"}})
    shown = ok(shown_preview(client, linked))
    assert shown["goals"] == []
    assert ok(shown_publish(client, linked, shown["preview_version"]))["goals"] == []
    [item] = ok(client.get("/api/horses/h1/training-updates", headers=h("owner_pu")))["items"]
    assert item["goals"] == []


def test_a_goal_change_between_preview_and_publish_asks_for_a_new_preview(client, done, isolated_app_database):
    linked = ok(link(client, done, "pgoal-1", goals=["plan_h1"]))
    shown = ok(shown_preview(client, linked))
    isolated_app_database.training_plans.update_one({"id": "plan_h1"}, {"$set": {"data.goal": "Lengthen and balance"}})
    stale = shown_publish(client, linked, shown["preview_version"])
    assert stale.status_code == 409 and code(stale) == "preview_changed"
    assert stale.json()["detail"]["current"]["goals"] == ["Lengthen and balance"]


def test_practice_links_never_reach_the_owner(client, done, practice):
    linked = ok(link(client, done, "pgoal-1", goals=["plan_h1"], items=[practice["own"]]))
    ok(shown_publish(client, linked, ok(shown_preview(client, linked))["preview_version"]))
    for path in ("/api/horses/h1/training-updates", "/api/horses/h1/training-week"):
        answer = client.get(path, headers=h("owner_pu"))
        assert answer.status_code == 200, answer.text
        assert "Item own" not in answer.text and practice["own"]["id"] not in answer.text


def test_an_older_app_previews_and_publishes_the_text_without_goals(client, done):
    """An app that never shows the goal line never publishes one: its preview and publication carry no goals."""
    linked = ok(link(client, done, "pgoal-1", goals=["plan_h1"]))
    old = ok(preview(client, linked))
    assert old["goals"] == []
    mixed = shown_publish(client, linked, old["preview_version"])  # a goal line it was never shown is not published
    assert mixed.status_code == 409 and code(mixed) == "preview_changed"
    assert ok(publish(client, linked, old["preview_version"]))["goals"] == []
    [item] = ok(client.get("/api/horses/h1/training-updates", headers=h("owner_pu")))["items"]
    assert item["goals"] == []
