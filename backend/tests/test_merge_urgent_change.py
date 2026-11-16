"""An urgent care change on a profile whose plan stays behind in a merge (the lead's ruling, 13 Nov 2026).

When the kept horse keeps its own care plan, the other profile's plan stays on the old profile with its history, so
people working on this horse's own tasks are never asked about the other's urgent change. The preview says so
(``other_urgent_change``: what changed, why, and the barn's local date), and the merge waits for the tick
(``urgent_change_read``), refusing 409 ``urgent_change_unread`` without it. The tick is recorded on the merge (who,
when, which change by id and version) and in an audit row, never with the typed text.

Behind HLC_FEATURES=merge_moves_records, like the rest of the moving merge. Real application, test DB; changes are made
through the care-profile and care-plan-change routes with reviews on."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

from core import barn_scope, care_instruction_reviews as cir
from core import delegation, hlc_features, permissions
from core.auth import create_token

BARN = "barn_urg"
USERS = (("urg_admin", "admin"), ("urg_owner", "barn_owner"), ("urg_mgr", "barn_manager"), ("urg_groom", "groom"))
REASON = "Colic watch: soak all feed"


def _headers(uid="urg_admin", role="admin"):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")
    monkeypatch.setenv(cir.ENV, "1")
    monkeypatch.setattr(cir, "_indexed", set())


def _seed(db, *, kept_plan=True, dup_plan=True):
    db.barns.insert_one({"id": BARN, "name": "Urgent Change", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                           "email_verified": True, "account_status": "active", "role_status": "active",
                           "minor_status": "adult"} for uid, role in USERS])
    db.horses.insert_many([{"id": "h_main", "barn_id": BARN, "name": "Comet", "status": "active"},
                           {"id": "h_dup", "barn_id": BARN, "name": "comet", "status": "active"}])
    if kept_plan:
        db.horse_care_profiles.insert_one({"id": "hcp_main", "horse_id": "h_main", "barn_id": BARN, "feeding": {"amount": "1 qt"}})
    if dup_plan:
        db.horse_care_profiles.insert_one({"id": "hcp_dup", "horse_id": "h_dup", "barn_id": BARN, "feeding": {"amount": "2 qt"}})


def _routine(client, horse, amount):
    r = client.patch(f"/api/horse-ledger/{horse}/care-profile", headers=_headers("urg_mgr", "barn_manager"),
                     json={"feeding": {"amount": amount}})
    assert r.status_code == 200 and r.json()["instruction_review"]["recorded"] is True, r.text


def _urgent(client, horse, reason=REASON):
    r = client.post(f"/api/horse-ledger/{horse}/care-plan-changes", headers=_headers("urg_mgr", "barn_manager"),
                    json={"reason": reason, "sections": {"feeding": {"soaking": True}}, "urgent": True})
    assert r.status_code == 200, r.text


def _stall_rest(client, horse):
    r = client.post(f"/api/horses/{horse}/stall-rest", headers=_headers("urg_mgr", "barn_manager"),
                    json={"reason": "Lame left fore", "turnout": "none"})
    assert r.status_code in (200, 201), r.text


def _preview(client):
    got = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers())
    assert got.status_code == 200, got.text
    return got.json()


def _merge(client, version, **extra):
    return client.post("/api/horses/h_main/merge", headers=_headers(),
                       json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": version, **extra})


def test_the_preview_names_the_other_profiles_urgent_change_when_its_plan_stays(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _urgent(client, "h_dup")
    change = db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True})
    # 03:00 UTC on the 14th is still the 13th in Denver: the barn's local date, never UTC's.
    db.care_instruction_changes.update_one({"_id": change["_id"]}, {"$set": {"created_at": "2026-11-14T03:00:00+00:00"}})
    preview = _preview(client)
    assert preview["own_care_plan_stays"] is True
    assert preview["other_urgent_change"] == {"change_id": change["id"], "change_version": change["version"],
                                              "what": "feeding", "reason": REASON, "changed_at": "2026-11-13",
                                              "followed_by_later_change": False, "urgent": True}


@pytest.mark.parametrize("case", ["plan_moves", "head_moves", "no_urgent_change", "superseded_by_routine_nobody_held",
                                  "from_before_the_other_profiles_arrival"])
def test_the_field_is_null_in_every_other_case(client, isolated_app_database, case):
    db = isolated_app_database
    if case == "plan_moves":                     # this horse has no plan, only a history: the other plan comes across
        _seed(db, kept_plan=False)
        _stall_rest(client, "h_main")
        _urgent(client, "h_dup")
    elif case == "head_moves":                   # this horse has neither: the plan and its history come across
        _seed(db, kept_plan=False)
        _urgent(client, "h_dup")
    elif case == "no_urgent_change":
        _seed(db)
        _routine(client, "h_dup", "3 qt")
    elif case == "superseded_by_routine_nobody_held":   # no worker on the other profile: nobody is held
        _seed(db)
        _urgent(client, "h_dup")
        _routine(client, "h_dup", "4 qt")
    else:                                        # urgent, but from before the other profile itself arrived
        _seed(db)
        _urgent(client, "h_dup")
        now = datetime.now(timezone.utc)
        db.care_instruction_changes.update_many({"horse_id": "h_dup"}, {"$set": {"created_at": (now - timedelta(days=2)).isoformat()}})
        db.horses.update_one({"id": "h_dup"}, {"$set": {"moved_at": (now - timedelta(days=1)).isoformat()}})
    preview = _preview(client)
    assert "other_urgent_change" in preview and preview["other_urgent_change"] is None
    assert _merge(client, preview["version"]).status_code == 200   # no tick needed


def _groom_on(db, horse="h_dup"):
    """A groom with an open task on the horse, so Care opens (and carries) a review need for them."""
    due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    db.tasks.insert_one({"id": f"t_{horse}", "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": "Feed",
                         "linked_horse_ids": [horse], "assignee_user_id": "urg_groom", "scheduled_at": due,
                         "window_start": due, "window_end": due, "status": "scheduled", "priority": "standard",
                         "created_at": due, "updated_at": due})


def _read_by_groom(db, horse, version):
    """The groom reviews it, through Care's own review (its routes are mounted only when reviews are on at boot)."""
    async def call():
        from motor.motor_asyncio import AsyncIOMotorClient
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await cir.review(motor[db.name], {"id": "urg_groom", "role": "groom", "barn_id": BARN}, BARN, horse, version)
        finally:
            motor.close()
    assert asyncio.run(call())["review"]["status"] == "reviewed"


