"""FF-17-R008: event document readiness from the horse's own documents.

Real app and MongoDB. Documents are horse_documents rows (owned by
core/horse_documents.py); Training only reads them and records a reviewer's
acceptance of one exact document for one entry.
"""
from __future__ import annotations

import pytest

from core import permissions
from core import training_events as te
from core import training_event_documents as tdocs
from core.auth import create_token

BARN = "barn_doc"
ROOT = "/api/training-events"
ROLES = {"trainer_doc": "trainer", "trainer2_doc": "trainer", "owner_doc": "horse_owner", "owner2_doc": "horse_owner"}
REQS = [{"key": "coggins", "kind": "coggins_eia", "purpose": "Show office entry"},
        {"key": "health_cert", "kind": "cvi", "purpose": "Crossing state lines"}]


def h(user):
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], BARN)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "events")


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "Doc Barn", "status": "active"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active"})
    d.riders.insert_many([
        {"id": "r1", "barn_id": BARN, "full_name": "Ada", "minor_status": "adult", "account_user_id": "owner_doc"},
        {"id": "r2", "barn_id": BARN, "full_name": "Bea", "minor_status": "adult", "account_user_id": "owner2_doc"},
    ])
    d.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Horse 1", "owner_id": "owner_doc"},
                          {"id": "h2", "barn_id": BARN, "name": "Horse 2", "owner_id": "owner2_doc"}])
    return d


def doc(db, did, horse="h1", kind="coggins_eia", expires="2027-06-01", uploaded="2026-10-01T00:00:00+00:00", **extra):
    db.horse_documents.insert_one({"id": did, "horse_id": horse, "barn_id": BARN, "kind": kind, "status": "uploaded",
                                   "expires_at": expires, "uploaded_at": uploaded, "archived_at": None, **extra})


def make_event(client, rid="doc-event", **extra):
    body = {"request_id": rid, "title": "Fall show", "start_date": "2026-11-14", "end_date": "2026-11-15",
            "divisions": [{"name": "Open", "capacity": None, "waitlist": False}], "document_requirements": REQS, **extra}
    event = ok(client.post(ROOT, headers=h("trainer_doc"), json=body))
    return ok(client.post(f"{ROOT}/{event['id']}/status", headers=h("trainer_doc"),
                          json={"request_id": f"{rid}-open", "version": event["version"], "status": "open"}))


def enter(client, event, rid, rider="r1", horse="h1"):
    return ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_doc"), json={
        "request_id": rid, "intent": "enter", "rider_id": rider, "horse_id": horse, "division_id": event["divisions"][0]["id"]}))


def readiness(client, event, user="trainer_doc"):
    return ok(client.get(f"{ROOT}/{event['id']}/documents", headers=h(user)))


def states(view, entry_id):
    row = next(e for e in view["entries"] if e["entry_id"] == entry_id)
    return {r["key"]: r["state"] for r in row["requirements"]}, row["ready"]


def entry_id(client, event, rider="r1"):
    return next(e for e in ok(client.get(f"{ROOT}/{event['id']}", headers=h("trainer_doc")))["entries"] if e["rider_id"] == rider)


def accept(client, event, entry, key, document_id, rid):
    return client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/documents/{key}/accept", headers=h("trainer_doc"),
                       json={"request_id": rid, "version": entry["version"], "document_id": document_id})


@pytest.mark.parametrize("bad", [[{"key": "x", "kind": "passport", "purpose": "p"}],
                                 [{"key": "x", "kind": "cvi", "purpose": "p"}, {"key": "x", "kind": "cvi", "purpose": "q"}],
                                 [{"key": "x", "kind": "cvi", "purpose": ""}], [{"key": "X Y", "kind": "cvi", "purpose": "p"}]])
def test_requirements_are_validated(client, db, on, bad):
    response = client.post(ROOT, headers=h("trainer_doc"), json={"request_id": "doc-bad", "title": "x", "document_requirements": bad})
    assert response.status_code == 422


