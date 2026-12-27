"""A horse's versioned hay instructions in a merge (FF-08-R001/R003; Care and Safety lead, 24 Dec 2026).

- Their bindings and selections stay with the horse they were saved for: a binding is unique per horse and meal, and
  every reader finds them through the binding on the feed task template.
- That template moves to the kept horse unless the kept horse has its own feed task for the meal; then the duplicate's
  stays, with what is left of its feedings, and nothing on the kept horse reads it. While any are still to come the
  merge is refused, since one horse would be given the meal twice: the instruction is ended, or the other feed task
  switched off, first.
- Versions and owner-notice records follow the instruction head (core/horse_merge_registry.FOLLOWS_HEAD): they move
  when the history moves and stay with it when it stays.
- A notice a version still owes is sent before any merge, and its staff asked to review it. The merge waits only while
  one of the two can't be done.
Real application and test database, through the merge routes, as test_merge_care_plan_unit.py does.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.test_merge_care_plan_unit import _headers
from tests.test_merge_care_plan_unit import BARN, _change, _merge, _preview, _seed
from tests.test_merge_care_plan_unit import switched_on  # noqa: F401  (the switches it needs)

HAY = ("care_instruction_versions", "care_hay_owner_notices")
REVIEW_OWED = ("The other profile's staff haven't yet been asked to review a hay instruction. Try the merge again in a few "
               "minutes.")


def _versioned(db, horse="h_dup"):
    """One saved version and the notice it still owes, as a save leaves them for a horse."""
    db.care_instruction_versions.insert_one({
        "_id": "hv_1", "id": "hv_1", "tenant_id": "default", "barn_id": BARN, "horse_id": horse,
        "feed_template_id": "meal-am", "care_instruction_binding_id": "hb_1", "zone": "America/Denver",
        "local_time": "06:30", "effective_from": "2026-12-26T13:00:00.000000Z",
        "effective_until": "2026-12-28T07:00:00.000000Z", "created_at": "2026-12-24T12:00:00.000000Z",
        "source": {"content": {"meal": "morning", "hay_type": "Orchard", "hay_lbs": 3.5}}})
    _versioned_notice_only(db, horse)


def _hay_on(db):
    return {c: sorted({r["horse_id"] for r in db[c].find({"barn_id": BARN}, {"_id": 0, "horse_id": 1})}) for c in HAY}


def test_when_the_history_moves_every_version_and_notice_record_moves_with_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")   # the duplicate's head, change and the groom's need
    _versioned(db)
    preview = _preview(client)
    assert preview["moves"].get("care") == 6   # the plan, its head, the change, the need, the version and the notice
    run = _merge(client, preview["version"])
    assert run["state"] == "completed", run
    assert _hay_on(db) == {c: ["h_main"] for c in HAY}
    # The notice was sent before the merge (nobody owns the duplicate, so nobody was told), and its record moved too.
    assert db.care_hay_owner_notices.find_one({"version_id": "hv_1"})["state"] == "written"


def test_when_the_history_stays_its_versions_and_notice_records_stay_with_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, kept_plan=True)            # the kept horse has its own plan, so the other's plan and history stay
    _change(client, "h_dup", "3 qt")
    _versioned(db)
    preview = _preview(client)
    assert preview["kept_as_they_are"] == ["horse_care_profiles", "care_instruction_heads"]
    run = _merge(client, preview["version"])
    assert run["state"] == "completed", run
    assert _hay_on(db) == {c: ["h_dup"] for c in HAY}


def _stamp(**delta):
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _saved_instruction(db, horse="h_dup", n="1", hay=("Orchard", 3.5), meal="meal-am"):
    """Every record one save leaves for a horse's morning meal, with the version in force now and its next feeding."""
    if not db.feed_templates.find_one({"id": "meal-am"}):
        db.feed_templates.insert_one({"id": "meal-am", "barn_id": BARN, "meal": "morning", "hay_type": "Timothy",
                                      "hay_lbs": 2.0})
    common = {"tenant_id": "default", "barn_id": BARN, "horse_id": horse, "feed_template_id": meal,
              "care_instruction_binding_id": f"hb_{n}"}
    start, until = _stamp(days=-1), _stamp(days=2)
    db.care_instruction_bindings.insert_one({**common, "_id": f"hb_{n}", "id": f"hb_{n}", "state": "scheduled"})
    db.care_instruction_selections.insert_one({**common, "_id": f"hs_{n}",
                                               "intervals": [{"from": start, "until": until, "version_id": f"hv_{n}"}]})
    db.care_instruction_versions.insert_one({**common, "_id": f"hv_{n}", "id": f"hv_{n}", "zone": "America/Denver",
                                             "local_time": "06:30", "effective_from": start, "effective_until": until,
                                             "created_at": start, "source": {"content": {
                                                 "meal": "morning", "hay_type": hay[0], "hay_lbs": hay[1]}}})
    db.task_templates.insert_one({**common, "_id": f"ht_{n}", "id": f"ht_{n}", "category": "feed", "title": "Hay care",
                                  "linked_horse_ids": [horse], "feed_horse_id": horse, "active": True,
                                  "materialized_until": until})
    db.tasks.insert_one({"_id": f"hk_{n}", "id": f"hk_{n}", "tenant_id": "default", "barn_id": BARN,
                         "template_id": f"ht_{n}", "category": "feed", "title": "Hay care", "linked_horse_ids": [horse],
                         "status": "scheduled", "scheduled_at": _stamp(hours=20), "window_start": _stamp(hours=19),
                         "window_end": _stamp(hours=22), "priority": "standard",
                         "care_instruction_binding_id": f"hb_{n}", "instruction_version_id": f"hv_{n}"})


