"""FF-46-R008 slice 2: a provider's completed visit goes into the horse's care ledger through Care's writer
(core/care_provider_visits.py), behind PROVIDER_FEATURES=service_closure. Founder answer 31 Oct 2026.
Real application, normal JWT, test DB."""
import pytest

from core.auth import create_token

BARN, OTHER = "vl-barn", "vl-other"
VET, OWNER = "vl-vet", "vl-owner"
ROLES = {VET: "veterinarian", OWNER: "horse_owner"}


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure")


def seed(db):
    db.barns.insert_many([{"id": BARN, "name": "Barn", "status": "active", "timezone": "America/Chicago"},
                          {"id": OTHER, "name": "Other", "status": "active"}])
    for uid, role in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.subscriptions.insert_one({"id": "vl-sub", "owner_user_id": VET, "plan_tier_code": "service_provider_premium",
                                 "status": "active"})
    db.horses.insert_one({"id": "vl-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER})
    db.horse_provider_assignments.insert_one({"id": "vl-hpa", "horse_id": "vl-h1", "barn_id": BARN,
                                              "provider_user_id": VET, "status": "active", "category": "vet"})
    return db


def plan(client):
    out = client.post("/api/service-provider/visits", headers=h(VET),
                      json={"horse_ids": ["vl-h1"], "category": "vet", "service": "Spring vaccines",
                            "timing": {"mode": "day", "day": "2026-10-20"}})
    assert out.status_code == 201, out.text
    return out.json()


def result(client, visit, **over):
    body = {"horse_id": "vl-h1", "outcome": "completed", "service_performed": "EWT and rabies",
            "notes": "Mild swelling expected at the site.", "expected_revision": visit["revision"], **over}
    out = client.post(f"/api/service-provider/visits/{visit['id']}/results", headers=h(VET), json=body)
    assert out.status_code == 200, out.text
    return out.json()


def ledger(client, horse="vl-h1"):
    out = client.get(f"/api/horse-ledger/{horse}/history", headers=h(OWNER))
    assert out.status_code == 200, out.text
    body = out.json()
    items = body if isinstance(body, list) else next((v for v in body.values() if isinstance(v, list)), [])
    return [e for e in items if e.get("entry_type") == "provider_visit"]


def test_a_completed_visit_goes_into_the_care_ledger(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    result(client, visit, remaining_work=None, follow_up_due="2026-11-20")
    entries = ledger(client)
    assert len(entries) == 1, entries
    text = str(entries[0])
    assert "vet" in text and "2026-11-20" in text and "Vl-Vet" in text
    # Nothing the provider typed: not the notes, the service label or what was performed (founder, 31 Oct 13:10Z).
    for typed in ("Mild swelling", "Spring vaccines", "EWT and rabies"):
        assert typed not in text
    assert db.audit_log.count_documents({"action": "provider_visit.ledger_refused"}) == 0


def test_nothing_goes_in_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits")
    seed(isolated_app_database)
    result(client, plan(client))
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,service_closure")
    assert ledger(client) == []


def test_an_unresolved_result_writes_nothing(client, isolated_app_database, on):
    seed(isolated_app_database)
    result(client, plan(client), outcome="deferred", remaining_work="Rabies next week")
    assert ledger(client) == []


def test_a_correction_away_from_completed_takes_the_entry_out_and_a_later_completion_brings_it_back(
        client, isolated_app_database, on):
    db = seed(isolated_app_database)
    visit = plan(client)
    v1 = result(client, visit)
    assert len(ledger(client)) == 1
    v2 = result(client, v1, outcome="partial", remaining_work="Rabies still due", corrects_version=1)
    assert ledger(client) == []
    result(client, v2, outcome="completed", corrects_version=2, service_performed="Rabies given")
    entries = ledger(client)
    assert len(entries) == 1 and "Rabies given" not in str(entries[0])
    assert db.horse_provider_visit_entries.find_one({})["result_version"] == 3


def test_a_retried_result_write_writes_no_second_entry(client, isolated_app_database, on):
    seed(isolated_app_database)
    visit = plan(client)
    result(client, visit, operation_id="vl-op-0001")
    result(client, visit, operation_id="vl-op-0001")        # the same operation replays
    assert len(ledger(client)) == 1


def test_a_visit_made_in_another_barn_is_refused_by_care_and_the_result_stands(client, isolated_app_database, on):
    # The horse has moved since the visit was planned: Care writes only into the visit's own barn.
    db = seed(isolated_app_database)
    visit = plan(client)
    db.provider_visits.update_one({"id": visit["id"]}, {"$set": {"barn_id": OTHER}})
    out = result(client, visit)
    assert out["results"][0]["outcome"] == "completed"
    refused = db.audit_log.find_one({"action": "provider_visit.ledger_refused"})
    assert refused and refused["metadata"]["status"] == 404


def test_the_ledger_date_is_the_day_the_work_was_done(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    result(client, plan(client), performed_on="2026-10-18")
    row = db.horse_provider_visit_entries.find_one({"visit_id": {"$exists": True}})
    assert row["completed_at"] == "2026-10-18T17:00:00+00:00"        # noon in the barn (Chicago, CDT), stored in UTC


def test_the_follow_up_is_the_date_only_and_never_the_providers_own_words(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    result(client, plan(client), outcome="completed", remaining_work="Recheck the left fore heel bulb",
           follow_up_due="2026-12-01")
    row = db.horse_provider_visit_entries.find_one({})
    assert row["follow_up"] == {"due_date": "2026-12-01", "services": []}
    assert "heel bulb" not in str(row) and "heel bulb" not in str(ledger(client))


def test_an_unresolved_first_result_leaves_no_placeholder(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    result(client, plan(client), outcome="deferred", remaining_work="Rabies next week")
    assert db.horse_provider_visit_entries.count_documents({}) == 0


def test_a_failed_ledger_write_keeps_the_result_and_a_replay_heals_it(client, isolated_app_database, on, monkeypatch):
    from core import care_provider_visits as care
    db = seed(isolated_app_database)
    real = care.record_completed_visit
    calls = {"n": 0}

    async def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("database unreachable")
        return await real(*a, **k)
    monkeypatch.setattr(care, "record_completed_visit", flaky)
    visit = plan(client)
    first = result(client, visit, operation_id="vl-op-heal-01")          # 200: the result is saved
    assert first["results"][0]["outcome"] == "completed"
    assert ledger(client) == []
    assert db.audit_log.count_documents({"action": "provider_visit.ledger_failed"}) == 1
    result(client, visit, operation_id="vl-op-heal-01")                  # the replay repeats the ledger write
    assert len(ledger(client)) == 1
