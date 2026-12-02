"""A retained program-work publication receipt from before atomic replacement."""
from tests.test_training_program_update_family import family, next_session, owners, share
from tests.test_training_program_updates import _dates_now, act, done, h, ok, preview, publish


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
