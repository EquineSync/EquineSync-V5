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
    for method, url, who in (("post", "/api/service-provider/visit-prep/templates", VET_H()),
                             ("get", "/api/service-provider/visit-prep/templates", VET_H()),
                             ("post", "/api/service-provider/visit-prep", VET_H()),
                             ("get", "/api/service-provider/visit-prep", VET_H()),
                             ("get", "/api/horses/vp-h1/visit-prep", headers(OWNER, "horse_owner")),
                             ("post", "/api/horses/vp-h1/visit-prep/pvpl_x/items/i1", headers(OWNER, "horse_owner"))):
        r = getattr(client, method)(url, headers=who, **({"json": {"x": 1}} if method == "post" else {}))
        assert r.status_code == 404, url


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


@pytest.mark.parametrize("items", [[], [{"label": "", "kind": "task"}], [{"label": "x", "kind": "dose"}],
                                   [{"label": {"x": 1}, "kind": "task"}], ["junk"]])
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
    db.provider_visit_prep_lists.insert_one({"id": "pvpl_theirs", "provider_user_id": "vp-other-vet",
                                             "horse_id": "vp-h1", "barn_id": BARN, "day": "2030-05-01",
                                             "created_at": "2030-01-01", "items": []})
    tpls = client.get("/api/service-provider/visit-prep/templates", headers=VET_H()).json()["items"]
    assert [t["name"] for t in tpls] == ["Dental visit"]
    assert apply(client, "pvpt_other").status_code == 404
    mine = client.get("/api/service-provider/visit-prep", headers=VET_H()).json()["items"]
    assert len(mine) == 1 and mine[0]["id"] != "pvpl_theirs"
    owner = headers(OWNER, "horse_owner")
    assert client.get("/api/service-provider/visit-prep", headers=owner).status_code == 403
    assert client.get("/api/service-provider/visit-prep/templates", headers=owner).status_code == 403


