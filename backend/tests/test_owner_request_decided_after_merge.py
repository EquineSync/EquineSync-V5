"""FF-06-R005 with C81 (the lead, 12 Nov 2026): an owner's pending request on a profile merged into another is decided on
the kept horse. The merge run moves it there (core/horse_merge_registry lists service_requests under MOVES), barn
management resolves it on the kept horse, and the same call on the merged profile is refused, never a silent success.

Real application, normal JWT, test DB; the request is raised and the merge made through their own routes."""
from __future__ import annotations

import pytest

from core import hlc_features
from core.auth import create_token

BARN = "barn_ormerge"


def _headers(uid, role):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}", "X-Active-Barn": BARN}


ADMIN = ("orm_admin", "admin")
OWNER = ("orm_owner", "horse_owner")


@pytest.fixture(autouse=True)
def moves_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "Owner Request Merge", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                           "email_verified": True, "account_status": "active", "role_status": "active",
                           "minor_status": "adult"} for uid, role in (ADMIN, OWNER)])
    db.horses.insert_many([{"id": "h_kept", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": OWNER[0]},
                           {"id": "h_dup", "barn_id": BARN, "name": "comet", "status": "active", "owner_id": OWNER[0]}])


def _merge_and_finish(client):
    version = client.get("/api/horses/h_kept/merge-preview?source_horse_id=h_dup", headers=_headers(*ADMIN)).json()["version"]
    merged = client.post("/api/horses/h_kept/merge", headers=_headers(*ADMIN),
                         json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": version})
    assert merged.status_code == 200, merged.text
    run = merged.json()["run"]
    for _ in range(20):
        if run["state"] != "running":
            break
        run = client.post(f"/api/horses/h_kept/merge-runs/{run['id']}/continue", headers=_headers(*ADMIN)).json()
    assert run["state"] == "completed", run


def test_a_pending_owner_request_is_decided_on_the_kept_horse_and_refused_on_the_merged_profile(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    asked = client.post("/api/horse-ledger/h_dup/owner-service-requests", headers=_headers(*OWNER),
                        json={"request_type": "question", "message": "Is she eating well?"})
    assert asked.status_code == 200, asked.text
    request = db.service_requests.find_one({"id": asked.json()["id"]}, {"_id": 0})
    assert request and request["horse_id"] == "h_dup" and request["status"] == "new"

    _merge_and_finish(client)
    moved = db.service_requests.find_one({"id": request["id"]}, {"_id": 0})
    assert moved["horse_id"] == "h_kept" and moved["status"] == "new"   # the run moved it, undecided
    assert db.service_requests.count_documents({"id": request["id"]}) == 1   # moved, not copied
    assert db.service_requests.count_documents({"horse_id": "h_dup", "source": "owner_care_ledger"}) == 0

    on_the_old = client.patch(f"/api/horse-ledger/h_dup/owner-service-requests/{request['id']}", headers=_headers(*ADMIN),
                              json={"status": "resolved", "staff_note": "Eating well."})
    assert on_the_old.status_code == 409, on_the_old.text
    assert on_the_old.json()["detail"] == {"code": "horse_merged",
                                           "message": "This profile was merged into Comet; make the change there."}
    assert db.service_requests.find_one({"id": request["id"]}, {"_id": 0}) == moved   # nothing changed

    decided = client.patch(f"/api/horse-ledger/h_kept/owner-service-requests/{request['id']}", headers=_headers(*ADMIN),
                           json={"status": "resolved", "staff_note": "Eating well."})
    assert decided.status_code == 200, decided.text
    after = db.service_requests.find_one({"id": request["id"]}, {"_id": 0})
    assert after["status"] == "resolved" and after["resolved_by_user_id"] == ADMIN[0] and after["horse_id"] == "h_kept"
    assert after["staff_note"] == "Eating well." and db.service_requests.count_documents({"id": request["id"]}) == 1
