"""FF-46-R003 C3: the inquiry form and waiting queue on the openings page
(frontend/src/pages/ServiceOpeningInquiries.jsx) are tested against what the routes really return. This drives the
real application, with a normal JWT and a test database, and compares each answer's shape with
frontend/src/pages/__fixtures__/service_opening_routes.json, which the Jest tests read. The fixture also keeps the
request bodies the interest route took, and the Jest tests check the form builds exactly those.
To regenerate after a deliberate change:
  UPDATE_SERVICE_OPENING_FIXTURE=1 python -m pytest backend/tests/test_service_opening_screen_contract.py
"""
import json
import os
from pathlib import Path

from test_provider_visits_screen_contract import shape
from test_service_openings import MGR, enabled, opening, seed  # noqa: F401  (enabled is a fixture)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "frontend" / "src" / "pages" / "__fixtures__" / "service_opening_routes.json"


def _ok(answer, code=200):
    assert answer.status_code == code, answer.text
    return answer.json()


def test_the_inquiry_fixture_is_what_the_routes_return(client, isolated_app_database, enabled):  # noqa: F811
    db = seed(isolated_app_database)
    # A rider always has a name: the rider form requires full_name (routes/care.py RiderIn).
    db.riders.update_one({"id": "so-r-adult"}, {"$set": {"full_name": "Synthetic Rider"}})
    captured, sent = {}, {}

    oid = _ok(opening(client), 201)["id"]
    captured["list"] = _ok(client.get("/api/service-openings", headers=MGR()))
    captured["detail_empty"] = _ok(client.get(f"/api/service-openings/{oid}", headers=MGR()))
    # The pickers read the barn's own horses and riders.
    captured["horses"] = _ok(client.get("/api/horses", headers=MGR()))
    # By id: the route sorts by created_at, which these seeded rows don't have, so its own order isn't fixed.
    captured["riders"] = sorted(_ok(client.get("/api/riders", headers=MGR())), key=lambda row: row["id"])
    assert [row["id"] for row in captured["horses"]] == ["so-h1"]
    assert "Synthetic Rider" in [row.get("full_name") for row in captured["riders"]]

    # Everything the form can send, then a name alone, as the form sends it with nothing else filled in.
    sent["full"] = {"contact_name": "Synthetic Full Inquiry", "contact_email": "inquiry@example.invalid",
                    "horse_id": "so-h1", "rider_id": "so-r-adult", "desired_start": "2030-05-01",
                    "desired_end": "2030-08-01", "needs": "A quiet stall near the arena", "priority": "high"}
    sent["name_only"] = {"contact_name": "Synthetic Name Only", "priority": "normal"}
    captured["interest"] = _ok(client.post(f"/api/service-openings/{oid}/interests", headers=MGR(),
                                           json=sent["full"]), 201)
    for key, value in sent["full"].items():
        assert captured["interest"][key] == value, key
    captured["interest_name_only"] = _ok(client.post(f"/api/service-openings/{oid}/interests", headers=MGR(),
                                                     json=sent["name_only"]), 201)
    captured["detail"] = _ok(client.get(f"/api/service-openings/{oid}", headers=MGR()))
    assert [row["contact_name"] for row in captured["detail"]["queue"]] == ["Synthetic Full Inquiry",
                                                                            "Synthetic Name Only"]

    # An older copy of the screen sent the name alone, with no priority: the route still takes it, as normal.
    older = _ok(client.post(f"/api/service-openings/{oid}/interests", headers=MGR(),
                            json={"contact_name": "Synthetic Older Copy"}), 201)
    assert (older["contact_name"], older["priority"], older["state"]) == ("Synthetic Older Copy", "normal", "waiting")

    # A horse or rider that has left this barn since the pickers were read: the opening stands, and the form says which.
    for key, field, record in (("missing_horse", "horse_id", "so-h-far"), ("missing_rider", "rider_id", "so-r-far")):
        gone = client.post(f"/api/service-openings/{oid}/interests", headers=MGR(),
                           json={**sent["name_only"], field: record})
        assert gone.status_code == 404, gone.text
        captured[key] = {"status": gone.status_code, "detail": gone.json()["detail"]}

    # The server's own check on the dates, which the form also makes before it sends.
    late = client.post(f"/api/service-openings/{oid}/interests", headers=MGR(),
                       json={**sent["name_only"], "desired_start": "2030-08-01", "desired_end": "2030-05-01"})
    assert late.status_code == 422
    captured["bad_dates"] = {"status": late.status_code, "detail": late.json()["detail"]}

    recorded = {"responses": captured, "sent": sent}
    if os.environ.get("UPDATE_SERVICE_OPENING_FIXTURE"):
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(recorded, indent=2, sort_keys=True) + "\n")
    stored = json.loads(FIXTURE.read_text())
    assert set(stored["responses"]) == set(captured)
    for name, response in captured.items():
        assert shape(response) == shape(stored["responses"][name]), name
    for name in ("bad_dates", "missing_horse", "missing_rider"):
        assert stored["responses"][name] == captured[name], name
    assert stored["sent"] == sent
