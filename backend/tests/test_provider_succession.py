"""FF-46-R009 part C: provider succession by per-horse owner consent
(core/provider_succession.py), behind PROVIDER_FEATURES=succession. Founder
decision 27 Oct 2026, B17. Real application, normal JWT, test DB."""
from datetime import datetime, timedelta, timezone

import pytest

from core import horse_ledger_grants as hlg
from core import privileged_session
from core import provider_succession as ps
from core.auth import create_token

BARN, OTHER_BARN = "su-barn", "su-barn-2"
VET, NEXT, OWNER, OWNER2, STRANGER = "su-vet", "su-next", "su-owner", "su-owner2", "su-stranger"
ROLES = {VET: ("veterinarian", BARN), NEXT: ("veterinarian", OTHER_BARN), OWNER: ("horse_owner", BARN),
         OWNER2: ("horse_owner", BARN), STRANGER: ("horse_owner", BARN), "su-staff": ("admin", BARN)}
START = "/api/service-provider/succession"
MINE = "/api/me/succession-requests"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "succession")


def h(uid):
    role, barn = ROLES[uid]
    return {"Authorization": "Bearer " + create_token(uid, role, barn), "X-Active-Barn": barn}


def seed(db):
    db.barns.insert_many([{"id": BARN, "name": "Barn", "status": "active"},
                          {"id": OTHER_BARN, "name": "Practice", "status": "active"}])
    for uid, (role, barn) in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": barn, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active",
                             **({"platform_role": "platform_admin"} if uid == "su-staff" else {})})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": barn, "barn_id": barn,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.horses.insert_many([{"id": "su-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER},
                           {"id": "su-h2", "barn_id": BARN, "name": "Duke", "owner_id": OWNER2}])
    # su-h1: the owner's FD-27 provider grant, with an owner-identity redaction.
    db.horse_access_grants.insert_one({
        "id": "su-g1", "barn_id": BARN, "horse_id": "su-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": VET, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": ["owner_identity"], "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})
    # su-h2: a barn assignment row.
    db.horse_provider_assignments.insert_one({"id": "su-a2", "horse_id": "su-h2", "barn_id": BARN,
                                              "provider_user_id": VET, "status": "active", "category": "vet"})
    return db


def handover(client, **over):
    body = {"successor_user_id": NEXT,
            "handover_on": (datetime.now(timezone.utc).date() + timedelta(days=14)).isoformat(),
            "note": "Retiring at the end of the month", **over}
    return client.post(START, headers=h(VET), json=body)


def requests_for(client, uid):
    return client.get(MINE, headers=h(uid)).json()["items"]


def decide(client, uid, rid, decision="accept"):
    return client.post(f"{MINE}/{rid}/decision", headers=h(uid), json={"decision": decision})


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert handover(client).status_code == 404
    assert client.get(MINE, headers=h(OWNER)).status_code == 404


def test_each_owner_is_asked_per_horse_and_nothing_transfers_until_they_accept(client, isolated_app_database,
                                                                               enabled):
    db = seed(isolated_app_database)
    made = handover(client)
    assert made.status_code == 201, made.text
    assert made.json()["requests"] == 2
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT}) == 0     # nothing yet
    mine = requests_for(client, OWNER)
    assert [(r["horse_name"], r["status"], r["successor_name"]) for r in mine] == [("Bella", "pending", NEXT.title())]
    assert "owner_user_id" not in mine[0] and "redactions" not in mine[0]
    assert [r["horse_name"] for r in requests_for(client, OWNER2)] == ["Duke"]
    assert requests_for(client, STRANGER) == []
    assert db.notifications.count_documents({"event_type": "provider_succession.requested"}) == 2


def test_accepting_issues_the_owners_own_grant_with_the_predecessors_redactions(client, isolated_app_database,
                                                                                enabled):
    db = seed(isolated_app_database)
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert decide(client, STRANGER, rid).status_code == 404                           # not their horse
    done = decide(client, OWNER, rid)
    assert done.status_code == 200 and done.json()["status"] == "accepted"
    grant = db.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1"})
    assert grant["granted_by_user_id"] == OWNER and grant["category"] == "provider"
    assert grant["redactions"] == ["owner_identity"] and grant["status"] == "active"
    assert decide(client, OWNER, rid).status_code == 409                              # decided once
    # The predecessor's grant is untouched (ending it is a later part); Duke stays ungranted to the successor.
    assert db.horse_access_grants.find_one({"id": "su-g1"})["status"] == "active"
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h2"}) == 0


def test_declined_expired_and_cancelled_requests_leave_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    sid = handover(client).json()["id"]
    r1 = requests_for(client, OWNER)[0]["id"]
    assert decide(client, OWNER, r1, "decline").json()["status"] == "declined"
    r2 = requests_for(client, OWNER2)[0]["id"]
    an_hour_ago = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    db.provider_succession_requests.update_one({"id": r2}, {"$set": {"expires_at": an_hour_ago}})
    assert requests_for(client, OWNER2)[0]["status"] == "expired"
    assert decide(client, OWNER2, r2).status_code == 409
    assert client.post(f"{START}/{sid}/cancel", headers=h(VET)).json()["status"] == "cancelled"
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT}) == 0
    # After a cancel a new handover may start; its waiting requests are withdrawn on a second cancel.
    sid2 = handover(client).json()["id"]
    client.post(f"{START}/{sid2}/cancel", headers=h(VET))
    assert {r["status"] for r in requests_for(client, OWNER) if r["succession_id"] == sid2} == {"withdrawn"}


def test_one_open_handover_and_a_cancelled_one_cannot_be_accepted(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    sid = handover(client).json()["id"]
    assert handover(client).status_code == 409
    rid = requests_for(client, OWNER)[0]["id"]
    db.provider_successions.update_one({"id": sid}, {"$set": {"status": "cancelled", "open_key": None}})
    assert decide(client, OWNER, rid).status_code == 409


def test_a_horse_sold_since_is_the_new_owners_not_the_old(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    db.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": STRANGER}})
    assert requests_for(client, OWNER) == [] and decide(client, OWNER, rid).status_code == 404


@pytest.mark.parametrize("change", [{"account_status": "suspended"}, {"role": "horse_owner"}])
def test_the_successor_must_be_a_current_provider_at_each_step(client, isolated_app_database, enabled, change):
    db = seed(isolated_app_database)
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    db.users.update_one({"id": NEXT}, {"$set": change})
    assert decide(client, OWNER, rid).status_code in (404, 409)
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT}) == 0
    assert db.provider_succession_requests.find_one({"id": rid})["status"] == "pending"


@pytest.mark.parametrize("over", [{"successor_user_id": VET}, {"successor_user_id": OWNER},
                                  {"successor_user_id": "su-nobody"}, {"handover_on": "2020-01-01"},
                                  {"handover_on": "soon"}])
def test_what_a_handover_refuses(client, isolated_app_database, enabled, over):
    db = seed(isolated_app_database)
    assert handover(client, **over).status_code in (404, 422)
    assert db.provider_successions.count_documents({}) == 0


def test_only_a_provider_with_grants_hands_over(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    assert client.post(START, headers=h(OWNER), json={"successor_user_id": NEXT,
                                                      "handover_on": "2099-01-01"}).status_code == 403
    db.horse_access_grants.delete_many({})
    db.horse_provider_assignments.delete_many({})
    assert handover(client).status_code == 409


def test_the_providers_view_shows_states_not_owner_ids(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    handover(client)
    item = client.get(START, headers=h(VET)).json()["items"][0]
    assert {r["status"] for r in item["requests"]} == {"pending"} and "open_key" not in item
    assert all("owner_user_id" not in r for r in item["requests"])


def test_a_failed_grant_releases_the_request(client, isolated_app_database, enabled, monkeypatch):
    from core import horse_ledger_grants as hlg
    db = seed(isolated_app_database)
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]

    async def boom(*a, **k):
        raise RuntimeError("store down")
    monkeypatch.setattr(hlg, "grant", boom)
    with pytest.raises(RuntimeError):
        decide(client, OWNER, rid)
    assert db.provider_succession_requests.find_one({"id": rid})["status"] == "pending"


def test_two_accepts_at_once_issue_one_grant(client, isolated_app_database, enabled):
    import asyncio
    import os
    from fastapi import HTTPException
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import provider_succession as ps
    db = seed(isolated_app_database)
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    owner = db.users.find_one({"id": OWNER}, {"_id": 0})

    async def go():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            mdb = motor[db.name]
            return await asyncio.gather(ps.decide(mdb, owner, rid, decision="accept"),
                                        ps.decide(mdb, owner, rid, decision="accept"), return_exceptions=True)
        finally:
            motor.close()
    results = asyncio.run(go())
    assert sum(1 for r in results if isinstance(r, dict)) == 1
    assert all(isinstance(r, HTTPException) and r.status_code == 409 for r in results if not isinstance(r, dict))
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h1"}) == 1


# Review of bdd33452, 27 Oct 2026.

def test_an_abandoned_accept_can_be_retried_and_a_cancel_withdraws_it(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    sid = handover(client).json()["id"]
    r1, r2 = requests_for(client, OWNER)[0]["id"], requests_for(client, OWNER2)[0]["id"]
    for rid in (r1, r2):
        db.provider_succession_requests.update_one({"id": rid}, {"$set": {
            "status": "accepting", "claimed_at": "2020-01-01T00:00:00+00:00"}})
    assert requests_for(client, OWNER)[0]["status"] == "pending"                   # shown as waiting again
    assert decide(client, OWNER, r1).json()["status"] == "accepted"                 # and the owner can retry
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h1"}) == 1
    out = client.post(f"{START}/{sid}/cancel", headers=h(VET)).json()
    assert out["withdrawn"] == 1 and db.provider_succession_requests.find_one({"id": r2})["status"] == "withdrawn"


def test_only_someone_who_owns_the_horse_decides(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert decide(client, STRANGER, rid).status_code == 404                         # founder C98: any owner, nobody else
    assert decide(client, OWNER, rid).status_code == 200


def test_a_request_whose_predecessor_was_already_revoked_is_withdrawn(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"status": "revoked"}})
    r = decide(client, OWNER, rid)
    assert r.status_code == 409 and "no longer has access" in r.json()["detail"]
    assert db.provider_succession_requests.find_one({"id": rid})["status"] == "withdrawn"
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT}) == 0


def test_only_the_owners_own_grant_counts_as_already_given_and_the_successor_is_told(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horse_access_grants.insert_one({
        "id": "su-trainer-g", "barn_id": BARN, "horse_id": "su-h1", "grant_type": "ledger_view",
        "category": "provider", "grantee_user_id": NEXT, "granted_by_user_id": "su-trainer",
        "granted_by_role": "trainer", "status": "active", "scope": ["read"], "redactions": [], "ends_at": None})
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert decide(client, OWNER, rid).status_code == 200
    mine = db.horse_access_grants.find_one({"grantee_user_id": NEXT, "granted_by_user_id": OWNER})
    assert mine and mine["redactions"] == ["owner_identity"]
    told = db.notifications.find_one({"user_id": NEXT, "event_type": "provider_succession.accepted"})
    assert told and "Bella" in told["title"]


def test_a_successor_who_owns_the_horse_gets_no_request_for_it_and_is_told_as_its_owner(client, isolated_app_database,
                                                                                         enabled):
    # Lead ruling (9 Nov 2026): no owner loses a provider's access to their horse without being told. Here the
    # successor owns Duke alone, so they're the one told, before the date, as an owner.
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h2"}, {"$set": {"owner_id": NEXT}})
    made = handover(client).json()
    assert made["requests"] == 1 and db.provider_succession_requests.count_documents({"horse_id": "su-h2"}) == 0
    [told] = _named(db, NEXT, ps.OWNED_NOTICE)
    assert told["subject_horse_ids"] == ["su-h2"] and told["title"].endswith("Su-Vet is leaving")
    assert "won't hand Duke to you, as you own it" in told["summary"] and "under Ledger access" in told["summary"]
    assert told["link"] == "/owner/horses/su-h2" and told["link_label"] == "Open horse"
    assert _named(db, OWNER2, ps.OWNED_NOTICE) == [] and _named(db, OWNER, ps.OWNED_NOTICE) == []


def test_a_slow_accept_never_overwrites_a_claim_another_retook(
        client, isolated_app_database, enabled, monkeypatch):
    from core import horse_ledger_grants as hlg
    db = seed(isolated_app_database)
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]

    async def slow_grant(mdb, **kw):
        # While this accept's grant is being issued, another accept retakes the claim.
        await mdb.provider_succession_requests.update_one({"id": rid}, {"$inc": {"version": 5}})
        return {"id": "g-slow"}
    monkeypatch.setattr(hlg, "grant", slow_grant)
    decide(client, OWNER, rid)
    after = db.provider_succession_requests.find_one({"id": rid})
    assert after["status"] == "accepting" and after.get("grant_id") is None   # the slow write did not land


# --- section C.4: the predecessor's own grants end on the handover date ----------------------------

RUN = "/api/admin/provider-successions/run"