def test_the_kept_horses_feed_reads_an_instruction_whose_records_stayed_behind(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)                      # no instruction history, so nothing that follows the head moves
    _saved_instruction(db)
    preview = _preview(client)
    assert _hay_meals(preview) == []   # nothing on the kept horse for that meal, so nothing is left to check
    run = _merge(client, preview["version"])
    assert run["state"] == "completed", run
    assert db.task_templates.find_one({"id": "ht_1"})["feed_horse_id"] == "h_main"   # the work moved
    for collection in ("care_instruction_bindings", "care_instruction_selections", "care_instruction_versions"):
        assert db[collection].find_one({})["horse_id"] == "h_dup", collection   # its records stayed
    [meal] = _meal_on(client, "h_main")
    assert (meal["care_assignment_held"], meal["care_instruction"]["state"], meal["ration"], meal["time"]) == (
        True, "current", "3.5 lb Orchard", "06:30")


def _hay_meals(preview):
    return [item for item in preview["same_work"]["check"] if item.get("why") == "hay_instruction_stays"]


def _refused(client, preview):
    """The refusals the preview lists, once the merge itself has given the same ones: [(code, sentence)]."""
    made = client.post("/api/horses/h_main/merge", headers=_headers(),
                       json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": preview["version"]})
    assert made.status_code == 409, made.text
    detail = made.json()["detail"]
    assert detail["code"] == "horse_merge_refused" and detail["refused"] == preview["refused"]
    assert detail["message"] == preview["refused"][0]["message"]
    return [(r["code"], r["message"]) for r in preview["refused"]]


def _end_feedings(db, n="1", feedings=("scheduled",)):
    """An instruction ended from now: its days stop here, and the feedings still to come are cancelled."""
    now, selection = _stamp(), db.care_instruction_selections.find_one({"_id": f"hs_{n}"})
    db.care_instruction_selections.update_one({"_id": f"hs_{n}"}, {"$set": {
        "intervals": [{**i, "until": now} for i in selection["intervals"]]}})
    db.tasks.update_many({"template_id": f"ht_{n}", "status": {"$in": list(feedings)}},
                         {"$set": {"status": "cancelled", "cancel_reason": "the hay instruction ended"}})


def _meal_on(client, horse):
    feed = client.get(f"/api/horses/{horse}/feed", headers=_headers())
    assert feed.status_code == 200, feed.text
    return [m for m in feed.json()["meals"] if m["feed_template_id"] == "meal-am"]


def test_when_both_have_an_instruction_for_the_meal_the_kept_horses_own_stands(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db)                                          # the duplicate's: 3.5 lb Orchard
    _saved_instruction(db, horse="h_main", n="k", hay=("Timothy", 2.0))   # the kept horse's own
    preview = _preview(client)
    # Two feedings of one meal are still to come for one horse, so the duplicate's is ended first. Keeping the other
    # profile would meet the same thing the other way round, so it is not offered.
    assert _refused(client, preview) == [
        ("hay_instruction_left", "The other profile has its own hay instruction for the morning meal. End it there first.")]
    assert db.task_templates.find_one({"id": "ht_1"})["feed_horse_id"] == "h_dup"   # nothing moved
    _end_feedings(db)
    preview = _preview(client)
    assert preview["refused"] == []
    # Listed for a person before they confirm: the old profile keeps the ended one.
    assert _hay_meals(preview) == [{"kind": "recurring", "why": "hay_instruction_stays", "meal": "morning"}]
    assert _merge(client, preview["version"])["state"] == "completed_with_items_left"   # left for a person to check
    # The duplicate's feed template stays on it, with its feeding, and the kept horse's own stands untouched.
    assert db.task_templates.find_one({"id": "ht_1"})["feed_horse_id"] == "h_dup"
    assert db.tasks.find_one({"id": "hk_1"})["linked_horse_ids"] == ["h_dup"]
    assert db.task_templates.find_one({"id": "ht_k"})["feed_horse_id"] == "h_main"
    left = db.horse_merge_move_items.find_one({"collection": "task_templates", "row_id": "ht_1"})
    assert left["state"] == "left" and "own feed task for this meal" in left["reason"]
    # Nothing on the kept horse reads the duplicate's instruction as its own.
    [meal] = _meal_on(client, "h_main")
    assert (meal["task_template_id"], meal["ration"]) == ("ht_k", "2 lb Timothy")
    assert db.tasks.count_documents({"linked_horse_ids": "h_main", "care_instruction_binding_id": "hb_1"}) == 0


def test_an_ordinary_meal_on_the_kept_horse_keeps_the_duplicates_instruction_where_it_is(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db)
    db.task_templates.insert_one({"_id": "plain", "id": "plain", "tenant_id": "default", "barn_id": BARN,
                                  "category": "feed", "title": "Morning feed", "linked_horse_ids": ["h_main"],
                                  "feed_horse_id": "h_main", "feed_template_id": "meal-am", "active": True})
    assert [code for code, _ in _refused(client, _preview(client))] == ["hay_instruction_left"]
    _end_feedings(db)
    preview = _preview(client)
    assert _hay_meals(preview) == [{"kind": "recurring", "why": "hay_instruction_stays", "meal": "morning"}]
    assert _merge(client, preview["version"])["state"] == "completed_with_items_left"
    assert db.task_templates.find_one({"id": "ht_1"})["feed_horse_id"] == "h_dup"
    assert db.tasks.find_one({"id": "hk_1"})["linked_horse_ids"] == ["h_dup"]
    [meal] = _meal_on(client, "h_main")
    assert meal["task_template_id"] == "plain" and "care_assignment_held" not in meal


def test_the_other_profile_is_offered_only_when_keeping_it_would_not_double_the_meal(client, isolated_app_database):
    """The kept horse's own feed task for the meal is switched off, so keeping the other profile leaves one feeding."""
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db)
    db.task_templates.insert_one({"_id": "off", "id": "off", "tenant_id": "default", "barn_id": BARN,
                                  "category": "feed", "title": "Morning feed", "linked_horse_ids": ["h_main"],
                                  "feed_horse_id": "h_main", "feed_template_id": "meal-am", "active": False})
    assert _refused(client, _preview(client)) == [
        ("hay_instruction_left", "The other profile has its own hay instruction for the morning meal. End it there "
                                 "first, or keep that profile.")]