def test_an_urgent_change_a_worker_has_not_read_still_asks_for_the_tick_after_a_routine_one(client, isolated_app_database):
    """The lead's ruling (13 Nov): Care still holds the groom for the urgent change a routine one superseded
    (care_instruction_reviews: urgent_carried), so the merge waits for the tick and the preview names the urgent
    change, saying a later change followed it."""
    db = isolated_app_database
    _seed(db)
    _groom_on(db)
    _urgent(client, "h_dup")
    urgent = db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True})
    _routine(client, "h_dup", "3 qt")
    assert db.care_instruction_reviews.find_one({"horse_id": "h_dup", "worker_id": "urg_groom", "status": "open"})["urgent"] is True
    preview = _preview(client)
    shown = preview["other_urgent_change"]
    assert (shown["change_id"], shown["change_version"], shown["reason"], shown["what"]) == (urgent["id"], urgent["version"], REASON, "feeding")
    assert shown["followed_by_later_change"] is True
    refused = _merge(client, preview["version"])
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "urgent_change_unread", refused.text


def _groom_off(db, horse="h_dup"):
    db.tasks.update_one({"id": f"t_{horse}"}, {"$set": {"status": "cancelled"}})


def _groom_back(db, horse="h_dup"):
    db.tasks.update_one({"id": f"t_{horse}"}, {"$set": {"status": "scheduled"}})


def _care(db, call):
    """One of Care's own calls on the other profile, as Care's reads make it (a settle, a review)."""
    async def run():
        from motor.motor_asyncio import AsyncIOMotorClient
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            mdb = motor[db.name]
            return await call(mdb, await mdb.horses.find_one({"id": "h_dup"}, cir._HORSE_FIELDS))
        finally:
            motor.close()
    return asyncio.run(run())


def _asks_naming(client, change):
    preview = _preview(client)
    shown = preview["other_urgent_change"]
    assert shown and (shown["change_id"], shown["followed_by_later_change"]) == (change["id"], True), preview
    refused = _merge(client, preview["version"])
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "urgent_change_unread", refused.text


def _asks_nothing(client):
    preview = _preview(client)
    assert preview["other_urgent_change"] is None, preview
    assert _merge(client, preview["version"]).status_code == 200


def test_a_worker_off_the_work_when_a_routine_change_landed_is_still_owed_the_urgent_one(client, isolated_app_database):
    """The lead's wider rule (13 Nov): the groom's urgent need was superseded unread while they were off the tasks,
    so there is no open need on the current version; Care would hold them as soon as they are back, so the tick is
    asked and names the urgent change."""
    db = isolated_app_database
    _seed(db)
    _groom_on(db)
    _urgent(client, "h_dup")
    urgent = db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True})
    _groom_off(db)
    _routine(client, "h_dup", "3 qt")
    assert not db.care_instruction_reviews.find_one({"horse_id": "h_dup", "status": "open"})
    _asks_naming(client, urgent)


def test_off_for_the_middle_change_and_back_for_the_next_is_still_asked(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _groom_on(db)
    _urgent(client, "h_dup")
    urgent = db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True})
    _groom_off(db)
    _routine(client, "h_dup", "3 qt")
    _groom_back(db)
    _routine(client, "h_dup", "4 qt")
    _asks_naming(client, urgent)