@pytest.fixture
def staff(monkeypatch):
    monkeypatch.setattr(privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(privileged_session, "touch_activity", lambda user, db=None: None)


def today():
    return datetime.now(timezone.utc).date().isoformat()


def run(client):
    out = client.post(RUN, headers=h("su-staff"))
    assert out.status_code == 200, out.text
    return out.json()


def test_nothing_ends_before_the_handover_date(client, isolated_app_database, enabled, staff):
    db = seed(isolated_app_database)
    handover(client)                                                            # 14 days away
    assert run(client)["handed_over"] == 0
    assert db.horse_access_grants.find_one({"id": "su-g1"})["status"] == "active"
    assert db.horse_provider_assignments.find_one({"id": "su-a2"})["status"] == "active"


def test_on_the_date_the_predecessors_own_grants_end_and_owners_can_still_accept(client, isolated_app_database,
                                                                                 enabled, staff):
    db = seed(isolated_app_database)
    sid = handover(client, handover_on=today()).json()["id"]
    out = run(client)
    assert out == {"handed_over": 1, "grants_ended": 2, "error": 0}
    g1 = db.horse_access_grants.find_one({"id": "su-g1"})
    assert g1["status"] == "revoked" and g1["revoke_reason"] == f"provider_succession_handover:{sid}"
    assert g1["revoked_by_user_id"] is None                                     # the system, not the predecessor
    a2 = db.horse_provider_assignments.find_one({"id": "su-a2"})
    assert a2["status"] == "revoked" and a2["succession_id"] == sid
    row = db.provider_successions.find_one({"id": sid})
    assert row["status"] == "handed_over" and row["ended_horse_ids"] == ["su-h1", "su-h2"]
    assert db.notifications.find_one({"user_id": VET, "event_type": "provider_succession.handed_over"})["link"] == "/dashboard/service-provider"
    assert client.post(f"{START}/{sid}/cancel", headers=h(VET)).status_code == 409
    rid = requests_for(client, OWNER)[0]["id"]
    got = decide(client, OWNER, rid)
    assert got.status_code == 200 and got.json()["status"] == "accepted" and got.json()["premise"] == \
        "ended_by_handover"
    assert db.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1"})["status"] == "active"
    assert run(client)["handed_over"] == 0                                     # once


def test_a_predecessor_revoked_before_the_date_cannot_be_succeeded(
        client, isolated_app_database, enabled, staff):
    db = seed(isolated_app_database)
    handover(client, handover_on=today())
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"status": "revoked"}})
    assert run(client)["grants_ended"] == 1                                    # only su-a2 was still theirs
    rid = requests_for(client, OWNER)[0]["id"]
    assert decide(client, OWNER, rid).status_code == 409
    rid2 = requests_for(client, OWNER2)[0]["id"]
    assert decide(client, OWNER2, rid2).json()["premise"] == "ended_by_handover"


def test_before_the_date_an_accept_records_the_predecessors_access(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert decide(client, OWNER, rid).json()["premise"] == "predecessor_access"


def test_only_their_own_rows_from_before_the_date_end(client, isolated_app_database, enabled, staff):
    db = seed(isolated_app_database)
    handover(client, handover_on=today())
    db.horses.insert_one({"id": "su-h3", "barn_id": BARN, "name": "Late", "owner_id": OWNER})
    db.horse_access_grants.insert_one({        # the owner granted the predecessor again today
        "id": "su-g3", "barn_id": BARN, "horse_id": "su-h3", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": VET, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": [], "ends_at": None, "starts_at": datetime.now(timezone.utc).isoformat(),
        "created_at": datetime.now(timezone.utc).isoformat()})
    db.horse_provider_assignments.insert_one({"id": "su-a4", "horse_id": "su-h2", "barn_id": BARN,
                                              "provider_id": "practice-1", "provider_user_ids": [VET],
                                              "status": "active", "category": "vet"})   # a practice's row (G8)
    run(client)
    assert db.horse_access_grants.find_one({"id": "su-g3"})["status"] == "active"
    assert db.horse_provider_assignments.find_one({"id": "su-a4"})["status"] == "active"


def test_a_cancelled_handover_ends_nothing(client, isolated_app_database, enabled, staff):
    db = seed(isolated_app_database)
    sid = handover(client, handover_on=today()).json()["id"]
    client.post(f"{START}/{sid}/cancel", headers=h(VET))
    assert run(client)["handed_over"] == 0
    assert db.horse_access_grants.find_one({"id": "su-g1"})["status"] == "active"


def test_a_failed_handover_is_retried_by_the_next_pass(client, isolated_app_database, enabled, staff, monkeypatch):
    db = seed(isolated_app_database)
    sid = handover(client, handover_on=today()).json()["id"]
    real = hlg.revoke

    async def down(*a, **kw):
        raise RuntimeError("store is down")
    monkeypatch.setattr(hlg, "revoke", down)
    assert run(client)["error"] == 1
    assert db.provider_successions.find_one({"id": sid})["status"] == "handing_over"
    assert client.post(f"{START}/{sid}/cancel", headers=h(VET)).status_code == 409   # mid-handover
    monkeypatch.setattr(hlg, "revoke", real)
    assert run(client)["handed_over"] == 1
    assert db.provider_successions.find_one({"id": sid})["status"] == "handed_over"


def test_only_platform_staff_run_the_handover_pass(client, isolated_app_database, enabled, staff):
    seed(isolated_app_database)
    assert client.post(RUN, headers=h(VET)).status_code == 403
    assert client.post(RUN, headers=h(OWNER)).status_code == 403


def test_a_pass_that_failed_part_way_still_lets_owners_accept(
        client, isolated_app_database, enabled, staff, monkeypatch):
    db = seed(isolated_app_database)
    sid = handover(client, handover_on=today()).json()["id"]
    real = hlg.revoke

    async def revoke_then_fail(*a, **kw):
        await real(*a, **kw)
        raise RuntimeError("stopped after the revoke")
    monkeypatch.setattr(hlg, "revoke", revoke_then_fail)
    assert run(client)["error"] == 1                                            # su-g1 ended, the rest did not run
    rid = requests_for(client, OWNER)[0]["id"]
    got = decide(client, OWNER, rid)                                            # mid-pass, read from the records
    assert got.status_code == 200 and got.json()["premise"] == "ended_by_handover"
    rid2 = requests_for(client, OWNER2)[0]["id"]
    assert decide(client, OWNER2, rid2).json()["premise"] == "predecessor_access"   # su-a2 not ended yet
    monkeypatch.setattr(hlg, "revoke", real)
    assert run(client)["handed_over"] == 1
    assert db.provider_successions.find_one({"id": sid})["ended_horse_ids"] == ["su-h1", "su-h2"]


def test_mid_pass_a_request_whose_grant_is_not_yet_ended_waits_rather_than_closes(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    sid = handover(client, handover_on=today()).json()["id"]
    db.provider_successions.update_one({"id": sid}, {"$set": {"status": "handing_over"}})
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"status": "revoked", "revoke_reason": "owner"}})
    rid = requests_for(client, OWNER)[0]["id"]
    r = decide(client, OWNER, rid)
    assert r.status_code == 409 and "taking effect" in r.json()["detail"]
    assert db.provider_succession_requests.find_one({"id": rid})["status"] == "pending"


def test_a_request_written_after_the_pass_is_still_acceptable(client, isolated_app_database, enabled, staff):
    db = seed(isolated_app_database)
    sid = handover(client, handover_on=today()).json()["id"]
    req = db.provider_succession_requests.find_one({"succession_id": sid, "horse_id": "su-h1"})
    db.provider_succession_requests.delete_one({"id": req["id"]})               # as if start were still writing it
    run(client)
    db.provider_succession_requests.insert_one(req)
    assert decide(client, OWNER, req["id"]).json()["premise"] == "ended_by_handover"


def test_an_owners_revoke_during_the_pass_stays_theirs(
        client, isolated_app_database, enabled, staff, monkeypatch):
    import core.provider_succession as ps
    db = seed(isolated_app_database)
    handover(client, handover_on=today())
    real = ps._handover_start

    def owner_revokes_after_listing(row):   # runs as the pass starts; the owner's revoke lands before the re-read
        db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"status": "revoked", "revoke_reason": "owner"}})
        return real(row)
    monkeypatch.setattr(ps, "_handover_start", owner_revokes_after_listing)
    assert run(client)["error"] == 0
    assert db.horse_access_grants.find_one({"id": "su-g1"})["revoke_reason"] == "owner"
    rid = requests_for(client, OWNER)[0]["id"]
    assert decide(client, OWNER, rid).status_code == 409                       # the owner had cut them off


def test_no_second_handover_starts_while_one_takes_effect(
        client, isolated_app_database, enabled, staff, monkeypatch):
    db = seed(isolated_app_database)
    sid = handover(client, handover_on=today()).json()["id"]

    async def down(*a, **kw):
        raise RuntimeError("store is down")
    monkeypatch.setattr(hlg, "revoke", down)
    run(client)                                                                 # left handing_over
    assert db.provider_successions.find_one({"id": sid})["status"] == "handing_over"
    assert handover(client).status_code == 409


def test_only_this_handovers_own_endings_count(client, isolated_app_database, enabled, staff):
    db = seed(isolated_app_database)
    # An earlier handover ended su-a2; the owner later granted the vet again, then revoked that grant.
    db.horse_provider_assignments.update_one({"id": "su-a2"}, {"$set": {
        "status": "revoked", "revoked_reason": "provider_succession_handover", "succession_id": "psu_earlier"}})
    db.horse_access_grants.insert_one({
        "id": "su-g2", "barn_id": BARN, "horse_id": "su-h2", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": VET, "granted_by_user_id": OWNER2, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": [], "ends_at": None, "starts_at": "2026-01-01T00:00:00+00:00",
        "created_at": "2026-01-01T00:00:00+00:00"})
    handover(client, handover_on=today())
    db.horse_access_grants.update_one({"id": "su-g2"}, {"$set": {"status": "revoked", "revoke_reason": "owner"}})
    run(client)
    rid = requests_for(client, OWNER2)[0]["id"]
    assert decide(client, OWNER2, rid).status_code == 409


# --- founder P3c: a request lasts until the later of start + 30 days and handover + 30 days ------------

def test_a_request_for_a_handover_eleven_months_out_is_still_open_after_it(client, isolated_app_database, enabled):
    from datetime import date
    from core import provider_succession as ps
    db = seed(isolated_app_database)
    on = datetime.now(timezone.utc).date() + timedelta(days=335)
    handover(client, handover_on=on.isoformat())
    row = db.provider_succession_requests.find_one({"horse_id": "su-h1"})
    assert row["expires_at"] == (datetime.combine(on, datetime.min.time(), timezone.utc)
                                 + timedelta(days=30)).isoformat()
    after_handover = datetime.combine(on + timedelta(days=10), datetime.min.time(), timezone.utc)
    assert ps.request_status(row, after_handover) == "pending"                 # open past the handover itself
    assert ps.request_status(row, after_handover + timedelta(days=21)) == "expired"
    assert ps.request_expiry(datetime(2026, 1, 1, tzinfo=timezone.utc), date(2025, 12, 1)) == \
        datetime(2026, 1, 31, tzinfo=timezone.utc)                             # never earlier than start + 30


# --- founder P3b: the owner sees what the successor gets and does not get ------------------------------

