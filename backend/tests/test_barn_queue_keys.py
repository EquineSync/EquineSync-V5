"""FF-39-R003: a queued incident report or bulk task completion is stored encrypted under a key the server releases per
barn and person, only to barn staff (barn_scope.BARN_STAFF_ROLES, the roles the incident screen and the bulk-complete
route take one from) of the barn they are signed in to."""
import pytest

from core import input_recovery as recovery
from test_input_recovery import client, config, encrypted, open_draft, put  # noqa: F401 (config is autouse)

SOURCE = "everyday-editor:v1"
INCIDENT = {"adapter": "care_editor_incident_queue", "subject_id": "barn", "source_version": SOURCE}
BULK = {"adapter": "care_editor_bulk_completion_queue", "subject_id": "barn", "source_version": SOURCE}
QUEUES = pytest.mark.parametrize("queue", [INCIDENT, BULK], ids=["incident", "bulk"])
STAFF = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"]


def staff(role="groom", person="groom-a"):
    return client(user={"id": person, "barn_id": "barn", "role": role})


def test_each_key_is_one_per_barn_and_person_and_the_two_queues_never_share_one():
    c, db, actor = staff()
    incident, bulk = open_draft(c, **INCIDENT), open_draft(c, **BULK)
    assert incident["key_b64"] != bulk["key_b64"]
    assert open_draft(c, **INCIDENT, draft_id=incident["draft_id"])["key_b64"] == incident["key_b64"]
    actor["id"] = "groom-b"
    assert c.post("/api/recovery-drafts/open", json={**INCIDENT, "draft_id": incident["draft_id"]}).status_code == 404
    assert open_draft(c, **INCIDENT)["key_b64"] != incident["key_b64"]


@QUEUES
@pytest.mark.parametrize("role", STAFF)
def test_barn_staff_get_the_key(queue, role):
    c, _, _ = staff(role)
    assert open_draft(c, **queue)["key_b64"]


@QUEUES
@pytest.mark.parametrize("role", ["vet", "staff", "horse_owner", "rider", "parent", "provider"])
def test_someone_who_is_not_barn_staff_gets_no_key_and_no_row(queue, role):
    c, db, _ = staff(role)
    refused = c.post("/api/recovery-drafts/open", json=queue)
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "care_editor_context_unavailable"
    assert not db[recovery.COLLECTION].rows


def test_no_key_for_a_barn_the_person_is_not_signed_in_to():
    c, db, _ = staff()
    for queue in (INCIDENT, BULK):
        assert c.post("/api/recovery-drafts/open", json={**queue, "subject_id": "other-barn"}).status_code == 403
    assert not db[recovery.COLLECTION].rows


def test_a_key_already_released_is_refused_once_the_person_is_no_longer_barn_staff():
    c, _, actor = staff()
    first = open_draft(c, **INCIDENT)
    actor["role"] = "rider"
    assert c.post("/api/recovery-drafts/open", json={**INCIDENT, "draft_id": first["draft_id"]}).status_code == 403
    assert c.get(f'/api/recovery-drafts/{first["draft_id"]}').status_code == 403


def test_a_key_already_released_is_refused_once_the_person_s_membership_of_the_barn_ends():
    c, _, actor = staff()
    first = open_draft(c, **BULK)
    actor["barn_id"] = "other-barn"
    assert c.post("/api/recovery-drafts/open", json={**BULK, "draft_id": first["draft_id"]}).status_code == 403
    assert c.get(f'/api/recovery-drafts/{first["draft_id"]}').status_code == 404


@QUEUES
def test_the_key_is_bound_to_the_barn_alone_and_to_the_queue_s_source(queue):
    c, db, _ = staff()
    assert c.post("/api/recovery-drafts/open", json={**queue, "record_id": "incident-1"}).status_code == 422
    assert c.post("/api/recovery-drafts/open", json={**queue, "source_version": "quick-add:v1"}).status_code == 422
    assert c.post("/api/recovery-drafts/open", json={**queue, "subject_id": None}).status_code == 422
    assert not db[recovery.COLLECTION].rows


@QUEUES
def test_the_key_s_row_never_keeps_a_queued_body_on_the_account(queue):
    c, db, _ = staff()
    opened = open_draft(c, **queue)
    assert put(c, opened, encrypted(opened, {"title": "Cut", "notes": "kept on the device only"})).status_code == 422
    assert db[recovery.COLLECTION].rows[0]["snapshot"] is None