def test_a_worker_who_reviewed_a_later_version_is_owed_nothing(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _groom_on(db)
    _urgent(client, "h_dup")
    _groom_off(db)
    _routine(client, "h_dup", "3 qt")
    _groom_back(db)
    _routine(client, "h_dup", "4 qt")
    latest = db.care_instruction_changes.find_one({"horse_id": "h_dup"}, sort=[("version", -1)])["version"]
    _read_by_groom(db, "h_dup", latest)
    _asks_nothing(client)


def test_a_need_closed_as_unassigned_before_the_routine_change_is_still_owed(client, isolated_app_database):
    """The lead, 15 Nov 2026 (reversing the earlier rule): an urgent change follows the worker for the whole stay, so a
    need closed as unassigned while they were off the work still asks for the tick."""
    db = isolated_app_database
    _seed(db)
    _groom_on(db)
    _urgent(client, "h_dup")
    urgent = db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True})
    _groom_off(db)
    _care(db, lambda mdb, horse: cir.settle(mdb, horse))           # a read closes the groom's need as unassigned
    assert db.care_instruction_reviews.find_one({"horse_id": "h_dup", "worker_id": "urg_groom"})["status"] == "unassigned"
    _routine(client, "h_dup", "3 qt")
    _asks_naming(client, urgent)


def test_an_urgent_need_from_an_earlier_stay_is_owed_nothing(client, isolated_app_database):
    """The horse moved away and came back: the groom's superseded urgent need belongs to the earlier stay."""
    db = isolated_app_database
    _seed(db)
    _groom_on(db)
    _urgent(client, "h_dup")
    _groom_off(db)
    _routine(client, "h_dup", "3 qt")
    db.horses.update_one({"id": "h_dup"}, {"$set": {"moved_at": datetime.now(timezone.utc).isoformat()}})
    _routine(client, "h_dup", "4 qt")                              # this stay's own change
    _asks_nothing(client)


def _routine_without_its_supersede(db):
    """A routine change recorded with no supersede after it (record_change's supersede is not transactional, and
    after_write never raises): the groom's urgent need on the earlier version is left OPEN."""
    was = db.care_instruction_changes.find_one({"horse_id": "h_dup"}, {"_id": 0}, sort=[("version", -1)])
    db.care_instruction_changes.insert_one({**was, "id": "cic_unsuperseded", "version": was["version"] + 1, "urgent": False,
                                            "reason": "More hay", "created_at": datetime.now(timezone.utc).isoformat()})
    return was["version"] + 1


def test_an_urgent_need_left_open_on_an_earlier_version_asks_for_the_tick(client, isolated_app_database):
    """The lead, 14 Nov 2026: Care would hold the groom at the next settle, which supersedes and carries it."""
    db = isolated_app_database
    _seed(db)
    _groom_on(db)
    _urgent(client, "h_dup")
    urgent = db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True})
    _routine_without_its_supersede(db)
    assert db.care_instruction_reviews.find_one({"horse_id": "h_dup", "worker_id": "urg_groom", "version": urgent["version"]})["status"] == "open"
    _asks_naming(client, urgent)


def test_an_urgent_need_left_open_but_reviewed_at_a_later_version_asks_for_nothing(client, isolated_app_database):
    """Its counterpart (Care): the groom already reviewed the later version, so the next settle carries nothing."""
    db = isolated_app_database
    _seed(db)
    _groom_on(db)
    _urgent(client, "h_dup")
    later = _routine_without_its_supersede(db)
    db.care_instruction_reviews.insert_one({"id": "cir_reviewed_later", "horse_id": "h_dup", "barn_id": BARN,
                                            "worker_id": "urg_groom", "version": later, "status": "reviewed",
                                            "urgent": False, "opened_at": datetime.now(timezone.utc).isoformat(),
                                            "reviewed_at": datetime.now(timezone.utc).isoformat()})
    _asks_nothing(client)


def test_once_every_worker_has_read_the_urgent_change_a_routine_one_after_it_asks_for_nothing(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _groom_on(db)
    _urgent(client, "h_dup")
    _read_by_groom(db, "h_dup", db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True})["version"])
    _routine(client, "h_dup", "3 qt")
    preview = _preview(client)
    assert preview["other_urgent_change"] is None
    assert _merge(client, preview["version"]).status_code == 200


