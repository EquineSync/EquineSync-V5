"""Providers Phase 4a (founder 14b, 20a-20c, 9 Nov 2026): a provider's recommendation on a horse they serve, behind
PROVIDER_FEATURES=provider_recommendations. This part is the record and the provider's side: making one, reading
their own with its status, and withdrawing it. It never changes care by itself (deciding is Phase 4b). Real
application and test DB; the screen contract's world."""
import pytest

from core.authorship import AUTHOR_FIELDS
from test_provider_visits_screen_contract import BARN, FREE, OWNER, VET, h, seed

URL = "/api/service-provider/recommendations"
ON = "provider_recommendations"
MED = {"name": "Bute", "dosage": "1 g", "frequency": "twice daily", "start_date": "2026-11-10"}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)


def recommend(client, uid=VET, **over):
    return client.post(URL, headers=h(uid), json={"horse_id": "pvs-h1", "kind": "medication", "medication": MED,
                                                  "text": "For the stiffness after work.", **over})


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "")
    seed(isolated_app_database)
    assert recommend(client).status_code == 404
    assert client.get(URL, headers=h(VET)).status_code == 404
    assert client.post(f"{URL}/prec_x/withdraw", headers=h(VET)).status_code == 404
    center = client.get("/api/service-provider/operating-center", headers=h(VET)).json()
    assert "recommendations_enabled" not in center


def test_a_provider_recommends_a_medication_on_a_horse_they_serve(client, isolated_app_database, on):
    db = isolated_app_database
    seed(db)
    db.provider_branding.insert_one({"provider_user_id": VET, "business_name": "Cedar Equine Vets"})
    made = recommend(client)
    assert made.status_code == 201, made.text
    rec = made.json()
    assert rec["status"] == "open" and rec["kind"] == "medication" and rec["barn_decides"] is True
    assert rec["medication"] == MED and rec["horse_name"] == "Bella"
    assert not set(AUTHOR_FIELDS) & set(rec) and "owner_decision" not in rec and "provider_user_id" not in rec
    stored = db.provider_recommendations.find_one({"id": rec["id"]})
    assert (stored["created_by_name"], stored["created_by_org"]) == ("Pvs-Vet", "Cedar Equine Vets")
    assert stored["barn_id"] == BARN and stored["owner_decision"] is None and stored["management_decision"] is None
    assert client.get("/api/service-provider/operating-center", headers=h(VET)).json()["recommendations_enabled"] is True
    assert db.medications.count_documents({}) == 0 and db.medication_logs.count_documents({}) == 0   # nothing applied


@pytest.mark.parametrize("over,said", [
    ({"kind": "massage"}, "kind must be one of"),
    ({"medication": {"name": "Bute"}}, "medication.dosage is required"),
    ({"medication": {**MED, "horse_id": "x"}}, "medication takes only"),
    ({"medication": {**MED, "start_date": "next week"}}, "is a date"),
    ({"medication": {**MED, "end_date": "2026-11-01"}}, "on or after its start date"),
    ({"kind": "feed", "medication": None, "text": "  "}, "text is required"),
    ({"kind": "feed", "text": "More hay"}, "Only a medication recommendation carries medication fields"),
])
def test_what_a_recommendation_refuses(client, isolated_app_database, on, over, said):
    seed(isolated_app_database)
    r = recommend(client, **over)
    assert r.status_code == 422 and said in str(r.json()["detail"]), r.text


def test_only_on_a_horse_they_serve_and_only_a_provider(client, isolated_app_database, on):
    db = isolated_app_database
    seed(db)
    db.horses.insert_one({"id": "pvs-other", "barn_id": BARN, "name": "Stranger", "owner_id": OWNER})
    assert recommend(client, horse_id="pvs-other").status_code in (403, 404)
    assert recommend(client, uid=OWNER).status_code == 403
    assert db.provider_recommendations.count_documents({}) == 0


def test_one_open_recommendation_of_a_kind_per_horse_until_it_is_withdrawn(client, isolated_app_database, on):
    db = isolated_app_database
    seed(db)
    first = recommend(client).json()
    again = recommend(client)
    assert again.status_code == 409 and "already have an open medication" in again.json()["detail"]
    assert recommend(client, kind="feed", medication=None, text="Soak the hay").status_code == 201   # another kind
    gone = client.post(f"{URL}/{first['id']}/withdraw", headers=h(VET))
    assert gone.status_code == 200 and gone.json()["status"] == "withdrawn" and gone.json()["withdrawn_at"]
    assert client.post(f"{URL}/{first['id']}/withdraw", headers=h(VET)).status_code == 409   # once
    assert recommend(client).status_code == 201                                     # free to recommend again


def test_a_provider_reads_and_withdraws_only_their_own(client, isolated_app_database, on):
    db = isolated_app_database
    seed(db)
    mine = recommend(client).json()
    assert client.post(f"{URL}/{mine['id']}/withdraw", headers=h(FREE)).status_code == 404
    assert db.provider_recommendations.find_one({"id": mine["id"]})["status"] == "open"   # untouched by another provider
    db.provider_recommendations.update_one({"id": mine["id"]}, {"$set": {"owner_decision": {"by": OWNER}}})
    listed = client.get(URL, headers=h(VET)).json()
    assert [r["id"] for r in listed["items"]] == [mine["id"]] and "owner_decision" not in listed["items"][0]
    assert {k["value"] for k in listed["kinds"]} == {"medication", "feed", "turnout", "handling", "restriction",
                                                     "exercise", "training"}
    assert {k["value"] for k in listed["kinds"] if k["barn_decides"]} == {"medication", "feed", "turnout", "handling",
                                                                          "restriction"}
    assert client.get(URL, headers=h(FREE)).json()["items"] == []


def test_a_decided_recommendation_cannot_be_withdrawn(client, isolated_app_database, on):
    db = isolated_app_database
    seed(db)
    rec = recommend(client).json()
    db.provider_recommendations.update_one({"id": rec["id"]}, {"$set": {"status": "accepted", "open_key": None}})
    r = client.post(f"{URL}/{rec['id']}/withdraw", headers=h(VET))
    assert r.status_code == 409 and db.provider_recommendations.find_one({"id": rec["id"]})["status"] == "accepted"
