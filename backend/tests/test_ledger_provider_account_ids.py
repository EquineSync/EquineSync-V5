"""The horse ledger's service providers carry no provider account id (the lead, 11 Nov 2026, under Providers 4b's
ruling that a decider never reads a provider's account id).

GET /horse-ledger/{id} is read by the horse's owners and the barn's staff, and the FD-27 granted view
(/horses/{id}/ledger-view) by whoever a share reaches. Each gets the provider assignments as they are shown today
(category, notes, dates, status) with the barn's own catalogue entry (provider_id, which the staff editor uses), and
never provider_user_id or any other account id, by the granted view's rule (user_id(s) and any *_user_id(s)).
The owner and staff readers prove this change; the share holder's view already left account ids out
(compose_granted_view), and is checked here so the three readers stay alike.

Real application, normal JWT, test DB; the provider-visits screen contract's world. Unswitched: a fix to a live read."""
from core.provider_dormancy import OWNER_REVOKE_REASON
from test_provider_visits_screen_contract import FREE, MANAGER, OWNER, VET, h, seed

# An assignment as the staff ledger's own routes write it: what the staff form sends, and what the route adds.
SENT = {"category": "vet", "notes": "6-week cycle", "interval_days": 42, "next_due_date": "2026-12-01",
        "last_service_date": "2026-10-20", "is_primary_for_horse": True}
SHOWN = {"id", "horse_id", "barn_id", "provider_id", "status", "created_at", *SENT}


def _account_keys(row):
    return {k for k in row if k in ("user_id", "user_ids") or k.endswith("_user_id") or k.endswith("_user_ids")}


def _assigned(client):
    listed = client.post("/api/horse-ledger/pvs-h1/service-providers", headers=h(MANAGER),
                         json={"category": "vet", "name": "Pvs-Vet", "company": "Cedar Equine Vets", "provider_user_id": VET})
    assert listed.status_code == 200, listed.text
    made = client.post("/api/horse-ledger/pvs-h1/provider-assignments", headers=h(MANAGER),
                       json={"provider_id": listed.json()["id"], **SENT})
    assert made.status_code == 200, made.text
    return listed.json()["id"], made.json()["id"]


def _shared_with_free(client):
    body = {"category": "provider", "purpose": "Second opinion on the lameness", "user_id": FREE}
    reviewed = client.post("/api/horses/pvs-h1/ledger-access/review", headers=h(OWNER), json=body)
    assert reviewed.status_code == 200, reviewed.text
    made = client.post("/api/horses/pvs-h1/ledger-access", headers=h(OWNER),
                       json={**body, "projection_version": reviewed.json()["projection_version"]})
    assert made.status_code == 200, made.text


def _ledger(client, uid):
    got = client.get("/api/horse-ledger/pvs-h1", headers=h(uid))
    assert got.status_code == 200, got.text
    return got.json()["service_providers"]


def _shared_view(client, uid):
    got = client.get("/api/horses/pvs-h1/ledger-view", headers=h(uid))
    assert got.status_code == 200, got.text
    return got.json()["service_providers"]


def test_every_ledger_reader_gets_the_assignments_without_any_account_id(client, isolated_app_database):
    db = isolated_app_database
    seed(db)
    catalogue_id, assignment_id = _assigned(client)
    _shared_with_free(client)
    stored = db.horse_provider_assignments.find_one({"id": assignment_id}, {"_id": 0})
    assert stored["provider_user_id"] == VET   # the record keeps it; only the reads leave it out
    for reader, rows in (("owner", _ledger(client, OWNER)), ("staff", _ledger(client, MANAGER)),
                         ("share holder", _shared_view(client, FREE))):
        mine = next(r for r in rows if r["id"] == assignment_id)
        assert set(mine) == SHOWN, (reader, sorted(set(mine) ^ SHOWN))
        assert mine["provider_id"] == catalogue_id and mine["notes"] == "6-week cycle" and mine["category"] == "vet"
        # every assignment on the horse, including the seeded ones from other writers
        assert len(rows) >= 2, reader
        assert [sorted(_account_keys(r)) for r in rows] == [[] for _ in rows], reader
        assert VET not in {v for r in rows for v in r.values() if isinstance(v, str)}, reader


def test_an_assignment_an_owner_ended_names_no_one_and_a_nested_account_key_goes_too(client, isolated_app_database):
    """Who ended an assignment, and the minor it was ended for, are account ids too: core/provider_dormancy
    (revoke_for_owner) writes both when an owner ends a dormant provider, the second None for an adult owner and a
    minor's id when a guardian acts. And the assignment routes check field names, not what a value holds, so a note
    sent as an object keeps its words and loses any account key inside it."""
    db = isolated_app_database
    seed(db)
    _catalogue_id, assignment_id = _assigned(client)
    # exactly as provider_dormancy.revoke_for_owner ends a dormant provider's assignment for the horse's adult owner
    db.horse_provider_assignments.update_one(
        {"id": "pvs-hpa-pvs-h1", "provider_user_id": VET, "status": "active"},
        {"$set": {"status": "revoked", "revoked_at": "2026-11-10T12:00:00+00:00", "revoked_reason": OWNER_REVOKE_REASON,
                  "revoked_by_user_id": OWNER, "revoked_for_user_id": None}})
    patched = client.patch(f"/api/horse-ledger/pvs-h1/provider-assignments/{assignment_id}", headers=h(MANAGER),
                           json={"notes": {"text": "6-week cycle", "asked_by_user_id": VET, "user_id": VET, "user_ids": [VET],
                                           "seen_by_user_ids": [VET], "seen": [{"by_user_id": VET}]}})
    assert patched.status_code == 200, patched.text
    for reader in (OWNER, MANAGER):
        rows = _ledger(client, reader)
        ended = next(r for r in rows if r["id"] == "pvs-hpa-pvs-h1")
        # the owner side reads its own dormancy reason; barn staff read "Removed", as for a guardian's (#1405)
        assert ended["status"] == "revoked"
        assert ended["revoked_reason"] == (OWNER_REVOKE_REASON if reader == OWNER else "Removed"), reader
        assert not _account_keys(ended) and {OWNER, VET}.isdisjoint(v for v in ended.values() if isinstance(v, str))
        mine = next(r for r in rows if r["id"] == assignment_id)
        assert mine["notes"] == {"text": "6-week cycle", "seen": [{}]}, reader