def test_a_routine_change_landing_before_the_commit_keeps_the_tick_for_the_urgent_change_it_carries(client, isolated_app_database, monkeypatch):
    """The tick was given for the urgent change; a routine change committed between the check and the transaction
    leaves the groom held for it (carried), so the transaction still finds that urgent change and the tick stands."""
    from core import horse_merge_run
    db = isolated_app_database
    _seed(db)
    _groom_on(db)
    _urgent(client, "h_dup")
    urgent = db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True})
    preview = _preview(client)
    real = horse_merge_run.ensure_indexes

    async def routine_meanwhile(db_):
        other = await db_.horses.find_one({"id": "h_dup"}, cir._HORSE_FIELDS)
        await cir.record_change(db_, horse=other, actor={"id": "urg_mgr"}, source="care_profile_edit", source_id="late",
                                paths=["feeding.amount"], reason="More hay")
        return await real(db_)
    monkeypatch.setattr(horse_merge_run, "ensure_indexes", routine_meanwhile)
    made = _merge(client, preview["version"], urgent_change_read=True)
    assert made.status_code == 200, made.text
    read = db.horse_merges.find_one({"source_horse_id": "h_dup"})["urgent_change_read"]
    assert (read["change_id"], read["change_version"]) == (urgent["id"], urgent["version"])


def _editor_merge(client, request_id, version, **extra):
    from core.recovery_care_editors import SOURCE_VERSION
    source = client.get("/api/editor-sources/care_editor_reconcile", headers=_headers(), params={"subject_id": "h_main"}).json()
    return client.post("/api/editor-commands/care_editor_reconcile/merge", headers=_headers(), json={
        "request_id": request_id, "context": {"subject_id": "h_main", "record_id": None, "source_version": SOURCE_VERSION},
        "base_version": source["source_version"],
        "data": {"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": version, **extra}})


def test_through_the_screens_editor_no_tick_is_refused_before_a_receipt_is_held_and_the_tick_merges(client, isolated_app_database):
    """As the form sends it (/editor-commands/care_editor_reconcile/merge): the refusal comes in the early check, so
    the form is left free (editor_command_rejected, no receipt), and with the tick the merge commits and the receipt
    completes."""
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    db = isolated_app_database
    _seed(db)
    _urgent(client, "h_dup")
    version = _preview(client)["version"]
    refused = _editor_merge(client, "urg-no-tick", version)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "editor_command_rejected", refused.text
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0
    assert db.horse_merges.count_documents({}) == 0
    done = _editor_merge(client, "urg-tick", version, urgent_change_read=True)
    assert done.status_code == 200, done.text
    assert [r["state"] for r in db[COMMAND_RECEIPTS].find({})] == ["completed"]
    assert db.horse_merges.find_one({"source_horse_id": "h_dup"})["urgent_change_read"]["by_user_id"] == "urg_admin"


@pytest.mark.parametrize("not_a_tick", ["yes", "on", 1, "true"])
def test_only_a_real_true_is_a_tick(client, isolated_app_database, not_a_tick):
    db = isolated_app_database
    _seed(db)
    _urgent(client, "h_dup")
    refused = _merge(client, _preview(client)["version"], urgent_change_read=not_a_tick)
    assert refused.status_code == 422, refused.text
    assert db.horse_merges.count_documents({}) == 0


def test_a_manager_fenced_out_of_the_other_profile_gets_no_preview(client, isolated_app_database):
    """The read rule's fence: the other profile is read through horse_read_filter, so a custodian its owner removed
    from it gets 404, never its urgent change (condition 1's test pins roles and delegation; this pins the fence)."""
    from core.horse_scope import REMOVED_FIELD
    db = isolated_app_database
    _seed(db)
    _urgent(client, "h_dup")
    db.horses.update_one({"id": "h_dup"}, {"$set": {REMOVED_FIELD: ["urg_mgr"]}})
    got = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers("urg_mgr", "barn_manager"))
    assert got.status_code == 404 and REASON not in got.text, got.text


def test_without_the_tick_the_merge_is_refused_and_nothing_happens(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _urgent(client, "h_dup")
    version = _preview(client)["version"]
    for extra in ({}, {"urgent_change_read": False}):
        refused = _merge(client, version, **extra)
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "urgent_change_unread", refused.text
    assert db.horses.find_one({"id": "h_dup"}).get("lifecycle_state") != "merged"
    assert db.horse_merges.count_documents({}) == 0


def test_with_the_tick_the_merge_goes_ahead_and_records_who_read_which_change(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _urgent(client, "h_dup")
    change = db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True})
    made = _merge(client, _preview(client)["version"], urgent_change_read=True)
    assert made.status_code == 200, made.text
    merge = db.horse_merges.find_one({"source_horse_id": "h_dup"}, {"_id": 0})
    read = merge["urgent_change_read"]
    assert (read["by_user_id"], read["change_id"], read["change_version"]) == ("urg_admin", change["id"], change["version"])
    assert read["at"] == merge["created_at"]
    event = db.horse_lifecycle_events.find_one({"event_type": "horse.merge_applied"}, {"_id": 0})
    assert event["payload"]["urgent_change_read"] == read
    audit = db.audit_log.find_one({"action": "horse.merge.urgent_change_read"}, {"_id": 0})
    assert audit["resource_id"] == "h_main"
    assert audit["metadata"] == {"merge_id": merge["id"], "source_horse_id": "h_dup", "change_id": change["id"],
                                 "change_version": change["version"]}
    for row in (merge, event, audit):            # ids only: the typed text never goes into the record
        assert REASON not in str(row) and "soaking" not in str(row)


