"""FF-46-R007 S3: a provider's read is of their own plan's wrap-up, never the latest wrap-up of another plan
(core/horse_stays.for_provider).

The lead's ruling, 22 Nov 2026: "only the service-ending case for their own plan". Mac 2's mutant W26 (the read drops
its plan) survived at d1e8e20f: no test had two linked wrap-ups open at once, so the newest of any plan was the one
case there was. This file adds that case. It is separate so the file that catches the other 45 mutants is unchanged."""
from tests.test_provider_service_ending_wrapup import (  # noqa: F401 (enabled is a fixture)
    BARN, FARRIER, MANAGER, NOT_THEIRS, OTHER, OWNER, TERMS, agreed_plan, day, enabled, h, open_ending, read, seed)


def _plan_by(client, uid, horse="sw-h1", service="Trim and balance"):
    offered = client.post("/api/service-provider/service-plans", headers=h(uid), json={
        "horse_id": horse, "terms": {**TERMS, "service": service}, "effective_from": day(0), "ends_on": day(90)})
    assert offered.status_code == 201, offered.text
    version = offered.json()["versions"][0]
    accepted = client.post(f"/api/service-plans/{offered.json()['id']}/versions/1/decision", headers=h(OWNER),
                           json={"accept": True, "terms_hash": version["terms_hash"]})
    assert accepted.status_code == 200, accepted.text
    return accepted.json()


def _cancel(client, case_id, rid):
    stay = client.get(f"/api/horse-stays/{case_id}", headers=h(OWNER)).json()
    assert client.post(f"/api/horse-stays/{case_id}/finish", headers=h(OWNER), json={
        "request_id": rid, "version": stay["version"], "outcome": "cancelled", "reason": "x"}).status_code == 200


def _management_opens(client, plan, rid):
    made = client.post("/api/horse-stays", headers=h(MANAGER), json={
        "horse_id": plan["subject_id"], "kind": "departure", "request_id": rid, "departure_type": "service_ending",
        "planned_date": day(35), "engagement": {"kind": "provider_service_plan", "id": plan["id"]}})
    assert made.status_code == 200, made.text
    return made.json()["id"]


def test_two_providers_on_one_horse_each_read_only_their_own_plans_wrap_up(client, isolated_app_database, enabled):
    """Bella has the farrier's plan and another farrier's plan, each with its own wrap-up (the lead, 23 Nov)."""
    seed(isolated_app_database)
    mine, theirs = agreed_plan(client), _plan_by(client, OTHER)   # the seed lets both farriers reach Bella
    my_case = open_ending(client, mine).json()["id"]
    _cancel(client, my_case, "sw-fin-r001")                      # one open departure a horse, so one at a time
    their_case = _management_opens(client, theirs, "sw-open-r002")   # newer, and open
    assert read(client, mine).json()["id"] == my_case
    assert read(client, theirs, uid=OTHER).json()["id"] == their_case
    for plan, uid in ((theirs, FARRIER), (mine, OTHER)):           # the other's plan: the same 403 as any miss
        seen = read(client, plan, uid=uid)
        assert seen.status_code == 403 and seen.json()["detail"] == NOT_THEIRS


def test_one_provider_with_two_plans_for_a_horse_reads_each_plans_own_wrap_up(client, isolated_app_database,
                                                                             enabled):
    seed(isolated_app_database)
    trims, shoes = agreed_plan(client), _plan_by(client, FARRIER, service="Front shoes")
    first = open_ending(client, trims).json()["id"]
    _cancel(client, first, "sw-fin-r003")
    second = _management_opens(client, shoes, "sw-open-r004")
    assert read(client, trims).json()["id"] == first and read(client, trims).json()["status"] == "cancelled"
    assert read(client, shoes).json()["id"] == second and read(client, shoes).json()["status"] == "open"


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