def test_the_owner_sees_what_the_successor_gets_and_does_not(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    handover(client)
    req = requests_for(client, OWNER)[0]
    assert "Access to this horse" in req["successor_gets"]
    assert any("labelled as theirs" in g for g in req["successor_gets"])
    assert {"The previous provider's invoices", "Their payouts", "Their disputes", "Their messages"} == \
        set(req["successor_does_not_get"])
    assert req["grant_terms"] == {"ends": None, "redactions": ["owner_identity"], "hidden": ["Owner identity"]}   # no end date (P3a)


def _owner_grant_to_next(db, gid, *, ends_at=None, redactions=("owner_identity",)):
    db.horse_access_grants.insert_one({
        "id": gid, "barn_id": BARN, "horse_id": "su-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": NEXT, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": list(redactions), "ends_at": ends_at,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})


def test_the_issued_grant_has_no_end_date(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)   # P3a: what the view promises is what is issued
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    gid = decide(client, OWNER, rid).json() and db.provider_succession_requests.find_one({"id": rid})["grant_id"]
    issued = db.horse_access_grants.find_one({"id": gid})
    assert issued["ends_at"] is None and issued["redactions"] == ["owner_identity"]


@pytest.mark.parametrize("held", [{"ends_at": "2030-01-01T00:00:00+00:00"}, {"redactions": ()}])
def test_a_held_grant_on_other_terms_does_not_stand_in_for_the_accepted_one(
        client, isolated_app_database, enabled, held):
    db = seed(isolated_app_database)   # an end date, or fewer redactions, than the owner was shown
    _owner_grant_to_next(db, "su-held", **held)
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert decide(client, OWNER, rid).status_code == 200
    gid = db.provider_succession_requests.find_one({"id": rid})["grant_id"]
    assert gid != "su-held"
    issued = db.horse_access_grants.find_one({"id": gid})
    assert issued["ends_at"] is None and issued["redactions"] == ["owner_identity"]


def test_a_held_grant_on_the_same_terms_is_used(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    _owner_grant_to_next(db, "su-held")
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    decide(client, OWNER, rid)
    assert db.provider_succession_requests.find_one({"id": rid})["grant_id"] == "su-held"
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT, "granted_by_user_id": OWNER}) == 1


# --- section C.3: the successor's labelled read, per accepted horse ----------------------------------

READ = "/api/service-provider/succession/horses/{}/predecessor-records"


def _predecessor_records(db):
    db.provider_visits.insert_one({
        "id": "pvisit_old", "provider_user_id": VET, "barn_id": BARN, "horse_ids": ["su-h1", "su-h2"],
        "category": "vet", "service": "Spring check", "timing": {"mode": "day", "day": "2026-04-01"},
        "status": "planned", "revision": 2, "created_at": "2026-04-01T00:00:00+00:00",
        "results": [{"horse_id": "su-h1", "version": 1, "outcome": "completed", "notes": "Sound",
                     "recorded_by": VET, "operation_id": "op-secret-1"},
                    {"horse_id": "su-h2", "version": 1, "outcome": "completed", "notes": "Duke's own result",
                     "recorded_by": VET, "operation_id": "op-secret-2"}]})
    db.provider_visits.insert_one({   # another provider's visit on the same horse: never part of the read
        "id": "pvisit_someone_else", "provider_user_id": "su-other-vet", "barn_id": BARN, "horse_ids": ["su-h1"],
        "category": "vet", "service": "Dental", "timing": {"mode": "day", "day": "2026-04-05"}, "status": "planned",
        "revision": 0, "created_at": "2026-04-05T00:00:00+00:00", "results": []})
    db.provider_visit_notes.insert_many([
        {"id": "n-mine", "provider_user_id": VET, "provider_name": "Su-Vet", "horse_id": "su-h1", "barn_id": BARN,
         "category": "exam", "title": "Lameness check", "notes": "Owner Jane Doe 555-0101; Emma (12) rides Tues",
         "visit_date": "2026-04-02", "created_at": "2026-04-02T00:00:00+00:00"},
        {"id": "n-other-barn", "provider_user_id": VET, "horse_id": "su-h1", "barn_id": OTHER_BARN,
         "note": "Elsewhere", "created_at": "2026-03-01T00:00:00+00:00"},
        {"id": "n-someone-else", "provider_user_id": "su-other-vet", "horse_id": "su-h1", "barn_id": BARN,
         "note": "Not theirs", "created_at": "2026-04-03T00:00:00+00:00"}])
    db.provider_documents.insert_many([
        {"id": "d-live", "provider_user_id": VET, "horse_id": "su-h1", "barn_id": BARN, "status": "uploaded",
         "title": "X-ray", "storage_key": "secret/key", "created_at": "2026-04-04T00:00:00+00:00"},
        {"id": "d-archived", "provider_user_id": VET, "horse_id": "su-h1", "barn_id": BARN, "status": "uploaded",
         "archived_at": "2026-05-01T00:00:00+00:00", "title": "Old"},
        {"id": "d-duke", "provider_user_id": VET, "horse_id": "su-h2", "barn_id": BARN, "status": "uploaded",
         "title": "Duke"},
        {"id": "d-invoice", "provider_user_id": VET, "horse_id": "su-h1", "barn_id": BARN, "status": "uploaded",
         "kind": "invoice_attachment", "title": "Invoice 1042", "created_at": "2026-04-05T00:00:00+00:00"}])


def _accepted(client, db):
    _predecessor_records(db)
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert decide(client, OWNER, rid).status_code == 200
    return rid


def test_the_successor_reads_the_predecessors_records_on_an_accepted_horse_labelled(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    _accepted(client, db)
    got = client.get(READ.format("su-h1"), headers=h(NEXT))
    assert got.status_code == 200, got.text
    [one] = got.json()["handovers"]
    assert one["predecessor_name"] == VET.title() and "Read-only" in one["label"] and VET.title() in one["label"]
    [visit] = one["visits"]
    assert visit["state"] == "completed" and visit["result"]["notes"] == "Sound"          # this horse's own state
    assert "Duke" not in str(visit) and "su-h2" not in str(visit) and "other_horses" not in visit   # no group
    assert "operation_id" not in visit["result"] and "recorded_by" not in visit["result"]
    assert "provider_user_id" not in visit and "request_id" not in visit      # not which visits were requested
    assert [n["id"] for n in one["visit_notes"]] == ["n-mine"]                 # their own, this barn only
    assert one["visit_notes"][0]["title"] == "Lameness check" and "notes" not in one["visit_notes"][0]
    assert "Jane" not in str(one) and "Emma" not in str(one)                  # the free-text body never leaves
    assert [d["id"] for d in one["documents"]] == ["d-live"]
    assert "storage_key" not in one["documents"][0] and "provider_user_id" not in one["documents"][0]
    assert "Invoice 1042" not in str(one)                                      # owners were told invoices stay theirs


def test_the_successor_is_told_which_horses_were_handed_over_only_once_accepted(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    _predecessor_records(db)
    handover(client)
    url = "/api/service-provider/succession/received"
    assert client.get(url, headers=h(NEXT)).json() == {"horses": []}             # asked isn't accepted
    assert decide(client, OWNER, requests_for(client, OWNER)[0]["id"]).status_code == 200
    assert client.get(url, headers=h(NEXT)).json() == {"horses": [{"id": "su-h1", "name": "Bella"}]}
    assert client.get(url, headers=h(VET)).json() == {"horses": []}              # the departing provider took over nothing
    assert client.get(url, headers=h(OWNER)).status_code == 403


def test_a_horse_the_successor_no_longer_holds_leaves_the_received_list(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    handover(client)
    assert decide(client, OWNER, requests_for(client, OWNER)[0]["id"]).status_code == 200
    url = "/api/service-provider/succession/received"
    assert [h["id"] for h in client.get(url, headers=h(NEXT)).json()["horses"]] == ["su-h1"]
    db.horses.update_one({"id": "su-h1"}, {"$set": {"name": "Bella Two"}})
    assert client.get(url, headers=h(NEXT)).json()["horses"] == [{"id": "su-h1", "name": "Bella Two"}]   # today's name
    db.horses.update_one({"id": "su-h1"}, {"$set": {"lifecycle_state": "merged"}})
    assert client.get(url, headers=h(NEXT)).json() == {"horses": []}
    db.horses.update_one({"id": "su-h1"}, {"$unset": {"lifecycle_state": ""}})
    db.horse_access_grants.update_many({"grantee_user_id": NEXT, "horse_id": "su-h1"}, {"$set": {"status": "revoked"}})
    assert client.get(url, headers=h(NEXT)).json() == {"horses": []}             # the owner ended it


def test_the_received_read_is_off_with_the_switch(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert client.get("/api/service-provider/succession/received", headers=h(NEXT)).status_code == 404


def test_the_operating_center_says_whether_handovers_are_on(client, isolated_app_database, monkeypatch):
    seed(isolated_app_database)
    monkeypatch.setenv("PROVIDER_FEATURES", "succession")
    assert client.get("/api/service-provider/operating-center", headers=h(VET)).json()["handovers_enabled"] is True
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    assert client.get("/api/service-provider/operating-center", headers=h(VET)).json()["handovers_enabled"] is False


def test_a_horse_whose_owner_did_not_accept_shows_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    _predecessor_records(db)
    handover(client)
    db.horse_provider_assignments.insert_one({"id": "su-next-a1", "horse_id": "su-h1", "barn_id": BARN,
                                              "provider_user_id": NEXT, "status": "active", "category": "vet"})
    assert client.get(READ.format("su-h1"), headers=h(NEXT)).status_code == 404   # access, but no acceptance


def test_the_read_ends_when_the_owner_ends_the_grant_they_accepted(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = _accepted(client, db)
    db.horse_provider_assignments.insert_one({"id": "su-next-a1", "horse_id": "su-h1", "barn_id": BARN,
                                              "provider_user_id": NEXT, "status": "active", "category": "vet"})
    gid = db.provider_succession_requests.find_one({"id": rid})["grant_id"]
    db.horse_access_grants.update_one({"id": gid}, {"$set": {"status": "revoked"}})
    assert client.get(READ.format("su-h1"), headers=h(NEXT)).status_code == 404   # other access does not revive it


def test_only_the_successor_reads_and_never_with_the_switch_off(client, isolated_app_database, enabled, monkeypatch):
    db = seed(isolated_app_database)
    _accepted(client, db)
    assert client.get(READ.format("su-h1"), headers=h(OWNER)).status_code == 403
    assert client.get(READ.format("su-h1"), headers=h(VET)).status_code in (403, 404)   # the predecessor
    assert client.get(READ.format("su-h2"), headers=h(NEXT)).status_code in (403, 404)  # not accepted
    monkeypatch.delenv("PROVIDER_FEATURES")
    assert client.get(READ.format("su-h1"), headers=h(NEXT)).status_code == 404


def test_a_sale_ends_the_read(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    _accepted(client, db)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": STRANGER}})   # the new owner never agreed
    assert client.get(READ.format("su-h1"), headers=h(NEXT)).status_code in (403, 404)


def test_a_barn_move_ends_the_read_even_if_the_new_barn_assigns_the_successor(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    _accepted(client, db)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"barn_id": OTHER_BARN}})
    db.horse_provider_assignments.insert_one({"id": "su-next-new", "horse_id": "su-h1", "barn_id": OTHER_BARN,
                                              "provider_user_id": NEXT, "status": "active", "category": "vet"})
    assert client.get(READ.format("su-h1"), headers=h(NEXT)).status_code == 404   # the accepted grant is elsewhere


def test_a_minor_owner_does_not_accept_a_handover(client, isolated_app_database, enabled):
    # FF-07-R001: accepting issues the owner's own ledger grant, which a minor owner does not do.
    db = seed(isolated_app_database)
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    db.users.update_one({"id": OWNER}, {"$set": {"minor_status": "under_13"}})
    assert decide(client, OWNER, rid).status_code == 403
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT}) == 0


# ---------------- co-owners: any one decides, the others are told who (founder C91, C98) ----------------

def _named(db, uid, event):
    return list(db.notifications.find({"user_id": uid, "event_type": event}, {"_id": 0}))


def _row(client, uid, rid):
    return next((r for r in requests_for(client, uid) if r["id"] == rid), None)


@pytest.mark.parametrize("field,value", [("primary_owner_id", STRANGER), ("owner_user_id", STRANGER),
                                         ("secondary_owner_ids", [STRANGER]), ("owner_user_ids", [STRANGER])])
def test_any_one_co_owner_accepts_and_the_others_see_who(client, isolated_app_database, enabled, field, value):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {field: value}})
    handover(client)
    for uid in (OWNER, STRANGER):
        assert _named(db, uid, "provider_succession.requested"), uid
    rid = requests_for(client, STRANGER)[0]["id"]
    assert _row(client, OWNER, rid)
    r = decide(client, STRANGER, rid)
    assert r.status_code == 200, r.text
    assert db.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1"})["granted_by_user_id"] == STRANGER
    seen = _row(client, OWNER, rid)
    assert seen["status"] == "accepted" and seen["decided_by_name"] == STRANGER.title()
    told = _named(db, OWNER, "provider_succession.accepted_by_owner")
    assert len(told) == 1 and STRANGER.title() in told[0]["title"]
    assert _named(db, STRANGER, "provider_succession.accepted_by_owner") == []
    assert decide(client, OWNER, rid).status_code == 409   # one decision stands for every owner
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h1"}) == 1


def test_one_co_owners_decline_stands_and_names_them(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": [STRANGER]}})
    handover(client)
    rid = requests_for(client, STRANGER)[0]["id"]
    assert decide(client, STRANGER, rid, "decline").status_code == 200
    assert _row(client, OWNER, rid)["decided_by_name"] == STRANGER.title()
    assert _named(db, OWNER, "provider_succession.declined_by_owner")
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h1"}) == 0


@pytest.mark.parametrize("field", ["trainer_id", "trainer_user_id", "rider_id"])
def test_a_name_on_another_field_neither_sees_nor_decides(client, isolated_app_database, enabled, field):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {field: STRANGER}})
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert requests_for(client, STRANGER) == [] and decide(client, STRANGER, rid).status_code == 404
    assert _named(db, STRANGER, "provider_succession.requested") == []


def test_a_sale_ends_the_request_even_for_a_co_owner_who_stays(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": [STRANGER]}})
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    db.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": OWNER2}})   # the owner who was asked has gone
    assert _row(client, STRANGER, rid) is None and _row(client, OWNER2, rid) is None
    assert decide(client, STRANGER, rid).status_code == 404 and decide(client, OWNER2, rid).status_code == 404


def test_a_co_owners_acceptance_outlasts_the_owner_who_was_asked(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": [STRANGER]}})
    _predecessor_records(db)
    handover(client)
    assert decide(client, STRANGER, requests_for(client, STRANGER)[0]["id"]).status_code == 200
    assert client.get(READ.format("su-h1"), headers=h(NEXT)).status_code == 200
    db.horses.update_one({"id": "su-h1"}, {"$unset": {"owner_id": ""}})   # the co-owner who agreed still owns it
    assert client.get(READ.format("su-h1"), headers=h(NEXT)).status_code == 200
    db.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": OWNER2}, "$unset": {"secondary_owner_ids": ""}})
    assert client.get(READ.format("su-h1"), headers=h(NEXT)).status_code in (403, 404)   # nobody who agreed is left


def test_an_acceptance_by_someone_on_an_owner_record_outlasts_the_owner_who_was_asked(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "rec-su", "barn_id": BARN, "user_id": STRANGER})
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": ["rec-su"]}})
    _predecessor_records(db)
    handover(client)
    assert decide(client, STRANGER, requests_for(client, STRANGER)[0]["id"]).status_code == 200
    db.horses.update_one({"id": "su-h1"}, {"$unset": {"owner_id": ""}})   # the person who agreed still owns it, on the record
    assert client.get(READ.format("su-h1"), headers=h(NEXT)).status_code == 200


@pytest.fixture
def family(isolated_app_database, monkeypatch):
    monkeypatch.setitem(ROLES, "su-teen", ("rider", BARN))
    monkeypatch.setitem(ROLES, "su-mum", ("parent", BARN))
    db = seed(isolated_app_database)
    db.users.update_one({"id": "su-teen"}, {"$set": {"minor_status": "minor_13_to_17", "student_profile_id": "su-sp"}})
    db.student_profiles.insert_one({"id": "su-sp", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": "su-teen"})
    db.guardian_links.insert_one({"id": "su-gl", "guardian_user_id": "su-mum", "student_profile_id": "su-sp", "barn_id": BARN,
                                  "status": "active", "authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]})
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": ["su-teen"]}})
    return db


def test_a_minor_co_owner_reads_a_handover_and_does_not_decide(client, family, enabled):
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert _row(client, "su-teen", rid)
    r = decide(client, "su-teen", rid)
    assert r.status_code == 403 and "guardian" in r.json()["detail"]
    assert family.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h1"}) == 0


def test_the_read_says_who_can_answer_by_the_checks_deciding_applies(client, family, enabled):
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert _row(client, OWNER, rid)["can_decide"] is True and _row(client, OWNER, rid)["cannot_decide_reason"] is None
    assert _row(client, "su-mum", rid)["can_decide"] is True      # for the minor co-owner
    minor = _row(client, "su-teen", rid)
    assert minor["can_decide"] is False and "guardian" in minor["cannot_decide_reason"]
    assert decide(client, "su-teen", rid).status_code == 403
    family.horses.update_one({"id": "su-h1"}, {"$addToSet": {"secondary_owner_ids": NEXT}})   # the successor bought in
    theirs = _row(client, NEXT, rid)
    assert theirs["can_decide"] is False and theirs["cannot_decide_reason"] == ps.SUCCESSOR_REFUSAL
    assert "Another owner" not in ps.SUCCESSOR_REFUSAL and "can't decide this handover yourself" in ps.SUCCESSOR_REFUSAL
    assert decide(client, NEXT, rid).status_code == 409
    assert decide(client, OWNER, rid, "decline").status_code == 200
    decided = _row(client, OWNER, rid)
    assert decided["can_decide"] is False and decided["cannot_decide_reason"] is None   # nothing left to answer
    assert _row(client, "su-teen", rid)["cannot_decide_reason"] is None


def _bella(client, uid=OWNER):
    return next(r for r in requests_for(client, uid) if r["horse_id"] == "su-h1")


def test_accept_isnt_offered_when_the_departing_provider_has_lost_the_horse(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    handover(client)
    before = _bella(client)
    assert before["can_accept"] is True and before["cannot_accept_reason"] is None
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"status": "revoked"}})
    gone = _bella(client)
    assert (gone["can_decide"], gone["can_accept"]) == (True, False) and gone["access_ends_on"] is None
    assert "no longer has access" in gone["cannot_accept_reason"]
    assert gone["status"] == "pending"
    assert decide(client, OWNER, gone["id"], "decline").status_code == 200   # declining still works, and nothing was lost


def test_accept_isnt_offered_for_a_successor_who_cant_take_it(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    handover(client)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": [NEXT]}})
    assert _bella(client)["cannot_accept_reason"] == "The successor already owns this horse."
    db.horses.update_one({"id": "su-h1"}, {"$unset": {"secondary_owner_ids": ""}})
    db.users.update_one({"id": NEXT}, {"$set": {"account_status": "suspended"}})
    row = _bella(client)
    assert row["can_accept"] is False and row["cannot_accept_reason"] == "The successor's account cannot hold provider access."
    assert decide(client, OWNER, row["id"]).status_code in (404, 409)


def test_the_read_says_when_the_departing_providers_access_ends_only_while_that_will_happen(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    handover(client)
    row = _bella(client)
    assert row["access_ends_on"] == row["handover_on"]
    duke = next(r for r in requests_for(client, OWNER2) if r["horse_id"] == "su-h2")
    assert duke["access_ends_on"] == duke["handover_on"]         # an assignment ends too
    db.provider_succession_requests.update_one({"id": row["id"]}, {"$set": {"handover_on": "2026-01-02"}})
    assert _bella(client)["access_ends_on"] is None              # that day has gone
    db.provider_succession_requests.update_one({"id": row["id"]}, {"$set": {"handover_on": row["handover_on"]}})
    db.provider_successions.update_one({"id": row["succession_id"]}, {"$set": {"status": "handed_over"}})
    assert _bella(client)["access_ends_on"] is None              # the pass has run


def test_a_guardian_is_led_to_the_decision_and_a_minor_isnt_asked_it(client, family, enabled):
    handover(client)
    asked = "provider_succession.requested"
    theirs = [n for n in _named(family, "su-mum", asked) if "su-h1" in n["subject_horse_ids"]]
    assert len(theirs) == 1 and theirs[0]["link"] == "/owner/horses/su-h1#provider-handover"
    assert _named(family, "su-teen", asked) == []
    assert "Grant them access" not in theirs[0]["summary"]


def test_an_owner_records_account_holder_isnt_told_what_they_cant_answer(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "su-rec", "barn_id": BARN, "user_id": STRANGER, "account_user_id": OWNER2})
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": ["su-rec"]}})
    handover(client)
    asked = "provider_succession.requested"
    assert [n for n in _named(db, STRANGER, asked) if "su-h1" in n["subject_horse_ids"]]
    assert [n for n in _named(db, OWNER2, asked) if "su-h1" in n["subject_horse_ids"]] == []


def test_a_copy_with_no_link_of_its_own_still_opens_the_horses_page():
    from core.notification_links import link_for
    copy = {"event_type": "provider_succession.requested", "subject_horse_ids": ["su-h1"]}
    assert link_for(copy, {"role": "parent"}) == ("/owner/horses/su-h1#provider-handover", "Review")
    assert link_for({**copy, "event_type": "provider_succession.declined_by_owner"}, {"role": "horse_owner"})[0] \
        == "/owner/horses/su-h1#provider-handover"
    assert link_for(copy, {"role": "barn_manager"}) == ("/horses/su-h1", "Open horse")


def test_needs_action_follows_who_can_answer_not_who_was_asked_first(client, family, enabled):
    def needed(uid):
        rows = client.get("/api/notifications", headers=h(uid)).json()
        rows = rows.get("items", rows) if isinstance(rows, dict) else rows
        return [n.get("action_needed") for n in rows
                if n.get("event_type") == "provider_succession.requested" and "su-h1" in (n.get("subject_horse_ids") or [])]
    handover(client)
    assert needed("su-mum") == [True] and needed(OWNER) == [True]
    sent = family.notifications.find_one({"user_id": OWNER, "event_type": "provider_succession.requested", "subject_horse_ids": "su-h1"}, {"_id": 0})
    family.notifications.insert_one({**sent, "id": "su-older-notice", "user_id": "su-teen"})   # sent before minors stopped being asked
    assert needed("su-teen") == [False]
    family.users.update_one({"id": "su-teen"}, {"$unset": {"minor_status": ""}})   # known a minor by the student profile alone
    assert needed("su-teen") == [False]
    assert decide(client, OWNER, _bella(client)["id"], "decline").status_code == 200
    assert needed("su-mum") == [False]


def _on_page(client, uid, horse="su-h1"):
    out = client.get(MINE, headers=h(uid), params={"horse_id": horse})
    assert out.status_code == 200, out.text
    return out.json()["items"]


def test_a_guardian_reads_how_it_ended_on_the_horses_page(client, family, enabled):
    handover(client)
    rid = _bella(client, "su-mum")["id"]
    assert decide(client, OWNER, rid).status_code == 200       # an owner got there first; the guardian's told
    assert family.notifications.find_one({"user_id": "su-mum", "event_type": "provider_succession.accepted_by_owner"})
    assert [(r["id"], r["status"], r["decided_by_name"]) for r in _on_page(client, "su-mum")] == [(rid, "accepted", OWNER.title())]


def test_one_horses_read_shows_only_who_answers_for_it(client, family, enabled):
    handover(client)
    assert [r["horse_id"] for r in _on_page(client, OWNER)] == ["su-h1"]
    assert _on_page(client, OWNER, "su-h2") == []              # OWNER2's horse
    assert _on_page(client, STRANGER) == []
    assert _on_page(client, NEXT) == []


def test_a_successor_who_owns_the_horse_on_an_owner_record_gets_no_request_for_it(client, isolated_app_database, enabled):
    # Lead ruling (9 Nov 2026): someone who owns the horse, directly or on an owner record, isn't handed it as its
    # provider, as a direct owner already isn't.
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "su-rec", "barn_id": BARN, "user_id": NEXT})
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": ["su-rec"]}})
    assert handover(client).json()["requests"] == 1                                 # Duke only
    assert db.provider_succession_requests.count_documents({"horse_id": "su-h1"}) == 0
    for uid in (NEXT, OWNER):
        assert [n for n in _named(db, uid, "provider_succession.requested") if "su-h1" in n["subject_horse_ids"]] == []
    # Every owner is told, before the date, that Bella's provider leaves and isn't replaced: the successor too, as an
    # owner (no owner loses a provider's access without being told).
    [told] = _named(db, OWNER, ps.OWNED_NOTICE)
    assert told["subject_horse_ids"] == ["su-h1"] and "won't hand Bella to the co-owner they named" in told["summary"]
    [theirs] = _named(db, NEXT, ps.OWNED_NOTICE)
    assert "won't hand Bella to you, as you own it" in theirs["summary"]
    assert _named(db, OWNER2, ps.OWNED_NOTICE) == []


def test_the_successors_notice_keeps_a_hidden_owner_hidden(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    handover(client)
    assert _bella(client)["grant_terms"]["hidden"] == ["Owner identity"]    # what the owner was promised
    assert decide(client, OWNER, _bella(client)["id"]).status_code == 200
    told = _named(db, NEXT, "provider_succession.accepted")
    assert len(told) == 1 and "The owner accepted" in told[0]["summary"] and OWNER.title() not in str(told[0])
    assert "Bella" in told[0]["summary"]    # the bell shows only the summary, and a handover covers many horses


def test_the_successor_is_told_when_they_already_held_the_owners_grant(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    handover(client)
    db.horse_access_grants.insert_one({
        "id": "su-g-next", "barn_id": BARN, "horse_id": "su-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": NEXT, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": ["owner_identity"], "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})
    assert decide(client, OWNER, _bella(client)["id"]).status_code == 200
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h1"}) == 1   # no second grant
    assert len(_named(db, NEXT, "provider_succession.accepted")) == 1


def _successor_joins_the_owner_side_after_start(client, db):
    handover(client)
    db.owners.insert_one({"id": "su-rec", "barn_id": BARN, "user_id": NEXT})
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": ["su-rec"]}})


def test_a_successor_who_has_come_to_own_the_horse_on_a_record_isnt_accepted_or_told_as_an_owner(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    _successor_joins_the_owner_side_after_start(client, db)
    bella = _bella(client)
    assert bella["can_accept"] is False and bella["cannot_accept_reason"] == "The successor already owns this horse."
    refused = decide(client, OWNER, bella["id"])
    assert refused.status_code == 409 and refused.json()["detail"] == "The successor already owns this horse."
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h1"}) == 0
    assert decide(client, OWNER, bella["id"], "decline").status_code == 200        # declining still stands
    assert _named(db, NEXT, "provider_succession.declined_by_owner") == []


def test_the_successors_notice_never_names_who_decided(client, isolated_app_database, enabled):
    """Not even with nothing hidden on this request: a grant they already hold may hide the owner."""
    db = seed(isolated_app_database)
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"redactions": []}})
    db.horse_access_grants.insert_one({
        "id": "su-g-next", "barn_id": BARN, "horse_id": "su-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": NEXT, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": ["owner_identity"], "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})
    handover(client)
    assert db.provider_succession_requests.find_one({"horse_id": "su-h1"})["redactions"] == []   # this request hides nothing
    assert _bella(client)["grant_terms"]["hidden"] == ["Owner identity"]                          # what they hold already does
    assert decide(client, OWNER, _bella(client)["id"]).status_code == 200
    told = _named(db, NEXT, "provider_succession.accepted")
    assert len(told) == 1 and "The owner accepted" in told[0]["summary"] and OWNER.title() not in str(told[0])


def test_accepting_opens_up_nothing_hidden_from_the_successor_now(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horse_access_grants.insert_one({    # another grantor's: not this owner's to count as already given
        "id": "su-g-other", "barn_id": BARN, "horse_id": "su-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": NEXT, "granted_by_user_id": OWNER2, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": ["emergency_contacts", "owner_identity"], "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})
    handover(client)
    assert decide(client, OWNER, _bella(client)["id"]).status_code == 200
    made = db.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1", "granted_by_user_id": OWNER})
    assert sorted(made["redactions"]) == ["emergency_contacts", "owner_identity"]


def test_the_terms_the_owner_reads_are_the_grant_accepting_issues(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"redactions": []}})
    db.horse_access_grants.insert_one({
        "id": "su-g-other", "barn_id": BARN, "horse_id": "su-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": NEXT, "granted_by_user_id": OWNER2, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": ["emergency_contacts"], "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})
    handover(client)
    shown = _bella(client)["grant_terms"]
    assert shown["redactions"] == ["emergency_contacts"] and shown["hidden"] == ["Emergency contacts"]
    assert decide(client, OWNER, _bella(client)["id"]).status_code == 200
    made = db.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1", "granted_by_user_id": OWNER})
    assert made["redactions"] == shown["redactions"]


def test_a_row_left_at_a_barn_the_horse_moved_from_lifts_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"owner_name": "Hidden Name"}})
    db.horse_provider_assignments.insert_one({"id": "su-a-old", "horse_id": "su-h1", "barn_id": OTHER_BARN, "provider_user_id": NEXT,
                                              "status": "active", "category": "vet"})
    handover(client)
    assert decide(client, OWNER, _bella(client)["id"]).status_code == 200
    read = client.get("/api/horses/su-h1", headers=h(NEXT))
    assert read.status_code == 200, read.text
    assert "owner_name" not in read.json() and "owner_id" not in read.json()