def test_when_the_grant_ends_the_provider_stops_seeing_it_and_nobody_records(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = apply(client, template(client)).json()["id"]
    db.horse_provider_assignments.update_one({"id": "vp-hpa-vp-h1"}, {"$set": {"status": "revoked"}})
    assert client.get("/api/service-provider/visit-prep", headers=VET_H()).json()["items"] == []
    assert record(client, OWNER, "horse_owner", lid, "i2", "yes").status_code == 409


@pytest.mark.parametrize("shape", ["provider_user_ids", "ledger"])
def test_every_grant_source_apply_accepts_keeps_the_list_alive(client, isolated_app_database, enabled, shape):
    db = seed(isolated_app_database)
    if shape == "provider_user_ids":
        db.horse_provider_assignments.update_one({"id": "vp-hpa-vp-h1"},
                                                 {"$unset": {"provider_user_id": ""},
                                                  "$set": {"provider_user_ids": [VET]}})
    else:
        db.horse_provider_assignments.delete_one({"id": "vp-hpa-vp-h1"})
        db.horse_access_grants.insert_one({"id": "vp-lg", "horse_id": "vp-h1", "barn_id": BARN,
                                           "grant_type": "ledger_view", "category": "provider",
                                           "grantee_user_id": VET, "status": "active"})
    r = apply(client, template(client))
    assert r.status_code == 201, r.text
    lid = r.json()["id"]
    assert [x["id"] for x in client.get("/api/service-provider/visit-prep", headers=VET_H()).json()["items"]] == [lid]
    assert record(client, MANAGER, "barn_manager", lid, "i1", "done").status_code == 200


def test_re_recording_needs_what_you_saw_and_keeps_the_earlier_answer(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    lid = apply(client, template(client)).json()["id"]
    first = record(client, OWNER, "horse_owner", lid, "i2", "yes").json()["readiness"][0]
    assert record(client, MANAGER, "barn_manager", lid, "i2", "no").status_code == 409
    r = client.post(f"/api/horses/vp-h1/visit-prep/{lid}/items/i2", headers=headers(MANAGER, "barn_manager"),
                    json={"value": "no", "expected_recorded_at": first["recorded_at"]})
    assert r.status_code == 200
    item = r.json()["readiness"][0]
    assert item["answer"] == "no" and item["recorded_by"] == MANAGER
    assert item["history"] == [{"answer": "yes", "note": "synthetic", "recorded_by": OWNER,
                                "recorded_at": first["recorded_at"]}]


def test_a_co_owner_answers_readiness(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "vp-h1"}, {"$set": {"secondary_owner_ids": [OUTSIDER]}})
    lid = apply(client, template(client)).json()["id"]
    assert record(client, OUTSIDER, "horse_owner", lid, "i2", "unknown").status_code == 200


def test_a_trainer_from_another_barn_can_record_the_task_assigned_to_them(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.insert_one({"id": "vp-trainer", "barn_id": "vp-tb", "role": "trainer", "full_name": "T",
                         "account_status": "active", "role_status": "active"})
    db.horses.update_one({"id": "vp-h1"}, {"$set": {"trainer_id": "vp-trainer"}})
    lid = apply(client, template(client), assignee="vp-trainer").json()["id"]
    r = client.post(f"/api/horses/vp-h1/visit-prep/{lid}/items/i1",
                    headers={"Authorization": "Bearer " + create_token("vp-trainer", "trainer", "vp-tb"),
                             "X-Active-Barn": "vp-tb"}, json={"value": "done"})
    assert r.status_code == 200, r.text


def test_apply_refuses_inactive_and_provider_assignees_and_stray_keys(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    tid = template(client)
    db.users.update_one({"id": MANAGER}, {"$set": {"account_status": "suspended"}})
    assert apply(client, tid).status_code == 409
    db.users.update_one({"id": MANAGER}, {"$set": {"account_status": "active"}})
    db.users.update_one({"id": OWNER}, {"$set": {"role": "farrier"}})
    assert apply(client, tid, assignee=OWNER).status_code == 422
    r = client.post("/api/service-provider/visit-prep", headers=VET_H(),
                    json={"template_id": tid, "horse_id": "vp-h1", "day": "2030-05-01",
                          "assignments": {"i1": MANAGER, "i2": MANAGER}})
    assert r.status_code == 422
    r = client.post("/api/service-provider/visit-prep", headers=VET_H(),
                    json={"template_id": tid, "horse_id": "vp-h1", "day": "not-a-day", "assignments": {"i1": MANAGER}})
    assert r.status_code == 422
    assert db.provider_visit_prep_lists.count_documents({}) == 0


def test_an_assignee_who_becomes_a_minor_or_suspended_cannot_record(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = apply(client, template(client)).json()["id"]
    db.users.update_one({"id": MANAGER}, {"$set": {"minor_status": "minor_13_to_17"}})
    assert record(client, MANAGER, "barn_manager", lid, "i1", "done").status_code == 403
    db.users.update_one({"id": MANAGER}, {"$unset": {"minor_status": ""}, "$set": {"account_status": "suspended"}})
    assert record(client, MANAGER, "barn_manager", lid, "i1", "done").status_code == 401   # refused at sign-in


def test_recording_from_another_barn_is_404(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = apply(client, template(client)).json()["id"]
    db.users.insert_one({"id": "vp-far", "barn_id": "vp-far-barn", "role": "barn_manager",
                         "account_status": "active", "role_status": "active"})
    r = client.post(f"/api/horses/vp-h1/visit-prep/{lid}/items/i2",
                    headers={"Authorization": "Bearer " + create_token("vp-far", "barn_manager", "vp-far-barn"),
                             "X-Active-Barn": "vp-far-barn"}, json={"value": "yes"})
    assert r.status_code == 404


def test_badly_formed_stored_items_are_skipped_not_a_500(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.provider_visit_prep_templates.insert_one({"id": "pvpt_bad", "provider_user_id": VET, "name": "Bad",
                                                 "archived": False, "created_at": "2030-01-01",
                                                 "items": [{"key": "i1", "label": "no kind"}, "junk",
                                                           {"key": "i2", "label": "ok", "kind": "reminder"}]})
    r = client.post("/api/service-provider/visit-prep", headers=VET_H(),
                    json={"template_id": "pvpt_bad", "horse_id": "vp-h1", "day": "2030-05-01", "assignments": {}})
    assert r.status_code == 201, r.text
    assert [i["key"] for i in r.json()["reminders"]] == ["i2"]
    assert record(client, OWNER, "horse_owner", r.json()["id"], "i1", "yes").status_code == 404


def test_a_custodian_the_owner_removed_is_fenced_out(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    tid = template(client)
    lid = apply(client, tid).json()["id"]
    db.horses.update_one({"id": "vp-h1"}, {"$set": {"removed_custodian_user_ids": [MANAGER]}})
    mgr = headers(MANAGER, "barn_manager")
    assert client.get("/api/horses/vp-h1/visit-prep", headers=mgr).status_code == 404
    assert record(client, MANAGER, "barn_manager", lid, "i2", "yes").status_code == 404
    assert apply(client, tid).status_code == 403