def _ordinary(db, horse, meal="meal-am", n="plain"):
    db.task_templates.insert_one({"_id": n, "id": n, "tenant_id": "default", "barn_id": BARN, "category": "feed",
                                  "title": "Morning feed", "linked_horse_ids": [horse], "feed_horse_id": horse,
                                  "feed_template_id": meal, "active": True})


def test_an_ended_instruction_never_asks_for_the_only_feed_task_left_to_be_switched_off(client, isolated_app_database):
    """The kept horse's instruction has ended and the other profile is still fed that meal the ordinary way: switching
    that off first would leave the horse with none, so the other profile is the one to keep."""
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db, horse="h_main", n="k", hay=("Timothy", 2.0))
    _ordinary(db, "h_dup")
    assert _refused(client, _preview(client)) == [
        ("hay_meal_left", "This horse follows a hay instruction for the morning meal, and the other profile has its own "
                          "feed task for it. Switch that one off on the other profile first.")]
    _end_feedings(db, "k")
    assert _refused(client, _preview(client)) == [
        ("hay_instruction_finished", "This horse's hay instruction for the morning meal has no feedings still to come, "
                                     "and the other profile has its own feed task for it. Keep that profile instead.")]


def test_where_neither_profile_can_be_kept_it_says_what_switching_off_leaves(client, isolated_app_database):
    """Morning as above; for the evening meal both are still fed, so keeping the other profile is refused as well."""
    db = isolated_app_database
    _seed(db)
    db.feed_templates.insert_one({"id": "meal-pm", "barn_id": BARN, "meal": "evening", "hay_type": "Timothy", "hay_lbs": 2.0})
    _saved_instruction(db, horse="h_main", n="k", hay=("Timothy", 2.0))
    _saved_instruction(db, horse="h_main", n="k2", hay=("Timothy", 2.0), meal="meal-pm")
    _ordinary(db, "h_dup")
    _ordinary(db, "h_dup", "meal-pm", "plain-pm")
    _end_feedings(db, "k")
    assert _refused(client, _preview(client)) == [
        ("hay_meal_left", "This horse follows a hay instruction for the evening meal, and the other profile has its own "
                          "feed task for it. Switch that one off on the other profile first."),
        ("hay_instruction_finished", "This horse's hay instruction for the morning meal has no feedings still to come, "
                                     "and the other profile has its own feed task for it. Switch that one off on the "
                                     "other profile first. This horse will then have no feedings planned for that meal.")]


