"""G1 WS-E incidents and welfare (ES-FEAT-INCIDENT-004, -005, -011, -012, -013):
structured medication-error and loose-horse facts, emergency contacts on the
incident, escalation that tells the managers, append-only hashed evidence,
and a seal. In-process."""
from __future__ import annotations

from core.auth import create_token

BARN = "barn_e1"


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "E1 Barn", "status": "active"})
    for uid, role, name in (("e1_admin", "admin", "Ada Admin"), ("e1_mgr", "barn_manager", "Max Manager"), ("e1_groom", "groom", "Gus Groom")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "status": "active"})
    db.emergency_contacts.insert_many([
        {"id": "ec_vet", "barn_id": BARN, "data": {"person_name": "Dr Vet", "relationship": "vet", "phone": "555-0200", "priority": 2}},
        {"id": "ec_owner", "barn_id": BARN, "data": {"person_name": "Olive Owner", "relationship": "owner", "phone": "555-0100", "priority": 1, "horse_name": "Comet"}},
        {"id": "ec_other", "barn_id": BARN, "data": {"person_name": "Someone Else", "phone": "555-0300", "priority": 1, "horse_name": "Star"}},
        {"id": "ec_farrier", "barn_id": BARN, "data": {"person_name": "Fay Farrier", "relationship": "farrier", "phone": "555-0400", "priority": 1}},
        {"id": "ec_elsewhere", "barn_id": "barn_other", "data": {"person_name": "Not Ours", "phone": "555-0900", "priority": 1}},
    ])


def test_structured_types_contacts_escalation_evidence_and_seal(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin, groom = _headers("e1_admin", "admin"), _headers("e1_groom", "groom")
    base = {"horse_id": "h_comet", "title": "Comet loose in the lane", "description": "Jumped the gate.", "severity": "severe", "occurred_at": "2026-09-23T06:10:00Z"}

    # structured facts are required for the two types
    assert client.post("/api/incidents", headers=groom, json={**base, "type": "loose_horse"}).status_code == 422
    assert client.post("/api/incidents", headers=groom, json={**base, "type": "medication_error", "medication_error": {"medication_name": "Bute"}}).status_code == 422
    med = client.post("/api/incidents", headers=groom, json={**base, "type": "medication_error", "title": "Double bute", "medication_error": {"medication_name": "Bute", "dose_given": "2 g", "dose_expected": "1 g", "route": "oral"}})
    assert med.status_code == 200, med.text
    loose = client.post("/api/incidents", headers=groom, json={**base, "type": "loose_horse", "loose_horse": {"last_seen_location": "Back lane", "containment": "loose"}})
    assert loose.status_code == 200, loose.text
    iid = loose.json()["id"]
    assert loose.json()["status"] == "open" and loose.json()["escalations"] == []

    # who to call: Comet's own contact first, then the barn-wide ones by priority; Star's and the other barn's never
    detail = client.get(f"/api/incidents/{iid}", headers=groom)
    assert detail.status_code == 200, detail.text
    assert [(c["id"], c["scope"]) for c in detail.json()["emergency_contacts"]] == [("ec_owner", "horse"), ("ec_farrier", "barn"), ("ec_vet", "barn")]

    # escalation: a level is required to be known; managers are told, not the escalating groom
    assert client.post(f"/api/incidents/{iid}/escalate", headers=groom, json={"level": "police"}).status_code == 422
    esc = client.post(f"/api/incidents/{iid}/escalate", headers=groom, json={"level": "vet", "note": "Cut on the near fore"})
    assert esc.status_code == 200, esc.text
    assert esc.json()["status"] == "escalated" and esc.json()["escalation_level"] == "vet" and esc.json()["managers_notified"] == 2
    assert esc.json()["escalations"][0]["by_name"] == "Gus Groom" and esc.json()["escalations"][0]["note"] == "Cut on the near fore"
    told = list(db.notifications.find({"event_type": "incident.escalated", "event_id": iid}))
    assert sorted(n["user_id"] for n in told) == ["e1_admin", "e1_mgr"]
    assert db.audit_log.count_documents({"action": "incident.escalated", "resource_id": iid}) == 1

    # evidence is append-only and hashed; a bad link is refused; there is no delete route
    assert client.post(f"/api/incidents/{iid}/evidence", headers=groom, json={"kind": "link", "url": "ftp://x"}).status_code == 422
    e1 = client.post(f"/api/incidents/{iid}/evidence", headers=groom, json={"kind": "statement", "text": "Saw him jump the gate at 6:10"})
    e2 = client.post(f"/api/incidents/{iid}/evidence", headers=groom, json={"kind": "link", "url": "https://photos.example/gate.jpg"})
    assert e1.status_code == 200 and e2.status_code == 200
    assert len(e1.json()["sha256"]) == 64 and e1.json()["recorded_by_name"] == "Gus Groom"
    assert client.delete(f"/api/incidents/{iid}/evidence/{e1.json()['id']}", headers=admin).status_code in (404, 405)

    # a groom cannot resolve or preserve; a manager seals the evidence as it stands
    assert client.post(f"/api/incidents/{iid}/preserve", headers=groom).status_code == 403
    assert client.post(f"/api/incidents/{iid}/resolve", headers=groom, json={"resolution": "x"}).status_code == 403
    sealed = client.post(f"/api/incidents/{iid}/preserve", headers=admin)
    assert sealed.status_code == 200, sealed.text
    assert sealed.json()["preserved_evidence_count"] == 2 and sealed.json()["preserved_evidence_ids"] == [e1.json()["id"], e2.json()["id"]]
    assert len(sealed.json()["preserved_chain_sha256"]) == 64
    assert client.post(f"/api/incidents/{iid}/preserve", headers=admin).status_code == 409
    # later evidence is still accepted and sits outside the seal
    e3 = client.post(f"/api/incidents/{iid}/evidence", headers=admin, json={"kind": "statement", "text": "Vet report received"})
    assert e3.status_code == 200
    after = client.get(f"/api/incidents/{iid}", headers=admin).json()
    assert [e["id"] for e in after["evidence"]] == [e1.json()["id"], e2.json()["id"], e3.json()["id"]] and e3.json()["id"] not in after["preserved_evidence_ids"]

    # resolution needs text; a resolved incident is not escalated again
    assert client.post(f"/api/incidents/{iid}/resolve", headers=admin, json={"resolution": " "}).status_code == 422
    done = client.post(f"/api/incidents/{iid}/resolve", headers=admin, json={"resolution": "Caught in the lane; vet stitched the cut."})
    assert done.status_code == 200 and done.json()["status"] == "resolved" and done.json()["resolved_by_name"] == "Ada Admin"
    assert client.post(f"/api/incidents/{iid}/escalate", headers=admin, json={"level": "owner"}).status_code == 409
    assert client.post(f"/api/incidents/{iid}/resolve", headers=admin, json={"resolution": "again"}).status_code == 409
    # the list carries the lifecycle
    listed = {r["id"]: r for r in client.get("/api/incidents", headers=groom).json()}
    assert listed[iid]["status"] == "resolved" and listed[iid]["preserved_at"] and listed[med.json()["id"]]["medication_error"]["dose_given"] == "2 g"
