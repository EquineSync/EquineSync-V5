"""FF-46-R007 S3: a provider's read is of their own plan's wrap-up, never the latest wrap-up of another plan
(core/horse_stays.for_provider).

The lead's ruling, 22 Nov 2026: "only the service-ending case for their own plan". Mac 2's mutant W26 (the read drops
its plan) survived at d1e8e20f: no test had two linked wrap-ups open at once, so the newest of any plan was the one
case there was. This file adds that case. It is separate so the file that catches the other 45 mutants is unchanged."""
from tests.test_provider_service_ending_wrapup import (  # noqa: F401 (enabled is a fixture)
    BARN, MANAGER, OTHER, OWNER, TERMS, agreed_plan, day, enabled, h, open_ending, read, seed)


def test_the_read_is_of_this_plans_wrap_up_never_another_providers(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    mine = agreed_plan(client)                                    # the farrier's plan for Bella
    db.horse_provider_assignments.insert_one({"id": "sw-a-other-h2", "horse_id": "sw-h2", "barn_id": BARN,
                                              "provider_user_id": OTHER, "status": "active", "category": "farrier"})
    offered = client.post("/api/service-provider/service-plans", headers=h(OTHER), json={
        "horse_id": "sw-h2", "terms": TERMS, "effective_from": day(0), "ends_on": day(90)})
    assert offered.status_code == 201, offered.text
    version = offered.json()["versions"][0]
    theirs = client.post(f"/api/service-plans/{offered.json()['id']}/versions/1/decision", headers=h(OWNER),
                         json={"accept": True, "terms_hash": version["terms_hash"]})
    assert theirs.status_code == 200, theirs.text
    own_case = open_ending(client, mine).json()["id"]
    other_case = client.post("/api/horse-stays", headers=h(MANAGER), json={   # another provider's, and newer
        "horse_id": "sw-h2", "kind": "departure", "request_id": "sw-open-other", "departure_type": "service_ending",
        "planned_date": day(35), "engagement": {"kind": "provider_service_plan", "id": theirs.json()["id"]}})
    assert other_case.status_code == 200, other_case.text
    seen = read(client, mine)
    assert seen.status_code == 200, seen.text
    assert seen.json()["id"] == own_case and seen.json()["engagement"]["id"] == mine["id"]
    assert other_case.json()["id"] not in seen.text
