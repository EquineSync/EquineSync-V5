"""A horse's versioned hay instructions in a merge (FF-08-R001/R003; Care and Safety lead, 24 Dec 2026).

Their bindings and selections stay with the horse they were saved for: the binding is unique per horse and meal, and
every reader finds them through the binding on the feed task template, which the merge moves. A notice a version still
owes is never stranded: when the history stays behind, the merge first tries to send it, and waits while it can't.

Their versions and the owner notices they owe follow the instruction head (core/horse_merge_registry.FOLLOWS_HEAD):
they move when the history moves, and stay with it when it stays. A notice still owed then sits on the kept horse,
where that horse's instructions read tries it again (core/care_hay_notices.settle_for_horse reads it by horse and
barn). Real application and test database, through the merge routes, as test_merge_care_plan_unit.py does.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.test_merge_care_plan_unit import _headers
from tests.test_merge_care_plan_unit import BARN, _change, _merge, _preview, _seed
from tests.test_merge_care_plan_unit import switched_on  # noqa: F401  (the switches it needs)

HAY = ("care_instruction_versions", "care_hay_owner_notices")


def _versioned(db, horse="h_dup"):
    """One saved version and the notice it still owes, as a save leaves them for a horse."""
    db.care_instruction_versions.insert_one({
        "_id": "hv_1", "id": "hv_1", "tenant_id": "default", "barn_id": BARN, "horse_id": horse,
        "feed_template_id": "meal-am", "care_instruction_binding_id": "hb_1", "zone": "America/Denver",
        "local_time": "06:30", "effective_from": "2026-12-26T13:00:00.000000Z",
        "effective_until": "2026-12-28T07:00:00.000000Z", "created_at": "2026-12-24T12:00:00.000000Z",
        "source": {"content": {"meal": "morning", "hay_type": "Orchard", "hay_lbs": 3.5}}})
    db.care_hay_owner_notices.insert_one({"_id": "hv_1", "id": "hv_1", "barn_id": BARN, "horse_id": horse,
                                          "actor_id": "cpu_mgr", "state": "owed", "tries": 1, "told": []})


def _hay_on(db):
    return {c: sorted({r["horse_id"] for r in db[c].find({"barn_id": BARN}, {"_id": 0, "horse_id": 1})}) for c in HAY}


def test_when_the_history_moves_every_version_and_owed_notice_moves_with_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")   # the duplicate's head, change and the groom's need
    _versioned(db)
    preview = _preview(client)
    assert preview["moves"].get("care") == 6   # the plan, its head, the change, the need, the version and the notice
    run = _merge(client, preview["version"])
    assert run["state"] == "completed", run
    assert _hay_on(db) == {c: ["h_main"] for c in HAY}
    # The kept horse's instructions read finds the notice it still owes, and tries it again.
    assert db.care_hay_owner_notices.find_one({"barn_id": BARN, "horse_id": "h_main", "state": "owed"})["id"] == "hv_1"


def test_when_the_history_stays_its_versions_and_owed_notices_stay_with_it(client, isolated_app_database):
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


def _saved_instruction(db, horse="h_dup"):
    """Every record one save leaves for a horse's morning meal, with the version in force now."""
    db.feed_templates.insert_one({"id": "meal-am", "barn_id": BARN, "meal": "morning", "hay_type": "Timothy",
                                  "hay_lbs": 2.0})
    common = {"tenant_id": "default", "barn_id": BARN, "horse_id": horse, "feed_template_id": "meal-am",
              "care_instruction_binding_id": "hb_1"}
    start, until = _stamp(days=-1), _stamp(days=2)
    db.care_instruction_bindings.insert_one({**common, "_id": "hb_1", "id": "hb_1", "state": "scheduled"})
    db.care_instruction_selections.insert_one({**common, "_id": "hs_1",
                                               "intervals": [{"from": start, "until": until, "version_id": "hv_1"}]})
    db.care_instruction_versions.insert_one({**common, "_id": "hv_1", "id": "hv_1", "zone": "America/Denver",
                                             "local_time": "06:30", "effective_from": start, "effective_until": until,
                                             "created_at": start, "source": {"content": {
                                                 "meal": "morning", "hay_type": "Orchard", "hay_lbs": 3.5}}})
    db.task_templates.insert_one({**common, "_id": "ht_1", "id": "ht_1", "category": "feed", "title": "Hay care",
                                  "linked_horse_ids": [horse], "feed_horse_id": horse, "active": True,
                                  "materialized_until": until})


def test_the_kept_horses_feed_reads_an_instruction_whose_records_stayed_behind(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)                      # no instruction history, so nothing that follows the head moves
    _saved_instruction(db)
    run = _merge(client, _preview(client)["version"])
    assert run["state"] == "completed", run
    assert db.task_templates.find_one({"id": "ht_1"})["feed_horse_id"] == "h_main"   # the work moved
    for collection in ("care_instruction_bindings", "care_instruction_selections", "care_instruction_versions"):
        assert db[collection].find_one({})["horse_id"] == "h_dup", collection   # its records stayed
    feed = client.get("/api/horses/h_main/feed", headers=_headers())
    assert feed.status_code == 200, feed.text
    [meal] = [m for m in feed.json()["meals"] if m["feed_template_id"] == "meal-am"]
    assert (meal["care_assignment_held"], meal["care_instruction"]["state"], meal["ration"], meal["time"]) == (
        True, "current", "3.5 lb Orchard", "06:30")


def test_a_notice_that_can_be_sent_now_is_sent_before_a_merge_that_leaves_it_behind(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _saved_instruction(db)
    _versioned_notice_only(db)
    preview = _preview(client)
    assert preview["refused"] == []
    assert db.care_hay_owner_notices.find_one({"id": "hv_1"})["state"] == "written"   # nobody to tell, and so said
    assert _merge(client, preview["version"])["state"] == "completed"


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
    assert db.care_hay_owner_notices.find_one({"id": "hv_1"})["horse_id"] == "h_dup"


def _versioned_notice_only(db):
    db.care_hay_owner_notices.insert_one({"_id": "hv_1", "id": "hv_1", "barn_id": BARN, "horse_id": "h_dup",
                                          "actor_id": "cpu_mgr", "state": "owed", "tries": 1, "told": []})