def _evening(db):
    db.feed_templates.insert_one({"id": "meal-pm", "barn_id": BARN, "meal": "evening", "hay_type": "Timothy", "hay_lbs": 2.0})


def test_neither_profile_is_offered_when_each_would_send_the_person_to_the_other(client, isolated_app_database):
    """The other profile still gives the morning meal; this one the evening meal, where the other's has ended."""
    db = isolated_app_database
    _seed(db)
    _evening(db)
    _saved_instruction(db)
    _ordinary(db, "h_main")
    db.task_templates.update_one({"id": "plain"}, {"$set": {"active": False}})
    _saved_instruction(db, horse="h_main", n="k", meal="meal-pm")
    _saved_instruction(db, n="2", meal="meal-pm")
    _end_feedings(db, "2")
    assert _refused(client, _preview(client)) == [
        ("hay_instruction_left", "The other profile has its own hay instruction for the morning meal. End it there first.")]


def test_the_other_profile_is_not_the_one_to_keep_when_this_one_still_gives_another_meal(client, isolated_app_database):
    """This horse's morning instruction has ended, and its evening one has not; the other's evening task is off."""
    db = isolated_app_database
    _seed(db)
    _evening(db)
    _saved_instruction(db, horse="h_main", n="k", hay=("Timothy", 2.0))
    _end_feedings(db, "k")
    _ordinary(db, "h_dup")
    _saved_instruction(db, horse="h_main", n="k2", meal="meal-pm")
    _ordinary(db, "h_dup", "meal-pm", "plain-pm")
    db.task_templates.update_one({"id": "plain-pm"}, {"$set": {"active": False}})
    assert _refused(client, _preview(client)) == [
        ("hay_instruction_finished", "This horse's hay instruction for the morning meal has no feedings still to come, "
                                     "and the other profile has its own feed task for it. Switch that one off on the "
                                     "other profile first. This horse will then have no feedings planned for that meal.")]


