"""A retained program-work publication receipt from before atomic replacement."""
from tests.test_training_program_update_family import family, next_session, owners, share
from tests.test_training_program_updates import EMAIL_ON, _dates_now, act, done, h, ok, preview, publish, sends


def interrupted_replacement(client, done, db, *, readdress=False):
    if readdress:
        owners(db, "owner_pu", "trainer_2")
    first = ok(publish(client, done, ok(preview(client, done))["preview_version"]))
    corrected = ok(act(client, done, "correction", "stored-fix", field="segments",
                       value=[{"category": "lunge", "measured_minutes": 20}], reason="Correct the activity"))
    accepted = ok(act(client, corrected, "brief-update", "stored-accept", decision="accept"))
    if readdress:
        owners(db, "owner_b", "trainer_2")
    version = ok(preview(client, accepted))["preview_version"]
    replacement = ok(publish(client, accepted, version, rid="stored-replacement"))

    # Recreate the two writes missing from a pre-transaction interruption. Use the actual
    # publication and decision documents so the request ID, version and backward link are real.
    db.training_owner_updates.update_one({"id": first["id"]}, {"$set": {"superseded_by": None},
                                                               "$unset": {"superseded_at": ""}})
    db.training_program_work.update_one({"id": done["id"]}, {"$set": {"completion.brief_update": accepted["completion"]["brief_update"]}})

    return first, accepted, version, replacement


def test_exact_retry_repairs_the_predecessor_of_an_already_stored_replacement(client, done, isolated_app_database):
    db = isolated_app_database
    first, accepted, version, replacement = interrupted_replacement(client, done, db)
    assert ok(publish(client, accepted, version, rid="stored-replacement")) == replacement
    path = f"/api/horses/{done['horse_id']}/training-updates"
    family = ok(client.get(path, headers=h("owner_pu"), params={"view": "family"}))["items"]
    assert [row["id"] for row in family] == [replacement["id"]]
    assert db.training_owner_updates.find_one({"id": first["id"]})["superseded_by"] == replacement["id"]
    assert db.training_program_work.find_one({"id": done["id"]})["completion"]["brief_update"]["published_update_id"] == replacement["id"]
    # Replaying the older decision cannot move the working marker or bring back the first text.
    assert ok(publish(client, done, first["preview_version"])) == first
    assert db.training_program_work.find_one({"id": done["id"]})["completion"]["brief_update"]["published_update_id"] == replacement["id"]


def test_family_read_before_exact_replay_hides_only_the_replaced_revision(client, done, isolated_app_database):
    db = isolated_app_database
    independent = share(client, next_session(client, done, 2), "other-session")
    first, _, _, replacement = interrupted_replacement(client, done, db, readdress=True)
    owners(db, "owner_pu", "owner_b", "trainer_2")  # The co-owning trainer was addressed on both revisions.
    target = {"id": replacement["id"]}
    original_ids = {independent["id"], first["id"]}

    def former_audience_ids():
        return {r["id"] for r in ok(family(client, h("owner_pu")))["items"]}

    # A backward reference alone cannot retire another work or skip a revision.
    db.training_owner_updates.update_one(target, {"$set": {"replaces_update_id": independent["id"]}})
    assert former_audience_ids() == original_ids
    db.training_owner_updates.update_one(target, {"$set": {"replaces_update_id": first["id"], "revision": 3}})
    assert former_audience_ids() == original_ids
    db.training_owner_updates.update_one(target, {"$set": {"revision": 2}})

    def stored():
        return (list(db.training_owner_updates.find({"horse_id": done["horse_id"]}).sort("id")),
                db.training_program_work.find_one({"id": done["id"]}))

    before = stored()
    assert former_audience_ids() == {independent["id"]}
    assert [r["id"] for r in ok(family(client, h("owner_b")))["items"]] == [replacement["id"]]
    assert [r["id"] for r in ok(family(client, h("trainer_2")))["items"]] == [replacement["id"]]
    history = ok(client.get(f"/api/horses/{done['horse_id']}/training-updates", headers=h("manager_pu")))["items"]
    assert {r["id"]: r["text"] for r in history} == {r["id"]: r["text"] for r in (independent, first, replacement)}
    assert stored() == before


