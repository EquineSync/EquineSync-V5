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
                                  "guardian_user_id": PARENT, "status": "active",
                                  "authority_scopes": ["MEDIA_RELEASE"]})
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
    for path in ("", "/x", "/x/usable?medium=quote&channel=site"):
        assert client.get(URL + path, headers=h(STAFF)).status_code == 404
    for path in ("/x/withdraw", "/x/revoke"):
        assert client.post(URL + path, headers=h(STAFF), json={}).status_code == 404
    assert client.get(MINE, headers=h(ADULT)).status_code == 404
    for path in ("sign", "decline", "revoke"):
        assert client.post(f"{MINE}/x/{path}", headers=h(ADULT), json={"terms_hash": "x", "typed_name": "x"}) \
            .status_code == 404


def test_staff_record_what_the_founder_listed(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    r = ask(client, incentive={"type": "non_monetary", "disclosure": "A free EquineSync cap, disclosed in the post"})
    assert r.status_code == 201, r.text
    row = r.json()
    assert (row["status"], row["media"], row["channels"]) == ("requested", ["photo", "quote"], ["site", "social"])
    assert row["audience"].startswith("Prospective") and row["ends_on"] == later() and row["minor_at_request"] is False
    assert row["warnings"] == []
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
    assert done.json()["your_mark"]["terms_hash"] == row["terms_hash"]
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
    assert row["minor_at_request"] is True and row["warnings"] == []
    assert sign(client, row, KID).json()["status"] == "requested"                 # assent alone is not enough
    assert sign(client, row, KID).status_code == 409                              # assent is given once
    assert usable(client, row["id"]).json()["usable"] is False
    assert sign(client, row, OTHER).status_code == 404                            # not a guardian
    done = sign(client, row, PARENT)
    assert done.json()["status"] == "active" and done.json()["your_mark"]["by"] == PARENT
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
    assert isolated_app_database.testimonial_consents.find_one({"id": row["id"]})["revocation"]["role"] == "subject"
    assert client.post(f"{MINE}/{row['id']}/revoke", headers=h(ADULT), json={}).status_code == 409
    assert usable(client, row["id"]).json()["usable"] is False
    assert sign(client, row, ADULT).status_code == 409
    # A minor's guardian can revoke too; staff record a revocation given elsewhere, with a reason.
    kid = ask(client, subject=KID).json()
    sign(client, kid, KID)
    sign(client, kid, PARENT)
    assert client.post(f"{MINE}/{kid['id']}/revoke", headers=h(PARENT), json={}).status_code == 200
    assert isolated_app_database.testimonial_consents.find_one({"id": kid["id"]})["revocation"]["role"] == "guardian"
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
    assert [(i["subject_name"], i["your_role"]) for i in client.get(MINE, headers=h(ADULT)).json()["items"]] == [
        (ADULT.title(), "subject")]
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


# Review of 8e545152, 27 Oct 2026: minor status and guardian eligibility are live.

def test_an_authorization_stops_counting_when_the_guardian_loses_standing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    row = ask(client, subject=KID).json()
    sign(client, row, PARENT)
    db.guardian_links.update_one({"id": "tc-gl"}, {"$set": {"status": "revoked"}})
    assert sign(client, row, KID).json()["status"] == "requested"                 # the authorization no longer counts
    # After it came into force, a guardian losing standing makes the use uncovered.
    db.guardian_links.update_one({"id": "tc-gl"}, {"$set": {"status": "active"}})
    again = ask(client, subject=KID, testimonial="Second").json()
    sign(client, again, KID)
    assert sign(client, again, PARENT).json()["status"] == "active"
    assert usable(client, again["id"]).json()["usable"] is True
    db.guardian_links.update_one({"id": "tc-gl"}, {"$set": {"disputed": True}})
    out = usable(client, again["id"]).json()
    assert out["usable"] is False and "missing an eligible guardian's authorization on these terms" in out["reasons"]


@pytest.mark.parametrize("change, status", [
    # still a current guardian of it: sees it, may decline or revoke, may not authorize
    ({"restricted_scopes": ["MEDIA_RELEASE"]}, 403), ({"authority_scopes": ["MESSAGING"]}, 403),
    # a link that no longer stands lets them neither authorize nor see it (G-153)
    ({"disputed": True}, 404), ({"suspended": True}, 404), ({"restricted_workflows": ["media_release"]}, 404),
    ({"expires_at": "2020-01-01T00:00:00+00:00"}, 404),
])
def test_only_a_guardian_with_media_release_standing_counts(client, isolated_app_database, enabled, change, status):
    db = seed(isolated_app_database)
    db.guardian_links.update_one({"id": "tc-gl"}, {"$set": change})
    row = ask(client, subject=KID).json()
    assert row["warnings"]
    r = sign(client, row, PARENT)
    assert r.status_code == status
    if status == 403:
        assert "media-release" in r.json()["detail"]


def test_a_person_classified_as_a_minor_later_needs_a_guardian(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    row = ask(client, subject=OTHER).json()
    assert row["minor_at_request"] is False
    db.users.update_one({"id": OTHER}, {"$set": {"minor_status": "minor_13_to_17", "student_profile_id": "tc-sp-o"}})
    db.student_profiles.insert_one({"id": "tc-sp-o", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    assert sign(client, row, OTHER).json()["status"] == "requested"               # assent alone, now a minor
    adult = ask(client).json()
    sign(client, adult, ADULT)
    db.users.update_one({"id": ADULT}, {"$set": {"minor_status": "under_13"}})
    assert usable(client, adult["id"]).json()["usable"] is False                  # reclassified after signing


def test_usable_checks_the_signatures_against_the_terms(client, isolated_app_database, enabled):
    from core import testimonial_consents as tc
    db = seed(isolated_app_database)
    row = ask(client).json()
    sign(client, row, ADULT)
    stored = db.testimonial_consents.find_one({"id": row["id"]}, {"_id": 0})
    stored["channels"] = ["ads", "site", "social"]
    db.testimonial_consents.update_one({"id": row["id"]}, {"$set": {"channels": stored["channels"],
                                                                    "terms_hash": tc.terms_hash(stored)}})
    out = usable(client, row["id"], channel="ads").json()
    assert out["usable"] is False and "missing the person's signature on these terms" in out["reasons"]


def test_a_guardian_linked_after_the_request_sees_and_revokes_it(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    row = ask(client, subject=KID).json()
    db.guardian_links.insert_one({"id": "tc-gl2", "student_profile_id": "tc-sp-kid", "barn_id": BARN,
                                  "guardian_user_id": OTHER, "status": "active", "authority_scopes": ["MEDIA_RELEASE"]})
    assert [i["id"] for i in client.get(MINE, headers=h(OTHER)).json()["items"]] == [row["id"]]
    assert client.post(f"{MINE}/{row['id']}/revoke", headers=h(OTHER), json={}).json()["status"] == "revoked"


def test_a_disabled_barn_never_blocks_a_revocation(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    row = ask(client, subject=KID).json()
    sign(client, row, KID)
    sign(client, row, PARENT)
    db.barns.update_one({"id": BARN}, {"$set": {"status": "disabled"}})
    assert client.post(f"{MINE}/{row['id']}/revoke", headers=h(KID), json={}).status_code == 200


def test_the_person_and_guardian_see_no_one_elses_ids(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    row = ask(client, subject=KID).json()
    sign(client, row, KID)
    for uid in (KID, PARENT):
        item = client.get(MINE, headers=h(uid)).json()["items"][0]
        assert not {"guardian_user_ids", "requested_by", "subject_user_id", "subject_signature",
                    "guardian_authorization", "version"} & set(item)
    assert client.get(MINE, headers=h(PARENT)).json()["items"][0]["other_party_signed"] is True


def test_a_request_past_its_end_date_is_not_signed(client, isolated_app_database, enabled):
    from core import testimonial_consents as tc
    db = seed(isolated_app_database)
    row = ask(client).json()
    stored = db.testimonial_consents.find_one({"id": row["id"]}, {"_id": 0})
    stored["ends_on"] = "2020-01-01"
    fresh = tc.terms_hash(stored)
    db.testimonial_consents.update_one({"id": row["id"]}, {"$set": {"ends_on": "2020-01-01", "terms_hash": fresh}})
    r = sign(client, {**row, "terms_hash": fresh}, ADULT)
    assert r.status_code == 409 and "end date has passed" in r.json()["detail"]


def test_not_usable_before_it_came_into_force_or_once_the_person_is_gone(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    row = ask(client).json()
    sign(client, row, ADULT)
    yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    assert usable(client, row["id"], on=yesterday).json()["usable"] is False
    db.users.delete_one({"id": ADULT})
    assert usable(client, row["id"]).json()["usable"] is False


def test_each_guardian_sees_only_their_own_mark(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.guardian_links.insert_one({"id": "tc-gl2", "student_profile_id": "tc-sp-kid", "barn_id": BARN,
                                  "guardian_user_id": OTHER, "status": "active", "authority_scopes": ["MEDIA_RELEASE"]})
    row = ask(client, subject=KID).json()
    sign(client, row, PARENT)
    item = client.get(MINE, headers=h(OTHER)).json()["items"][0]
    assert item["your_role"] == "guardian" and item["your_mark"] is None


def test_other_platform_roles_and_bad_filters_are_refused(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.update_one({"id": STAFF}, {"$set": {"platform_role": "billing_admin"}})
    assert ask(client).status_code == 403
    db.users.update_one({"id": STAFF}, {"$set": {"platform_role": "platform_admin"}})
    assert client.get(URL, headers=h(STAFF), params={"status": "bogus"}).status_code == 422


def test_a_guardian_declines_and_staff_cannot_revoke_what_is_over(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    row = ask(client, subject=KID).json()
    assert client.post(f"{MINE}/{row['id']}/decline", headers=h(PARENT), json={}).json()["status"] == "declined"
    assert client.post(f"{URL}/{row['id']}/revoke", headers=h(STAFF), json={"reason": "x"}).status_code == 409


# Review of decc44a4, 27 Oct 2026.

def test_any_current_guardian_may_revoke_but_only_media_release_authority_authorizes(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.guardian_links.insert_one({"id": "tc-gl2", "student_profile_id": "tc-sp-kid", "barn_id": BARN,
                                  "guardian_user_id": OTHER, "status": "active", "authority_scopes": ["COMMUNICATION"]})
    row = ask(client, subject=KID).json()
    assert sign(client, row, OTHER).status_code == 403                            # no media-release authority
    sign(client, row, KID)
    sign(client, row, PARENT)
    assert [i["id"] for i in client.get(MINE, headers=h(OTHER)).json()["items"]] == [row["id"]]
    assert client.post(f"{MINE}/{row['id']}/revoke", headers=h(OTHER), json={}).json()["status"] == "revoked"


def test_a_second_guardian_does_not_overwrite_a_standing_authorization(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.guardian_links.insert_one({"id": "tc-gl2", "student_profile_id": "tc-sp-kid", "barn_id": BARN,
                                  "guardian_user_id": OTHER, "status": "active", "authority_scopes": ["MEDIA_RELEASE"]})
    row = ask(client, subject=KID).json()
    sign(client, row, PARENT)
    assert sign(client, row, OTHER).status_code == 409
    assert db.testimonial_consents.find_one({"id": row["id"]})["guardian_authorization"]["by"] == PARENT
    db.guardian_links.update_one({"id": "tc-gl"}, {"$set": {"status": "revoked"}})
    assert sign(client, row, OTHER).status_code == 200                            # the first no longer counts


def test_staff_see_whether_it_is_in_force_and_a_suspended_person_is_not_usable(client, isolated_app_database,
                                                                               enabled):
    db = seed(isolated_app_database)
    row = ask(client).json()
    sign(client, row, ADULT)
    assert client.get(f"{URL}/{row['id']}", headers=h(STAFF)).json()["in_force"] is True
    db.users.update_one({"id": ADULT}, {"$set": {"account_status": "suspended"}})
    one = client.get(f"{URL}/{row['id']}", headers=h(STAFF)).json()
    assert one["status"] == "active" and one["in_force"] is False
    assert one["missing"] == ["a current account for the person"]
    assert usable(client, row["id"]).json()["usable"] is False


def test_one_guardian_is_enough_and_the_others_are_told_and_can_take_it_down(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)   # founder P2a: one authorization suffices; others told, may revoke
    db.guardian_links.insert_one({"id": "tc-gl2", "student_profile_id": "tc-sp-kid", "barn_id": BARN,
                                  "guardian_user_id": OTHER, "status": "active", "authority_scopes": ["COMMUNICATION"]})
    row = ask(client, subject=KID).json()
    sign(client, row, KID)
    sign(client, row, PARENT)
    assert db.testimonial_consents.find_one({"id": row["id"]})["status"] == "active"
    told = list(db.notifications.find({"event_type": "testimonial_consent.guardian_authorized"}))
    assert [n["user_id"] for n in told] == [OTHER] and "revoke" in told[0]["summary"]
    assert PARENT.title() not in told[0]["summary"] and "now in force" in told[0]["summary"]   # no one is named
    assert usable(client, row["id"]).json()["usable"] is True
    assert client.post(f"{MINE}/{row['id']}/revoke", headers=h(OTHER), json={}).status_code == 200
    assert usable(client, row["id"]).json()["usable"] is False                   # revoking takes it down


def test_before_the_minor_agrees_the_notice_says_it_is_not_yet_in_force(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.guardian_links.insert_one({"id": "tc-gl2", "student_profile_id": "tc-sp-kid", "barn_id": BARN,
                                  "guardian_user_id": OTHER, "status": "active", "authority_scopes": ["COMMUNICATION"]})
    row = ask(client, subject=KID).json()
    mark = sign(client, row, PARENT)
    assert mark.status_code == 200
    note = db.notifications.find_one({"event_type": "testimonial_consent.guardian_authorized"})
    assert "only once" in note["summary"] and "now in force" not in note["summary"]
    stored = db.testimonial_consents.find_one({"id": row["id"]})["guardian_authorization"]
    assert stored["by"] == PARENT and stored["account_name"] == PARENT.title()   # the guardian's evidence too


def test_a_guardian_excluded_by_safeguarding_is_not_told(client, isolated_app_database, enabled, monkeypatch):
    from core import testimonial_consents as tc
    db = seed(isolated_app_database)
    real = tc._live

    async def without_other(db_, subject):   # as an open protected report would remove them (minor_communication)
        live = await real(db_, subject)
        return {**live, "any_guardians": [g for g in live["any_guardians"] if g != OTHER]}
    db.guardian_links.insert_one({"id": "tc-gl2", "student_profile_id": "tc-sp-kid", "barn_id": BARN,
                                  "guardian_user_id": OTHER, "status": "active", "authority_scopes": ["COMMUNICATION"]})
    monkeypatch.setattr(tc, "_live", without_other)
    row = ask(client, subject=KID).json()
    sign(client, row, PARENT)
    assert db.notifications.count_documents({"event_type": "testimonial_consent.guardian_authorized"}) == 0


def test_each_mark_keeps_the_signed_in_account_its_name_and_the_time(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)   # founder P2b: any typed name, with the account evidence beside it
    row = ask(client).json()
    sign(client, row, ADULT, typed_name="A. Nickname")
    mark = db.testimonial_consents.find_one({"id": row["id"]})["subject_signature"]
    assert mark["by"] == ADULT and mark["account_name"] == ADULT.title() and mark["typed_name"] == "A. Nickname"
    assert mark["at"]
