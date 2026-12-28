"""FF-46-R006: the service-plan pages (frontend/src/features/servicePlans) are tested against what the routes really
return. This drives the real application, with a normal JWT and a test database, into each state the pages show and
compares each answer's shape with frontend/src/pages/__fixtures__/service_plan_routes.json, which the Jest tests read.
The fixture also keeps the request bodies the routes took, and the Jest tests check the forms build exactly those.
To regenerate after a deliberate change:
  UPDATE_SERVICE_PLAN_FIXTURE=1 python -m pytest backend/tests/test_service_plan_screen_contract.py
"""
import json
import os
import re
from pathlib import Path

import pytest

from test_provider_service_plans import BASE, CO_OWNER, FARRIER, OWNER, STRANGER, day, h, seed
from test_provider_visits_screen_contract import shape

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "frontend" / "src" / "pages" / "__fixtures__" / "service_plan_routes.json"
PROVIDER_LIST = "/api/service-provider/service-plans"


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "service_plans")


def _ok(answer, code=200):
    assert answer.status_code == code, answer.text
    return answer.json()


# The bodies as the pages build them (PlanTermsFields termsBody, PlanPauseForm pauseBody, the decision buttons).
def _offer_body(horse, **over):
    body = {"horse_id": horse,
            "terms": {"service": "Trim and balance", "category": "farrier", "price_cents": 9000, "cadence": "every_6_weeks",
                      "description": "Front shoes reset each visit."},
            "effective_from": day(0), "ends_on": day(20), "continuation": None, "continuation_terms": None}
    return {**body, **over}


def _plan(client, plan_id, uid):
    return _ok(client.get(f"{BASE}/{plan_id}", headers=h(uid)))


def _accept(client, plan, uid=OWNER, number=1):
    compared = _ok(client.get(f"{BASE}/{plan['id']}/versions/{number}/compare", headers=h(uid)))
    body = {"accept": True, "terms_hash": compared["terms_hash"]}
    return compared, body, _ok(client.post(f"{BASE}/{plan['id']}/versions/{number}/decision", headers=h(uid), json=body))