def test_family_read_keeps_one_visible_revision_during_a_same_owner_replacement(
        client, done, isolated_app_database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo.monitoring import CommandListener

    from core import training_program_updates as updates
    from core.db import mongo_url
    from core.mongo import mongo_client_kwargs

    independent = share(client, next_session(client, done, 2), "other-work")
    first = share(client, done, "first-publication")
    corrected = ok(act(client, done, "correction", "correct-work", field="segments",
                       value=[{"category": "lunge", "measured_minutes": 20}], reason="Correct the activity"))
    accepted = ok(act(client, corrected, "brief-update", "accept-correction",
                      decision="accept", text="Worked on the lunge."))
    shown = ok(preview(client, accepted))
    assert shown["replaces_update_id"] == first["id"]

    def read_family():
        return ok(family(client, h("owner_pu")))["items"]

    before = read_family()
    assert {row["id"] for row in before} == {independent["id"], first["id"]}
    publications = isolated_app_database.training_owner_updates
    read_batch, resume, timed_out = Event(), Event(), Event()

    class FamilyBatch(CommandListener):
        def started(self, event):
            pass

        def failed(self, event):
            pass

        def succeeded(self, event):
            # Motor runs this callback on its database worker, outside the app loop.
            cursor = event.reply.get("cursor", {})
            if (not read_batch.is_set() and cursor.get("ns") == publications.full_name
                    and any(row.get("id") == first["id"] for row in cursor.get("firstBatch", []))):
                read_batch.set()
                if not resume.wait(20):
                    timed_out.set()

    # Observe the real route's read on the same DB. The writer keeps its ordinary
    # connection. This watches a server reply for either a find or an aggregation.
    observer = AsyncIOMotorClient(mongo_url, event_listeners=[FamilyBatch()], **mongo_client_kwargs(mongo_url))
    family_projection = updates.owner_updates

    async def observed_projection(db, *args, **kwargs):
        return await family_projection(observer[db.name], *args, **kwargs)

    try:
        with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
            patch.setattr(updates, "owner_updates", observed_projection)
            pending = pool.submit(read_family)
            try:
                assert read_batch.wait(10), "Family GET did not reach its first publication batch"
                replacement = ok(publish(client, accepted, shown["preview_version"], rid="replace-during-read"))
                assert publications.find_one({"id": first["id"]})["superseded_by"] == replacement["id"]
            finally:
                resume.set()
            during = pending.result(timeout=10)
            assert not timed_out.is_set(), "Family GET resumed before the replacement committed"
    finally:
        observer.close()

    after = read_family()
    assert {row["id"] for row in after} == {independent["id"], replacement["id"]}
    assert [row["text"] for row in after if row["work_id"] == done["id"]] == [shown["text"]]
    assert [row["text"] for row in during if row["id"] == independent["id"]] == [independent["text"]]
    assert during in (before, after), "Family history lost a visible revision during replacement"


def test_replacement_rolls_back_when_the_work_marker_names_another_publication(client, done, isolated_app_database):
    db = isolated_app_database
    first = share(client, done, "original")
    other = share(client, next_session(client, done, 2), "other-session")
    corrected = ok(act(client, done, "correction", "correct", field="segments",
                       value=[{"category": "lunge", "measured_minutes": 20}], reason="Correct the activity"))
    accepted = ok(act(client, corrected, "brief-update", "accept-correction", decision="accept"))
    work = {"id": done["id"]}
    db.training_program_work.update_one(work, {"$set": {"completion.brief_update.published_update_id": other["id"]}})
    shown = ok(preview(client, accepted))
    assert shown["replaces_update_id"] == first["id"]

    def publications():
        return list(db.training_owner_updates.find({"horse_id": done["horse_id"]}).sort("id"))

    before = publications()
    work_before = db.training_program_work.find_one(work)
    refused = publish(client, accepted, shown["preview_version"], rid="replace-original")
    assert ok(refused, 409)["detail"]["code"] == "preview_changed"
    assert publications() == before
    assert db.training_program_work.find_one(work) == work_before


def test_exact_retry_advances_a_retained_predecessor_marker(client, done, isolated_app_database):
    db = isolated_app_database
    first, accepted, version, replacement = interrupted_replacement(client, done, db)
    work = {"id": accepted["id"]}
    db.training_program_work.update_one(work, {"$set": {
        "completion.brief_update.published": True, "completion.brief_update.published_update_id": first["id"],
    }})

    assert ok(publish(client, accepted, version, rid="stored-replacement")) == replacement
    assert db.training_owner_updates.find_one({"id": first["id"]})["superseded_by"] == replacement["id"]
    brief = db.training_program_work.find_one(work)["completion"]["brief_update"]
    assert brief["published_update_id"] == replacement["id"]
    assert brief["published"] is True
    assert ok(publish(client, done, first["preview_version"])) == first
    assert db.training_program_work.find_one(work)["completion"]["brief_update"] == brief


def test_exact_retry_preserves_an_unrelated_publication_marker(client, done, isolated_app_database):
    db = isolated_app_database
    other = share(client, next_session(client, done, 2), "other-session")
    first, accepted, version, replacement = interrupted_replacement(client, done, db)
    work = {"id": accepted["id"]}
    db.training_program_work.update_one(work, {"$set": {"completion.brief_update.published_update_id": other["id"]}})
    before = db.training_program_work.find_one(work)

    assert ok(publish(client, accepted, version, rid="stored-replacement")) == replacement
    assert db.training_owner_updates.find_one({"id": first["id"]})["superseded_by"] == replacement["id"]
    assert db.training_program_work.find_one(work) == before


def test_exact_retry_preserves_a_later_private_decision_with_the_predecessor_marker(
        client, done, isolated_app_database, monkeypatch, sends):
    db = isolated_app_database
    monkeypatch.setenv("COMMS_FEATURES", EMAIL_ON)
    first, accepted, version, replacement = interrupted_replacement(client, done, db)
    corrected = ok(act(client, accepted, "correction", "later-correction", field="segments",
                       value=[{"category": "ride", "measured_minutes": 25}], reason="Correct the activity"))
    later = ok(act(client, corrected, "brief-update", "later-accept", decision="accept", text="New private decision."))
    assert later["completion"]["brief_update"]["decided_at"] != accepted["completion"]["brief_update"]["decided_at"]
    work = {"id": accepted["id"]}
    db.training_program_work.update_one(work, {"$set": {"completion.brief_update.published_update_id": first["id"]}})
    before = db.training_program_work.find_one(work)

    assert ok(publish(client, accepted, version, rid="stored-replacement")) == replacement
    assert db.training_program_work.find_one(work) == before
    [visible] = ok(family(client, h("owner_pu")))["items"]
    assert (visible["id"], visible["text"]) == (replacement["id"], replacement["text"])
    assert visible["changed_since_shared"] is True
    history = ok(client.get(f"/api/horses/{done['horse_id']}/training-updates", headers=h("manager_pu")))["items"]
    assert [(row["id"], row["text"]) for row in history] == [(r["id"], r["text"]) for r in (replacement, first)]
    events = db.task_events.find({"subject_horse_ids": done["horse_id"],
                                 "payload_snapshot.training_update_id": {"$exists": True}})
    recorded = sorted(event["payload_snapshot"]["training_update_id"] for event in events)
    assert recorded == sorted([first["id"], replacement["id"]])


def test_next_decision_replaces_revision_two_when_its_predecessor_was_not_retired(
        client, done, isolated_app_database):
    first, accepted, _, second = interrupted_replacement(client, done, isolated_app_database)
    corrected = ok(act(client, accepted, "correction", "third-correction", field="segments",
                       value=[{"category": "ride", "measured_minutes": 15}], reason="Correct the minutes"))
    third_decision = ok(act(client, corrected, "brief-update", "third-accept", decision="accept",
                            text="Fifteen minutes of riding."))
    shown = ok(preview(client, third_decision))
    assert shown["replaces_update_id"] == second["id"]
    third = ok(publish(client, third_decision, shown["preview_version"], rid="third-publication"))
    assert third["revision"] == 3
    assert isolated_app_database.training_owner_updates.find_one({"id": second["id"]})["superseded_by"] == third["id"]
    assert [r["id"] for r in ok(family(client, h("owner_pu")))["items"]] == [third["id"]]
    history = ok(client.get(f"/api/horses/{done['horse_id']}/training-updates", headers=h("manager_pu")))["items"]
    assert [r["id"] for r in history] == [third["id"], second["id"], first["id"]]