def test_each_state_and_ready_only_when_all_accepted(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-e1")
    entry = entry_id(client, event)
    view_states, ready = states(readiness(client, event), entry["id"])
    assert view_states == {"coggins": "missing", "health_cert": "missing"} and ready is False
    doc(db, "coggins_ok")
    doc(db, "cvi_short", kind="cvi", expires="2026-11-14")  # expires the day before the event's last day
    view_states, ready = states(readiness(client, event), entry["id"])
    assert view_states == {"coggins": "needs_review", "health_cert": "expired_for_event"} and ready is False
    db.horse_documents.update_one({"id": "cvi_short"}, {"$set": {"expires_at": None}})
    assert states(readiness(client, event), entry["id"])[0]["health_cert"] == "uncertain"
    db.horse_documents.update_one({"id": "cvi_short"}, {"$set": {"expires_at": "2026-11-15"}})  # valid through the last day
    ok(accept(client, event, entry, "coggins", "coggins_ok", "doc-acc-1"))
    entry = entry_id(client, event)
    view_states, ready = states(readiness(client, event), entry["id"])
    assert view_states == {"coggins": "accepted", "health_cert": "needs_review"} and ready is False
    ok(accept(client, event, entry, "health_cert", "cvi_short", "doc-acc-2"))
    assert states(readiness(client, event), entry["id"]) == ({"coggins": "accepted", "health_cert": "accepted"}, True)


@pytest.mark.parametrize("status", ["declined", "revoked", "superseded", "upload_pending"])
def test_only_current_uploaded_documents_count(client, db, on, status):
    event = make_event(client)
    enter(client, event, "doc-e2")
    doc(db, "c_bad", status=status)
    assert states(readiness(client, event), entry_id(client, event)["id"])[0]["coggins"] == "missing"


def test_archived_document_does_not_count(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-e3")
    doc(db, "c_arch", archived_at="2026-10-02T00:00:00+00:00")
    assert states(readiness(client, event), entry_id(client, event)["id"])[0]["coggins"] == "missing"


def test_a_changed_document_needs_review_again(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-e4")
    doc(db, "c_v1")
    entry = entry_id(client, event)
    ok(accept(client, event, entry, "coggins", "c_v1", "doc-acc-3"))
    doc(db, "c_v2", uploaded="2026-10-20T00:00:00+00:00")
    assert states(readiness(client, event), entry["id"])[0]["coggins"] == "review_required"
    db.horse_documents.update_many({}, {"$set": {"status": "revoked"}})
    assert states(readiness(client, event), entry["id"])[0]["coggins"] == "missing"


def test_an_event_without_a_date_is_uncertain(client, db, on):
    event = make_event(client, rid="doc-nodate", start_date=None, end_date=None)
    enter(client, event, "doc-e5")
    doc(db, "c_any")
    assert states(readiness(client, event), entry_id(client, event)["id"])[0]["coggins"] == "uncertain"


def test_an_entry_without_a_horse_is_never_ready(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-e6", horse=None)
    assert states(readiness(client, event), entry_id(client, event)["id"]) == ({"coggins": "no_horse", "health_cert": "no_horse"}, False)


@pytest.mark.parametrize("setup,expected", [({"expires": "2026-11-01"}, "document_not_acceptable"), ({"expires": None}, "document_not_acceptable")])
def test_only_a_current_valid_document_can_be_accepted(client, db, on, setup, expected):
    event = make_event(client)
    enter(client, event, "doc-e7")
    doc(db, "c_x", **{"expires": setup["expires"]})
    refused = accept(client, event, entry_id(client, event), "coggins", "c_x", "doc-acc-bad")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == expected
    assert db[te.ENTRIES].find_one({"rider_id": "r1"}).get("document_acceptances") is None


def test_accepting_a_document_that_is_not_the_current_one_is_refused(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-e8")
    doc(db, "c_old", uploaded="2026-09-01T00:00:00+00:00")
    doc(db, "c_new", uploaded="2026-10-01T00:00:00+00:00")
    refused = accept(client, event, entry_id(client, event), "coggins", "c_old", "doc-acc-old")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "document_changed"
    missing_key = accept(client, event, entry_id(client, event), "passport", "c_new", "doc-acc-key")
    assert missing_key.status_code == 404


def test_acceptance_is_versioned_and_idempotent(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-e9")
    doc(db, "c_idem")
    entry = entry_id(client, event)
    ok(accept(client, event, entry, "coggins", "c_idem", "doc-acc-idem"))
    ok(accept(client, event, entry, "coggins", "c_idem", "doc-acc-idem"))
    stale = accept(client, event, entry, "coggins", "c_idem", "doc-acc-stale")
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "entry_changed"


def test_reviewers_need_health_read_at_the_moment_of_acceptance(client, db, on, monkeypatch):
    event = make_event(client)
    enter(client, event, "doc-e10")
    doc(db, "c_perm")
    entry = entry_id(client, event)
    monkeypatch.setitem(permissions.CAPABILITIES, "health:read", permissions.CAPABILITIES["health:read"] - {"trainer"})
    refused = accept(client, event, entry, "coggins", "c_perm", "doc-acc-perm")
    assert refused.status_code == 403
    view = readiness(client, event)
    assert view["can_review"] is False and view["entries"] == []  # no reviewer view without health:read


def test_families_see_their_own_states_but_no_document_details(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-e11", rider="r1", horse="h1")
    enter(client, event, "doc-e12", rider="r2", horse="h2")
    doc(db, "c_fam", issuer="Dr Private")
    mine = readiness(client, event, user="owner_doc")
    assert mine["can_review"] is False and len(mine["entries"]) == 1
    assert {r["key"]: r["state"] for r in mine["entries"][0]["requirements"]} == {"coggins": "outstanding", "health_cert": "outstanding"}
    assert "document" not in str(mine) and "c_fam" not in str(mine)
    assert client.post(f"{ROOT}/{event['id']}/entries/{mine['entries'][0]['entry_id']}/documents/coggins/accept",
                       headers=h("owner_doc"), json={"request_id": "fam-accept", "version": 1, "document_id": "c_fam"}).status_code == 403


def test_templates_carry_document_requirements(client, db, on):
    event = make_event(client)
    template = ok(client.post(f"{ROOT}/{event['id']}/template", headers=h("trainer_doc"), json={"request_id": "doc-tpl", "name": "Show"}))
    assert template["document_requirements"] == REQS



def test_a_horse_that_left_the_barn_shows_no_documents_and_cannot_be_accepted(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-moved")
    doc(db, "c_moved", issuer="Other vet")
    entry = entry_id(client, event)
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": "barn_elsewhere"}})
    view = readiness(client, event)
    assert states(view, entry["id"])[0] == {"coggins": "horse_unavailable", "health_cert": "horse_unavailable"}
    assert "c_moved" not in str(view) and "2027-06-01" not in str(view)
    refused = accept(client, event, entry, "coggins", "c_moved", "doc-acc-moved")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "document_not_acceptable"


def test_a_custodian_the_owner_removed_sees_no_documents_for_that_horse_and_cannot_accept_them(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-fd27")
    doc(db, "c_fd27")
    doc(db, "cvi_fd27", kind="cvi")
    entry = entry_id(client, event)
    ok(accept(client, event, entry, "health_cert", "cvi_fd27", "doc-acc-before"))
    entry = entry_id(client, event)
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["trainer_doc"]}})
    removed = readiness(client, event)
    assert states(removed, entry["id"])[0] == {"coggins": "horse_unavailable", "health_cert": "horse_unavailable"}  # even what they accepted
    assert "c_fd27" not in str(removed) and "cvi_fd27" not in str(removed) and "2027-06-01" not in str(removed)
    refused = accept(client, event, entry, "coggins", "c_fd27", "doc-acc-removed")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "document_not_acceptable"
    stored = db.training_event_entries.find_one({"id": entry["id"]})
    assert set(stored["document_acceptances"]) == {"health_cert"} and stored["version"] == entry["version"]
    assert states(readiness(client, event, "trainer2_doc"), entry["id"])[0] == {"coggins": "needs_review", "health_cert": "accepted"}


def test_a_custodian_the_owner_removed_cannot_see_the_horses_name_or_enter_it(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-fd27-name")
    entry = entry_id(client, event)
    assert entry["horse_name"] == "Horse 1"
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["trainer_doc"]}})
    assert entry_id(client, event)["horse_name"] == "Horse no longer listed"
    other = ok(client.get(f"{ROOT}/{event['id']}", headers=h("trainer2_doc")))["entries"]
    assert [row["horse_name"] for row in other] == ["Horse 1"]
    refused = client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_doc"), json={
        "request_id": "doc-fd27-enter", "intent": "enter", "rider_id": "r2", "horse_id": "h1", "division_id": event["divisions"][0]["id"]})
    moved = client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_doc"), json={
        "request_id": "doc-fd27-gone", "intent": "enter", "rider_id": "r2", "horse_id": "no_such_horse", "division_id": event["divisions"][0]["id"]})
    assert refused.status_code == moved.status_code == 422 and refused.json() == moved.json()      # no different from a horse that is not here
    assert ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer2_doc"), json={
        "request_id": "doc-fd27-other", "intent": "enter", "rider_id": "r2", "horse_id": "h1", "division_id": event["divisions"][0]["id"]}))


