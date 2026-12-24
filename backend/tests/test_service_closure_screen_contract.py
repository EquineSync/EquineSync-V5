"""FF-46-R008: the owner side's Service & Payment view on a provider visit (frontend/src/features/serviceClosure) is
tested against what the routes really return. This drives the real application, with a normal JWT and a test
database, into each state the view shows and compares each answer's shape with
frontend/src/pages/__fixtures__/service_closure_routes.json, which the Jest tests read. The fixture also keeps the
request body the question route took, and the Jest tests check the form builds exactly that.
To regenerate after a deliberate change:
  UPDATE_SERVICE_CLOSURE_FIXTURE=1 python -m pytest backend/tests/test_service_closure_screen_contract.py
"""
import json
import os
from pathlib import Path

import pytest

from test_provider_service_closure import GUARD, KID, OWNER, VET, VISIT, h, seed
from test_provider_visits_screen_contract import shape

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "frontend" / "src" / "pages" / "__fixtures__" / "service_closure_routes.json"


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "service_closure,provider_visits,disputes")


def _ok(answer, code=200):
    assert answer.status_code == code, answer.text
    return answer.json()


def _closure(client, uid, horse="sc-h1"):
    return _ok(client.get(f"/api/horses/{horse}/provider-visits/{VISIT}/closure", headers=h(uid)))


def test_the_views_fixture_is_what_the_routes_return(client, isolated_app_database):
    db = seed(isolated_app_database)
    captured, sent = {}, {}

    # The visit rows the panel lists: the owner may complain about this visit; the guardian of a minor owner may not
    # (the dispute intake has no guardian path), so the view offers them a question and no concern.
    captured["owner_visits"] = _ok(client.get("/api/horses/sc-h1/provider-visits", headers=h(OWNER)))
    captured["guardian_visits"] = _ok(client.get("/api/horses/sc-h2/provider-visits", headers=h(GUARD)))
    owner_row = next(v for v in captured["owner_visits"]["items"] if v["id"] == VISIT)
    guardian_row = next(v for v in captured["guardian_visits"]["items"] if v["id"] == VISIT)
    assert owner_row["can_complain"] is True and not guardian_row.get("can_complain")
    captured["owner_disputes"] = _ok(client.get("/api/disputes", headers=h(OWNER), params={"limit": 200}))   # LIST_LIMIT, as the screen reads

    # Service and money side by side, through each money state; the service stays closed throughout.
    captured["closure_open"] = _closure(client, OWNER)
    assert captured["closure_open"]["service"]["closed"] is True and captured["closure_open"]["money"]["state"] == "open"
    db.provider_invoices.update_one({"id": "pinv_sc1"}, {"$set": {"settlement_status": "processing"}})
    captured["closure_processing"] = _closure(client, OWNER)
    assert captured["closure_processing"]["money"]["state"] == "processing"
    db.provider_invoices.update_one({"id": "pinv_sc1"}, {"$set": {"status": "paid", "paid_at": "2026-10-22T09:00:00+00:00"},
                                                         "$unset": {"settlement_status": ""}})
    captured["closure_settled"] = _closure(client, OWNER)
    assert captured["closure_settled"]["money"]["state"] == "settled"
    db.provider_invoices.delete_many({})
    captured["closure_not_invoiced"] = _closure(client, OWNER)
    assert captured["closure_not_invoiced"]["money"] == {"state": "not_invoiced", "invoices": []}

    # A guardian reads the minor's horse: acting for the minor, and Pip's part of the visit is not closed.
    captured["closure_guardian"] = _closure(client, GUARD, horse="sc-h2")
    assert captured["closure_guardian"]["acting_for"] == KID and captured["closure_guardian"]["service"]["closed"] is False

    # The question as the view sends it (the text trimmed), and the server's own words for an empty one.
    sent["question"] = {"text": "Was the booster included?"}
    captured["question"] = _ok(client.post(f"/api/horses/sc-h1/provider-visits/{VISIT}/question", headers=h(OWNER),
                                           json=sent["question"]))
    assert db.messages.find_one({"id": captured["question"]["message_id"]})["to_user_id"] == VET
    empty = client.post(f"/api/horses/sc-h1/provider-visits/{VISIT}/question", headers=h(OWNER), json={"text": "   "})
    assert empty.status_code == 422
    captured["question_empty"] = {"status": empty.status_code, "detail": empty.json()["detail"]}

    recorded = {"responses": captured, "sent": sent}
    if os.environ.get("UPDATE_SERVICE_CLOSURE_FIXTURE"):
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(recorded, indent=2, sort_keys=True) + "\n")
    stored = json.loads(FIXTURE.read_text())
    assert set(stored["responses"]) == set(captured)
    for name, response in captured.items():
        assert shape(response) == shape(stored["responses"][name]), name
    assert stored["responses"]["question_empty"]["detail"] == captured["question_empty"]["detail"]
    assert stored["sent"] == sent