def test_an_instruction_saved_after_the_merge_was_checked_still_holds_it(client, isolated_app_database, monkeypatch):
    """Both checks before the merge's transaction see one feeding of the meal; the one inside it sees two."""
    from core import horse_merge_preview, horse_merge_same_work as same_work
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db)
    preview = _preview(client)
    assert preview["refused"] == []
    real, built, asked = same_work.care_bound_refusals, horse_merge_preview.build, []

    async def noted(database, **given):
        asked.append(given.get("session") is not None)
        return await real(database, **given)

    async def then_saved(*args, **given):   # once the merge has agreed the preview is still the one that was shown
        found = await built(*args, **given)
        _saved_instruction(db, horse="h_main", n="k", hay=("Timothy", 2.0))
        return found
    monkeypatch.setattr(same_work, "care_bound_refusals", noted)
    monkeypatch.setattr(horse_merge_preview, "build", then_saved)
    made = client.post("/api/horses/h_main/merge", headers=_headers(),
                       json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": preview["version"]})
    assert made.status_code == 409, made.text
    assert made.json()["detail"]["code"] == "horse_merge_refused"
    assert [r["code"] for r in made.json()["detail"]["refused"]] == ["hay_instruction_left"]
    assert asked == [False, False, True]
    assert db.horses.find_one({"id": "h_dup"}).get("lifecycle_state") != "merged"
    assert db.horse_merges.count_documents({}) == 0


def test_a_feeding_already_open_does_not_hold_the_merge(client, isolated_app_database):
    """Ending the instruction can't cancel it, so a merge that waited for it would ask for what is already done."""
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db)
    _saved_instruction(db, horse="h_main", n="k", hay=("Timothy", 2.0))
    db.tasks.update_one({"id": "hk_1"}, {"$set": {"window_start": _stamp(minutes=-5), "scheduled_at": _stamp(minutes=25)}})
    _end_feedings(db, feedings=())
    assert db.tasks.find_one({"id": "hk_1"})["status"] == "scheduled"
    assert _preview(client)["refused"] == []


@pytest.mark.parametrize("left", [
    {"status": "cancelled", "cancel_reason": "that day's hay was already given"}, {"status": "completed"}, None],
    ids=["stood_down", "given_ahead", "never_made"])
def test_a_feeding_that_can_come_back_holds_the_merge_until_the_instruction_is_ended(client, isolated_app_database, left):
    """G-138. Nothing of the duplicate's is planned at this moment, but its instruction is in force: once a record is
    withdrawn, its next feeding is work again, beside the kept horse's own."""
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db)
    _saved_instruction(db, horse="h_main", n="k", hay=("Timothy", 2.0))
    if left:
        db.tasks.update_one({"id": "hk_1"}, {"$set": left})
    else:
        db.tasks.delete_one({"id": "hk_1"})
    assert _refused(client, _preview(client)) == [
        ("hay_instruction_left", "The other profile has its own hay instruction for the morning meal. End it there first.")]
    _end_feedings(db)
    preview = _preview(client)
    assert preview["refused"] == []
    assert _merge(client, preview["version"])["state"] == "completed_with_items_left"


