"""FF-27-R001: a directory listing is for providers on the Provider plan, the trial included (the founder, 24 Dec 2026).
Checked when a version is sent, when it is published, and on every read of a shown listing (core/provider_directory.py).
Real application, normal JWT, test DB; the seed and helpers are test_provider_directory.py's, whose providers are on
the plan, and each test here moves VET off it or onto a trial."""
import pytest

from core import provider_directory as pd
from tests.test_provider_directory import (ADMIN, OWNER, VET, VET2, decide, draft, enabled, h, publish, search,  # noqa: F401
                                           seed, step_ups, submit)

OWN = "/api/service-provider/directory/listing"


def plan(db, code="service_provider_premium", status="active", uid=VET):
    db.users.update_one({"id": uid}, {"$set": {"subscription_plan_code": code, "subscription_status": status}})


def own(client, uid=VET):
    r = client.get(OWN, headers=h(uid))
    assert r.status_code == 200, r.text
    return r.json()


def listing_id(db, uid=VET):
    return db.provider_listings.find_one({"provider_user_id": uid})["id"]


@pytest.mark.parametrize("code,status", [
    ("service_provider_free", "active"),            # invited access is the free plan: never listed
    ("service_provider_premium", "pending_payment"),  # a sign-up that never finished Checkout
    ("service_provider_premium", "canceled"),
    (None, None),
])
def test_off_the_plan_a_draft_saves_and_sending_it_is_refused_in_a_sentence(client, isolated_app_database, enabled,
                                                                            code, status):
    db = seed(isolated_app_database)
    plan(db, code, status)
    vid = draft(client).json()["id"]
    r = submit(client)
    assert r.status_code == 403
    assert r.json()["detail"] == pd.NOT_ON_PLAN     # a sentence, so an older app's card shows it as it is
    assert db.provider_listing_versions.find_one({"id": vid})["status"] == "draft"
    body = own(client)
    assert body["on_provider_plan"] is False and body["plan_words"] == pd.NOT_ON_PLAN
    assert {"listing", "versions"} <= set(body)     # the fields an older app reads are all still there


def test_the_trial_is_the_plan(client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    plan(db, None, None)
    db.subscriptions.insert_one({"id": "sub-pd-vet", "owner_user_id": VET, "plan_tier_code": "service_provider_premium",
                                 "status": "trialing"})
    publish(client)
    assert [row["display_name"] for row in search(client).json()["items"]] == ["Bluegrass Equine Vet"]
    body = own(client)
    assert body["on_provider_plan"] is True and body["plan_words"] is None


def test_a_lapsed_plan_hides_the_published_listing_everywhere_and_its_return_shows_it_again(
        client, isolated_app_database, enabled, step_ups, monkeypatch):
    db = seed(isolated_app_database)
    monkeypatch.setenv("PROVIDER_FEATURES", "directory,directory_reviews,directory_bookings,service_menu")
    publish(client)
    publish(client, VET2, name="Second Vet")
    lid = listing_id(db)
    review = f"/api/directory/providers/{lid}/reviews"
    booking = f"/api/directory/providers/{lid}/booking"
    assert client.get(booking, headers=h(OWNER)).status_code == 200

    plan(db, status="canceled")
    assert [row["display_name"] for row in search(client).json()["items"]] == ["Second Vet"]
    assert client.get(booking, headers=h(OWNER)).status_code == 404
    assert client.post(review, headers=h(OWNER), json={"rating": 5, "text": "Kind"}).status_code == 404
    body = own(client)
    assert body["on_provider_plan"] is False and body["plan_words"] == pd.HIDDEN_OFF_PLAN
    stored = db.provider_listings.find_one({"id": lid})
    assert stored["state"] == "listed" and stored["published_version_id"]   # hidden, not unpublished

    plan(db, status="active")
    assert [row["display_name"] for row in search(client).json()["items"]] == ["Bluegrass Equine Vet", "Second Vet"]
    assert client.get(booking, headers=h(OWNER)).status_code == 200
    assert client.get("/api/admin/provider-directory/queue", headers=h(ADMIN)).json()["items"] == []   # no new review
    assert own(client)["plan_words"] is None


def test_a_version_waiting_when_the_plan_lapses_is_not_published(client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    vid = draft(client).json()["id"]
    assert submit(client).status_code == 200
    plan(db, status="canceled")
    r = decide(client, vid)
    assert r.status_code == 409 and r.json()["detail"] == pd.PUBLISH_OFF_PLAN
    assert db.provider_listing_versions.find_one({"id": vid})["status"] == "submitted"
    assert db.provider_listings.find_one({"provider_user_id": VET})["state"] == "unlisted"
    assert search(client).json()["items"] == []
    plan(db, status="active")
    assert decide(client, vid).status_code == 200
    assert len(search(client).json()["items"]) == 1


def test_a_rejection_needs_no_plan(client, isolated_app_database, enabled, step_ups):
    """Only publishing shows a listing, so only publishing asks for the plan: a waiting version can still be turned
    down, with its reason, after the plan lapses."""
    db = seed(isolated_app_database)
    vid = draft(client).json()["id"]
    assert submit(client).status_code == 200
    plan(db, status="canceled")
    assert decide(client, vid, decision="reject", reason="Missing licence number").status_code == 200
    assert db.provider_listing_versions.find_one({"id": vid})["status"] == "rejected"
