"""FF-45-R005: testimonial consent records (core/testimonial_consents.py), behind
PROVIDER_FEATURES=testimonial_consents. Founder decisions 27 Oct 2026, A11 + B10.
Real application, normal JWT, test DB; the privileged session is stubbed as in
test_provider_directory.py."""
from datetime import datetime, timedelta, timezone

import pytest

from core import privileged_session
from core.auth import create_token

BARN = "tc-barn"
STAFF, ADULT, KID, PARENT, OTHER = "tc-staff", "tc-adult", "tc-kid", "tc-parent", "tc-other"
ROLES = {STAFF: "admin", ADULT: "horse_owner", KID: "rider", PARENT: "parent", OTHER: "horse_owner"}
URL = "/api/admin/testimonial-consents"
MINE = "/api/me/testimonial-consents"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "testimonial_consents")
    monkeypatch.setattr(privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(privileged_session, "touch_activity", lambda user, db=None: None)


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Consent barn", "status": "active"})
    for uid, role in ROLES.items():
        row = {"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(), "email": uid + "@example.invalid",
               "email_verified": True, "account_status": "active", "role_status": "active"}
        if uid == STAFF:
            row["platform_role"] = "platform_admin"
        if uid == KID:
            row.update({"minor_status": "minor_13_to_17", "student_profile_id": "tc-sp-kid"})
        db.users.insert_one(row)
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.student_profiles.insert_one({"id": "tc-sp-kid", "barn_id": BARN, "minor_status": "minor_13_to_17",
                                    "user_id": KID})
    db.guardian_links.insert_one({"id": "tc-gl", "student_profile_id": "tc-sp-kid", "barn_id": BARN,
                                  "guardian_user_id": PARENT, "status": "active"})
    return db


def later(days=365):
    return (datetime.now(timezone.utc).date() + timedelta(days=days)).isoformat()


BODY = {"testimonial": "EquineSync saved my Sunday evenings.", "media": ["quote", "photo"],
        "channels": ["site", "social"], "audience": "Prospective barn owners in the US", "ends_on": None}


def ask(client, subject=ADULT, uid=STAFF, **over):
    body = {**BODY, "ends_on": later(), "subject_user_id": subject, **over}
    return client.post(URL, headers=h(uid), json=body)


def sign(client, row, uid, **over):
    body = {"terms_hash": row["terms_hash"], "typed_name": uid.title(), **over}
    return client.post(f"{MINE}/{row['id']}/sign", headers=h(uid), json=body)


def usable(client, cid, medium="quote", channel="site", **params):
    return client.get(f"{URL}/{cid}/usable", headers=h(STAFF), params={"medium": medium, "channel": channel, **params})


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert ask(client).status_code == 404
    assert client.get(MINE, headers=h(ADULT)).status_code == 404


def test_staff_record_what_the_founder_listed(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    r = ask(client, incentive={"type": "non_monetary", "disclosure": "A free EquineSync cap, disclosed in the post"})
    assert r.status_code == 201, r.text
    row = r.json()
    assert (row["status"], row["media"], row["channels"]) == ("requested", ["photo", "quote"], ["site", "social"])
    assert row["audience"].startswith("Prospective") and row["ends_on"] == later() and row["minor"] is False
    assert row["incentive"] == {"type": "non_monetary", "disclosure": "A free EquineSync cap, disclosed in the post"}
    assert len(row["terms_hash"]) == 64
    assert db.audit_log.find_one({"action": "testimonial_consent.requested"})["resource_id"] == row["id"]


@pytest.mark.parametrize("over", [
    {"incentive": {"type": "payment"}}, {"incentive": {"type": "credit"}},
    {"incentive": {"type": "non_monetary"}}, {"incentive": {"type": "gift"}}, {"incentive": "none"},
    {"media": []}, {"media": ["audio"]}, {"channels": ["billboard"]}, {"channels": "site"},
    {"audience": " "}, {"testimonial": ""}, {"ends_on": "2020-01-01"}, {"ends_on": "next year"},
])
def test_what_a_request_refuses(client, isolated_app_database, enabled, over):
    db = seed(isolated_app_database)
    assert ask(client, **over).status_code == 422
    assert db.testimonial_consents.count_documents({}) == 0


def test_only_platform_staff_record_or_read_requests(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    assert ask(client, uid=ADULT).status_code == 403
    assert client.get(URL, headers=h(ADULT)).status_code == 403
    assert ask(client, subject="tc-nobody").status_code == 404
    db.users.update_one({"id": OTHER}, {"$set": {"account_status": "suspended"}})
    assert ask(client, subject=OTHER).status_code == 404                         # not a current account


@pytest.mark.parametrize("kind", ["payment", "credit"])
def test_no_payment_or_credit_for_a_testimonial(client, isolated_app_database, enabled, kind):
    seed(isolated_app_database)
    r = ask(client, incentive={"type": kind, "disclosure": "Disclosed"})
    assert r.status_code == 422 and "No payment or credit" in r.json()["detail"]


def test_an_adult_signs_the_exact_terms_and_the_use_is_covered(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    row = ask(client).json()
    assert usable(client, row["id"]).json()["usable"] is False                   # not signed yet
    assert sign(client, row, OTHER).status_code == 404                            # someone else
    assert sign(client, row, ADULT, terms_hash="0" * 64).status_code == 409       # not the terms on record
    done = sign(client, row, ADULT)
    assert done.status_code == 200 and done.json()["status"] == "active"
    assert done.json()["subject_signature"]["terms_hash"] == row["terms_hash"]
    assert sign(client, row, ADULT).status_code == 409                            # once
    assert usable(client, row["id"]).json() == {"usable": True, "reasons": [], "audience": row["audience"],
                                                "incentive": row["incentive"], "ends_on": row["ends_on"]}
    assert usable(client, row["id"], medium="video").json()["usable"] is False    # video not consented
    assert usable(client, row["id"], channel="ads").json()["usable"] is False     # ads not consented
    assert usable(client, row["id"], on=later(400)).json()["usable"] is False     # after the end date
    assert db.audit_log.count_documents({"action": "testimonial_consent.signed"}) == 1


def test_a_minor_needs_their_own_assent_and_a_guardians_authorization(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    row = ask(client, subject=KID).json()
    assert row["minor"] is True and row["guardian_user_ids"] == [PARENT]
    assert sign(client, row, KID).json()["status"] == "requested"                 # assent alone is not enough
    assert sign(client, row, KID).status_code == 409                              # assent is given once
    assert usable(client, row["id"]).json()["usable"] is False
    assert sign(client, row, OTHER).status_code == 404                            # not a guardian
    done = sign(client, row, PARENT)
    assert done.json()["status"] == "active" and done.json()["guardian_authorization"]["by"] == PARENT
    # The other order works too.
    other = ask(client, subject=KID, testimonial="The app keeps my lessons straight.").json()
    assert sign(client, other, PARENT).json()["status"] == "requested"            # authorization alone is not enough
    assert sign(client, other, KID).json()["status"] == "active"


def test_a_guardian_whose_link_ended_cannot_authorize_or_see_it(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    row = ask(client, subject=KID).json()
    db.guardian_links.update_one({"id": "tc-gl"}, {"$set": {"status": "revoked"}})
    assert sign(client, row, PARENT).status_code == 404
    assert client.get(MINE, headers=h(PARENT)).json()["items"] == []


def test_a_consent_is_revocable_at_any_time_and_that_is_final(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    row = ask(client).json()
    sign(client, row, ADULT)
    gone = client.post(f"{MINE}/{row['id']}/revoke", headers=h(ADULT), json={})
    assert gone.status_code == 200 and gone.json()["status"] == "revoked"
    assert gone.json()["revocation"]["role"] == "subject"
    assert client.post(f"{MINE}/{row['id']}/revoke", headers=h(ADULT), json={}).status_code == 409
    assert usable(client, row["id"]).json()["usable"] is False
    assert sign(client, row, ADULT).status_code == 409
    # A minor's guardian can revoke too; staff record a revocation given elsewhere, with a reason.
    kid = ask(client, subject=KID).json()
    sign(client, kid, KID)
    sign(client, kid, PARENT)
    by_parent = client.post(f"{MINE}/{kid['id']}/revoke", headers=h(PARENT), json={})
    assert by_parent.json()["revocation"]["role"] == "guardian"
    third = ask(client, testimonial="Third").json()
    assert client.post(f"{URL}/{third['id']}/revoke", headers=h(STAFF), json={}).status_code == 422
    by_staff = client.post(f"{URL}/{third['id']}/revoke", headers=h(STAFF), json={"reason": "Asked by email"})
    revocation = by_staff.json()["revocation"]
    assert (revocation["role"], revocation["reason"], revocation["by"]) == ("staff", "Asked by email", STAFF)


def test_decline_and_withdraw(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    row = ask(client).json()
    no = client.post(f"{MINE}/{row['id']}/decline", headers=h(ADULT), json={"reason": "Not comfortable"})
    assert no.json()["status"] == "declined" and sign(client, row, ADULT).status_code == 409
    signed = ask(client, testimonial="Second").json()
    sign(client, signed, ADULT)
    assert client.post(f"{URL}/{signed['id']}/withdraw", headers=h(STAFF)).status_code == 409   # revoke instead
    half = ask(client, subject=KID).json()
    sign(client, half, KID)
    assert client.post(f"{URL}/{half['id']}/withdraw", headers=h(STAFF)).status_code == 409     # assent recorded
    fresh = ask(client, testimonial="Third").json()
    assert client.post(f"{URL}/{fresh['id']}/withdraw", headers=h(STAFF)).json()["status"] == "withdrawn"


def test_the_person_sees_their_own_and_their_role(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    ask(client)
    ask(client, subject=KID)
    assert [(i["subject_user_id"], i["your_role"]) for i in client.get(MINE, headers=h(ADULT)).json()["items"]] == [
        (ADULT, "subject")]
    assert [i["your_role"] for i in client.get(MINE, headers=h(PARENT)).json()["items"]] == ["guardian"]
    assert client.get(MINE, headers=h(OTHER)).json()["items"] == []


def test_stored_terms_that_changed_after_signing_are_not_usable(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    row = ask(client).json()
    sign(client, row, ADULT)
    db.testimonial_consents.update_one({"id": row["id"]}, {"$set": {"channels": ["site", "social", "ads"]}})
    out = usable(client, row["id"], channel="ads").json()
    assert out["usable"] is False and "the stored terms do not match what was signed" in out["reasons"]
    pending = ask(client, testimonial="Pending").json()
    db.testimonial_consents.update_one({"id": pending["id"]}, {"$set": {"media": ["video"]}})
    assert sign(client, pending, ADULT).status_code == 409


def test_a_stale_write_is_refused(isolated_app_database):
    import asyncio
    import os
    from fastapi import HTTPException
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import testimonial_consents as tc
    db = isolated_app_database
    db.testimonial_consents.insert_one({"id": "tcs_x", "status": "requested", "version": 2})

    async def go():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await tc._write(motor[db.name], {"id": "tcs_x", "version": 1}, {"status": "revoked"})
        finally:
            motor.close()
    with pytest.raises(HTTPException) as caught:
        asyncio.run(go())
    assert caught.value.status_code == 409
    assert db.testimonial_consents.find_one({"id": "tcs_x"})["status"] == "requested"
