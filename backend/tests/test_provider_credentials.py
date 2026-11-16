"""FF-27-R002: professional credential claims and their manual verification
(core/provider_credentials.py; FD-2026-09-20-01 D-V3, D-V10; VET-03 items 2-4).

Real application and normal JWT against the test database. The privileged
session (P01-D) is stubbed to an ok verdict with a recorder, so the tests can
also assert that every reviewer decision demands a fresh step-up.
"""
from datetime import datetime, timedelta, timezone

import pytest

from core import privileged_session
from core import provider_credentials as pc
from core.auth import create_token

BARN = "pcred-barn"
VET, VET2, OWNER, ADMIN = "pcred-vet", "pcred-vet2", "pcred-owner", "pcred-admin"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")


@pytest.fixture
def step_ups(monkeypatch):
    calls = []
    monkeypatch.setattr(privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(privileged_session, "touch_activity", lambda user, db=None: None)
    monkeypatch.setattr(privileged_session, "enforce_step_up",
                        lambda user, now=None: calls.append(user.get("id")) or {"ok": True})
    return calls


def headers(uid, role):
    return {"Authorization": "Bearer " + create_token(uid, role, BARN), "X-Active-Barn": BARN}


VET_H = lambda: headers(VET, "veterinarian")  # noqa: E731
ADMIN_H = lambda: headers(ADMIN, "admin")  # noqa: E731


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Synthetic barn", "status": "active"})
    people = [(VET, "veterinarian", None), (VET2, "farrier", None), (OWNER, "horse_owner", None),
              (ADMIN, "admin", "platform_admin")]
    for uid, role, platform in people:
        row = {"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
               "email": uid + "@example.invalid", "email_verified": True,
               "account_status": "active", "role_status": "active"}
        if platform:
            row["platform_role"] = platform
        db.users.insert_one(row)
        db.account_memberships.insert_one({"id": f"member-{uid}", "user_id": uid, "account_id": BARN,
                                           "barn_id": BARN, "account_type": "facility", "role": role,
                                           "role_status": "active", "membership_status": "active"})
    return db


CLAIM = {"kind": "veterinary_license", "credential_label": "Veterinary licence", "issuer": "Synthetic State Board",
         "jurisdiction": "us-ky", "license_number": "SYN-0001", "claimed_expires_at": "2030-12-31"}


def claim(client, body=None, h=None):
    return client.post("/api/service-provider/credentials", headers=h or VET_H(), json=body or CLAIM)


def decide(client, cid, action, revision, **extra):
    return client.post(f"/api/admin/provider-credentials/{cid}/decision", headers=ADMIN_H(),
                       json={"action": action, "expected_revision": revision, **extra})


VERIFY = {"source": "https://board.example.invalid/lookup (synthetic)", "identity_match": True,
          "authority_status_seen": "Active", "evidence_note": "Synthetic rehearsal record"}


def future(days=365):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert claim(client).status_code == 404
    assert client.get("/api/service-provider/credentials", headers=VET_H()).status_code == 404
    assert client.get("/api/admin/provider-credentials", headers=ADMIN_H()).status_code == 404
    assert isolated_app_database.provider_credentials.count_documents({}) == 0


def test_a_claim_is_pending_and_self_reported_until_a_reviewer_verifies_it(
        client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    r = claim(client)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "pending_review" and body["effective_status"] == "pending"
    assert body["self_reported"] is True and body["verification"] is None and body["jurisdiction"] == "US-KY"
    assert claim(client).status_code == 409  # the same credential twice

    queue = client.get("/api/admin/provider-credentials", headers=ADMIN_H())
    assert queue.status_code == 200 and queue.json()["count"] == 1
    item = queue.json()["items"][0]
    assert item["provider"]["id"] == VET and item["license_number"] == "SYN-0001"

    done = decide(client, body["id"], "verify", 0, expires_at=future(), **VERIFY)
    assert done.status_code == 200, done.text
    assert step_ups == [ADMIN]
    row = db.provider_credentials.find_one({"id": body["id"]})
    assert row["status"] == "verified" and row["self_reported"] is False and row["revision"] == 1
    assert row["verification"]["reviewer_user_id"] == ADMIN and row["verification"]["identity_match"] is True
    assert row["verification"]["source"] == VERIFY["source"]
    assert row["verification"]["authority_status_seen"] == "Active"
    assert [h["event"] for h in row["history"]] == ["claimed", "verify"]
    assert row["history"][1]["actor_user_id"] == ADMIN and row["history"][1]["from"] == "pending_review"

    own = client.get("/api/service-provider/credentials", headers=VET_H()).json()
    assert [i["status"] for i in own["summary"]["credentials"]] == ["verified"]
    assert own["items"][0]["effective_status"] == "verified"
    assert "reviewer_user_id" not in (own["items"][0]["verification"] or {})
    assert all("actor_user_id" not in h for h in own["items"][0]["history"])


@pytest.mark.parametrize("bad,why", [
    ({"identity_match": False}, "identity"), ({"source": ""}, "source"), ({"authority_status_seen": None}, "status"),
])
def test_verification_records_the_manual_check_or_refuses(client, isolated_app_database, enabled, step_ups, bad, why):
    db = seed(isolated_app_database)
    cid = claim(client).json()["id"]
    r = decide(client, cid, "verify", 0, expires_at=future(), **{**VERIFY, **bad})
    assert r.status_code == 422, (why, r.text)
    assert db.provider_credentials.find_one({"id": cid})["status"] == "pending_review"


def test_a_past_expiry_cannot_be_verified(client, isolated_app_database, enabled, step_ups):
    seed(isolated_app_database)
    cid = claim(client).json()["id"]
    assert decide(client, cid, "verify", 0, expires_at=future(-1), **VERIFY).status_code == 422


def test_expiry_has_no_grace_period():
    now = datetime(2026, 10, 25, 12, tzinfo=timezone.utc)
    row = {"status": "verified", "expires_at": "2026-10-25T12:00:00+00:00", "restrictions": []}
    assert pc.effective_status(row, now) == "expired"
    assert pc.effective_status(row, now - timedelta(microseconds=1)) == "verified"
    dated = {"status": "verified", "expires_at": pc.iso(pc.parse_instant("2026-10-25")), "restrictions": []}
    assert pc.effective_status(dated, datetime(2026, 10, 25, 23, 59, tzinfo=timezone.utc)) == "verified"
    assert pc.effective_status(dated, datetime(2026, 10, 26, 0, 0, tzinfo=timezone.utc)) == "expired"
    assert pc.effective_status(None) == "unknown"
    assert pc.summary([]) == {"credentials": [], "on_record": False, "adverse": False}


def test_suspend_restrict_reinstate_and_revoke_are_explicit_and_attributed(
        client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    cid = claim(client).json()["id"]
    assert decide(client, cid, "verify", 0, expires_at=future(), **VERIFY).status_code == 200
    assert decide(client, cid, "restrict", 1, restrictions=["No controlled substances"],
                  reason="Board order").json()["effective_status"] == "verified_restricted"
    assert decide(client, cid, "suspend", 2).status_code == 422  # a reason is required
    assert decide(client, cid, "suspend", 2, reason="Board suspension").json()["effective_status"] == "suspended"
    assert decide(client, cid, "restrict", 3, restrictions=["x"], reason="y").status_code == 409
    reinstated = decide(client, cid, "reinstate", 3, reason="Reinstated", expires_at=future(), **VERIFY).json()
    # A reinstatement keeps the recorded restrictions unless the reviewer changes them.
    assert reinstated["effective_status"] == "verified_restricted"
    assert reinstated["restrictions"] == ["No controlled substances"]
    assert len(reinstated["verification_history"]) == 2
    assert decide(client, cid, "revoke", 4, reason="Board revocation").json()["effective_status"] == "revoked"
    assert decide(client, cid, "reinstate", 5, reason="no", **VERIFY).status_code == 409  # revocation is final
    row = db.provider_credentials.find_one({"id": cid})
    assert [h["event"] for h in row["history"]] == ["claimed", "verify", "restrict", "suspend", "reinstate", "revoke"]
    assert all(h["actor_user_id"] == ADMIN for h in row["history"][1:])
    assert len(step_ups) == 8  # every decision attempt, refused ones included, demanded step-up


def test_a_stale_reviewer_or_a_self_review_changes_nothing(client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    cid = claim(client).json()["id"]
    assert decide(client, cid, "verify", 3, expires_at=future(), **VERIFY).status_code == 409  # wrong revision
    db.provider_credentials.update_one({"id": cid}, {"$set": {"provider_user_id": ADMIN}})
    assert decide(client, cid, "verify", 0, **VERIFY).status_code == 403
    assert db.provider_credentials.find_one({"id": cid})["status"] == "pending_review"


def test_only_providers_claim_and_only_platform_reviewers_decide(client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    assert claim(client, h=headers(OWNER, "horse_owner")).status_code == 403
    cid = claim(client).json()["id"]
    r = client.post(f"/api/admin/provider-credentials/{cid}/decision", headers=VET_H(),
                    json={"action": "verify", "expected_revision": 0, **VERIFY})
    assert r.status_code == 403
    assert client.get("/api/admin/provider-credentials", headers=VET_H()).status_code == 403
    assert db.provider_credentials.find_one({"id": cid})["status"] == "pending_review"


def test_withdrawal_ends_the_claim_and_allows_a_new_one(client, isolated_app_database, enabled, step_ups):
    seed(isolated_app_database)
    cid = claim(client).json()["id"]
    w = client.post(f"/api/service-provider/credentials/{cid}/withdraw", headers=VET_H(), json={"reason": "typo"})
    assert w.status_code == 200 and w.json()["effective_status"] == "withdrawn"
    assert client.post(f"/api/service-provider/credentials/{cid}/withdraw", headers=VET_H()).status_code == 409
    assert claim(client).status_code == 200
    other = client.post(f"/api/service-provider/credentials/{cid}/withdraw", headers=headers(VET2, "farrier"))
    assert other.status_code == 404


def test_a_role_change_does_not_touch_a_credential(client, isolated_app_database, enabled, step_ups):
    """AT-09: changing provider class never elevates or verifies anything."""
    db = seed(isolated_app_database)
    cid = claim(client).json()["id"]
    db.users.update_one({"id": VET}, {"$set": {"role": "service_provider", "provider_type": "veterinarian"}})
    own = client.get("/api/service-provider/credentials", headers=headers(VET, "service_provider")).json()
    assert own["items"][0]["status"] == "pending_review"
    assert [i["status"] for i in own["summary"]["credentials"]] == ["pending"]
    assert db.provider_credentials.find_one({"id": cid})["revision"] == 0


def test_summary_shows_status_without_numbers_or_evidence():
    now = datetime(2026, 10, 25, tzinfo=timezone.utc)
    rows = [
        {"id": "a", "kind": "veterinary_license", "credential_label": "L", "jurisdiction": "US-KY",
         "license_number": "SECRET", "status": "verified", "expires_at": "2027-01-01T00:00:00+00:00",
         "restrictions": ["r"], "verification": {"evidence_note": "SECRET", "reviewer_user_id": "SECRET"}},
        {"id": "b", "kind": "veterinary_license", "credential_label": "L2", "jurisdiction": "US-TN",
         "license_number": "SECRET", "status": "pending_review", "restrictions": []},
        {"id": "c", "kind": "certification", "credential_label": "C", "jurisdiction": "US",
         "license_number": "SECRET", "status": "withdrawn", "restrictions": []},
        {"id": "d", "kind": "certification", "credential_label": "D", "jurisdiction": "US",
         "license_number": "SECRET", "status": "rejected", "restrictions": []},
    ]
    out = pc.summary(rows, now)
    assert "status" not in out and out["on_record"] is True and out["adverse"] is False
    assert [(i["id"], i["status"], i["self_reported_only"], i["restricted"]) for i in out["credentials"]] == [
        ("a", "verified_restricted", False, True), ("b", "pending", True, False)]
    assert "SECRET" not in repr(out)
    expired = pc.summary([{**rows[0], "expires_at": "2026-01-01T00:00:00+00:00"}], now)
    assert [i["status"] for i in expired["credentials"]] == ["expired"] and expired["adverse"] is True


def test_the_owner_deciding_a_client_request_sees_the_providers_credential_status(
        client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    db.provider_client_requests.insert_one({
        "id": "pcr_cred0000000000000001", "provider_user_id": VET, "provider_name": "Pcred-Vet",
        "provider_category": "vet", "owner_user_id": OWNER, "status": "pending",
        "created_at": now.isoformat(), "expires_at": (now + timedelta(days=14)).isoformat()})
    owner_h = headers(OWNER, "horse_owner")
    first = client.get("/api/me/client-requests", headers=owner_h).json()["requests"][0]
    assert first["provider_credentials"] == {"credentials": [], "on_record": False, "adverse": False}
    cid = claim(client).json()["id"]
    pending = client.get("/api/me/client-requests", headers=owner_h).json()["requests"][0]
    assert [i["status"] for i in pending["provider_credentials"]["credentials"]] == ["pending"]
    decide(client, cid, "verify", 0, expires_at=future(), **VERIFY)
    verified = client.get("/api/me/client-requests", headers=owner_h).json()["requests"][0]
    assert [i["status"] for i in verified["provider_credentials"]["credentials"]] == ["verified"]
    assert "SYN-0001" not in repr(verified)


def test_an_adverse_state_cannot_be_hidden_by_withdrawing_or_claiming_again(
        client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    cid = claim(client).json()["id"]
    assert decide(client, cid, "verify", 0, expires_at=future(), **VERIFY).status_code == 200
    assert decide(client, cid, "suspend", 1, reason="Board suspension").status_code == 200
    withdraw = client.post(f"/api/service-provider/credentials/{cid}/withdraw", headers=VET_H())
    assert withdraw.status_code == 409
    assert claim(client).status_code == 409  # the same number while suspended
    assert decide(client, cid, "revoke", 2, reason="Board revocation").status_code == 200
    assert claim(client).status_code == 409  # nor after revocation
    assert client.post(f"/api/service-provider/credentials/{cid}/withdraw", headers=VET_H()).status_code == 409
    owner_view = client.get("/api/service-provider/credentials", headers=VET_H()).json()["summary"]
    assert [i["status"] for i in owner_view["credentials"]] == ["revoked"] and owner_view["adverse"] is True
    assert db.provider_credentials.count_documents({}) == 1


def test_an_expired_credential_stays_visible_while_its_renewal_is_pending(
        client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    cid = claim(client).json()["id"]
    assert decide(client, cid, "verify", 0, expires_at=future(), **VERIFY).status_code == 200
    db.provider_credentials.update_one({"id": cid}, {"$set": {"expires_at": future(-1)}})
    assert client.post(f"/api/service-provider/credentials/{cid}/withdraw", headers=VET_H()).status_code == 409
    renewal = claim(client)
    assert renewal.status_code == 200, renewal.text
    assert renewal.json()["renewal_of"] == [cid]
    summary = client.get("/api/service-provider/credentials", headers=VET_H()).json()["summary"]
    assert sorted(i["status"] for i in summary["credentials"]) == ["expired", "pending"]
    assert summary["adverse"] is True
    assert claim(client).status_code == 409  # one renewal at a time


def test_no_global_verified_flag_masks_an_adverse_licence():
    """AT-12: an expired licence beside a verified certification is not 'verified'."""
    now = datetime(2026, 10, 25, tzinfo=timezone.utc)
    rows = [{"id": "lic", "kind": "veterinary_license", "credential_label": "L", "jurisdiction": "US-KY",
             "status": "verified", "expires_at": "2026-01-01T00:00:00+00:00", "restrictions": []},
            {"id": "cert", "kind": "certification", "credential_label": "C", "jurisdiction": "US",
             "status": "verified", "expires_at": None, "restrictions": []}]
    out = pc.summary(rows, now)
    assert "status" not in out and out["adverse"] is True
    assert {i["id"]: i["status"] for i in out["credentials"]} == {"lic": "expired", "cert": "verified"}


def test_a_credential_needs_an_expiry_or_an_explicit_none(client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    cid = claim(client).json()["id"]
    assert decide(client, cid, "verify", 0, **VERIFY).status_code == 422
    done = decide(client, cid, "verify", 0, no_expiry_confirmed=True, **VERIFY)
    assert done.status_code == 200, done.text
    assert db.provider_credentials.find_one({"id": cid})["verification"]["no_expiry_confirmed"] is True
    # Every kind needs the expiry or an explicit none, so filing a licence
    # under another kind does not skip the rule.
    cert = claim(client, {**CLAIM, "kind": "certification", "license_number": "CERT-1"}).json()["id"]
    assert decide(client, cert, "verify", 0, **VERIFY).status_code == 422


@pytest.mark.parametrize("value", ["9999-12-31T23:00:00-05:00", "0001-01-01T00:00:00+05:00",
                                   "2026-10-25T12:00:00", "not a date"])
def test_unparseable_or_out_of_range_dates_are_422_not_500(client, isolated_app_database, enabled, step_ups, value):
    seed(isolated_app_database)
    r = claim(client, {**CLAIM, "claimed_expires_at": value})
    assert r.status_code == 422, r.text
    cid = claim(client).json()["id"]
    assert decide(client, cid, "verify", 0, **{**VERIFY, "expires_at": value}).status_code == 422


def test_an_unreadable_stored_expiry_never_reads_as_verified():
    assert pc.effective_status({"status": "verified", "expires_at": "garbage", "restrictions": []}) == "unknown"


def test_switch_off_leaves_the_client_request_list_unchanged(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    db = seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    db.provider_client_requests.insert_one({
        "id": "pcr_cred0000000000000002", "provider_user_id": VET, "owner_user_id": OWNER, "status": "pending",
        "created_at": now.isoformat(), "expires_at": (now + timedelta(days=14)).isoformat()})
    row = client.get("/api/me/client-requests", headers=headers(OWNER, "horse_owner")).json()["requests"][0]
    assert "provider_credentials" not in row


def test_a_stale_step_up_refuses_with_no_write(client, isolated_app_database, enabled, step_ups, monkeypatch):
    db = seed(isolated_app_database)
    cid = claim(client).json()["id"]
    from fastapi import HTTPException

    def stale(user, now=None):
        raise HTTPException(403, "step_up_required")
    monkeypatch.setattr(privileged_session, "enforce_step_up", stale)
    assert decide(client, cid, "verify", 0, expires_at=future(), **VERIFY).status_code == 403
    assert db.provider_credentials.find_one({"id": cid})["revision"] == 0
    assert client.get(f"/api/admin/provider-credentials/{cid}", headers=VET_H()).status_code == 403


@pytest.mark.parametrize("variant", [{"license_number": "syn-0001"}, {"license_number": "SYN 0001"},
                                     {"license_number": "syn0001", "kind": "professional_license"},
                                     {"jurisdiction": " US-KY "}])
def test_a_variant_of_a_suspended_licence_cannot_be_claimed(client, isolated_app_database, enabled, step_ups, variant):
    seed(isolated_app_database)
    cid = claim(client).json()["id"]
    assert decide(client, cid, "verify", 0, expires_at=future(), **VERIFY).status_code == 200
    assert decide(client, cid, "suspend", 1, reason="Board suspension").status_code == 200
    assert claim(client, {**CLAIM, **variant}).status_code == 409


def test_a_verified_credential_cannot_be_withdrawn_ahead_of_a_suspension(
        client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    cid = claim(client).json()["id"]
    assert decide(client, cid, "verify", 0, expires_at=future(), **VERIFY).status_code == 200
    assert client.post(f"/api/service-provider/credentials/{cid}/withdraw", headers=VET_H()).status_code == 409
    assert decide(client, cid, "suspend", 1, reason="Board suspension").status_code == 200
    assert db.provider_credentials.find_one({"id": cid})["status"] == "suspended"


def test_a_renewal_carries_the_expired_credentials_restrictions(client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    cid = claim(client).json()["id"]
    assert decide(client, cid, "verify", 0, expires_at=future(), restrictions=["Large animal only"],
                  **VERIFY).status_code == 200
    db.provider_credentials.update_one({"id": cid}, {"$set": {"expires_at": future(-1)}})
    renewal = claim(client, {**CLAIM, "license_number": "syn 0001"}).json()
    assert renewal["renewal_of"] == [cid] and renewal["prior_restrictions"] == ["Large animal only"]
    detail = client.get(f"/api/admin/provider-credentials/{renewal['id']}", headers=ADMIN_H()).json()
    assert [r["id"] for r in detail["related"]] == [cid]
    done = decide(client, renewal["id"], "verify", 0, expires_at=future(), **VERIFY).json()
    assert done["effective_status"] == "verified_restricted" and done["restrictions"] == ["Large animal only"]


def test_reinstating_keeps_the_recorded_expiry(client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    cid = claim(client, {**CLAIM, "kind": "farrier_certification"}).json()["id"]
    expiry = future(200)
    assert decide(client, cid, "verify", 0, expires_at=expiry, **VERIFY).status_code == 200
    assert decide(client, cid, "suspend", 1, reason="Lapsed insurance").status_code == 200
    assert decide(client, cid, "reinstate", 2, reason="Rechecked", **VERIFY).status_code == 200
    assert pc.parse_instant(db.provider_credentials.find_one({"id": cid})["expires_at"]) == pc.parse_instant(expiry)


def test_the_providers_own_view_hides_reviewers_in_every_verification(client, isolated_app_database, enabled, step_ups):
    seed(isolated_app_database)
    cid = claim(client).json()["id"]
    decide(client, cid, "verify", 0, expires_at=future(), **VERIFY)
    own = client.get("/api/service-provider/credentials", headers=VET_H()).json()["items"][0]
    assert ADMIN not in repr(own) and "Synthetic rehearsal record" not in repr(own)
    assert own["verification_history"][0]["authority_status_seen"] == "Active"


def test_throwaway_claims_cannot_push_an_adverse_credential_out_of_the_summary(
        client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    cid = claim(client).json()["id"]
    decide(client, cid, "verify", 0, expires_at=future(), **VERIFY)
    decide(client, cid, "suspend", 1, reason="Board suspension")
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    db.provider_credentials.insert_many([{"id": f"pcred_junk{i:04d}", "provider_user_id": VET, "status": "withdrawn",
                                          "created_at": old, "kind": "certification", "restrictions": []}
                                         for i in range(250)])
    summary = __import__("asyncio").run(_summary(VET))
    assert summary["adverse"] is True and [i["status"] for i in summary["credentials"]] == ["suspended"]


async def _summary(provider_id):
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
    try:
        return await pc.summary_for(motor[os.environ["DB_NAME"]], provider_id)
    finally:
        motor.close()


def test_open_pending_claims_are_capped(client, isolated_app_database, enabled, step_ups):
    seed(isolated_app_database)
    for i in range(pc.MAX_PENDING_CLAIMS):
        assert claim(client, {**CLAIM, "license_number": f"N-{i}"}).status_code == 200
    assert claim(client, {**CLAIM, "license_number": "N-over"}).status_code == 409


def test_the_review_queue_reads_these_fields_from_the_real_routes(client, isolated_app_database, enabled, step_ups):
    """frontend/src/pages/admin/AdminCredentials.jsx: what it reads, and the section it sits in."""
    from routes.admin_portal._helpers import SECTION_CAPABILITIES

    seed(isolated_app_database)
    assert set(SECTION_CAPABILITIES["credentials"]) == set(pc.QUEUE_ROLES)     # who sees the queue (Q24-1: fewer decide)
    made = claim(client).json()
    listed = client.get("/api/admin/provider-credentials", headers=ADMIN_H(), params={"status": "pending_review"})
    assert listed.status_code == 200, listed.text
    [row] = listed.json()["items"]
    assert {"id", "kind", "credential_label", "effective_status", "created_at"} <= set(row)
    assert {"full_name", "email"} <= set(row["provider"])
    one = client.get(f"/api/admin/provider-credentials/{made['id']}", headers=ADMIN_H()).json()
    assert {"issuer", "jurisdiction", "license_number", "claimed_expires_at", "expires_at", "restrictions", "status",
            "revision", "related"} <= set(one)
    body = {"action": "verify", "expected_revision": one["revision"], "source": "https://board.example.invalid/lookup",
            "authority_status_seen": "Active", "identity_match": True, "evidence_note": None,
            "no_expiry_confirmed": True, "restrictions": []}                  # as the page's decisionBody sends it
    done = client.post(f"/api/admin/provider-credentials/{made['id']}/decision", headers=ADMIN_H(), json=body)
    assert done.status_code == 200 and done.json()["status"] == pc.VERIFIED, done.text


def test_a_decision_tells_the_provider_where_to_look_and_names_no_reviewer(client, isolated_app_database, enabled,
                                                                           step_ups):
    from pathlib import Path

    db = seed(isolated_app_database)
    made = claim(client).json()
    assert decide(client, made["id"], "reject", made["revision"], reason="No such license").status_code == 200
    [note] = list(db.notifications.find({"event_id": made["id"]}, {"_id": 0}))
    assert note["user_id"] == VET and note["event_type"] == "provider_credential.reject"
    assert note["link"] == pc.NOTICE_LINK and "Veterinary licence" in note["summary"]
    assert ADMIN not in str(note) and "No such license" not in str(note)
    app = (Path(__file__).resolve().parents[2] / "frontend/src/App.js").read_text()
    assert f'path="{pc.NOTICE_LINK}"' in app                                    # the link is a real route


def test_a_refused_decision_tells_no_one(client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    made = claim(client).json()
    assert decide(client, made["id"], "suspend", made["revision"], reason="Too early").status_code == 409
    assert decide(client, made["id"], "reject", made["revision"] + 1, reason="Stale").status_code == 409
    assert db.notifications.count_documents({"event_id": made["id"]}) == 0


def test_a_lost_notice_never_fails_a_saved_decision(client, isolated_app_database, enabled, step_ups, monkeypatch):
    from core import in_app_notices

    async def broken(*args, **kwargs):
        raise RuntimeError("bell down")

    db = seed(isolated_app_database)
    monkeypatch.setattr(in_app_notices, "insert_one", broken)
    made = claim(client).json()
    assert decide(client, made["id"], "reject", made["revision"], reason="No such license").status_code == 200
    assert db[pc.COLLECTION].find_one({"id": made["id"]})["status"] == pc.REJECTED


def test_the_providers_card_reads_these_fields_from_the_real_routes(client, isolated_app_database, enabled, step_ups):
    """frontend/src/features/dashboards/ProviderCredentialsCard.jsx: what it sends and what it reads."""
    import re
    from pathlib import Path

    seed(isolated_app_database)
    sent = {"kind": "farrier_certification", "credential_label": "Journeyman farrier", "issuer": "Synthetic Board",
            "jurisdiction": "KY", "license_number": "F-100", "claimed_expires_at": None}
    made = client.post("/api/service-provider/credentials", headers=VET_H(), json=sent)
    assert made.status_code == 200, made.text
    body = client.get("/api/service-provider/credentials", headers=VET_H()).json()
    [row] = body["items"]
    assert {"id", "kind", "credential_label", "issuer", "jurisdiction", "status", "effective_status", "expires_at",
            "restrictions"} <= set(row)
    assert row["status"] == pc.PENDING_REVIEW and row["effective_status"] == pc.EFFECTIVE_PENDING
    verified = decide(client, row["id"], "verify", row["revision"], source="https://board.example.invalid/lookup",
                      identity_match=True, authority_status_seen="Active", expires_at=future(),
                      restrictions=["Equine only"])
    assert verified.status_code == 200, verified.text
    [row] = client.get("/api/service-provider/credentials", headers=VET_H()).json()["items"]
    assert row["effective_status"] == pc.EFFECTIVE_RESTRICTED and row["restrictions"] == ["Equine only"]
    assert row["expires_at"]
    card = (Path(__file__).resolve().parents[2] / "frontend/src/features/dashboards/ProviderCredentialsCard.jsx") \
        .read_text()
    for shown in ("pending", "verified", "verified_restricted", "expired", "suspended", "revoked", "rejected",
                  "withdrawn"):                              # every status a stored row can show (unknown means no row)
        assert re.search(rf"\b{shown}:\s*\[", card), shown
    for kind in pc.KINDS:
        assert re.search(rf"\[\s*\"{kind}\"\s*,", card), kind   # and every kind the route takes can be chosen
    for field in sent:
        assert re.search(rf"\b{field}\b", card), field       # the fields sent above are the ones the card sends