def test_an_instruction_whose_days_are_over_holds_nothing(client, isolated_app_database):
    """One left to run out, which nobody ended: its last day is past, so nothing of it can come back."""
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db)
    _saved_instruction(db, horse="h_main", n="k", hay=("Timothy", 2.0))
    db.care_instruction_selections.update_one({"_id": "hs_1"}, {"$set": {
        "intervals": [{"from": _stamp(days=-9), "until": _stamp(days=-1), "version_id": "hv_1"}]}})
    db.tasks.update_one({"id": "hk_1"}, {"$set": {"status": "completed", "scheduled_at": _stamp(days=-2),
                                                  "window_start": _stamp(days=-2, hours=-1)}})
    assert _preview(client)["refused"] == []


def test_that_open_feeding_stays_with_its_feed_task_is_still_listed_and_can_be_recorded(client, isolated_app_database):
    """The kept horse has its own for that meal, so this one is left on the duplicate, where someone may be giving it."""
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db)
    _saved_instruction(db, horse="h_main", n="k", hay=("Timothy", 2.0))
    db.tasks.update_one({"id": "hk_1"}, {"$set": {"window_start": _stamp(minutes=-30), "scheduled_at": _stamp()}})
    _end_feedings(db, feedings=())
    _merge(client, _preview(client)["version"])
    assert db.task_templates.find_one({"id": "ht_1"})["feed_horse_id"] == "h_dup"
    today = client.get("/api/tasks/today", headers=_headers())
    assert today.status_code == 200, today.text
    [listed] = [t for group in today.json()["groups"].values() for t in group if t["id"] == "hk_1"]
    assert listed["linked_horse_ids"] == ["h_dup"] and listed["status"] in {"due", "scheduled"}
    made = client.post("/api/tasks/hk_1/complete", headers=_headers(),
                       json={"client_completion_id": "after-the-merge", "outcome": "done"})
    assert made.status_code == 200, made.text
    assert db.tasks.find_one({"id": "hk_1"})["status"] == "completed"


def test_a_switched_off_feed_task_left_behind_is_listed_too(client, isolated_app_database):
    """The duplicate's meal was switched off the ordinary way (its template is kept, inactive); the kept horse has a hay
    instruction for that meal. The merge leaves the duplicate's where it is, and says so before anyone confirms."""
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db, horse="h_main", n="k", hay=("Timothy", 2.0))
    db.task_templates.insert_one({"_id": "off", "id": "off", "tenant_id": "default", "barn_id": BARN,
                                  "category": "feed", "title": "Morning feed", "linked_horse_ids": ["h_dup"],
                                  "feed_horse_id": "h_dup", "feed_template_id": "meal-am", "active": False})
    preview = _preview(client)
    assert _hay_meals(preview) == [{"kind": "recurring", "why": "hay_instruction_stays", "meal": "morning"}]
    assert _merge(client, preview["version"])["state"] == "completed_with_items_left"
    assert db.task_templates.find_one({"id": "off"})["feed_horse_id"] == "h_dup"


