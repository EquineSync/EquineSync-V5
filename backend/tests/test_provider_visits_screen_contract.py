"""The provider's Visits and requests page is tested against what the routes really return (FF-26-R002, R003)

This drives the real application and compares each response's shape with
frontend/src/pages/__fixtures__/provider_visit_routes.json, which the Jest tests read. To regenerate after a
deliberate change:
  UPDATE_PROVIDER_VISITS_FIXTURE=1 python -m pytest backend/tests/test_provider_visits_screen_contract.py
"""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core import provider_visit_requests as vr
from core.auth import create_token

FIXTURE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "__fixtures__" / "provider_visit_routes.json"
BARN = "pvs-barn"
VET, FREE, OWNER, MANAGER = "pvs-vet", "pvs-free", "pvs-owner", "pvs-manager"
ROLES = {VET: "veterinarian", FREE: "farrier", OWNER: "horse_owner", MANAGER: "barn_manager"}
GONE = "pvs-gone"   # a horse whose grant ended after the visit was planned


def shape(value):
    # Every row, not the first: a request's visit_id is null until it is accepted.
    if isinstance(value, dict):
        return {key: shape(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [shape(item) for item in value]
    return type(value).__name__ if value is not None else "null"


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


def later(**kw):
    return (datetime.now(timezone.utc) + timedelta(**kw)).isoformat()


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Cedar Barn", "status": "active", "timezone": "America/Chicago"})
    for uid, role in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.subscriptions.insert_one({"id": "pvs-sub", "owner_user_id": VET, "plan_tier_code": "service_provider_premium",
                                 "status": "active"})
    db.horses.insert_many([{"id": "pvs-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER},
                           {"id": "pvs-h2", "barn_id": BARN, "name": "Comet", "owner_id": OWNER},
                           {"id": GONE, "barn_id": BARN, "name": "Dusty", "owner_id": OWNER}])
    db.horse_provider_assignments.insert_many([
        {"id": f"pvs-hpa-{x}", "horse_id": x, "barn_id": BARN, "provider_user_id": VET, "status": "active",
         "category": "vet"} for x in ("pvs-h1", "pvs-h2", GONE)])
    db.horse_provider_assignments.insert_one({"id": "pvs-hpa-free", "horse_id": "pvs-h1", "barn_id": BARN,
                                              "provider_user_id": FREE, "status": "active", "category": "farrier"})


def ask(client, service, **over):
    body = {"provider_user_id": VET, "horse_ids": ["pvs-h1"], "category": "vet", "service": service,
            "preferred_timing": {"mode": "window", "window_start": later(days=5), "window_end": later(days=5, hours=4)},
            "respond_by": later(days=3), "note": "Please call the barn first.", **over}
    response = client.post("/api/provider-visit-requests", headers=h(OWNER), json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def plan(client, service, timing, horses=("pvs-h1",)):
    response = client.post("/api/service-provider/visits", headers=h(VET), json={
        "horse_ids": list(horses), "category": "vet", "service": service, "timing": timing})
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def world(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits,service_closure,word_sharing,succession,dormancy")
    seed(isolated_app_database)
    return client, isolated_app_database


def test_the_screens_fixture_is_what_the_routes_return(world, monkeypatch):
    client, db = world
    captured = {}
    ask(client, "Spring vaccinations")   # stays open
    ask(client, "Herd check", horse_ids=["pvs-h1", GONE])   # stays open, and the grant on one horse ends
    accepted = ask(client, "Coggins draw", horse_ids=["pvs-h1", "pvs-h2"])
    declined = ask(client, "Dental float", note=None)
    withdrawn = ask(client, "Lameness exam")
    expired = ask(client, "Annual exam")
    db[vr.COLLECTION].update_one({"id": expired}, {"$set": {"respond_by": later(days=-1)}})

    answered = client.post(f"/api/service-provider/visit-requests/{accepted}/accept", headers=h(VET))
    assert answered.status_code == 200, answered.text
    captured["accept"] = answered.json()
    refused = client.post(f"/api/service-provider/visit-requests/{declined}/decline", headers=h(VET),
                          json={"reason": "I'm away that week."})
    assert refused.status_code == 200, refused.text
    captured["decline"] = refused.json()
    assert client.post(f"/api/me/provider-visit-requests/{withdrawn}/withdraw", headers=h(OWNER)).status_code == 200

    plan(client, "Recheck", {"mode": "day", "day": later(days=9)[:10]})
    plan(client, "Farrier consult", {"mode": "exact", "at": later(days=2)})
    moved = plan(client, "Moved visit", {"mode": "day", "day": later(days=12)[:10]})
    assert client.post(f"/api/service-provider/visits/{moved['id']}/reschedule", headers=h(VET), json={
        "timing": {"mode": "day", "day": later(days=14)[:10]}, "reason": "Truck in the shop.",
        "expected_revision": moved["revision"]}).status_code == 200
    partly = plan(client, "Two horses, one seen", {"mode": "day", "day": later(days=-1)[:10]}, ("pvs-h1", GONE))
    recorded = client.post(f"/api/service-provider/visits/{partly['id']}/results", headers=h(VET), json={
        "horse_id": "pvs-h1", "outcome": "partial", "remaining_work": "Second hoof.", "expected_revision": partly["revision"]})
    assert recorded.status_code == 200, recorded.text
    finished = plan(client, "All done", {"mode": "day", "day": later(days=-2)[:10]})
    first_result = client.post(f"/api/service-provider/visits/{finished['id']}/results", headers=h(VET), json={
        "horse_id": "pvs-h1", "outcome": "completed", "expected_revision": finished["revision"]})
    assert first_result.status_code == 200, first_result.text
    corrected = client.post(f"/api/service-provider/visits/{finished['id']}/results", headers=h(VET), json={
        "horse_id": "pvs-h1", "outcome": "completed", "service_performed": "Full exam", "notes": "Sound at the trot.",
        "performed_on": later(days=-2)[:10], "follow_up_due": later(days=30)[:10], "corrects_version": 1,
        "expected_revision": first_result.json()["revision"]})
    assert corrected.status_code == 200, corrected.text
    underway = plan(client, "One of two so far", {"mode": "day", "day": later(days=-2)[:10]}, ("pvs-h1", "pvs-h2"))
    assert client.post(f"/api/service-provider/visits/{underway['id']}/results", headers=h(VET), json={
        "horse_id": "pvs-h1", "outcome": "completed", "expected_revision": underway["revision"]}).status_code == 200
    plan(client, "Never recorded", {"mode": "day", "day": later(days=-3)[:10]})
    called_off = plan(client, "Called off", {"mode": "day", "day": later(days=20)[:10]})
    assert client.post(f"/api/service-provider/visits/{called_off['id']}/cancel", headers=h(VET),
                       json={"reason": "Client moved barns.", "expected_revision": called_off["revision"]}).status_code == 200
    db.horse_provider_assignments.update_one({"id": f"pvs-hpa-{GONE}"}, {"$set": {"status": "revoked"}})

    requests = client.get("/api/service-provider/visit-requests", headers=h(VET))
    visits = client.get("/api/service-provider/visits", headers=h(VET))
    center = client.get("/api/service-provider/operating-center", headers=h(VET))
    assert (requests.status_code, visits.status_code, center.status_code) == (200, 200, 200), center.text
    captured["requests"] = requests.json()
    captured["visits"] = visits.json()
    capabilities = {"client_notes": center.json()["entitlements"]["capabilities"]["client_notes"]}
    captured["center"] = {"shared_horses": [{"id": row["id"], "name": row["name"]} for row in center.json()["shared_horses"]],
                          "entitlements": {"capabilities": capabilities}}

    assert {row["status"] for row in captured["requests"]["items"]} == {"open", "accepted", "declined", "withdrawn", "expired"}
    assert GONE not in {row["id"] for row in captured["center"]["shared_horses"]}
    assert {row["state"] for row in captured["visits"]["items"]} == {
        "planned", "missed", "in_progress", "recorded_with_unresolved", "completed", "cancelled"}
    assert capabilities == {"client_notes": "granted"}

    free = client.get("/api/service-provider/visits", headers=h(FREE))
    assert free.status_code == 403, free.text
    captured["premium_refusal"] = free.json()

    owner = client.get("/api/horses/pvs-h1/provider-visits", headers=h(OWNER))     # what the owner's panel reads
    assert owner.status_code == 200, owner.text
    captured["owner_visits"] = owner.json()
    choices = [row["word_share"] for row in owner.json()["items"]]
    assert any(c["can_share"] for c in choices) and not any(c["shared"] for c in choices)
    staff = client.get("/api/horses/pvs-h1/provider-visits", headers=h(MANAGER))
    assert staff.status_code == 200, staff.text
    captured["staff_visits"] = staff.json()
    assert all("word_share" not in row for row in staff.json()["items"])
    shared = client.post(f"/api/horses/pvs-h1/provider-visits/{finished['id']}/share-words", headers=h(OWNER),
                         json={"result_version": 2, "operation_id": "contract-share"})
    assert shared.status_code == 200, shared.text
    captured["share"] = shared.json()
    captured["owner_visits_shared"] = client.get("/api/horses/pvs-h1/provider-visits", headers=h(OWNER)).json()
    assert any(row["word_share"]["shared"] for row in captured["owner_visits_shared"]["items"])
    ledger = client.get("/api/horse-ledger/pvs-h1/history", headers=h(MANAGER), params={"limit": 50})   # the barn's screen
    assert ledger.status_code == 200, ledger.text
    captured["ledger_history"] = ledger.json()
    assert any((row.get("shared_words") or {}).get("notes") == "Sound at the trot." for row in ledger.json()["items"])
    # Founder 14a: with visit_attribution on, the same two screens read who made each visit and their practice.
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits,service_closure,word_sharing,succession,dormancy,"
                                            "visit_attribution")
    captured["owner_visits_attributed"] = client.get("/api/horses/pvs-h1/provider-visits", headers=h(OWNER)).json()
    assert all("attribution" in row for row in captured["owner_visits_attributed"]["items"])
    captured["ledger_history_attributed"] = client.get("/api/horse-ledger/pvs-h1/history", headers=h(MANAGER),
                                                       params={"limit": 50}).json()
    assert any("attribution" in row for row in captured["ledger_history_attributed"]["items"])
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits,service_closure,word_sharing,succession,dormancy")
    earlier = plan(client, "Comet's check", {"mode": "day", "day": later(days=-4)[:10]}, ("pvs-h2",))   # what the successor will read
    assert client.post(f"/api/service-provider/visits/{earlier['id']}/results", headers=h(VET), json={
        "horse_id": "pvs-h2", "outcome": "completed", "service_performed": "Teeth checked", "notes": "All fine.",
        "expected_revision": earlier["revision"]}).status_code == 200
    db.provider_visit_notes.insert_one({"id": "pvs-note", "provider_user_id": VET, "horse_id": "pvs-h2", "barn_id": BARN, "category": "exam",
                                        "title": "Hoof check", "visit_date": later(days=-4)[:10], "created_at": later(days=-4)})
    db.provider_documents.insert_many([
        {"id": f"pvs-doc-{kind}", "provider_user_id": VET, "horse_id": "pvs-h2", "barn_id": BARN, "status": "uploaded", "kind": kind,
         "title": title, "filename": f"{kind}.pdf", "uploaded_at": later(days=-4), "created_at": later(days=-4)}
        for kind, title in (("vet_report", "Exam report"), ("invoice_attachment", "Invoice 1042"))])
    started = client.post("/api/service-provider/succession", headers=h(VET), json={
        "successor_user_id": FREE, "handover_on": later(days=14)[:10], "note": "Retiring at the end of the month."})
    assert started.status_code == 201, started.text
    handovers = client.get("/api/me/succession-requests", headers=h(OWNER))    # what the owner's handover panel reads
    assert handovers.status_code == 200, handovers.text
    captured["owner_handovers"] = handovers.json()
    assert handovers.json()["items"] and all(row["can_decide"] for row in handovers.json()["items"])
    accepted = next(row for row in handovers.json()["items"] if row["horse_id"] == "pvs-h2")
    decided = client.post(f"/api/me/succession-requests/{accepted['id']}/decision", headers=h(OWNER), json={"decision": "accept"})
    assert decided.status_code == 200, decided.text
    captured["owner_handovers_decided"] = client.get("/api/me/succession-requests", headers=h(OWNER)).json()
    mine = client.get("/api/service-provider/succession", headers=h(VET))    # what the departing provider's panel reads
    assert mine.status_code == 200, mine.text
    captured["provider_succession"] = mine.json()
    assert mine.json()["items"] and {row["status"] for item in mine.json()["items"] for row in item["requests"]} >= {"pending", "accepted"}
    records = client.get("/api/service-provider/succession/horses/pvs-h2/predecessor-records", headers=h(FREE))   # the successor's labelled read
    assert records.status_code == 200, records.text
    captured["predecessor_records"] = records.json()
    assert records.json()["horse_id"] == "pvs-h2" and records.json()["handovers"]
    assert any(handover["visits"] for handover in records.json()["handovers"])   # the predecessor's visits on this horse, labelled as theirs
    [record] = records.json()["handovers"]
    assert any(visit["result"] for visit in record["visits"]) and record["visit_notes"]
    assert [doc["kind"] for doc in record["documents"]] == ["vet_report"]      # owners were told invoices stay the predecessor's
    handed = client.get("/api/service-provider/succession/received", headers=h(FREE))   # which horses the successor's page reads
    assert handed.status_code == 200, handed.text
    captured["received"] = handed.json()
    assert handed.json()["horses"] == [{"id": "pvs-h2", "name": "Comet"}]
    db.users.insert_one({"id": "pvs-quiet", "barn_id": BARN, "role": "farrier", "full_name": "Quinn Farrier", "email": "pvs-quiet@example.invalid",
                         "email_verified": True, "account_status": "active", "role_status": "active", "created_at": later(days=-800)})
    db.horse_provider_assignments.insert_one({"id": "pvs-hpa-quiet", "horse_id": "pvs-h1", "barn_id": BARN, "provider_user_id": "pvs-quiet",
                                              "status": "active", "category": "farrier"})
    db.provider_dormancy.insert_one({"id": "pvs-dormant", "provider_user_id": "pvs-quiet", "provider_name": "Quinn Farrier", "status": "dormant",
                                     "dormant_key": "pvs-quiet", "entered_at": later(days=-2), "horse_ids": ["pvs-h1"]})
    dormant = client.get("/api/me/dormant-providers", headers=h(OWNER), params={"horse_id": "pvs-h1"})   # what the owner's panel reads
    assert dormant.status_code == 200, dormant.text
    captured["dormant_providers"] = dormant.json()
    assert [row["provider_user_id"] for row in dormant.json()["items"]] == ["pvs-quiet"]
    free_center = client.get("/api/service-provider/operating-center", headers=h(FREE))
    assert free_center.status_code == 200, free_center.text
    captured["free_capabilities"] = {"client_notes": free_center.json()["entitlements"]["capabilities"]["client_notes"]}
    captured["successor_center"] = {"handovers_enabled": free_center.json()["handovers_enabled"],
                                    "shared_horses": [{"id": row["id"], "name": row["name"]} for row in free_center.json()["shared_horses"]]}
    assert captured["successor_center"]["handovers_enabled"] is True
    # Founder, 8 Nov 2026: a provider may leave without naming anyone, and owners name one (succession_naming).
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits,service_closure,word_sharing,succession,succession_naming")
    free_mine = client.get("/api/service-provider/succession", headers=h(FREE))   # the START form is offered
    assert free_mine.status_code == 200 and free_mine.json()["can_start"] is True, free_mine.text
    captured["provider_succession_can_start"] = free_mine.json()
    found = client.post("/api/service-provider/succession/provider", headers=h(FREE), json={"email": VET + "@example.invalid"})
    assert found.status_code == 200, found.text
    captured["succession_provider_lookup"] = found.json()                          # what START confirms by name
    gone = client.post("/api/service-provider/succession", headers=h(FREE), json={
        "successor_user_id": None, "handover_on": later(days=21)[:10], "note": None})
    assert gone.status_code == 201, gone.text
    captured["provider_succession_unnamed"] = client.get("/api/service-provider/succession", headers=h(FREE)).json()
    unnamed = client.get("/api/me/succession-requests", headers=h(OWNER), params={"horse_id": "pvs-h1"})
    assert unnamed.status_code == 200, unnamed.text
    captured["owner_handovers_unnamed"] = {"items": [row for row in unnamed.json()["items"] if row["needs_name"]]}
    [waiting] = captured["owner_handovers_unnamed"]["items"]
    assert waiting["can_name"] is True and waiting["horse_id"] == "pvs-h1"
    lookup = client.post(f"/api/me/succession-requests/{waiting['id']}/provider", headers=h(OWNER),
                         json={"email": VET + "@example.invalid"})
    assert lookup.status_code == 200, lookup.text
    captured["owner_provider_lookup"] = lookup.json()                              # what the owner confirms by name
    # Lead, 9 Nov 2026: naming a co-owner of the horse doesn't hand it to them; the other owners name one instead.
    assert client.post(f"/api/service-provider/succession/{gone.json()['id']}/cancel", headers=h(FREE)).status_code == 200
    db.horses.update_one({"id": "pvs-h1"}, {"$addToSet": {"secondary_owner_ids": VET}})
    named = client.post("/api/service-provider/succession", headers=h(FREE), json={
        "successor_user_id": VET, "handover_on": later(days=21)[:10], "note": None})
    assert named.status_code == 201, named.text
    owned = client.get("/api/me/succession-requests", headers=h(OWNER), params={"horse_id": "pvs-h1"})
    assert owned.status_code == 200, owned.text
    captured["owner_handovers_not_handed"] = {"items": [row for row in owned.json()["items"]
                                                        if row["needs_name"] and row["succession_id"] == named.json()["id"]]}
    [not_handed] = captured["owner_handovers_not_handed"]["items"]
    assert not_handed["not_handed_as"] == "owner" and not_handed["named_you"] is False and not_handed["can_name"] is True
    assert captured["free_capabilities"] == {"client_notes": "locked"}

    if os.environ.get("UPDATE_PROVIDER_VISITS_FIXTURE"):
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(captured, indent=2, sort_keys=True) + "\n")
    recorded_routes = json.loads(FIXTURE.read_text())
    assert set(recorded_routes) == set(captured)
    for name, response in captured.items():
        assert shape(response) == shape(recorded_routes[name]), name


def instant(**kw):
    """As the page sends a time: Date.toISOString()."""
    return (datetime.now(timezone.utc) + timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def test_what_the_forms_send_is_what_the_routes_take(world):
    client, db = world
    url = "/api/service-provider/visits"
    body = {"horse_ids": ["pvs-h1", "pvs-h2"], "category": "vet", "service": "Spring shots", "operation_id": "8f14e45f-ceea-4e7d-9a3c-1c2b3d4e5f60",
            "timing": {"mode": "window", "window_start": instant(days=4), "window_end": instant(days=4, hours=2)}}
    first = client.post(url, headers=h(VET), json=body)
    assert first.status_code == 201, first.text
    again = client.post(url, headers=h(VET), json=body)   # a lost response, sent again
    assert again.json()["id"] == first.json()["id"]
    assert db.provider_visits.count_documents({"provider_user_id": VET}) == 1
    visit = first.json()

    moved = client.post(f"{url}/{visit['id']}/reschedule", headers=h(VET), json={
        "timing": {"mode": "exact", "at": instant(days=5)}, "reason": None, "expected_revision": visit["revision"]})
    assert moved.status_code == 200, moved.text
    assert moved.json()["timing"]["mode"] == "exact"
    stale = client.post(f"{url}/{visit['id']}/cancel", headers=h(VET), json={"reason": None, "expected_revision": visit["revision"]})
    assert stale.status_code == 409   # the page shows the server's words and reloads

    done = client.post(f"{url}/{visit['id']}/results", headers=h(VET), json={
        "horse_id": "pvs-h1", "outcome": "completed", "expected_revision": moved.json()["revision"]})
    assert done.status_code == 200, done.text
    locked = done.json()
    for action, extra in (("reschedule", {"timing": {"mode": "day", "day": later(days=9)[:10]}}), ("cancel", {})):
        refused = client.post(f"{url}/{visit['id']}/{action}", headers=h(VET), json={**extra, "expected_revision": locked["revision"]})
        assert refused.status_code == 409, action   # so the page offers neither once a result is in


def test_a_result_is_what_the_form_sends_and_a_correction_names_what_it_corrects(world):
    client, db = world
    visit = plan(client, "Exam", {"mode": "day", "day": later(days=-1)[:10]}, ("pvs-h1", "pvs-h2"))
    url = f"/api/service-provider/visits/{visit['id']}/results"
    blank = {"performed_on": None, "follow_up_due": None, "service_performed": None, "notes": None, "remaining_work": None,
             "corrects_version": None, "operation_id": "11111111-2222-3333-4444-555555555555"}

    unresolved = client.post(url, headers=h(VET), json={**blank, "horse_id": "pvs-h1", "outcome": "partial", "expected_revision": visit["revision"]})
    assert unresolved.status_code == 422   # so the form asks for what still needs doing

    saved = client.post(url, headers=h(VET), json={**blank, "horse_id": "pvs-h1", "outcome": "partial", "remaining_work": "Second hoof.", "expected_revision": visit["revision"]})
    assert saved.status_code == 200, saved.text
    again = client.post(url, headers=h(VET), json={**blank, "horse_id": "pvs-h1", "outcome": "partial", "remaining_work": "Second hoof.", "expected_revision": visit["revision"]})
    assert len(again.json()["result_history"]) == 1   # a lost response, sent again
    row = saved.json()

    second = {**blank, "operation_id": "11111111-2222-3333-4444-666666666666", "horse_id": "pvs-h1", "outcome": "completed", "expected_revision": row["revision"]}
    assert client.post(url, headers=h(VET), json=second).status_code == 409   # a result is only ever corrected by name
    fixed = client.post(url, headers=h(VET), json={**second, "corrects_version": 1})
    assert fixed.status_code == 200, fixed.text
    assert [r["version"] for r in fixed.json()["result_history"]] == [1, 2]   # the earlier one is kept
    assert fixed.json()["results"][0]["version"] == 2

    stale = {**blank, "operation_id": "11111111-2222-3333-4444-777777777777", "horse_id": "pvs-h2", "outcome": "completed", "expected_revision": row["revision"]}
    assert client.post(url, headers=h(VET), json=stale).status_code == 409

    db.horse_provider_assignments.update_one({"id": "pvs-hpa-pvs-h1"}, {"$set": {"status": "revoked"}})
    lost = client.post(url, headers=h(VET), json={**second, "operation_id": "11111111-2222-3333-4444-888888888888", "corrects_version": 2, "expected_revision": fixed.json()["revision"]})
    assert lost.status_code in (403, 404), lost.text   # so the page offers no correction once the horse has gone


def test_what_the_form_says_about_who_reads_a_result_is_true(world):
    client, _ = world
    visit = plan(client, "Exam", {"mode": "day", "day": later(days=-1)[:10]})
    worked, due = later(days=-1)[:10], later(days=30)[:10]
    saved = client.post(f"/api/service-provider/visits/{visit['id']}/results", headers=h(VET), json={
        "horse_id": "pvs-h1", "outcome": "partial", "notes": "Typed note", "service_performed": "Typed service", "remaining_work": "Typed remainder",
        "performed_on": worked, "follow_up_due": due, "expected_revision": visit["revision"]})
    assert saved.status_code == 200, saved.text
    corrected = client.post(f"/api/service-provider/visits/{visit['id']}/results", headers=h(VET), json={
        "horse_id": "pvs-h1", "outcome": "partial", "notes": "Better note", "remaining_work": "Typed remainder", "performed_on": worked,
        "follow_up_due": due, "corrects_version": 1, "expected_revision": saved.json()["revision"]})
    assert corrected.status_code == 200, corrected.text
    words = ("Typed note", "Typed service", "Typed remainder")

    owner = client.get("/api/horses/pvs-h1/provider-visits", headers=h(OWNER))
    assert all(word in owner.text for word in words)   # "the earlier result is kept, and the owner can still read it"
    assert "Better note" in owner.text

    staff = client.get("/api/horses/pvs-h1/provider-visits", headers=h(MANAGER))
    assert staff.status_code == 200, staff.text
    assert not any(word in staff.text for word in (*words, "Better note"))
    seen = next(row for row in staff.json()["items"] if row["id"] == visit["id"])["result"]   # "barn staff see the outcome and dates"
    assert (seen["outcome"], seen["performed_on"], seen["follow_up_due"]) == ("partial", worked, due)


def test_a_lost_horse_blocks_moving_a_visit_but_not_cancelling_it(world):
    client, db = world
    visit = plan(client, "Lost a horse", {"mode": "day", "day": later(days=9)[:10]}, ("pvs-h1", GONE))
    db.horse_provider_assignments.update_one({"id": f"pvs-hpa-{GONE}"}, {"$set": {"status": "revoked"}})
    moved = client.post(f"/api/service-provider/visits/{visit['id']}/reschedule", headers=h(VET), json={
        "timing": {"mode": "day", "day": later(days=10)[:10]}, "expected_revision": visit["revision"]})
    assert moved.status_code in (403, 404), moved.text
    cancelled = client.post(f"/api/service-provider/visits/{visit['id']}/cancel", headers=h(VET), json={"expected_revision": visit["revision"]})
    assert cancelled.status_code == 200, cancelled.text


def test_a_reason_stays_with_the_provider(world):
    """The forms say only the provider sees these words."""
    client, _ = world
    moved = plan(client, "Moved", {"mode": "day", "day": later(days=9)[:10]})
    assert client.post(f"/api/service-provider/visits/{moved['id']}/reschedule", headers=h(VET), json={
        "timing": {"mode": "day", "day": later(days=10)[:10]}, "reason": "Private reason one", "expected_revision": moved["revision"]}).status_code == 200
    gone = plan(client, "Gone", {"mode": "day", "day": later(days=9)[:10]})
    assert client.post(f"/api/service-provider/visits/{gone['id']}/cancel", headers=h(VET), json={
        "reason": "Private reason two", "expected_revision": gone["revision"]}).status_code == 200
    mine = client.get("/api/service-provider/visits", headers=h(VET)).text
    assert "Private reason one" in mine and "Private reason two" in mine
    for reader in (OWNER, MANAGER):
        read = client.get("/api/horses/pvs-h1/provider-visits", headers=h(reader))
        assert read.status_code == 200, read.text
        items = {row["id"]: row for row in read.json()["items"]}
        assert {moved["id"], gone["id"]} <= set(items), reader   # they read the visits, just not the words
        assert items[moved["id"]]["rescheduled"] is True
        assert "Private reason" not in read.text


def test_a_free_plan_provider_keeps_the_request_list_the_page_shows_them(world):
    """The page offers Decline to someone the visit list refuses, so that has to be true of the routes."""
    client, _ = world
    assert client.get("/api/service-provider/visits", headers=h(FREE)).json()["detail"]["code"] == "premium_required"
    response = client.post("/api/provider-visit-requests", headers=h(OWNER), json={
        "provider_user_id": FREE, "horse_ids": ["pvs-h1"], "category": "farrier", "service": "Trim",
        "preferred_timing": {"mode": "day", "day": later(days=5)[:10]}, "respond_by": later(days=3)})
    assert response.status_code == 201, response.text
    rid = response.json()["id"]
    assert [row["id"] for row in client.get("/api/service-provider/visit-requests", headers=h(FREE)).json()["items"]] == [rid]
    assert client.post(f"/api/service-provider/visit-requests/{rid}/accept", headers=h(FREE)).status_code == 403
    declined = client.post(f"/api/service-provider/visit-requests/{rid}/decline", headers=h(FREE), json={"reason": "Booked."})
    assert declined.status_code == 200, declined.text


def test_the_notice_paths_are_mounted_on_the_page():
    app = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "App.js").read_text()
    for path in ("/service-provider/visits", "/service-provider/visit-requests"):
        assert f'<Route path="{path}" element={{permit(<ProviderVisits />, ROLE_DASHBOARD_ROLES.serviceProvider)}} />' in app
    # Handover notices sent before they linked to the horse's page.
    assert '<Route path="/providers/succession-requests" element={<Navigate to="/my-horses" replace />} />' in app
    assert '<Route path="/providers/dormant" element={<Navigate to="/my-horses" replace />} />' in app
    # Where a dormant provider's welcome-back notice lands them.
    assert '<Route path="/dashboard/service-provider" element={permit(<ServiceProviderDashboard />, ROLE_DASHBOARD_ROLES.serviceProvider)} />' in app
    # Where a handover's acceptance notice lands the successor (core/provider_succession.py _notify default link).
    assert '<Route path="/service-provider/horses" element={permit(<ProviderHorses />, ROLE_DASHBOARD_ROLES.serviceProvider)} />' in app
