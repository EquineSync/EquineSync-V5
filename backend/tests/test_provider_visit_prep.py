"""FF-26-R004 "Visit prep" (core/provider_visit_prep.py) behind
PROVIDER_FEATURES=visit_prep. Real application, normal JWT, test DB."""
import pytest

from core.auth import create_token

BARN = "vp-barn"
VET, OWNER, MANAGER, GROOM, KID, OUTSIDER = "vp-vet", "vp-owner", "vp-manager", "vp-groom", "vp-kid", "vp-outsider"
CARE_COLLECTIONS = ("tasks", "task_completions", "medication_logs", "care_preparations")


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_prep")


def headers(uid, role):
    return {"Authorization": "Bearer " + create_token(uid, role, BARN), "X-Active-Barn": BARN}


VET_H = lambda: headers(VET, "veterinarian")  # noqa: E731


def seed(db, *, premium=True):
    db.barns.insert_one({"id": BARN, "name": "Prep Barn", "status": "active"})
    for uid, role, extra in ((VET, "veterinarian", {}), (OWNER, "horse_owner", {}), (MANAGER, "barn_manager", {}),
                             (GROOM, "groom", {}), (KID, "horse_owner", {"minor_status": "minor_13_to_17"}),
                             (OUTSIDER, "horse_owner", {})):
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active", **extra})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    if premium:
        db.subscriptions.insert_one({"id": "vp-sub", "owner_user_id": VET,
                                     "plan_tier_code": "service_provider_premium", "status": "active"})
    db.horses.insert_many([{"id": "vp-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER},
                           {"id": "vp-h-kid", "barn_id": BARN, "name": "Pony", "owner_id": KID}])
    db.horse_provider_assignments.insert_many([
        {"id": f"vp-hpa-{h}", "horse_id": h, "barn_id": BARN, "provider_user_id": VET, "status": "active",
         "category": "vet"} for h in ("vp-h1", "vp-h-kid")])
    return db


ITEMS = [{"label": "Bring Bella in from the field by 8", "kind": "task"},
         {"label": "Has she eaten this morning?", "kind": "readiness"},
         {"label": "Her bute is in the tack room (reminder only)", "kind": "reminder"}]


def template(client):
    r = client.post("/api/service-provider/visit-prep/templates", headers=VET_H(),
                    json={"name": "Dental visit", "items": ITEMS})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def apply(client, tid, horse="vp-h1", assignee=MANAGER):
    return client.post("/api/service-provider/visit-prep", headers=VET_H(),
                       json={"template_id": tid, "horse_id": horse, "day": "2030-05-01",
                             "assignments": {"i1": assignee} if assignee else {}})


def record(client, uid, role, lid, key, value, horse="vp-h1"):
    return client.post(f"/api/horses/{horse}/visit-prep/{lid}/items/{key}", headers=headers(uid, role),
                       json={"value": value, "note": "synthetic"})


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert client.post("/api/service-provider/visit-prep/templates", headers=VET_H(), json={"x": 1}).status_code == 404
    assert client.get("/api/horses/vp-h1/visit-prep", headers=headers(OWNER, "horse_owner")).status_code == 404


def test_visit_prep_keeps_the_professional_performer_and_readiness_apart(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = apply(client, template(client)).json()["id"]
    assert record(client, MANAGER, "barn_manager", lid, "i1", "done").status_code == 200
    r = record(client, OWNER, "horse_owner", lid, "i2", "yes")
    assert r.status_code == 200
    body = r.json()
    assert body["label"] == "Visit prep" and body["professional"]["user_id"] == VET
    assert body["tasks"][0]["assignee_user_id"] == MANAGER and body["tasks"][0]["recorded_by"] == MANAGER
    assert body["tasks"][0]["outcome"] == "done"
    assert body["readiness"][0]["answer"] == "yes" and body["readiness"][0]["recorded_by"] == OWNER
    assert body["reminders"] == [{"key": "i3", "label": "Her bute is in the tack room (reminder only)"}]
    listed = client.get("/api/horses/vp-h1/visit-prep", headers=headers(OWNER, "horse_owner")).json()["items"]
    assert [x["id"] for x in listed] == [lid]
    # Never a care record: no care task, completion, medication log or care preparation.
    for name in CARE_COLLECTIONS:
        assert db[name].count_documents({}) == 0, name
    assert db.audit_log.count_documents({"action": {"$regex": "^care\\.preparation"}}) == 0


@pytest.mark.parametrize("who,role,key,value,status", [
    (OWNER, "horse_owner", "i1", "done", 403),          # only the assignee records a task
    (MANAGER, "barn_manager", "i1", "prepared", 422),   # never "prepared": done / not_done / not_needed
    (MANAGER, "barn_manager", "i3", "yes", 422),        # a reminder records nothing, not even an answer
    (OWNER, "horse_owner", "i2", "maybe", 422),
    (OUTSIDER, "horse_owner", "i2", "yes", 403),        # another owner: no health:read on this horse
    (GROOM, "groom", "i2", "yes", 403),                 # staff without a messaging relation to the horse
])
def test_what_recording_refuses(client, isolated_app_database, enabled, who, role, key, value, status):
    seed(isolated_app_database)
    lid = apply(client, template(client)).json()["id"]
    assert record(client, who, role, lid, key, value).status_code == status


@pytest.mark.parametrize("assignee,status", [(OUTSIDER, 403), (KID, 403), (None, 422)])
def test_task_assignees_are_connected_adults_and_every_task_is_assigned(
        client, isolated_app_database, enabled, assignee, status):
    db = seed(isolated_app_database)
    r = apply(client, template(client), assignee=assignee)
    assert r.status_code == status, r.text
    assert db.provider_visit_prep_lists.count_documents({}) == 0


def test_a_minor_owner_is_never_a_task_assignee(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    r = apply(client, template(client), horse="vp-h-kid", assignee=KID)
    assert r.status_code == 422 and "minor" in r.json()["detail"]
    assert db.provider_visit_prep_lists.count_documents({}) == 0


def test_an_assignee_who_stops_being_current_or_connected_cannot_record(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = apply(client, template(client)).json()["id"]
    db.users.update_one({"id": MANAGER}, {"$set": {"role": "groom"}})
    assert record(client, MANAGER, "barn_manager", lid, "i1", "done").status_code == 403


def test_providers_need_premium_and_a_grant(client, isolated_app_database, enabled):
    db = seed(isolated_app_database, premium=False)
    r = client.post("/api/service-provider/visit-prep/templates", headers=VET_H(), json={"name": "x", "items": ITEMS})
    assert r.status_code == 403
    db.subscriptions.insert_one({"id": "vp-sub", "owner_user_id": VET,
                                 "plan_tier_code": "service_provider_premium", "status": "active"})
    tid = template(client)
    db.horse_provider_assignments.update_one({"id": "vp-hpa-vp-h1"}, {"$set": {"status": "revoked"}})
    assert apply(client, tid).status_code == 404


@pytest.mark.parametrize("items", [[], [{"label": "", "kind": "task"}], [{"label": "x", "kind": "dose"}]])
def test_malformed_templates_are_refused(client, isolated_app_database, enabled, items):
    seed(isolated_app_database)
    r = client.post("/api/service-provider/visit-prep/templates", headers=VET_H(), json={"name": "x", "items": items})
    assert r.status_code == 422


def test_the_horse_routes_are_for_the_barn_side_only(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = apply(client, template(client)).json()["id"]
    assert client.get("/api/horses/vp-h1/visit-prep", headers=VET_H()).status_code == 403
    assert record(client, VET, "veterinarian", lid, "i2", "yes").status_code == 403
    db.barns.insert_one({"id": "vp-other", "name": "Other", "status": "active"})
    other = {"Authorization": "Bearer " + create_token("vp-other-mgr", "barn_manager", "vp-other"),
             "X-Active-Barn": "vp-other"}
    db.users.insert_one({"id": "vp-other-mgr", "barn_id": "vp-other", "role": "barn_manager",
                         "account_status": "active", "role_status": "active"})
    assert client.get("/api/horses/vp-h1/visit-prep", headers=other).status_code == 404


def test_a_provider_sees_only_their_own_lists_and_templates(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    apply(client, template(client))
    db.provider_visit_prep_templates.insert_one({"id": "pvpt_other", "provider_user_id": "vp-other-vet",
                                                 "name": "Theirs", "items": [], "archived": False,
                                                 "created_at": "2030-01-01"})
    tpls = client.get("/api/service-provider/visit-prep/templates", headers=VET_H()).json()["items"]
    assert [t["name"] for t in tpls] == ["Dental visit"]
    assert apply(client, "pvpt_other").status_code == 404
    assert len(client.get("/api/service-provider/visit-prep", headers=VET_H()).json()["items"]) == 1