def test_a_left_over_row_doesnt_cancel_what_a_current_grant_hides(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horse_access_grants.insert_one({
        "id": "su-g-other", "barn_id": BARN, "horse_id": "su-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": NEXT, "granted_by_user_id": OWNER2, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": ["emergency_contacts"], "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})
    db.horse_provider_assignments.insert_one({"id": "su-a-old", "horse_id": "su-h1", "barn_id": OTHER_BARN, "provider_user_id": NEXT,
                                              "status": "active", "category": "vet"})
    handover(client)
    assert decide(client, OWNER, _bella(client)["id"]).status_code == 200
    made = db.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1", "granted_by_user_id": OWNER})
    assert sorted(made["redactions"]) == ["emergency_contacts", "owner_identity"]


def test_a_grant_left_at_an_old_barn_isnt_counted_as_already_given(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horse_access_grants.insert_one({
        "id": "su-g-old", "barn_id": OTHER_BARN, "horse_id": "su-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": NEXT, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": ["owner_identity"], "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})
    assert client.get("/api/horses/su-h1", headers=h(NEXT)).status_code == 404    # it reaches nothing here
    handover(client)
    assert decide(client, OWNER, _bella(client)["id"]).status_code == 200
    assert client.get("/api/horses/su-h1", headers=h(NEXT)).status_code == 200    # accepting gave them access


def test_a_grant_at_an_old_barn_keeps_what_it_hides_on_the_ledger_view(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"redactions": []}})
    db.horse_access_grants.insert_one({
        "id": "su-g-old", "barn_id": OTHER_BARN, "horse_id": "su-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": NEXT, "granted_by_user_id": OWNER2, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": ["owner_identity"], "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})
    handover(client)
    assert _bella(client)["grant_terms"]["redactions"] == ["owner_identity"]
    assert decide(client, OWNER, _bella(client)["id"]).status_code == 200
    made = db.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1", "granted_by_user_id": OWNER})
    assert made["redactions"] == ["owner_identity"]