def test_a_change_made_after_the_preview_refuses_the_stale_merge(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _urgent(client, "h_dup")
    noon = "2026-11-13T18:00:00+00:00"   # one instant, so a midnight can't split the dates
    db.care_instruction_changes.update_many({"horse_id": "h_dup"}, {"$set": {"created_at": noon}})
    first = _preview(client)
    # A new change in the same words (the same paths, reason and instant): only its id and version differ.
    was = db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True}, {"_id": 0})
    db.care_instruction_changes.insert_one({**was, "id": "cic_again", "version": was["version"] + 1})
    second = _preview(client)["other_urgent_change"]
    assert {k: second[k] for k in ("what", "reason", "changed_at")} == {k: first["other_urgent_change"][k] for k in ("what", "reason", "changed_at")}
    assert second["change_version"] == first["other_urgent_change"]["change_version"] + 1
    stale = _merge(client, first["version"], urgent_change_read=True)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "horse_merge_preview_stale", stale.text
    assert db.horse_merges.count_documents({}) == 0


def test_an_urgent_change_made_after_the_check_and_before_the_merge_commits_refuses_it(client, isolated_app_database, monkeypatch):
    """The preview check runs before the merge's transaction; an urgent change committed in between (here, while the
    merge's indexes are made) is read again inside the transaction, and the merge is refused as stale, never merged
    without its tick (independent review of 616a4982)."""
    from core import horse_merge_run
    db = isolated_app_database
    _seed(db)
    _routine(client, "h_dup", "3 qt")
    preview = _preview(client)
    assert preview["other_urgent_change"] is None
    real = horse_merge_run.ensure_indexes

    async def urgent_meanwhile(db_):
        was = await db_.care_instruction_changes.find_one({"horse_id": "h_dup"}, {"_id": 0}, sort=[("version", -1)])
        await db_.care_instruction_changes.insert_one({**was, "id": "cic_meanwhile", "version": was["version"] + 1,
                                                       "urgent": True, "reason": REASON})
        return await real(db_)
    monkeypatch.setattr(horse_merge_run, "ensure_indexes", urgent_meanwhile)
    raced = _merge(client, preview["version"])
    assert raced.status_code == 409 and raced.json()["detail"]["code"] == "horse_merge_preview_stale", raced.text
    assert db.horses.find_one({"id": "h_dup"}).get("lifecycle_state") != "merged"
    assert db.horse_merges.count_documents({}) == 0


def test_a_horse_moved_to_another_barn_between_the_reads_shows_none_of_that_barns_text(client, isolated_app_database, monkeypatch):
    """The reload is tied to the barn the caller was allowed to read the other profile in (CodeRabbit on 5111f2dc):
    a horse moved away after the route's own read gives no urgent change, never the other barn's typed reason."""
    from core import horse_merge_preview
    db = isolated_app_database
    _seed(db)
    db.care_instruction_changes.insert_one({"id": "cic_far", "horse_id": "h_dup", "barn_id": "barn_far", "version": 1,
                                            "source": "care_plan_change", "paths": ["feeding.amount"], "urgent": True,
                                            "reason": "Far barn's own words", "created_at": "2026-11-13T18:00:00+00:00"})
    real = horse_merge_preview.care_plan_decision

    async def moved_away(db_, barn_id, source_id, target_id):      # after the route's read, before the reload
        decision = await real(db_, barn_id, source_id, target_id)
        await db_.horses.update_one({"id": "h_dup"}, {"$set": {"barn_id": "barn_far"}})
        return decision
    monkeypatch.setattr(horse_merge_preview, "care_plan_decision", moved_away)
    got = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers())
    assert got.status_code == 200, got.text
    assert got.json()["other_urgent_change"] is None and "Far barn" not in got.text


def test_a_plan_the_kept_horse_gains_before_the_merge_commits_brings_the_urgent_change_back(client, isolated_app_database, monkeypatch):
    """The transaction works out whether the other plan stays from its own reads (CodeRabbit on 5111f2dc): the preview
    said the plan moves, so no tick; the kept horse gains a plan before the transaction, so the plan now stays and the
    other profile's urgent change is not covered by any tick. The merge is refused as stale."""
    from core import horse_merge_run
    db = isolated_app_database
    _seed(db, kept_plan=False)
    _urgent(client, "h_dup")
    preview = _preview(client)
    assert preview["own_care_plan_stays"] is False and preview["other_urgent_change"] is None
    real = horse_merge_run.ensure_indexes

    async def gains_a_plan(db_):                                   # after the preview check, before the transaction
        await db_.horse_care_profiles.insert_one({"id": "hcp_late", "horse_id": "h_main", "barn_id": BARN,
                                                  "feeding": {"amount": "5 qt"}})
        return await real(db_)
    monkeypatch.setattr(horse_merge_run, "ensure_indexes", gains_a_plan)
    raced = _merge(client, preview["version"])
    assert raced.status_code == 409 and raced.json()["detail"]["code"] == "horse_merge_preview_stale", raced.text
    assert db.horse_merges.count_documents({}) == 0