def test_the_owner_of_a_horse_is_never_fenced_from_it(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-fd27-owner")
    doc(db, "c_owner")
    entry = entry_id(client, event)
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "trainer_doc", "removed_custodian_user_ids": ["trainer_doc"]}})  # bought it after removal
    assert states(readiness(client, event), entry["id"])[0]["coggins"] == "needs_review"
    assert entry_id(client, event)["horse_name"] == "Horse 1"
    ok(accept(client, event, entry, "coggins", "c_owner", "doc-acc-owner"))


def test_a_co_owner_is_never_fenced_and_an_owner_may_enter_their_horse(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-fd27-co")
    doc(db, "c_co")
    entry = entry_id(client, event)
    db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["trainer_doc"], "removed_custodian_user_ids": ["trainer_doc"]}})
    assert states(readiness(client, event), entry["id"])[0]["coggins"] == "needs_review"
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_doc"), json={
        "request_id": "doc-fd27-co-enter", "intent": "enter", "rider_id": "r2", "horse_id": "h1", "division_id": event["divisions"][0]["id"]}))


def test_a_rider_the_owner_removed_is_told_only_that_a_document_is_outstanding(client, db, on):
    # A family login reaches the removed list as a trainer who was removed and later changed role.
    event = make_event(client)
    enter(client, event, "doc-fd27-rider", rider="r2", horse="h1")
    doc(db, "cvi_fd27", kind="cvi")
    entry = entry_id(client, event, rider="r2")
    ok(accept(client, event, entry, "health_cert", "cvi_fd27", "doc-acc-rider"))
    assert states(readiness(client, event, "owner2_doc"), entry["id"])[0]["health_cert"] == "accepted"
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["owner2_doc"]}})
    assert states(readiness(client, event, "owner2_doc"), entry["id"])[0]["health_cert"] == "outstanding"
    itinerary = ok(client.get(f"{ROOT}/{event['id']}/itinerary", headers=h("owner2_doc")))
    assert states({"entries": itinerary["personal"]["documents"]}, entry["id"])[0]["health_cert"] == "outstanding"  # the same on both pages