def test_someone_who_cant_accept_reads_the_same_terms(client, family, enabled):
    family.horse_access_grants.insert_one({
        "id": "su-g-other", "barn_id": BARN, "horse_id": "su-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": NEXT, "granted_by_user_id": OWNER2, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": ["emergency_contacts"], "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})
    handover(client)
    assert _bella(client, "su-teen")["grant_terms"] == _bella(client)["grant_terms"]
    assert "Emergency contacts" in _bella(client, "su-teen")["grant_terms"]["hidden"]


def test_redactions_count_only_rows_that_reach_the_horses_barn():
    from core.provider_access import grant_redactions
    here = {"horse_id": "h", "barn_id": "now", "redactions": ["owner_identity"]}
    old = {"horse_id": "h", "barn_id": "before", "redactions": []}
    assert grant_redactions([here, old], "h", "now") == ["owner_identity"]
    assert grant_redactions([here, {**old, "barn_id": None}], "h", "now") == []    # no barn on the row: it stands
    assert grant_redactions([here, {**old, "barn_id": "now"}], "h", "now") == []
    assert grant_redactions([here, old], "h") == []                                # as every other caller reads it


def test_a_successor_on_the_owner_side_doesnt_read_who_decided(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    _successor_joins_the_owner_side_after_start(client, db)
    assert decide(client, OWNER, _bella(client)["id"], "decline").status_code == 200
    theirs = _on_page(client, NEXT)
    assert theirs and all("decided_by_name" not in row for row in theirs)
    assert _on_page(client, OWNER)[0]["decided_by_name"] == OWNER.title()


def test_a_successor_with_no_access_gets_exactly_the_shown_redactions(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    handover(client)
    assert decide(client, OWNER, _bella(client)["id"]).status_code == 200
    assert db.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1"})["redactions"] == ["owner_identity"]


def test_a_successors_notice_names_the_barn_the_horse_is_in(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    handover(client)
    rid = _bella(client)["id"]
    db.horses.update_one({"id": "su-h1"}, {"$set": {"barn_id": OTHER_BARN}})
    assert decide(client, OWNER, rid).status_code == 200
    assert _named(db, NEXT, "provider_succession.accepted")[0]["barn_id"] == OTHER_BARN


def test_told_is_exactly_who_can_answer(client, family, enabled):
    """The list comes from decide()'s own check: a narrowed guardian isn't told, and an adult of unknown age is."""
    family.guardian_links.update_one({"id": "su-gl"}, {"$set": {"authority_scopes": ["MESSAGING"]}})
    family.student_profiles.insert_one({"id": "su-sp2", "barn_id": BARN, "minor_status": "unknown", "linked_user_id": OWNER})
    family.users.update_one({"id": OWNER}, {"$set": {"student_profile_id": "su-sp2"}})
    handover(client)
    asked = "provider_succession.requested"
    bella = lambda uid: [n for n in _named(family, uid, asked) if "su-h1" in n["subject_horse_ids"]]
    assert len(bella(OWNER)) == 1 and _bella(client)["can_decide"] is True
    assert bella("su-mum") == [] and _on_page(client, "su-mum") == []


def test_a_notice_sent_earlier_opens_the_horses_page_for_an_owner():
    from core.notification_links import link_for
    sent = {"subject_horse_ids": ["su-h1"], "link": "/service-provider/horses", "link_label": "Open"}
    target = ("/owner/horses/su-h1#provider-handover", "Review")
    assert link_for({**sent, "event_type": "provider_succession.accepted_by_owner"}, {"role": "horse_owner"}) == target
    assert link_for({**sent, "event_type": "provider_succession.requested", "link": "/providers/succession-requests"}, {"role": "parent"}) == target
    theirs = {**sent, "event_type": "provider_succession.accepted"}   # the successor's stays theirs
    assert link_for(theirs, {"role": "veterinarian"}) == ("/service-provider/horses", "Open")
    assert link_for(theirs, {"role": "horse_owner"}) == ("/service-provider/horses", "Open")   # by event, not by reader


def test_a_providers_own_words_dont_reach_a_minor(client, family, enabled):
    handover(client)
    assert _bella(client)["note"] == "Retiring at the end of the month"
    assert _bella(client, "su-teen")["note"] is None


def test_closed_requests_leave_the_page_after_a_while_and_waiting_ones_dont(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    handover(client)
    row = _bella(client)
    assert decide(client, OWNER, row["id"], "decline").status_code == 200
    db.provider_succession_requests.update_one({"id": row["id"]}, {"$set": {"decided_at": "2026-01-02T00:00:00+00:00"}})
    assert [r for r in requests_for(client, OWNER) if r["id"] == row["id"]] == []
    db.provider_succession_requests.update_one({"id": row["id"]}, {"$set": {"status": "pending", "created_at": "2026-01-01T00:00:00+00:00"}})
    assert [r["id"] for r in requests_for(client, OWNER) if r["id"] == row["id"]] == [row["id"]]


def test_a_co_owner_is_told_in_the_barn_the_horses_page_opens_in(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": [STRANGER]}})
    handover(client)
    rid = _bella(client)["id"]
    db.horses.update_one({"id": "su-h1"}, {"$set": {"barn_id": OTHER_BARN}})
    assert decide(client, OWNER, rid, "decline").status_code == 200
    assert _named(db, STRANGER, "provider_succession.declined_by_owner")[0]["barn_id"] == OTHER_BARN


def test_the_owner_sees_what_stays_hidden_from_the_successor(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    handover(client)
    row = next(r for r in requests_for(client, OWNER) if r["horse_id"] == "su-h1")
    assert row["grant_terms"]["hidden"] == ["Owner identity"]
    assert row["grant_terms"]["redactions"] == ["owner_identity"]


def test_handover_notices_open_the_horses_page_and_promise_only_whats_true(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": [STRANGER]}})
    handover(client)
    asked = _named(db, OWNER, "provider_succession.requested")
    bella = next(n for n in asked if "su-h1" in n["subject_horse_ids"])
    assert bella["link"] == "/owner/horses/su-h1#provider-handover"
    # The handover pass ends the old provider's own access on the date, accepted or not.
    assert "Nothing changes" not in bella["summary"] and "This handover gives them nothing on Bella unless it's accepted." in bella["summary"]
    rid = next(r["id"] for r in requests_for(client, OWNER) if r["horse_id"] == "su-h1")
    assert decide(client, OWNER, rid).status_code == 200
    told = _named(db, STRANGER, "provider_succession.accepted_by_owner")
    assert [(n["link"], n["link_label"]) for n in told] == [("/owner/horses/su-h1#provider-handover", "Review")]
    assert OWNER.title() in told[0]["summary"] and "Bella" in told[0]["summary"]   # the bell shows only the summary
    assert _named(db, NEXT, "provider_succession.accepted")[0]["link"] == "/service-provider/horses"   # theirs stays


def test_a_verified_guardian_decides_for_a_minor_co_owner(client, family, enabled):
    handover(client)
    rid = requests_for(client, "su-mum")[0]["id"]
    r = decide(client, "su-mum", rid)
    assert r.status_code == 200, r.text
    assert family.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1"})["granted_by_user_id"] == "su-mum"
    assert _row(client, OWNER, rid)["decided_by_name"] == "Su-Mum"


def test_a_removed_custodian_who_is_a_guardian_neither_sees_nor_decides(client, family, enabled):
    # FD-27: a guardian isn't an owner, so the list the owner set still reaches them.
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    family.horses.update_one({"id": "su-h1"}, {"$set": {"removed_custodian_user_ids": ["su-mum"]}})
    assert _row(client, "su-mum", rid) is None
    assert decide(client, "su-mum", rid).status_code == 404
    assert family.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h1"}) == 0


def test_a_listed_owner_on_the_removed_list_still_decides(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": [STRANGER], "removed_custodian_user_ids": [STRANGER]}})
    handover(client)
    assert decide(client, STRANGER, requests_for(client, STRANGER)[0]["id"]).status_code == 200


def test_who_decided_stays_on_the_owners_side(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert decide(client, OWNER, rid).json()["decided_by_name"] == OWNER.title()
    assert OWNER.title() not in client.get(START, headers=h(VET)).text
    assert db.provider_succession_requests.find_one({"id": rid})["decided_by_name"] == OWNER.title()


def test_a_guardian_in_another_barn_lists_and_decides(client, family, enabled, monkeypatch):
    monkeypatch.setitem(ROLES, "su-mum", ("parent", OTHER_BARN))
    family.users.update_one({"id": "su-mum"}, {"$set": {"barn_id": OTHER_BARN}})
    family.account_memberships.delete_many({"user_id": "su-mum"})   # or the request is moved back to the horse's barn
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert _row(client, "su-mum", rid)
    assert decide(client, "su-mum", rid).status_code == 200


def test_a_guardian_of_someone_of_unknown_age_is_not_offered_it(client, family, enabled):
    family.users.update_one({"id": "su-teen"}, {"$unset": {"minor_status": ""}})
    family.student_profiles.update_one({"id": "su-sp"}, {"$set": {"minor_status": "unknown"}})
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert _row(client, "su-mum", rid) is None and decide(client, "su-mum", rid).status_code == 404


def test_the_provider_taking_over_cannot_accept_their_own_handover(client, family, enabled, monkeypatch):
    family.guardian_links.update_one({"id": "su-gl"}, {"$set": {"guardian_user_id": NEXT}})
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert decide(client, NEXT, rid).status_code == 409
    assert family.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h1"}) == 0


def test_a_guardians_acceptance_outlasts_the_owner_who_was_asked(client, family, enabled):
    _predecessor_records(family)
    handover(client)
    assert decide(client, "su-mum", requests_for(client, "su-mum")[0]["id"]).status_code == 200
    family.horses.update_one({"id": "su-h1"}, {"$unset": {"owner_id": ""}})   # the minor who stays was an owner then
    assert client.get(READ.format("su-h1"), headers=h(NEXT)).status_code == 200


def test_the_notices_name_the_barn(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": [STRANGER]}})
    handover(client)
    assert decide(client, STRANGER, requests_for(client, STRANGER)[0]["id"]).status_code == 200
    for event in ("provider_succession.requested", "provider_succession.accepted_by_owner"):
        assert all(n.get("barn_id") == BARN for n in _named(db, OWNER, event)) and _named(db, OWNER, event), event



# --- naming by the owner (founder, 8 Nov 2026, item 6), behind succession_naming ------------------------------

@pytest.fixture
def naming(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "succession,succession_naming")


def lookup(client, uid, rid, email):
    return client.post(f"{MINE}/{rid}/provider", headers=h(uid), json={"email": email})


def name_one(client, uid, rid, provider=NEXT):
    return client.post(f"{MINE}/{rid}/name", headers=h(uid), json={"provider_user_id": provider})


def unnamed(client, **over):
    return handover(client, **{"successor_user_id": None, **over})


def test_without_the_naming_switch_a_successor_is_still_required(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    assert unnamed(client).status_code == 422
    assert client.post(f"{START}/provider", headers=h(VET), json={"email": NEXT + "@example.invalid"}).status_code == 404
    handover(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert requests_for(client, OWNER)[0]["needs_name"] is False
    for path, body in (("provider", {"email": "x@y.z"}), ("name", {"provider_user_id": NEXT}), ("later", None)):
        assert client.post(f"{MINE}/{rid}/{path}", headers=h(OWNER), json=body).status_code == 404


def test_a_provider_may_leave_without_naming_and_each_owner_is_asked_to_name_one(client, isolated_app_database, naming):
    db = seed(isolated_app_database)
    made = unnamed(client)
    assert made.status_code == 201, made.text
    assert made.json()["successor_user_id"] is None and made.json()["requests"] == 2
    [mine] = requests_for(client, OWNER)
    assert mine["needs_name"] is True and mine["successor_name"] is None and mine["expires_at"] is None
    assert mine["can_decide"] and mine["can_name"] and not mine["can_accept"] and mine["chose_later"] is False
    told = db.notifications.find_one({"user_id": OWNER, "event_type": "provider_succession.name_requested"})
    assert "hasn't named anyone" in told["summary"] and "now or later" in told["summary"]
    assert told["link"] == "/owner/horses/su-h1#provider-handover"
    assert db.notifications.count_documents({"event_type": "provider_succession.requested"}) == 0
    assert decide(client, OWNER, mine["id"]).status_code == 409                    # nobody to accept yet
    assert decide(client, OWNER, mine["id"], "decline").status_code == 409


def test_an_owner_finds_a_provider_by_email_and_sees_only_their_name(client, isolated_app_database, naming):
    seed(isolated_app_database)
    unnamed(client)
    rid = requests_for(client, OWNER)[0]["id"]
    found = lookup(client, OWNER, rid, "  " + NEXT.upper() + "@EXAMPLE.INVALID ")
    assert found.status_code == 200
    assert {k: found.json()[k] for k in ("user_id", "name")} == {"user_id": NEXT, "name": NEXT.title()}
    assert found.json()["grant_terms"]["redactions"] == ["owner_identity"]          # what naming them would hide
    assert set(found.json()) == {"user_id", "name", "grant_terms"}                   # nothing else about the account
    assert lookup(client, OWNER, rid, "nobody@example.invalid").status_code == 404
    assert lookup(client, OWNER, rid, OWNER2 + "@example.invalid").status_code == 404    # an account, not a provider's
    assert lookup(client, OWNER, rid, VET + "@example.invalid").status_code == 422       # the one leaving
    assert lookup(client, OWNER, rid, "not an email").status_code == 422
    assert lookup(client, STRANGER, rid, NEXT + "@example.invalid").status_code == 404   # not their horse


def test_naming_a_provider_hands_over_as_accepting_does(client, isolated_app_database, naming):
    db = seed(isolated_app_database)
    _predecessor_records(db)
    unnamed(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert name_one(client, STRANGER, rid).status_code == 404
    done = name_one(client, OWNER, rid)
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "accepted" and done.json()["successor_name"] == NEXT.title()
    grant = db.horse_access_grants.find_one({"grantee_user_id": NEXT, "horse_id": "su-h1"})
    assert grant["granted_by_user_id"] == OWNER and grant["redactions"] == ["owner_identity"] and not grant["ends_at"]
    told = db.notifications.find_one({"user_id": NEXT, "event_type": "provider_succession.accepted"})
    assert told["title"].endswith("You're the new provider for Bella") and "named you" in told["summary"]
    assert client.get(READ.format("su-h1"), headers=h(NEXT)).status_code == 200   # the old provider's records, labelled
    assert name_one(client, OWNER, rid, "su-staff").status_code == 409               # decided once
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h2"}) == 0   # Duke untouched


def test_who_can_be_named(client, isolated_app_database, naming):
    db = seed(isolated_app_database)
    unnamed(client)
    rid = requests_for(client, OWNER)[0]["id"]
    assert name_one(client, OWNER, rid, VET).status_code == 422                     # not the one leaving
    assert name_one(client, OWNER, rid, OWNER2).status_code == 404                  # not a provider
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": [NEXT]}})
    assert name_one(client, OWNER, rid, NEXT).status_code == 409                    # owns the horse
    row = db.provider_succession_requests.find_one({"id": rid})
    assert row["successor_user_id"] is None and "named_by" not in row               # nothing stuck after a refusal


def test_a_failed_hand_over_leaves_nobody_named(client, isolated_app_database, naming, monkeypatch):
    db = seed(isolated_app_database)
    unnamed(client)
    rid = requests_for(client, OWNER)[0]["id"]

    async def broken(*args, **kwargs):
        raise RuntimeError("grant store down")
    monkeypatch.setattr(hlg, "grant", broken)
    with pytest.raises(RuntimeError):
        name_one(client, OWNER, rid)
    row = db.provider_succession_requests.find_one({"id": rid})
    assert row["successor_user_id"] is None and row["status"] == "pending" and "named_at" not in row
    monkeypatch.undo()
    monkeypatch.setenv("PROVIDER_FEATURES", "succession,succession_naming")
    assert name_one(client, OWNER, rid).status_code == 200                          # and it can be tried again


def test_once_the_departing_provider_lost_the_horse_the_request_closes_when_read(client, isolated_app_database, naming):
    db = seed(isolated_app_database)
    unnamed(client)
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"status": "revoked"}})
    [mine] = requests_for(client, OWNER)
    assert mine["status"] == "withdrawn" and mine["can_name"] is False              # nothing left to hand over
    assert name_one(client, OWNER, mine["id"]).status_code == 409
    row = db.provider_succession_requests.find_one({"id": mine["id"]})
    assert row["successor_user_id"] is None and row["status"] == "withdrawn"


def test_later_stops_asking_that_owner_only_and_any_owner_can_still_name(client, isolated_app_database, naming):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": [OWNER2]}})
    unnamed(client)
    rid = requests_for(client, OWNER)[0]["id"]
    out = client.post(f"{MINE}/{rid}/later", headers=h(OWNER))
    assert out.status_code == 200 and out.json()["chose_later"] is True and out.json()["can_name"] is True
    assert [r["chose_later"] for r in requests_for(client, OWNER) if r["id"] == rid] == [True]
    assert [r["chose_later"] for r in requests_for(client, OWNER2) if r["id"] == rid] == [False]
    assert client.post(f"{MINE}/{rid}/later", headers=h(STRANGER)).status_code == 404
    assert name_one(client, OWNER2, rid).status_code == 200                          # a co-owner names one
    told = db.notifications.find_one({"user_id": OWNER, "event_type": "provider_succession.named_by_owner"})
    assert told["title"].endswith(f"{OWNER2.title()} named a new provider for Bella")
    assert client.post(f"{MINE}/{rid}/later", headers=h(OWNER)).status_code == 409     # it's no longer waiting


def test_an_unnamed_request_doesnt_expire_and_a_cancel_withdraws_it(client, isolated_app_database, naming):
    from core import provider_succession as ps
    db = seed(isolated_app_database)
    made = unnamed(client).json()
    row = db.provider_succession_requests.find_one({"horse_id": "su-h1"})
    assert ps.request_status(row, datetime.now(timezone.utc) + timedelta(days=3000)) == "pending"
    assert client.post(f"{START}/{made['id']}/cancel", headers=h(VET)).json()["withdrawn"] == 2
    assert requests_for(client, OWNER)[0]["status"] == "withdrawn"


def test_a_guardian_names_for_a_minor_owner_who_does_not(client, family, naming):
    db = family
    db.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": "su-teen", "secondary_owner_ids": []}})
    unnamed(client)
    told = {n["user_id"] for n in db.notifications.find({"event_type": "provider_succession.name_requested"})}
    assert "su-mum" in told and "su-teen" not in told
    rid = db.provider_succession_requests.find_one({"horse_id": "su-h1"})["id"]
    assert name_one(client, "su-teen", rid).status_code == 403                       # a minor doesn't decide
    assert name_one(client, "su-mum", rid).status_code == 200


def test_the_departing_provider_finds_their_successor_by_email(client, isolated_app_database, naming):
    seed(isolated_app_database)
    find = lambda uid, email: client.post(f"{START}/provider", headers=h(uid), json={"email": email})
    assert find(VET, NEXT + "@example.invalid").json() == {"user_id": NEXT, "name": NEXT.title()}
    assert find(VET, VET + "@example.invalid").status_code == 422                     # not themselves
    assert find(VET, OWNER + "@example.invalid").status_code == 404                   # not a provider's account
    assert find(OWNER, NEXT + "@example.invalid").status_code == 403                  # only a provider looks


def test_a_horse_owned_through_an_owner_record_gets_its_request(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "rec-only", "barn_id": BARN, "user_id": OWNER})
    db.horses.insert_one({"id": "su-h3", "barn_id": BARN, "name": "Pip", "owner_id": "rec-only"})
    db.horse_access_grants.insert_one({
        "id": "su-g3", "barn_id": BARN, "horse_id": "su-h3", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": VET, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": [], "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})
    assert handover(client).json()["requests"] == 3
    row = db.provider_succession_requests.find_one({"horse_id": "su-h3"})
    assert row["owner_user_id"] == OWNER
    assert decide(client, OWNER, row["id"]).status_code == 200


def test_naming_notices_open_the_horses_handover_panel_for_an_owner():
    from core.notification_links import link_for
    for event in ("provider_succession.name_requested", "provider_succession.named_by_owner"):
        sent = {"event_type": event, "link": None, "subject_horse_ids": ["su-h1"]}   # a guardian's copy carries none
        for role in ("horse_owner", "parent"):
            assert link_for(sent, {"role": role}) == ("/owner/horses/su-h1#provider-handover", "Review"), (event, role)


def test_start_is_offered_only_with_naming_on_nothing_open_and_horses_to_hand_over(client, isolated_app_database, enabled,
                                                                                   monkeypatch):
    db = seed(isolated_app_database)
    offered = lambda uid=VET: client.get(START, headers=h(uid)).json()["can_start"]
    assert offered() is False                                                        # naming off
    monkeypatch.setenv("PROVIDER_FEATURES", "succession,succession_naming")
    assert offered() is True
    assert offered(NEXT) is False                                                     # nothing to hand over
    made = unnamed(client).json()
    assert offered() is False                                                         # one is open
    client.post(f"{START}/{made['id']}/cancel", headers=h(VET))
    assert offered() is True


def _record_horse(db, record_people, horse_id="su-h3", grant_id="su-g3"):
    db.owners.insert_one({"id": "rec-" + horse_id, "barn_id": BARN, **record_people})
    db.horses.insert_one({"id": horse_id, "barn_id": BARN, "name": "Pip", "owner_id": "rec-" + horse_id})
    db.horse_access_grants.insert_one({
        "id": grant_id, "barn_id": BARN, "horse_id": horse_id, "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": VET, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": [], "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})


def test_a_horse_a_minor_owns_through_a_record_is_asked_and_the_guardian_answers(client, family, naming):
    db = family
    _record_horse(db, {"user_id": "su-teen"})
    unnamed(client)
    row = db.provider_succession_requests.find_one({"horse_id": "su-h3"})
    assert row and row["owner_user_id"] == "su-teen"
    assert "su-mum" in {n["user_id"] for n in db.notifications.find({"event_type": "provider_succession.name_requested",
                                                                       "subject_horse_ids": "su-h3"})}
    refused = name_one(client, "su-teen", row["id"])
    assert refused.status_code == 403 and "expires" not in refused.json()["detail"]   # no expiry is promised
    assert name_one(client, "su-mum", row["id"]).status_code == 200


def test_while_a_naming_holds_its_claim_no_one_else_decides_or_names(
        client, isolated_app_database, naming, monkeypatch):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": [OWNER2]}})
    unnamed(client)
    rid = requests_for(client, OWNER)[0]["id"]
    seen = {}
    real = hlg.grant

    async def meanwhile(app_db, *args, **kwargs):   # another owner acts while the grant is being issued
        from fastapi import HTTPException
        from core import provider_succession as ps
        seen["status"] = db.provider_succession_requests.find_one({"id": rid})["status"]
        other = db.users.find_one({"id": OWNER2}, {"_id": 0})
        for key, act in (("decline", ps.decide(app_db, other, rid, decision="decline")),
                         ("name", ps.name(app_db, other, rid, "su-staff"))):
            try:
                await act
                seen[key] = 200
            except HTTPException as refused:
                seen[key] = refused.status_code
        return await real(app_db, *args, **kwargs)
    monkeypatch.setattr(hlg, "grant", meanwhile)
    done = name_one(client, OWNER, rid)
    assert done.status_code == 200 and done.json()["status"] == "accepted", done.text
    assert seen == {"status": "accepting", "decline": 409, "name": 409}
    row = db.provider_succession_requests.find_one({"id": rid})
    assert row["successor_user_id"] == NEXT and row["grant_id"] and row["named_by"] == OWNER
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h1"}) == 1


def test_naming_once_the_departing_provider_lost_the_horse_closes_the_request(client, isolated_app_database, naming):
    db = seed(isolated_app_database)
    unnamed(client)
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"status": "revoked"}})
    rid = db.provider_succession_requests.find_one({"horse_id": "su-h1"})["id"]
    assert name_one(client, OWNER, rid).status_code == 409
    assert db.provider_succession_requests.find_one({"id": rid})["status"] == "withdrawn"


def test_a_guardian_reads_their_wards_requests_and_no_one_elses(client, family, naming):
    db = family
    db.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": "su-teen", "secondary_owner_ids": []}})
    unnamed(client)
    mine = [r["horse_id"] for r in requests_for(client, "su-mum")]
    assert mine == ["su-h1"]                                                       # the ward's, not Duke (OWNER2's)


def test_the_bell_asks_for_a_name_until_that_reader_chooses_later(client, isolated_app_database, naming):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": [OWNER2]}})

    def needed(uid):
        rows = client.get("/api/notifications", headers=h(uid)).json()
        rows = rows.get("items", rows) if isinstance(rows, dict) else rows
        return [n.get("action_needed") for n in rows
                if n.get("event_type") == "provider_succession.name_requested" and "su-h1" in (n.get("subject_horse_ids") or [])]
    unnamed(client)
    assert needed(OWNER) == [True] and needed(OWNER2) == [True]
    rid = db.provider_succession_requests.find_one({"horse_id": "su-h1"})["id"]
    client.post(f"{MINE}/{rid}/later", headers=h(OWNER))
    assert needed(OWNER) == [False] and needed(OWNER2) == [True]
    name_one(client, OWNER2, rid)
    assert needed(OWNER2) == [False]


def test_lookups_are_limited_per_person(client, isolated_app_database, naming, monkeypatch):
    from core import provider_succession as ps
    seed(isolated_app_database)
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setattr(ps, "LOOKUP_LIMIT", "2/hour")
    monkeypatch.setattr(ps, "_lookups", None)
    find = lambda uid: client.post(f"{START}/provider", headers=h(uid), json={"email": NEXT + "@example.invalid"})
    assert [find(VET).status_code for _ in range(3)] == [200, 200, 429]
    isolated_app_database.horse_access_grants.insert_one({**isolated_app_database.horse_access_grants.find_one(
        {"id": "su-g1"}, {"_id": 0}), "id": "su-g-next", "grantee_user_id": NEXT})   # NEXT could start one too
    nxt = client.post(f"{START}/provider", headers=h(NEXT), json={"email": VET + "@example.invalid"})
    assert nxt.status_code == 200, nxt.text                                         # their own count, not VET's


def test_no_account_and_not_a_provider_answer_alike(client, isolated_app_database, naming):
    seed(isolated_app_database)
    find = lambda email: client.post(f"{START}/provider", headers=h(VET), json={"email": email})
    nobody, owner = find("nobody@example.invalid"), find(OWNER + "@example.invalid")
    assert nobody.status_code == owner.status_code == 404
    assert nobody.json()["detail"] == owner.json()["detail"] == "No provider with a current account uses that email."


def test_a_named_providers_records_read_follows_one_switch(client, isolated_app_database, naming, monkeypatch):
    from core import provider_succession as ps
    db = seed(isolated_app_database)
    _predecessor_records(db)
    unnamed(client)
    assert name_one(client, OWNER, requests_for(client, OWNER)[0]["id"]).status_code == 200
    received = lambda: client.get(f"{START}/received", headers=h(NEXT)).json()["horses"]
    assert client.get(READ.format("su-h1"), headers=h(NEXT)).status_code == 200 and [x["id"] for x in received()] == ["su-h1"]
    monkeypatch.setattr(ps, "NAMED_PROVIDER_READS_RECORDS", False)
    assert client.get(READ.format("su-h1"), headers=h(NEXT)).status_code == 404 and received() == []


def test_an_owner_on_a_record_is_not_named_by_anyone_themself_included(client, isolated_app_database, naming):
    # An owner, directly or on an owner record, isn't the horse's provider: the same answer whoever names them.
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "rec-next", "barn_id": BARN, "user_id": NEXT})
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": ["rec-next"]}})
    unnamed(client)
    rid = db.provider_succession_requests.find_one({"horse_id": "su-h1"})["id"]
    for who in (NEXT, OWNER):
        assert lookup(client, who, rid, NEXT + "@example.invalid").status_code == 409
        owns = name_one(client, who, rid, NEXT)
        assert owns.status_code == 409 and owns.json()["detail"] == "The successor already owns this horse."
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h1"}) == 0


def test_a_guardian_who_is_a_provider_doesnt_name_themself(client, family, naming, monkeypatch):
    # They decide for their ward's horse without owning it: naming themself would be deciding alone.
    db = family
    monkeypatch.setitem(ROLES, "su-mum", ("veterinarian", BARN))
    db.users.update_one({"id": "su-mum"}, {"$set": {"role": "veterinarian"}})
    db.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": "su-teen", "secondary_owner_ids": []}})
    unnamed(client)
    rid = db.provider_succession_requests.find_one({"horse_id": "su-h1"})["id"]
    refused = name_one(client, "su-mum", rid, "su-mum")
    assert refused.status_code == 422 and refused.json()["detail"] == "You can't name yourself. Name a different provider."
    assert db.horse_access_grants.count_documents({"grantee_user_id": "su-mum", "horse_id": "su-h1"}) == 0


def test_nobody_is_left_waiting_on_a_request_with_nothing_to_hand_over(client, isolated_app_database, naming):
    db = seed(isolated_app_database)

    def needed():
        rows = client.get("/api/notifications", headers=h(OWNER)).json()
        rows = rows.get("items", rows) if isinstance(rows, dict) else rows
        return [n.get("action_needed") for n in rows if n.get("event_type") == "provider_succession.name_requested"
                and "su-h1" in (n.get("subject_horse_ids") or [])]
    unnamed(client)
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"status": "revoked"}})
    states = {r["horse_name"]: r["status"] for i in client.get(START, headers=h(VET)).json()["items"] for r in i["requests"]}
    assert states["Bella"] == "withdrawn"                                          # the provider's panel closes it
    assert needed() == [False]                                                     # and the bell no longer asks


def test_switching_naming_off_stops_offering_and_asking(client, isolated_app_database, naming, monkeypatch):
    db = seed(isolated_app_database)
    unnamed(client)
    monkeypatch.setenv("PROVIDER_FEATURES", "succession")
    [mine] = requests_for(client, OWNER)
    assert mine["can_name"] is False and mine["can_decide"] is False and mine["cannot_decide_reason"]
    rows = client.get("/api/notifications", headers=h(OWNER)).json()
    rows = rows.get("items", rows) if isinstance(rows, dict) else rows
    assert [n.get("action_needed") for n in rows if n.get("event_type") == "provider_succession.name_requested"] == [False]


def test_the_departing_provider_sees_that_an_owner_named_someone_not_whom(client, isolated_app_database, naming):
    seed(isolated_app_database)
    unnamed(client)
    name_one(client, OWNER, requests_for(client, OWNER)[0]["id"])
    [handed] = client.get(START, headers=h(VET)).json()["items"]
    bella = next(r for r in handed["requests"] if r["horse_name"] == "Bella")
    assert bella["status"] == "accepted" and bella["successor_name"] is None


def test_only_a_provider_who_could_start_looks_up_an_email(client, isolated_app_database, naming):
    seed(isolated_app_database)
    find = lambda: client.post(f"{START}/provider", headers=h(VET), json={"email": NEXT + "@example.invalid"})
    assert find().status_code == 200
    unnamed(client)
    assert find().status_code == 409                                               # one is open: nothing to start


def test_the_records_line_follows_the_records_switch(client, isolated_app_database, naming, monkeypatch):
    from core import provider_succession as ps
    seed(isolated_app_database)
    unnamed(client)
    assert any("records" in line for line in requests_for(client, OWNER)[0]["successor_gets"])
    monkeypatch.setattr(ps, "NAMED_PROVIDER_READS_RECORDS", False)
    assert not any("records" in line for line in requests_for(client, OWNER)[0]["successor_gets"])


def test_a_disabled_barn_doesnt_close_a_request_for_good(client, isolated_app_database, naming):
    # provider_grants hides a disabled barn's grants for now; the request waits rather than closing.
    db = seed(isolated_app_database)
    unnamed(client)
    db.barns.update_one({"id": BARN}, {"$set": {"status": "disabled"}})
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import provider_succession as ps

    async def settle():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            mdb = motor[db.name]
            row = await mdb.provider_succession_requests.find_one({"horse_id": "su-h1"}, {"_id": 0})
            assert await ps._no_premise(mdb, row, await mdb.horses.find_one({"id": "su-h1"}, {"_id": 0})) == ps.NO_PREDECESSOR
            return await ps.settle_unnamed(mdb, row, await mdb.horses.find_one({"id": "su-h1"}, {"_id": 0}))
        finally:
            motor.close()
    assert asyncio.run(settle())["status"] == "pending"                            # hidden for now, not gone


def test_an_owner_named_rows_records_line_follows_the_switch_too(client, isolated_app_database, naming, monkeypatch):
    from core import provider_succession as ps
    seed(isolated_app_database)
    monkeypatch.setattr(ps, "NAMED_PROVIDER_READS_RECORDS", False)
    unnamed(client)
    done = name_one(client, OWNER, requests_for(client, OWNER)[0]["id"])
    assert done.status_code == 200 and not any("records" in line for line in done.json()["successor_gets"])


def test_a_departing_provider_hidden_for_now_holds_the_request_open_and_says_so(client, isolated_app_database, naming):
    # Their role changed for a while: provider_grants can't see their grant, but it still stands.
    db = seed(isolated_app_database)
    unnamed(client)
    db.users.update_one({"id": VET}, {"$set": {"role": "horse_owner"}})
    [mine] = requests_for(client, OWNER)
    assert mine["status"] == "pending" and mine["can_name"] is False and mine["can_decide"] is True
    assert mine["cannot_name_reason"] == "Naming a provider for this horse isn't available right now."
    assert mine["access_ends_on"] is None                                           # no end date beside a refusal
    refused = name_one(client, OWNER, mine["id"])
    assert refused.status_code == 409 and "right now" in refused.json()["detail"]
    assert db.provider_succession_requests.find_one({"id": mine["id"]})["status"] == "pending"   # not closed for good
    assert client.post(f"{MINE}/{mine['id']}/later", headers=h(OWNER)).status_code == 200      # they can quiet it


def test_an_expired_grant_holds_nothing_open_and_a_real_handover_leaves_a_hidden_provider_nameable(
        client, isolated_app_database, naming, staff):
    db = seed(isolated_app_database)
    unnamed(client, handover_on=today())
    db.users.update_one({"id": VET}, {"$set": {"role": "horse_owner"}})               # hidden from provider_grants
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"ends_at": "2026-01-02T00:00:00+00:00"}})
    bella = next(r for r in requests_for(client, OWNER) if r["horse_name"] == "Bella")
    assert bella["status"] == "withdrawn"                                          # ended on its own: nothing to hold
    assert run(client)["handed_over"] == 1                                         # the real pass ends Duke's assignment
    duke = next(r for r in requests_for(client, OWNER2) if r["horse_name"] == "Duke")
    assert duke["status"] == "pending" and duke["can_name"] is True                # ended by the handover: nameable