def test_a_change_whose_time_cannot_be_read_shows_no_date_and_never_fails_the_preview(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _urgent(client, "h_dup")
    db.care_instruction_changes.update_many({"horse_id": "h_dup"}, {"$unset": {"created_at": ""}})
    urgent = _preview(client)["other_urgent_change"]
    assert urgent["changed_at"] is None and urgent["reason"] == REASON


def test_with_the_switch_off_nothing_changes_and_no_field_is_sent(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _urgent(client, "h_dup")
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    assert client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers()).status_code == 404
    made = client.post("/api/horses/h_main/merge", headers=_headers(), json={"source_horse_id": "h_dup", "reason": "Entered twice"})
    assert made.status_code == 200, made.text
    assert "other_urgent_change" not in made.text and "urgent_change_read" not in made.text
    assert "urgent_change_read" not in db.horse_merges.find_one({"source_horse_id": "h_dup"})
    assert db.audit_log.count_documents({"action": "horse.merge.urgent_change_read"}) == 0


def test_everyone_who_may_merge_may_read_the_change_so_there_is_no_second_branch(client, isolated_app_database):
    """Condition 1 of the ruling: the typed text is shown only to a reader today's read rule lets read the change
    (care_instruction_reviews.horse_status: require_barn_lead, then the horse in the barn past the fence). The merge
    needs barn:manage. Every role holding it is a barn lead (barn:manage matches the role exactly; the read rule
    trims and lowercases it), and barn:manage cannot be delegated, so everyone who may merge passes the read rule."""
    assert set(permissions.CAPABILITIES["barn:manage"]) <= barn_scope.BARN_LEAD_ROLES
    assert all(barn_scope.is_barn_lead({"role": role}) for role in permissions.CAPABILITIES["barn:manage"])
    assert "barn:manage" not in delegation.DELEGABLE_CAPABILITIES
    db = isolated_app_database
    _seed(db)
    _urgent(client, "h_dup")

    async def read_as(role):
        from motor.motor_asyncio import AsyncIOMotorClient
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            user = {"id": f"urg_{role}", "role": role, "barn_id": BARN}
            return await cir.horse_status(motor[db.name], user, BARN, "h_dup")
        finally:
            motor.close()

    for role in sorted(permissions.CAPABILITIES["barn:manage"]):   # each of them can open the change on the old profile
        status = asyncio.run(read_as(role))
        assert status["current"]["reason"] == REASON and status["current"]["urgent"] is True
    # A delegation row naming barn:manage never reaches a session: a groom given it still cannot open the preview.
    now = datetime.now(timezone.utc)
    db.delegations.insert_one({"id": "dg_urg", "barn_id": BARN, "from_user_id": "urg_mgr", "to_user_id": "urg_groom",
                               "status": "active", "capabilities": ["barn:manage"],
                               "starts_at": (now - timedelta(days=1)).isoformat(), "ends_at": (now + timedelta(days=1)).isoformat()})
    groom = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers("urg_groom", "groom"))
    assert groom.status_code == 403, groom.text


# ---------------- only current staff of the barn are owed it (the lead, 15 Nov 2026) ----------------

def _owed(client, db):
    """The groom's urgent need superseded unread while they were off the work: owed, so the tick is asked."""
    _seed(db)
    _groom_on(db)
    _urgent(client, "h_dup")
    urgent = db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True})
    _groom_off(db)
    _routine(client, "h_dup", "3 qt")
    return urgent


def _no_longer_staff(db, how):
    if how == "left_the_barn":
        db.users.update_one({"id": "urg_groom"}, {"$set": {"barn_id": "barn_elsewhere"}})
    elif how == "suspended":
        db.users.update_one({"id": "urg_groom"}, {"$set": {"account_status": "suspended"}})
    elif how == "ended":
        db.users.update_one({"id": "urg_groom"}, {"$set": {"account_status": "deleted"}})
    else:   # the owner removed them as a custodian of the horse
        db.horses.update_one({"id": "h_dup"}, {"$set": {"removed_custodian_user_ids": ["urg_groom"]}})


@pytest.mark.parametrize("how", ["left_the_barn", "suspended", "ended", "removed_as_custodian"])
def test_a_worker_who_is_no_longer_staff_here_is_owed_nothing(client, isolated_app_database, how):
    db = isolated_app_database
    _owed(client, db)
    _no_longer_staff(db, how)
    _asks_nothing(client)


def test_a_worker_who_rejoins_the_barn_is_owed_it_again(client, isolated_app_database):
    db = isolated_app_database
    urgent = _owed(client, db)
    _no_longer_staff(db, "left_the_barn")
    assert _preview(client)["other_urgent_change"] is None
    db.users.update_one({"id": "urg_groom"}, {"$set": {"barn_id": BARN}})   # back: the rows were never touched
    _asks_naming(client, urgent)


