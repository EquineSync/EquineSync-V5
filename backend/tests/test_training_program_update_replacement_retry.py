"""Exact retry of a corrected program-work publication after an interrupted replacement."""
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import OperationFailure

from tests.test_training_program_updates import (
    BARN, EMAIL_ON, _dates_now, act, done, h, ok, preview, publish, sends,
)


def test_retry_of_interrupted_replacement_leaves_one_family_revision_and_one_notice_per_revision(
        client, done, isolated_app_database, monkeypatch, sends):
    db = isolated_app_database
    monkeypatch.setenv("COMMS_FEATURES", EMAIL_ON)
    first = ok(publish(client, done, ok(preview(client, done))["preview_version"]))
    corrected = ok(act(client, done, "correction", "fix-session", field="segments",
                       value=[{"category": "lunge", "measured_minutes": 20}], reason="Correct the activity"))
    accepted = ok(act(client, corrected, "brief-update", "accept-replacement",
                      decision="accept", text="Worked on the lunge."))
    shown = ok(preview(client, accepted))
    assert shown["replaces_update_id"] == first["id"] and shown["will_send_notice"] is True
    request_id = "publish-replacement"
    work_key = {"barn_id": BARN, "id": done["id"]}
    work_before = db.training_program_work.find_one(work_key)
    updates = db.training_owner_updates
    first_before = updates.find_one({"id": first["id"]})
    notices = {"barn_id": BARN, "subject_horse_ids": done["horse_id"], "payload_snapshot.training_update_id": {"$exists": True}}

    def notice_updates():
        return sorted(event["payload_snapshot"]["training_update_id"] for event in db.task_events.find(notices))

    assert notice_updates() == [first["id"]]
    inserted = []
    insert = AsyncIOMotorCollection.insert_one

    async def interrupt_after_replacement(collection, doc, *args, **kwargs):
        result = await insert(collection, doc, *args, **kwargs)
        if (not inserted and collection.full_name == updates.full_name and doc.get("work_id") == done["id"]
                and doc.get("request_id") == request_id and doc.get("replaces_update_id") == first["id"]):
            inserted.append(doc["id"])
            raise OperationFailure("Synthetic interruption after the replacement insert")
        return result

    def submit():
        return publish(client, accepted, shown["preview_version"], rid=request_id)

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorCollection, "insert_one", interrupt_after_replacement)
        patch.setattr(client._transport, "raise_server_exceptions", False)
        interrupted = submit()
    assert len(inserted) == 1
    assert interrupted.status_code == 503 and interrupted.json()["detail"]["code"] == "publication_unconfirmed"
    assert updates.find_one({"barn_id": BARN, "request_id": request_id}) is None
    assert updates.find_one({"id": first["id"]}) == first_before
    assert db.training_program_work.find_one(work_key) == work_before
    path = f"/api/horses/{done['horse_id']}/training-updates"
    before_retry = ok(client.get(path, headers=h("owner_pu"), params={"view": "family"}))["items"]
    assert [(row["id"], row["text"]) for row in before_retry] == [(first["id"], first["text"])]
    assert notice_updates() == [first["id"]]

    receipt = ok(submit())
    assert receipt["work_id"] == done["id"] and receipt["preview_version"] == shown["preview_version"]
    assert receipt["revision"] == 2 and receipt["text"] == shown["text"]
    family = ok(client.get(path, headers=h("owner_pu"), params={"view": "family"}))["items"]
    assert [row["id"] for row in family] == [receipt["id"]]
    assert family[0]["text"] == shown["text"] and family[0]["changed_since_shared"] is False
    history = ok(client.get(path, headers=h()))["items"]
    assert [(row["id"], row["revision"], row["text"]) for row in history] == [
        (receipt["id"], 2, shown["text"]), (first["id"], 1, first["text"]),
    ]
    assert updates.find_one({"id": first["id"]})["superseded_by"] == receipt["id"]
    assert db.training_program_work.find_one(work_key)["completion"]["brief_update"]["published_update_id"] == receipt["id"]
    assert notice_updates() == sorted([first["id"], receipt["id"]])
    assert ok(submit()) == receipt
    assert notice_updates() == sorted([first["id"], receipt["id"]])
