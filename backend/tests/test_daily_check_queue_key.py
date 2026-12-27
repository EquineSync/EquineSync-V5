"""FF-39-R003: a queued daily check or amendment is stored encrypted under a key the server releases per horse and
person, only to someone the daily-check route would take a check from for that horse, and never for another barn."""
import pytest

from core import input_recovery as recovery
from test_input_recovery import client, config, encrypted, open_draft, put  # noqa: F401 (config is autouse)

QUEUE = {"adapter": "care_editor_daily_check_queue", "subject_id": "horse-a", "source_version": "everyday-editor:v1"}


def horses(db):
    db.horses.rows.extend([{"id": "horse-a", "barn_id": "barn"}, {"id": "horse-b", "barn_id": "barn"},
                           {"id": "horse-c", "barn_id": "other-barn"}])


def test_the_key_is_the_same_for_one_horse_and_person_and_distinct_for_another_horse_or_person():
    c, db, actor = client(user={"id": "groom-a", "barn_id": "barn", "role": "groom"})
    horses(db)
    first = open_draft(c, **QUEUE)
    assert open_draft(c, **QUEUE, draft_id=first["draft_id"])["key_b64"] == first["key_b64"]
    assert open_draft(c, **{**QUEUE, "subject_id": "horse-b"})["key_b64"] != first["key_b64"]
    actor["id"] = "groom-b"
    assert c.post("/api/recovery-drafts/open", json={**QUEUE, "draft_id": first["draft_id"]}).status_code == 404
    assert open_draft(c, **QUEUE)["key_b64"] != first["key_b64"]


@pytest.mark.parametrize("role", ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student", "vet",
                                  "staff"])
def test_everyone_who_may_record_a_daily_check_gets_the_key(role):
    c, db, _ = client(user={"id": "actor", "barn_id": "barn", "role": role})
    horses(db)
    assert open_draft(c, **QUEUE)["key_b64"]


@pytest.mark.parametrize("role", ["horse_owner", "rider", "parent", "provider"])
def test_someone_who_may_not_record_a_daily_check_gets_no_key(role):
    c, db, _ = client(user={"id": "actor", "barn_id": "barn", "role": role})
    horses(db)
    assert c.post("/api/recovery-drafts/open", json=QUEUE).status_code == 403
    assert not db[recovery.COLLECTION].rows


def test_no_key_for_a_horse_of_another_barn_or_one_the_person_was_removed_from():
    c, db, _ = client(user={"id": "groom-a", "barn_id": "barn", "role": "groom"})
    horses(db)
    assert c.post("/api/recovery-drafts/open", json={**QUEUE, "subject_id": "horse-c"}).status_code == 404
    assert c.post("/api/recovery-drafts/open", json={**QUEUE, "subject_id": "no-such-horse"}).status_code == 404
    db.horses.rows[0]["removed_custodian_user_ids"] = ["groom-a"]
    assert c.post("/api/recovery-drafts/open", json=QUEUE).status_code == 404
    assert not db[recovery.COLLECTION].rows


def test_a_key_already_released_is_refused_once_the_person_may_no_longer_record_checks():
    c, db, actor = client(user={"id": "groom-a", "barn_id": "barn", "role": "groom"})
    horses(db)
    first = open_draft(c, **QUEUE)
    actor["role"] = "rider"
    assert c.post("/api/recovery-drafts/open", json={**QUEUE, "draft_id": first["draft_id"]}).status_code == 403
    actor["role"] = "groom"
    db.horses.rows[0]["removed_custodian_user_ids"] = ["groom-a"]
    assert c.get(f'/api/recovery-drafts/{first["draft_id"]}').status_code == 404


def test_the_key_is_bound_to_the_horse_alone_and_to_the_queue_s_source():
    c, db, _ = client(user={"id": "groom-a", "barn_id": "barn", "role": "groom"})
    horses(db)
    assert c.post("/api/recovery-drafts/open", json={**QUEUE, "record_id": "check-1"}).status_code == 422
    assert c.post("/api/recovery-drafts/open", json={**QUEUE, "source_version": "check_type:general"}).status_code == 422
    assert c.post("/api/recovery-drafts/open", json={**QUEUE, "subject_id": None}).status_code == 422


def test_the_key_s_row_never_keeps_a_queued_body_on_the_account():
    c, db, _ = client(user={"id": "groom-a", "barn_id": "barn", "role": "groom"})
    horses(db)
    opened = open_draft(c, **QUEUE)
    assert put(c, opened, encrypted(opened, {"status": "ok", "notes": "kept on the device only"})).status_code == 422
    assert db[recovery.COLLECTION].rows[0]["snapshot"] is None
