"""A horse's versioned hay instructions in a merge (FF-08-R001/R003; Care and Safety lead, 24 Dec 2026).

Their versions and the owner notices they owe follow the instruction head (core/horse_merge_registry.FOLLOWS_HEAD):
they move when the history moves, and stay with it when it stays. A notice still owed then sits on the kept horse,
where that horse's instructions read tries it again (core/care_hay_notices.settle_for_horse reads it by horse and
barn). Real application and test database, through the merge routes, as test_merge_care_plan_unit.py does.
"""
from __future__ import annotations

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
