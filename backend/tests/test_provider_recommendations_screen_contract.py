"""The Recommendations from providers panel (frontend/src/components/ProviderRecommendationsPanel.jsx) is tested against
what the 4b and 4c routes really return. This drives the real application into each state the panel shows and compares each
response's shape with frontend/src/pages/__fixtures__/provider_recommendation_routes.json, which the Jest tests read.
To regenerate after a deliberate change:
  UPDATE_PROVIDER_RECOMMENDATIONS_FIXTURE=1 python -m pytest backend/tests/test_provider_recommendations_screen_contract.py
"""
import json
import os
from pathlib import Path

import pytest

from test_provider_visits_screen_contract import MANAGER, OWNER, VET, h, seed, shape

FIXTURE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "__fixtures__" / "provider_recommendation_routes.json"
MINE = "/api/service-provider/recommendations"


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_recommendations")


def _made(client, kind, **over):
    body = {"horse_id": "pvs-h1", "kind": kind, "text": f"{kind.title()} as discussed at the visit.", **over}
    made = client.post(MINE, headers=h(VET), json=body)
    assert made.status_code == 201, made.text
    return made.json()["id"]


def _decide(client, rid, side, decision, uid, explanation=None):
    body = {"side": side, "decision": decision, **({"explanation": explanation} if explanation else {})}
    done = client.post(f"/api/provider-recommendations/{rid}/decide", headers=h(uid), json=body)
    assert done.status_code == 200, done.text
    return done.json()


def _list(client, side, uid):
    got = client.get("/api/horses/pvs-h1/provider-recommendations", headers=h(uid), params={"side": side})
    assert got.status_code == 200, got.text
    return got.json()


def test_the_panels_fixture_is_what_the_routes_return(client, isolated_app_database):
    db = isolated_app_database
    seed(db)
    db.provider_branding.insert_one({"provider_user_id": VET, "business_name": "Cedar Equine Vets"})
    medication = _made(client, "medication", medication={"name": "Bute", "dosage": "1 g", "frequency": "twice daily",
                                                         "start_date": "2026-11-10"})
    _made(client, "turnout")
    feed = _made(client, "feed")
    exercise = _made(client, "exercise")
    captured = {"owner_open": _list(client, "owner", OWNER), "management_open": _list(client, "management", MANAGER)}
    captured["decided_by_owner"] = _decide(client, medication, "owner", "accept", OWNER)
    _decide(client, feed, "management", "decline", MANAGER, "Ask us first; she's on the hay plan.")
    _decide(client, exercise, "owner", "accept", OWNER)
    captured["owner_after"] = _list(client, "owner", OWNER)
    captured["management_after"] = _list(client, "management", MANAGER)

    by_status = {}
    for row in captured["owner_after"]["items"]:
        by_status.setdefault(row["status"], []).append(row)
    assert {r["kind"] for r in by_status["open"]} == {"medication", "turnout"}
    waiting = next(r for r in captured["management_after"]["items"] if r["kind"] == "medication")
    assert waiting["owner_decision"]["decision"] == "accepted" and waiting["can_decide"] is True
    assert waiting["created_by_org"] == "Cedar Equine Vets" and waiting["medication"]["start_date"] == "2026-11-10"
    assert by_status["declined"][0]["decline_explanation"] == "Ask us first; she's on the hay plan."
    assert by_status["accepted"][0]["kind"] == "exercise" and by_status["accepted"][0]["barn_decides"] is False
    assert {r["kind"] for r in captured["management_after"]["items"]} == {"medication", "turnout", "feed"}
    # 4c: once both sides accept the medication, management may add it to the barn's medication list
    _decide(client, medication, "management", "accept", MANAGER)
    captured["management_can_order"] = _list(client, "management", MANAGER)
    assert next(r for r in captured["management_can_order"]["items"] if r["id"] == medication)["can_order"] is True
    ordered = client.post(f"/api/provider-recommendations/{medication}/order", headers=h(MANAGER), json={"route": "oral"})
    assert ordered.status_code == 200, ordered.text
    captured["ordered"] = ordered.json()
    captured["management_ordered"] = _list(client, "management", MANAGER)
    assert next(r for r in captured["management_ordered"]["items"] if r["id"] == medication)["order"]["id"]

    if os.environ.get("UPDATE_PROVIDER_RECOMMENDATIONS_FIXTURE"):
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(captured, indent=2, sort_keys=True) + "\n")
    recorded = json.loads(FIXTURE.read_text())
    assert set(recorded) == set(captured)
    for name, response in captured.items():
        assert shape(response) == shape(recorded[name]), name


def test_the_panel_is_mounted_for_each_side():
    root = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages"
    assert 'side="owner"' in (root / "OwnerCareLedger.jsx").read_text()
    staff = (root / "HorseProfile.jsx").read_text()
    assert 'side="management"' in staff
    assert 'side="owner"' in staff   # a barn owner or trainer who owns the horse decides as the owner side here