def test_a_pass_landing_mid_read_leaves_the_request_nameable(client, isolated_app_database, naming, monkeypatch):
    from core import provider_succession as ps
    db = seed(isolated_app_database)
    unnamed(client, handover_on=today())
    db.users.update_one({"id": VET}, {"$set": {"role": "horse_owner"}})               # hidden: the first answer is "none"
    real, ran = ps._no_premise, []

    async def racing(app_db, row, horse):
        out = await real(app_db, row, horse)
        if not ran:   # the daily pass lands right after the first answer
            ran.append(await ps.run_handovers(app_db))
        return out
    monkeypatch.setattr(ps, "_no_premise", racing)
    [bella] = [r for r in requests_for(client, OWNER) if r["horse_name"] == "Bella"]
    assert ran and ran[0]["handed_over"] == 1
    assert bella["status"] == "pending"                                            # not closed for good
    monkeypatch.setattr(ps, "_no_premise", real)
    assert next(r for r in requests_for(client, OWNER) if r["horse_name"] == "Bella")["can_name"] is True


def test_an_expired_grant_the_pass_revoked_isnt_ended_by_the_handover(client, isolated_app_database, naming, staff):
    db = seed(isolated_app_database)
    unnamed(client, handover_on=today())
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"ends_at": "2026-01-02T00:00:00+00:00"}})
    assert run(client)["handed_over"] == 1                                         # nobody read it before the pass
    bella = next(r for r in requests_for(client, OWNER) if r["horse_name"] == "Bella")
    assert bella["status"] == "withdrawn"                                          # it ran out on its own


