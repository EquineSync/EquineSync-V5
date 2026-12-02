"""A retained program-work publication receipt from before atomic replacement."""
from tests.test_training_program_updates import _dates_now, act, done, h, ok, preview, publish


def test_exact_retry_repairs_the_predecessor_of_an_already_stored_replacement(client, done, isolated_app_database):
    db = isolated_app_database
    first = ok(publish(client, done, ok(preview(client, done))["preview_version"]))
    corrected = ok(act(client, done, "correction", "stored-fix", field="segments",
                       value=[{"category": "lunge", "measured_minutes": 20}], reason="Correct the activity"))
    accepted = ok(act(client, corrected, "brief-update", "stored-accept", decision="accept"))
    version = ok(preview(client, accepted))["preview_version"]
    replacement = ok(publish(client, accepted, version, rid="stored-replacement"))

    # Recreate the two writes missing from a pre-transaction interruption. Use the actual
    # publication and decision documents so the request ID, version and backward link are real.
    db.training_owner_updates.update_one({"id": first["id"]}, {"$set": {"superseded_by": None},
                                                               "$unset": {"superseded_at": ""}})
    db.training_program_work.update_one({"id": done["id"]}, {"$set": {"completion.brief_update": accepted["completion"]["brief_update"]}})

    assert ok(publish(client, accepted, version, rid="stored-replacement")) == replacement
    path = f"/api/horses/{done['horse_id']}/training-updates"
    family = ok(client.get(path, headers=h("owner_pu"), params={"view": "family"}))["items"]
    assert [row["id"] for row in family] == [replacement["id"]]
    assert db.training_owner_updates.find_one({"id": first["id"]})["superseded_by"] == replacement["id"]
    assert db.training_program_work.find_one({"id": done["id"]})["completion"]["brief_update"]["published_update_id"] == replacement["id"]
    # Replaying the older decision cannot move the working marker or bring back the first text.
    assert ok(publish(client, done, first["preview_version"])) == first
    assert db.training_program_work.find_one({"id": done["id"]})["completion"]["brief_update"]["published_update_id"] == replacement["id"]