def test_a_feed_task_left_for_a_hay_instruction_is_listed_once_and_never_ended_as_a_double(client, isolated_app_database):
    """Two of the barn's meals share a name. The duplicate's plain template for the hay meal pairs by name with the kept
    horse's other meal, but it meets the kept horse's hay instruction, so it is listed only as staying, and it stays."""
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db, horse="h_main", n="k", hay=("Timothy", 2.0))
    db.feed_templates.insert_one({"id": "meal-am2", "barn_id": BARN, "meal": "morning", "grain_type": "Oats",
                                  "grain_lbs": 1.0})
    plain = {"tenant_id": "default", "barn_id": BARN, "category": "feed", "title": "Morning feed", "active": True,
             "rrule": "FREQ=DAILY", "dtstart": "2026-11-02T15:00:00+00:00",
             "payload_defaults": {"meal": "morning", "hay_type": "Timothy", "hay_lbs": 2.0}}
    db.task_templates.insert_many([
        {**plain, "_id": "dup-am", "id": "dup-am", "linked_horse_ids": ["h_dup"], "feed_horse_id": "h_dup",
         "feed_template_id": "meal-am"},
        {**plain, "_id": "kept-am2", "id": "kept-am2", "linked_horse_ids": ["h_main"], "feed_horse_id": "h_main",
         "feed_template_id": "meal-am2"}])
    preview = _preview(client)
    listed = [item for item in preview["same_work"]["check"] + preview["same_work"]["will_end"]]
    assert [item.get("why") for item in listed] == ["hay_instruction_stays"]
    # Switched on, it would go on feeding the meal beside the kept horse's instruction.
    assert _refused(client, preview) == [
        ("hay_meal_left", "This horse follows a hay instruction for the morning meal, and the other profile has its own "
                          "feed task for it. Switch that one off on the other profile first.")]
    db.task_templates.update_one({"id": "dup-am"}, {"$set": {"active": False}})   # as the Feed tab switches it off
    _merge(client, _preview(client)["version"])
    row = db.task_templates.find_one({"id": "dup-am"})
    assert row["feed_horse_id"] == "h_dup" and "duplicate_of" not in row


def test_two_meals_left_behind_are_named_in_one_sentence(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.feed_templates.insert_one({"id": "meal-pm", "barn_id": BARN, "meal": "evening", "hay_type": "Timothy",
                                  "hay_lbs": 2.0})
    for horse, n, meal in (("h_dup", "1", "meal-am"), ("h_dup", "2", "meal-pm"), ("h_main", "k", "meal-am"),
                           ("h_main", "l", "meal-pm")):
        _saved_instruction(db, horse=horse, n=n, meal=meal)
    assert _refused(client, _preview(client)) == [
        ("hay_instruction_left", "The other profile has its own hay instructions for the evening and morning meals. End "
                                 "them there first.")]


def test_a_notice_that_can_be_sent_now_is_sent_before_a_merge_that_leaves_it_behind(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db)
    _versioned_notice_only(db)
    preview = _preview(client)
    assert preview["refused"] == []
    assert db.care_hay_owner_notices.find_one({"version_id": "hv_1"})["state"] == "written"   # nobody to tell, and so said
    assert _merge(client, preview["version"])["state"] == "completed"


def test_a_notice_owed_is_sent_before_a_merge_that_moves_the_history_too(client, isolated_app_database):
    """Settled first whatever the history does: the owners are owed it anyway, and a notice moved across would be read
    as the kept horse's."""
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")   # a head that moves
    _saved_instruction(db)
    _versioned_notice_only(db)
    assert _preview(client)["refused"] == []
    assert db.care_hay_owner_notices.find_one({"version_id": "hv_1"})["state"] == "written"


def test_a_staff_review_still_owed_is_asked_for_before_a_merge_that_would_leave_it_behind(client, isolated_app_database):
    """Its notice is written, so nothing else would have it looked at again."""
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db)
    _versioned_notice_only(db)
    db.care_hay_owner_notices.update_one({}, {"$set": {"state": "written", "review": "owed", "urgent": True,
                                                       "reason": "Colic", "actor_name": "Lee Lead"}})
    preview = _preview(client)
    assert preview["refused"] == [] and db.care_hay_owner_notices.find_one({})["review"] == "written"
    asked = db.care_instruction_changes.find_one({"source": "hay_instruction"})
    assert (asked["horse_id"], asked["source_id"], asked["urgent"], asked["reason"]) == ("h_dup", "rcpt_1", True, "Colic")