def test_a_sale_closes_an_unnamed_request_for_the_provider_too(client, isolated_app_database, naming):
    db = seed(isolated_app_database)
    unnamed(client)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": STRANGER}})
    states = {r["horse_name"]: r["status"] for i in client.get(START, headers=h(VET)).json()["items"] for r in i["requests"]}
    assert states["Bella"] == "withdrawn"
    assert requests_for(client, STRANGER) == [] and requests_for(client, OWNER) == []


def test_a_grant_run_out_before_the_pass_supplies_no_accept_and_the_notice_promises_nothing(
        client, isolated_app_database, enabled, staff):
    db = seed(isolated_app_database)
    handover(client, handover_on=today())                                           # named: to NEXT
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"ends_at": "2026-01-02T00:00:00+00:00"}})
    db.horse_provider_assignments.update_one({"id": "su-a2"}, {"$set": {"status": "revoked"}})   # the barn ended Duke's
    assert run(client)["handed_over"] == 1
    bella = _bella(client)
    assert decide(client, OWNER, bella["id"]).status_code == 409                    # an expired grant isn't a premise
    assert db.provider_succession_requests.find_one({"id": bella["id"]})["status"] == "withdrawn"
    told = db.notifications.find_one({"user_id": VET, "event_type": "provider_succession.handed_over"})
    assert "None of your own access" in told["summary"] and "can still" not in told["summary"]