def test_one_worker_gone_and_another_who_has_not_read_it_is_still_asked(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "urg_groom2", "email": "urg_groom2@example.test", "full_name": "urg_groom2", "role": "groom",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    _groom_on(db)
    due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    db.tasks.insert_one({"id": "t_dup_2", "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": "Hay",
                         "linked_horse_ids": ["h_dup"], "assignee_user_id": "urg_groom2", "scheduled_at": due,
                         "window_start": due, "window_end": due, "status": "scheduled", "priority": "standard",
                         "created_at": due, "updated_at": due})
    _urgent(client, "h_dup")
    urgent = db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True})
    db.tasks.update_many({"id": {"$in": ["t_h_dup", "t_dup_2"]}}, {"$set": {"status": "cancelled"}})
    _routine(client, "h_dup", "3 qt")
    _no_longer_staff(db, "left_the_barn")      # urg_groom left; urg_groom2 is staff and has not read it
    _asks_naming(client, urgent)


def test_a_staff_change_between_preview_and_merge_refuses_the_merge_as_stale(client, isolated_app_database):
    """The preview asked for the tick; the only worker owed it then left. The merge reads who is staff at its own
    snapshot, so the preview it was agreed on no longer matches: stale, never merged on the old picture."""
    db = isolated_app_database
    _owed(client, db)
    preview = _preview(client)
    assert preview["other_urgent_change"] is not None
    _no_longer_staff(db, "left_the_barn")
    stale = _merge(client, preview["version"], urgent_change_read=True)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "horse_merge_preview_stale", stale.text


def test_a_failed_staff_read_raises_and_never_releases_the_hold(client, isolated_app_database, monkeypatch):
    """It fails closed: a staff read that raises is never read as "nobody is staff"."""
    from core import facility_maintenance
    db = isolated_app_database
    _owed(client, db)

    async def broken(*_a, **_k):
        raise RuntimeError("staff read failed")
    monkeypatch.setattr(facility_maintenance, "barn_principals", broken)
    with pytest.raises(RuntimeError, match="staff read failed"):
        _care(db, lambda mdb, horse: cir.urgent_change_held(mdb, horse))


def test_the_merge_reads_who_is_staff_at_its_own_transactions_snapshot(client, isolated_app_database, monkeypatch):
    """The groom leaves after the merge's transaction has taken its snapshot (its first read) and before the
    transaction reads who is owed the urgent change. Read with the transaction's session, the staff read sees the
    snapshot, so it agrees with the preview and the ticked merge goes through; read outside it, it would see the
    departure, disagree with what was agreed, and refuse the merge as stale."""
    from core import horse_merge_preview
    db = isolated_app_database
    _owed(client, db)
    preview = _preview(client)
    assert preview["other_urgent_change"] is not None
    real = horse_merge_preview.own_plan_stays_now

    async def leaves_meanwhile(*args, session=None, **kwargs):
        if session is not None:   # inside the merge's transaction, after its first read
            db.users.update_one({"id": "urg_groom"}, {"$set": {"barn_id": "barn_elsewhere"}})
        return await real(*args, session=session, **kwargs)
    monkeypatch.setattr(horse_merge_preview, "own_plan_stays_now", leaves_meanwhile)
    made = _merge(client, preview["version"], urgent_change_read=True)
    assert made.status_code == 200, made.text


def test_the_merge_reads_membership_staff_at_its_own_transactions_snapshot(client, isolated_app_database, monkeypatch):
    """A groom who is staff here by a membership (their home barn is elsewhere) and owed the urgent change; their
    membership ends after the merge's transaction took its snapshot and before it reads who is staff. Read with the
    session, the membership read (barn_members.first_rows) sees the snapshot and the ticked merge goes through."""
    from core import horse_merge_preview
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "urg_member", "email": "urg_member@example.test", "full_name": "urg_member", "role": "groom",
                         "barn_id": "barn_home_elsewhere", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    db.account_memberships.insert_one({"id": "m_urg_member", "user_id": "urg_member", "barn_id": BARN, "account_id": BARN,
                                       "account_type": "facility", "membership_status": "active", "role": "groom",
                                       "role_status": "active", "source": "invite"})
    due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    db.tasks.insert_one({"id": "t_member", "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": "Hay",
                         "linked_horse_ids": ["h_dup"], "assignee_user_id": "urg_member", "scheduled_at": due,
                         "window_start": due, "window_end": due, "status": "scheduled", "priority": "standard",
                         "created_at": due, "updated_at": due})
    _urgent(client, "h_dup")
    assert db.care_instruction_reviews.find_one({"horse_id": "h_dup", "worker_id": "urg_member"})["urgent"] is True
    db.tasks.update_one({"id": "t_member"}, {"$set": {"status": "cancelled"}})
    _routine(client, "h_dup", "3 qt")
    preview = _preview(client)
    assert preview["other_urgent_change"] is not None
    real = horse_merge_preview.own_plan_stays_now

    async def membership_ends_meanwhile(*args, session=None, **kwargs):
        if session is not None:
            db.account_memberships.update_one({"id": "m_urg_member"}, {"$set": {"membership_status": "ended"}})
        return await real(*args, session=session, **kwargs)
    monkeypatch.setattr(horse_merge_preview, "own_plan_stays_now", membership_ends_meanwhile)
    made = _merge(client, preview["version"], urgent_change_read=True)
    assert made.status_code == 200, made.text