def test_a_staff_review_that_still_cannot_be_asked_for_holds_the_merge(client, isolated_app_database, monkeypatch):
    from core import care_instruction_reviews

    async def fails(*args, **given):
        raise RuntimeError("no answer")
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db)
    _versioned_notice_only(db)
    db.care_hay_owner_notices.update_one({}, {"$set": {"state": "written", "review": "owed", "urgent": False}})
    with monkeypatch.context() as patched:
        patched.setattr(care_instruction_reviews, "record_once", fails)
        assert _refused(client, _preview(client)) == [("hay_review_owed", REVIEW_OWED)]
        assert db.care_hay_owner_notices.find_one({})["review"] == "owed"
    assert _merge(client, _preview(client)["version"])["state"] == "completed"   # asked for by now


def test_a_notice_still_owed_holds_a_merge_that_would_leave_it_behind(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db)
    _versioned_notice_only(db)
    db.care_instruction_versions.delete_many({})    # it can't be written now: what it would say can't be read
    preview = _preview(client)
    assert [r["code"] for r in preview["refused"]] == ["hay_notice_owed"]
    made = client.post("/api/horses/h_main/merge", headers=_headers(),
                       json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": preview["version"]})
    assert made.status_code == 409 and made.json()["detail"]["refused"][0]["code"] == "hay_notice_owed", made.text
    assert db.care_hay_owner_notices.find_one({"version_id": "hv_1"})["horse_id"] == "h_dup"


@pytest.mark.parametrize("owes,code,message", [
    ({}, "hay_notice_owed", "The other profile's owners haven't yet been told about a hay instruction. Try the merge "
                            "again once that notice has been sent."),
    ({"state": "written", "review": "owed", "urgent": True}, "hay_review_owed", REVIEW_OWED)],
    ids=["its_owners_a_notice", "its_staff_a_review"])
def test_what_a_hay_save_owes_since_the_merge_was_checked_still_holds_it(client, isolated_app_database, monkeypatch, owes,
                                                                         code, message):
    """G-140. A hay instruction is saved for the duplicate alone once both checks have passed, and the server has not
    told its owners, or asked its staff, yet. The merge reads it again as it is made, and sends nothing itself."""
    from core import care_hay_notices, horse_merge_preview
    db = isolated_app_database
    _seed(db)
    preview = _preview(client)
    built, sent = horse_merge_preview.build, []

    async def then_saved(*args, **given):
        found = await built(*args, **given)
        _saved_instruction(db)
        _versioned_notice_only(db)
        if owes:
            db.care_hay_owner_notices.update_one({}, {"$set": owes})
        monkeypatch.setattr(care_hay_notices, "settle_for_horse", sends)   # what is sent from here on
        return found

    async def sends(*args, **given):
        sent.append(given)
    monkeypatch.setattr(horse_merge_preview, "build", then_saved)
    made = client.post("/api/horses/h_main/merge", headers=_headers(),
                       json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": preview["version"]})
    assert made.status_code == 409, made.text
    detail = made.json()["detail"]
    assert (detail["code"], [r["code"] for r in detail["refused"]]) == ("horse_merge_refused", [code])
    assert detail["message"] == message
    assert sent == [] and "owed" in db.care_hay_owner_notices.find_one({}).values()
    assert db.horses.find_one({"id": "h_dup"}).get("lifecycle_state") != "merged"
    assert db.horse_merges.count_documents({}) == 0


def _versioned_notice_only(db, horse="h_dup"):
    """Keyed by the save's own receipt, and naming the version it set."""
    db.care_hay_owner_notices.insert_one({"_id": "rcpt_1", "id": "rcpt_1", "version_id": "hv_1",
                                          "before_version_id": None, "effective_from": "2026-12-26T13:00:00.000000Z",
                                          "barn_id": BARN, "horse_id": horse, "actor_id": "cpu_mgr", "state": "owed",
                                          "created_at": "2026-12-24T12:00:00.000000Z", "tries": 1, "told": []})