def test_one_request_id_cannot_accept_two_requirements(client, db, on):
    reqs = [{"key": "coggins_a", "kind": "coggins_eia", "purpose": "Show"}, {"key": "coggins_b", "kind": "coggins_eia", "purpose": "Stabling"}]
    event = make_event(client, rid="doc-twin", document_requirements=reqs)
    enter(client, event, "doc-twin-e")
    doc(db, "c_twin")
    entry = entry_id(client, event)
    ok(accept(client, event, entry, "coggins_a", "c_twin", "doc-twin-req"))
    reused = client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/documents/coggins_b/accept", headers=h("trainer_doc"),
                         json={"request_id": "doc-twin-req", "version": entry["version"], "document_id": "c_twin"})
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "request_id_reused"
    assert states(readiness(client, event), entry["id"])[0] == {"coggins_a": "accepted", "coggins_b": "needs_review"}


def test_changing_a_requirement_needs_a_fresh_review(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-edit")
    doc(db, "c_edit")
    entry = entry_id(client, event)
    ok(accept(client, event, entry, "coggins", "c_edit", "doc-acc-edit"))
    current = ok(client.get(f"{ROOT}/{event['id']}", headers=h("trainer_doc")))
    changed = [{**REQS[0], "purpose": "Different show office"}, REQS[1]]
    ok(client.patch(f"{ROOT}/{event['id']}", headers=h("trainer_doc"),
                    json={"request_id": "doc-purpose", "version": current["version"], "document_requirements": changed}))
    assert states(readiness(client, event), entry["id"])[0]["coggins"] == "review_required"


def test_a_revoked_newest_document_falls_back_to_the_older_one_for_review(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-fallback")
    doc(db, "c_older", uploaded="2026-09-01T00:00:00+00:00")
    doc(db, "c_newer", uploaded="2026-10-01T00:00:00+00:00")
    entry = entry_id(client, event)
    ok(accept(client, event, entry, "coggins", "c_newer", "doc-acc-newer"))
    db.horse_documents.update_one({"id": "c_newer"}, {"$set": {"status": "revoked"}})
    assert states(readiness(client, event), entry["id"])[0]["coggins"] == "review_required"


@pytest.mark.parametrize("expires,expected", [("2026-11-15T00:00:00Z", "expired_for_event"), ("2026-11-15T00:00:00", "expired_for_event"),
                                              ("2026-11-16T09:00:00+00:00", "needs_review")])
def test_timestamp_expiries_are_instants(client, db, on, expires, expected):
    event = make_event(client)
    enter(client, event, "doc-ts")
    doc(db, "c_ts", expires=expires)
    assert states(readiness(client, event), entry_id(client, event)["id"])[0]["coggins"] == expected


def test_a_reviewer_from_another_barn_sees_nothing(client, db, on):
    event = make_event(client)
    enter(client, event, "doc-foreign")
    db.users.insert_one({"id": "trainer_far", "email": "far@example.test", "full_name": "Far", "role": "trainer", "barn_id": "barn_far",
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    headers = {"Authorization": f"Bearer {create_token('trainer_far', 'trainer', 'barn_far')}"}
    assert client.get(f"{ROOT}/{event['id']}/documents", headers=headers).status_code == 404