# ---- #1469's follow-up (the lead, 14 Nov 2026): two workers, reads only, and the fallback's own words -------------

def _read_by(db, uid, horse, version):
    """A worker reviews the change through Care's own review, as _read_by_groom does for urg_groom."""
    async def call():
        from motor.motor_asyncio import AsyncIOMotorClient
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await cir.review(motor[db.name], {"id": uid, "role": "groom", "barn_id": BARN}, BARN, horse, version)
        finally:
            motor.close()
    assert asyncio.run(call())["review"]["status"] == "reviewed"


def _second_groom(db):
    due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    db.users.insert_one({"id": "urg_groom2", "email": "urg_groom2@example.test", "full_name": "urg_groom2", "role": "groom",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    db.tasks.insert_one({"id": "t_dup_2", "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": "Hay",
                         "linked_horse_ids": ["h_dup"], "assignee_user_id": "urg_groom2", "scheduled_at": due,
                         "window_start": due, "window_end": due, "status": "scheduled", "priority": "standard",
                         "created_at": due, "updated_at": due})


def test_two_workers_who_have_not_read_it_keep_the_merge_asking_until_both_have(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _groom_on(db)
    _second_groom(db)
    _urgent(client, "h_dup")
    urgent = db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True})
    _routine(client, "h_dup", "3 qt")
    current = db.care_instruction_changes.find_one({"horse_id": "h_dup"}, sort=[("version", -1)])
    _asks_naming(client, urgent)
    assert _preview(client)["other_urgent_change"]["urgent"] is True          # the change named is the urgent one
    _read_by(db, "urg_groom", "h_dup", current["version"])
    _asks_naming(client, urgent)                                               # the second groom still hasn't read it
    _read_by(db, "urg_groom2", "h_dup", current["version"])
    _asks_nothing(client)


WRITES = ("insert_one", "insert_many", "update_one", "update_many", "replace_one", "delete_one", "delete_many",
          "find_one_and_update", "find_one_and_replace", "find_one_and_delete", "bulk_write")


class _Recording:
    """A database that records every data write made through it, and makes the real call."""
    def __init__(self, inner, writes, name=None):
        self._inner, self._writes, self._name = inner, writes, name

    def __getitem__(self, name):
        return _Recording(self._inner[name], self._writes, name)

    def __getattr__(self, attr):
        target = getattr(self._inner, attr)
        if self._name is None:
            from motor.motor_asyncio import AsyncIOMotorCollection
            return _Recording(target, self._writes, attr) if isinstance(target, AsyncIOMotorCollection) else target
        if attr in WRITES:
            def record(*args, **kwargs):
                self._writes.append((self._name, attr))
                return target(*args, **kwargs)
            return record
        return target


def test_working_out_who_is_held_for_an_urgent_change_writes_nothing(client, isolated_app_database):
    """urgent_change_held reads only (it never settles a need): the preview, the merge's own re-check and Care's carry
    all call it, so a write there would change what the next call sees."""
    db = isolated_app_database
    urgent = _owed(client, db)
    writes = []
    held = _care(db, lambda mdb, horse: cir.urgent_change_held(_Recording(mdb, writes), horse))
    assert held and held["id"] == urgent["id"] and held["carried"] is True
    assert writes == []


def test_held_with_no_urgent_change_to_name_the_preview_says_the_change_shown_is_not_the_urgent_one(
        client, isolated_app_database):
    """urgent_change_held's fallback (A): a worker is held for an urgent need, but no urgent change is found in the
    stay, so the current routine change comes back, carried. The preview says it isn't urgent, so the screen can say
    what is true, and the merge still waits for the tick."""
    db = isolated_app_database
    _seed(db)
    _groom_on(db)
    _routine(client, "h_dup", "3 qt")
    current = db.care_instruction_changes.find_one({"horse_id": "h_dup"}, sort=[("version", -1)])
    db.care_instruction_reviews.update_one({"horse_id": "h_dup", "worker_id": "urg_groom", "version": current["version"]},
                                           {"$set": {"urgent": True}})    # held, with no urgent change to name
    preview = _preview(client)
    shown = preview["other_urgent_change"]
    assert (shown["change_id"], shown["urgent"], shown["followed_by_later_change"]) == (current["id"], False, True)
    refused = _merge(client, preview["version"])
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "urgent_change_unread", refused.text