def test_the_took_effect_notice_promises_only_what_owners_can_still_do(client, isolated_app_database, enabled, staff):
    db = seed(isolated_app_database)
    handover(client, handover_on=today())
    for uid in (OWNER, OWNER2):                                                     # every owner answered already
        rid = requests_for(client, uid)[0]["id"]
        assert decide(client, uid, rid, "decline").status_code == 200
    assert run(client)["handed_over"] == 1
    told = db.notifications.find_one({"user_id": VET, "event_type": "provider_succession.handed_over"})
    assert "ended on" in told["summary"] and "can still" not in told["summary"]



@pytest.mark.parametrize("record", [{"user_ids": [STRANGER, NEXT]}, {"owner_user_id": NEXT}, {"linked_user_id": NEXT}])
def test_any_person_on_an_owner_record_counts_as_owning_it(client, isolated_app_database, enabled, record):
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "su-rec", "barn_id": BARN, **record})
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": ["su-rec"]}})
    assert handover(client).json()["requests"] == 1
    assert db.provider_succession_requests.count_documents({"horse_id": "su-h1"}) == 0


def test_a_paying_account_link_alone_isnt_owning_so_they_can_be_handed_it(client, isolated_app_database, enabled):
    # Founder C27: an account link on a record is never the owner.
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "su-rec", "barn_id": BARN, "user_id": STRANGER, "account_user_id": NEXT})
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": ["su-rec"]}})
    assert handover(client).json()["requests"] == 2
    assert decide(client, OWNER, _bella(client)["id"]).status_code == 200


# --- a successor who owns the horse, with naming on (lead ruling, 9 Nov 2026) ---------------------------------

def _third_provider(db, uid="su-third"):
    db.users.insert_one({"id": uid, "barn_id": OTHER_BARN, "role": "farrier", "full_name": "Su-Third",
                         "email": uid + "@example.invalid", "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": OTHER_BARN, "barn_id": OTHER_BARN,
                                       "account_type": "facility", "role": "farrier", "role_status": "active",
                                       "membership_status": "active"})
    return uid


def test_with_naming_on_the_other_owners_name_a_provider_for_a_horse_the_successor_co_owns(client, isolated_app_database,
                                                                                          naming):
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "su-rec", "barn_id": BARN, "user_id": NEXT})
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": ["su-rec"]}})
    made = handover(client).json()
    assert made["requests"] == 2 and sorted(made["requested_horse_ids"]) == ["su-h1", "su-h2"]
    row = db.provider_succession_requests.find_one({"horse_id": "su-h1"})
    assert row["successor_user_id"] is None and row["successor_name"] is None and row["expires_at"] is None
    assert db.provider_succession_requests.find_one({"horse_id": "su-h2"})["successor_user_id"] == NEXT   # Duke as before
    [mine] = requests_for(client, OWNER)
    assert mine["needs_name"] is True and mine["can_name"] is True and mine["can_accept"] is False
    [told] = [n for n in _named(db, OWNER, "provider_succession.name_requested") if n["subject_horse_ids"] == ["su-h1"]]
    assert "won't hand Bella to the co-owner they named" in told["summary"] and "now or later" in told["summary"]
    assert "hasn't named anyone" not in told["summary"]                              # they did name someone
    assert told["link"] == "/owner/horses/su-h1#provider-handover"
    [told_them] = _named(db, NEXT, "provider_succession.name_requested")             # told as an owner, too
    assert "won't hand Bella to you, as you own it" in told_them["summary"]
    [theirs] = [r for r in requests_for(client, NEXT) if r["horse_id"] == "su-h1"]   # an owner's page shows it, as any owner's
    assert theirs["needs_name"] is True and theirs["successor_name"] is None
    # The page says why, per reader, and never carries the successor's id.
    assert (theirs["not_handed_as"], theirs["named_you"]) == ("owner", True)
    assert (mine["not_handed_as"], mine["named_you"]) == ("owner", False) and NEXT not in str(mine)
    assert db.notifications.count_documents({"event_type": ps.OWNED_NOTICE}) == 0    # asked, so not also just told
    other = _third_provider(db)
    assert name_one(client, OWNER, mine["id"], NEXT).status_code == 409              # still an owner, still not its provider
    done = name_one(client, OWNER, mine["id"], other)
    assert done.status_code == 200, done.text
    assert db.horse_access_grants.find_one({"grantee_user_id": other, "horse_id": "su-h1"})["status"] == "active"
    assert db.horse_access_grants.count_documents({"grantee_user_id": NEXT, "horse_id": "su-h1"}) == 0


def test_with_naming_on_a_successor_who_owns_the_horse_alone_is_asked_as_its_owner(client, isolated_app_database, naming):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h2"}, {"$set": {"owner_id": NEXT}})
    handover(client)
    row = db.provider_succession_requests.find_one({"horse_id": "su-h2"})
    assert row["successor_user_id"] is None and row["expires_at"] is None
    [told] = _named(db, NEXT, "provider_succession.name_requested")
    assert told["subject_horse_ids"] == ["su-h2"] and "won't hand Duke to you, as you own it" in told["summary"]
    rows = client.get("/api/notifications", headers=h(NEXT)).json()
    rows = rows.get("items", rows) if isinstance(rows, dict) else rows
    assert [n.get("action_needed") for n in rows if n.get("event_type") == "provider_succession.name_requested"] == [True]
    [duke] = [r for r in requests_for(client, NEXT) if r["horse_id"] == "su-h2"]
    assert duke["can_name"] is True
    assert name_one(client, NEXT, duke["id"], NEXT).status_code in (409, 422)         # never themself
    assert name_one(client, NEXT, duke["id"], _third_provider(db)).status_code == 200


def test_when_the_date_comes_the_departing_provider_is_told_what_owners_can_still_do_per_horse(
        client, isolated_app_database, naming, staff):
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "su-rec", "barn_id": BARN, "user_id": NEXT})
    db.horses.update_one({"id": "su-h1"}, {"$set": {"secondary_owner_ids": ["su-rec"]}})
    handover(client, handover_on=today())
    assert run(client)["handed_over"] == 1
    [told] = _named(db, VET, "provider_succession.handed_over")
    assert "Owners can still accept Su-Next." in told["summary"]                     # Duke names them
    assert "Where nobody is named, owners can still name a new provider." in told["summary"]   # Bella names nobody


def _guardian_vet_alone(db, monkeypatch):
    """The minor owns Bella alone and her only guardian is a vet: the one person who decides for it."""
    monkeypatch.setitem(ROLES, "su-mum", ("veterinarian", BARN))
    db.users.update_one({"id": "su-mum"}, {"$set": {"role": "veterinarian"}})
    db.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": "su-teen", "secondary_owner_ids": []}})


@pytest.mark.parametrize("switches", ["succession", "succession,succession_naming"])
def test_a_successor_who_is_the_only_one_deciding_isnt_handed_it_and_is_told(client, family, monkeypatch, switches):
    # They couldn't accept their own handover, so a request naming them would only expire while the access ends.
    monkeypatch.setenv("PROVIDER_FEATURES", switches)
    db = family
    _guardian_vet_alone(db, monkeypatch)
    assert handover(client, successor_user_id="su-mum").status_code == 201
    row = db.provider_succession_requests.find_one({"horse_id": "su-h1"})
    if "naming" in switches:
        assert row["successor_user_id"] is None and row["expires_at"] is None
        [told] = _named(db, "su-mum", "provider_succession.name_requested")
    else:
        assert row is None
        [told] = _named(db, "su-mum", ps.OWNED_NOTICE)
    assert "won't hand Bella to you, as you decide for it" in told["summary"]
    assert db.notifications.count_documents({"user_id": "su-teen"}) == 0          # never the minor
    if "naming" in switches:   # the minor owner's page: told why, without being told the guardian is a co-owner
        [hers] = [r for r in requests_for(client, "su-teen") if r["horse_id"] == "su-h1"]
        assert (hers["not_handed_as"], hers["named_you"]) == ("decider", False)
        [mums] = [r for r in requests_for(client, "su-mum") if r["horse_id"] == "su-h1"]
        assert (mums["not_handed_as"], mums["named_you"]) == ("decider", True)


def test_the_date_message_doesnt_promise_an_accept_while_an_owner_is_naming(client, isolated_app_database, naming, staff):
    db = seed(isolated_app_database)
    unnamed(client, handover_on=today())
    other = _third_provider(db)
    # Bella mid-naming, exactly as name() claims it; Duke still names nobody.
    db.provider_succession_requests.update_one({"horse_id": "su-h1"}, {"$set": {
        "successor_user_id": other, "successor_name": "Su-Third", "named_by": OWNER, "status": "accepting",
        "named_at": datetime.now(timezone.utc).isoformat(), "claimed_at": datetime.now(timezone.utc).isoformat()}})
    run(client)
    [told] = _named(db, VET, "provider_succession.handed_over")
    assert "can still accept" not in told["summary"] and "Owners can still name a new provider." in told["summary"]


def test_a_successor_selling_their_share_doesnt_end_the_other_owners_request(client, isolated_app_database, naming):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": NEXT, "secondary_owner_ids": [OWNER]}})
    handover(client)
    row = db.provider_succession_requests.find_one({"horse_id": "su-h1"})
    assert row["owner_user_id"] == OWNER and row["successor_user_id"] is None       # asked: an owner who isn't them
    db.horses.update_one({"id": "su-h1"}, {"$set": {"owner_id": OWNER, "secondary_owner_ids": []}})   # NEXT sells out
    [bella] = [r for r in requests_for(client, OWNER) if r["horse_id"] == "su-h1"]
    assert bella["status"] == "pending" and bella["can_name"] is True


def test_the_date_message_promises_naming_only_while_naming_is_on(client, isolated_app_database, naming, staff,
                                                                   monkeypatch):
    db = seed(isolated_app_database)
    unnamed(client, handover_on=today())
    monkeypatch.setenv("PROVIDER_FEATURES", "succession")                          # naming switched off since
    run(client)
    [told] = _named(db, VET, "provider_succession.handed_over")
    assert "ended on" in told["summary"] and "can still name" not in told["summary"]


def test_the_successor_never_reads_who_made_the_predecessors_visits_or_their_practice(client, isolated_app_database,
                                                                                      monkeypatch):
    # Lead, 9 Nov 2026: nobody decided the successor reads the predecessor's practice (14a), and no screen does.
    from core.authorship import AUTHOR_FIELDS
    monkeypatch.setenv("PROVIDER_FEATURES", "succession,visit_attribution")
    db = seed(isolated_app_database)
    _accepted(client, db)
    db.provider_visits.update_one({"id": "pvisit_old"}, {"$set": {   # as a visit made since 14a records it
        "created_by_user_id": VET, "created_by_name": "Su-Vet", "created_by_role": "veterinarian",
        "created_by_org": "Cedar Equine Vets"}})
    r = client.get(READ.format("su-h1"), headers=h(NEXT))
    assert r.status_code == 200, r.text
    visits = [v for handover in r.json()["handovers"] for v in handover["visits"]]
    assert visits                                                                   # the read still shows them
    for visit in visits:
        assert "attribution" not in visit and not set(AUTHOR_FIELDS) & set(visit)
    assert "Cedar Equine Vets" not in r.text