def test_the_pages_fixture_is_what_the_routes_return(client, isolated_app_database):
    db = seed(isolated_app_database)
    db.horses.insert_one({"id": "sp-h3", "barn_id": "sp-barn", "name": "Copper", "owner_id": OWNER})
    db.horse_provider_assignments.insert_one({"id": "sp-a-sp-h3", "horse_id": "sp-h3", "barn_id": "sp-barn",
                                              "provider_user_id": FARRIER, "status": "active", "category": "farrier"})
    captured, sent = {}, {}

    # An offer, as each side reads it, and its comparison (nothing agreed yet).
    sent["offer"] = {**_offer_body("sp-h1"), "operation_id": "sp-offer-operation-1"}   # the screen sends its own id
    offered = _ok(client.post(PROVIDER_LIST, headers=h(FARRIER), json=sent["offer"]), 201)
    # Check Again sends the same body: the answer is the plan already made, and it is the same answer.
    assert _ok(client.post(PROVIDER_LIST, headers=h(FARRIER), json=sent["offer"]), 201) == offered
    captured["offered_provider"] = _plan(client, offered["id"], FARRIER)
    captured["offered_owner_list"] = _ok(client.get("/api/me/service-plans", headers=h(OWNER)))
    captured["compare_offer"], sent["accept"], captured["accepted"] = _accept(client, offered)
    assert captured["compare_offer"]["current_number"] is None
    assert captured["accepted"]["status"]["state"] == "ending_soon"            # a term ending within 30 days

    # A renewal with a change, proposed by the provider, compared and waiting for the owner.
    sent["renewal"] = {**{k: v for k, v in _offer_body("sp-h1").items() if k != "horse_id"},
                       "terms": {**sent["offer"]["terms"], "price_cents": 9500}, "effective_from": day(21),
                       "ends_on": day(200), "supersede": False}
    _ok(client.post(f"{BASE}/{offered['id']}/versions", headers=h(FARRIER), json=sent["renewal"]))
    captured["renewal_owner"] = _plan(client, offered["id"], OWNER)
    captured["compare_renewal"] = _ok(client.get(f"{BASE}/{offered['id']}/versions/2/compare", headers=h(OWNER)))
    assert set(captured["compare_renewal"]["changed"]) == {"price_cents", "ends_on"}

    # A pause the owner proposes from today, which the provider accepts: the plan reads as paused.
    sent["pause"] = {"starts_on": day(0), "expected_return_on": day(14),
                     "effects": {"charges": "reduced", "visits": "made_up_later", "reduced_price_cents": 4500,
                                 "note": "Box rest after the abscess."}, "end_date_effect_days": 7}
    proposed = _ok(client.post(f"{BASE}/{offered['id']}/pauses", headers=h(OWNER), json=sent["pause"]))
    captured["pause_provider"] = _plan(client, offered["id"], FARRIER)
    pause = proposed["pauses"][0]
    sent["pause_accept"] = {"accept": True, "effects_hash": pause["effects_hash"]}
    captured["paused"] = _ok(client.post(f"{BASE}/{offered['id']}/pauses/{pause['id']}/decision", headers=h(FARRIER),
                                         json=sent["pause_accept"]))
    assert captured["paused"]["status"]["state"] == "paused" and captured["paused"]["status"]["pause"]["id"] == pause["id"]
    sent["decline"] = {"accept": False}
    captured["renewal_declined"] = _ok(client.post(f"{BASE}/{offered['id']}/versions/2/decision", headers=h(OWNER),
                                                   json=sent["decline"]))

    # A month-to-month continuation agreed with the term shows as scheduled; ending it on the agreed date stops it.
    cont = _offer_body("sp-h1", ends_on=day(10), continuation="month_to_month",
                       continuation_terms={"price_cents": 8500, "notice_days": 30})
    sent["offer_continuing"] = cont
    continuing = _ok(client.post(PROVIDER_LIST, headers=h(FARRIER), json=cont), 201)
    _, _, captured["continuation_scheduled"] = _accept(client, continuing, uid=CO_OWNER)
    assert captured["continuation_scheduled"]["status"]["state"] == "continuation_scheduled"
    captured["ended_on_date"] = _ok(client.post(f"{BASE}/{continuing['id']}/end", headers=h(OWNER), json={}))
    assert captured["ended_on_date"]["status"]["state"] == "ending_soon"
    assert captured["ended_on_date"]["end_decisions"][0]["side"] == "owner"

    # An offer the owner declines, and a plan a sale ends (only the provider still sees it).
    declined = _ok(client.post(PROVIDER_LIST, headers=h(FARRIER), json=_offer_body("sp-h1", ends_on=None)), 201)
    captured["offer_declined"] = _ok(client.post(f"{BASE}/{declined['id']}/versions/1/decision", headers=h(OWNER),
                                                 json=sent["decline"]))
    sold = _ok(client.post(PROVIDER_LIST, headers=h(FARRIER), json=_offer_body("sp-h3", ends_on=None)), 201)
    _accept(client, sold)
    db.horses.update_one({"id": "sp-h3"}, {"$set": {"owner_id": STRANGER}})
    captured["sold_provider"] = _plan(client, sold["id"], FARRIER)
    assert captured["sold_provider"]["status"]["ended_reason"] == "horse_sold"

    captured["provider_list"] = _ok(client.get(PROVIDER_LIST, headers=h(FARRIER)))
    captured["owner_list"] = _ok(client.get("/api/me/service-plans", headers=h(OWNER)))
    captured["settings"] = _ok(client.get(f"{PROVIDER_LIST}/settings", headers=h(FARRIER)))
    # The page's checkbox sends the opposite of what it read, with the stored range unchanged.
    sent["settings"] = {"offer_to_new_owners": not captured["settings"]["offer_to_new_owners"],
                        "new_owner_range_miles": captured["settings"]["new_owner_range_miles"]}
    captured["settings_saved"] = _ok(client.put(f"{PROVIDER_LIST}/settings", headers=h(FARRIER), json=sent["settings"]))
    assert OWNER not in json.dumps(captured["provider_list"]) and CO_OWNER not in json.dumps(captured["provider_list"])

    recorded = {"responses": captured, "sent": sent}
    if os.environ.get("UPDATE_SERVICE_PLAN_FIXTURE"):
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(recorded, indent=2, sort_keys=True) + "\n")
    stored = json.loads(FIXTURE.read_text())
    assert set(stored["responses"]) == set(captured)
    for name, response in captured.items():
        assert shape(response) == shape(stored["responses"][name]), name
    # The bodies the Jest tests hold the forms to: the same keys and kinds of value as the routes took here. Dates move
    # with the day the fixture was made, so they are compared by shape.
    assert set(stored["sent"]) == set(sent)
    for name, body in sent.items():
        assert shape(body) == shape(stored["sent"][name]), name


def test_the_notice_links_are_the_pages_routes():
    """The server's notices link to /service-provider/service-plans and /me/service-plans (core/provider_service_plans
    _tell_other_side and _sold); both are routes of the app, and each plan opens at /<list>/<id>."""
    core = (ROOT / "backend" / "core" / "provider_service_plans.py").read_text()
    links = set(re.findall(r'"(/(?:service-provider|me)/service-plans)"', core))
    assert links == {"/service-provider/service-plans", "/me/service-plans"}
    app = (ROOT / "frontend" / "src" / "App.js").read_text()
    for link in links:
        assert f'<Route path="{link}"' in app and f'<Route path="{link}/:planId"' in app
