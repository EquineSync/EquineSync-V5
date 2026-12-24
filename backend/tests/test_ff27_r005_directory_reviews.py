"""FF-27-R005: who may review a listed provider, and how a review is published (the founder, 24 Dec 2026: "only a
person with a completed visit or a paid invoice with that provider may review", checked on the server when it is
sent; "every review is held until a platform admin publishes it"). core/provider_directory.py review_basis,
leave_review, decide_review, published_reviews and held_reviews. Real application, normal JWT, test DB; the seed and
helpers are test_provider_directory.py's, and the visits and invoices are seeded in the shape their own modules write
(core/provider_visits.py, routes/service_provider_payments.py)."""
import pytest

from core import provider_directory as pd
from core.auth import create_token
from tests.test_provider_directory import (ADMIN, BARN, OWNER, VET, VET2, h, may_review, publish, search, seed,  # noqa: F401
                                           step_ups)

MANAGER = "pd-manager"
OTHER_BARN = "pd-barn-2"
DECISION = "/api/admin/provider-directory/reviews/{}/decision"
QUEUE = "/api/admin/provider-directory/queue"


@pytest.fixture
def reviews_on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "directory,directory_reviews")


def listed(client, db, uid=VET):
    publish(client, uid)
    return db.provider_listings.find_one({"provider_user_id": uid})["id"]


def review(client, lid, uid=OWNER, rating=4, text="On time and kind", headers=None):
    return client.post(f"/api/directory/providers/{lid}/reviews", headers=headers or h(uid),
                       json={"rating": rating, "text": text})


def decide(client, review_id, decision="publish", reason="Meets the review rules", uid=ADMIN):
    return client.post(DECISION.format(review_id), headers=h(uid), json={"decision": decision, "reason": reason})


def published(client, lid, uid=OWNER):
    return client.get(f"/api/directory/providers/{lid}/reviews", headers=h(uid))


def invoice(db, status="paid", owner=OWNER, provider=VET, barn=BARN, horse="pd-horse-billed", **extra):
    """A provider invoice as the provider's routes issue it and the payment webhook marks it paid (no "paid by" is
    recorded: the invoice's payer is read by its own access rule)."""
    db.horses.update_one({"id": horse}, {"$setOnInsert": {"id": horse, "barn_id": barn, "name": "Billed", "owner_id": owner}},
                         upsert=True)
    db.provider_invoices.insert_one({
        "id": f"pinv-{status}-{owner}-{provider}-{barn}", "provider_user_id": provider, "barn_id": barn,
        "horse_id": horse, "owner_id": owner, "status": status, "total": 120.0, "line_items": [],
        "created_at": "2026-12-02T09:00:00+00:00", **({"paid_at": "2026-12-03T09:00:00+00:00"} if status != "open" else {}),
        **extra})


def manager(db):
    db.users.insert_one({"id": MANAGER, "barn_id": BARN, "role": "barn_manager", "full_name": "Pd-Manager",
                         "email": MANAGER + "@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    db.account_memberships.insert_one({"id": f"m-{MANAGER}", "user_id": MANAGER, "account_id": BARN, "barn_id": BARN,
                                       "account_type": "facility", "role": "barn_manager", "role_status": "active",
                                       "membership_status": "active"})
    return {"Authorization": "Bearer " + create_token(MANAGER, "barn_manager", BARN), "X-Active-Barn": BARN}


def test_an_adult_owner_with_a_completed_visit_leaves_one_held_review(client, isolated_app_database, reviews_on,
                                                                      step_ups):
    db = seed(isolated_app_database)
    lid = listed(client, db)
    may_review(db)
    r = review(client, lid)
    assert r.status_code == 201, r.text
    row = r.json()
    assert (row["status"], row["basis"], row["provider_user_id"]) == ("held", "completed_visit", VET)
    again = review(client, lid, rating=5, text="Changed my mind")
    assert again.status_code == 409 and again.json()["detail"] == pd.REVIEW_ALREADY
    assert db.provider_listing_reviews.count_documents({"listing_id": lid}) == 1
    assert published(client, lid).json()["items"] == []                       # held: nothing shows
    assert "On time" not in str(search(client).json())
    mine = client.get("/api/directory/reviews/mine", headers=h(OWNER)).json()["items"]
    assert [(m["id"], m["status"], m["decision"]) for m in mine] == [(row["id"], "held", None)]
    assert "basis" not in mine[0] and "decisions" not in mine[0]


@pytest.mark.parametrize("change", [
    "no_visit",
    "cancelled",          # a cancelled visit never counts
    "partial",            # the horse was seen but the work isn't done
    "corrected",          # a correction undid the completed result
    "other_provider",     # a completed visit with someone else
    "not_their_horse",    # a completed visit on another person's horse
])
def test_without_a_completed_visit_or_a_paid_invoice_a_review_is_refused_in_a_sentence(
        client, isolated_app_database, reviews_on, step_ups, change):
    db = seed(isolated_app_database)
    lid = listed(client, db)
    if change != "no_visit":
        may_review(db)
        visit = {"provider_user_id": VET, "horse_ids": ["pd-horse"]}
        if change == "cancelled":
            db.provider_visits.update_one(visit, {"$set": {"status": "cancelled"}})
        elif change == "partial":
            db.provider_visits.update_one(visit, {"$set": {"results.0.outcome": "partial"}})
        elif change == "corrected":
            db.provider_visits.update_one(visit, {"$push": {"results": {
                "horse_id": "pd-horse", "outcome": "deferred", "version": 2, "corrects_version": 1,
                "recorded_at": "2026-12-02T11:00:00+00:00"}}})
        elif change == "other_provider":
            db.provider_visits.update_one(visit, {"$set": {"provider_user_id": VET2}})
        elif change == "not_their_horse":
            db.horses.update_one({"id": "pd-horse"}, {"$set": {"owner_id": "someone-else"}})
    else:
        db.users.update_one({"id": OWNER}, {"$set": {"minor_status": "adult"}})
    r = review(client, lid)
    assert r.status_code == 403 and r.json()["detail"] == pd.REVIEW_NOT_ELIGIBLE, (change, r.text)
    assert db.provider_listing_reviews.count_documents({}) == 0


@pytest.mark.parametrize("status,counts", [
    ("paid", True), ("partially_refunded", True),     # paid, and not fully refunded
    ("refunded", False), ("void", False), ("open", False), ("overdue", False),
])
def test_the_payer_of_a_paid_invoice_may_review(client, isolated_app_database, reviews_on, step_ups, status, counts):
    db = seed(isolated_app_database)
    lid = listed(client, db)
    db.users.update_one({"id": OWNER}, {"$set": {"minor_status": "adult"}})
    invoice(db, status)
    r = review(client, lid)
    if counts:
        assert r.status_code == 201 and r.json()["basis"] == "paid_invoice", r.text
    else:
        assert r.status_code == 403 and r.json()["detail"] == pd.REVIEW_NOT_ELIGIBLE, r.text


def test_an_invoice_from_another_provider_or_in_another_barn_does_not_count(client, isolated_app_database, reviews_on,
                                                                            step_ups):
    db = seed(isolated_app_database)
    lid = listed(client, db)
    db.users.update_one({"id": OWNER}, {"$set": {"minor_status": "adult"}})
    invoice(db, provider=VET2)
    invoice(db, barn=OTHER_BARN, horse="pd-horse-far")
    assert review(client, lid).status_code == 403
    invoice(db)
    assert review(client, lid).status_code == 201


@pytest.mark.parametrize("minor_status", ["minor", None])
def test_a_minor_or_an_account_of_unknown_age_is_refused(client, isolated_app_database, reviews_on, step_ups,
                                                         minor_status):
    db = seed(isolated_app_database)
    lid = listed(client, db)
    may_review(db)
    invoice(db)
    db.users.update_one({"id": OWNER}, {"$set": {"minor_status": minor_status}})
    r = review(client, lid)
    assert r.status_code == 403 and r.json()["detail"] == pd.REVIEW_NOT_ADULT, r.text


def test_staff_review_only_as_the_payer_of_a_paid_invoice(client, isolated_app_database, reviews_on, step_ups):
    db = seed(isolated_app_database)
    lid = listed(client, db)
    headers = manager(db)
    may_review(db, uid=MANAGER)                       # the manager's own horse, with a completed visit
    db.users.update_one({"id": MANAGER}, {"$set": {"minor_status": "adult"}})
    refused = review(client, lid, headers=headers)
    assert refused.status_code == 403 and refused.json()["detail"] == pd.REVIEW_NOT_ELIGIBLE, refused.text
    invoice(db, owner=MANAGER)
    r = review(client, lid, headers=headers)
    assert r.status_code == 201 and r.json()["basis"] == "paid_invoice", r.text


def test_a_platform_admin_publishes_and_the_review_shows_its_rating_words_and_month_only(
        client, isolated_app_database, reviews_on, step_ups):
    db = seed(isolated_app_database)
    lid = listed(client, db)
    may_review(db)
    row = review(client, lid, rating=5, text="Came out at 2am").json()
    for missing in ("", "   "):
        assert decide(client, row["id"], reason=missing).status_code == 422
    assert decide(client, row["id"], "hide").status_code == 422
    db.users.update_one({"id": ADMIN}, {"$set": {"platform_role": "support_admin"}})
    assert decide(client, row["id"]).status_code == 403                        # support admins read, never decide
    db.users.update_one({"id": ADMIN}, {"$set": {"platform_role": "platform_admin"}})
    before = len(step_ups)
    done = decide(client, row["id"])
    assert done.status_code == 200 and done.json()["status"] == "published", done.text
    assert step_ups[before:] == [ADMIN]                                        # the decision stepped up
    assert decide(client, row["id"], "reject").status_code == 409              # decided once
    shown = published(client, lid).json()["items"]
    assert shown == [{"rating": 5, "text": "Came out at 2am", "month": row["created_at"][:7]}]
    mine = client.get("/api/directory/reviews/mine", headers=h(OWNER)).json()["items"][0]
    assert mine["status"] == "published" and mine["decision"]["reason"] == "Meets the review rules"
    assert "by" not in mine["decision"]                                        # not which admin decided
    kept = db.provider_listing_reviews.find_one({"id": row["id"]})["decisions"]
    assert [(d["by"], d["decision"]) for d in kept] == [(ADMIN, "publish")]


def test_a_rejected_review_never_shows_and_the_writer_reads_the_reason(client, isolated_app_database, reviews_on,
                                                                       step_ups):
    db = seed(isolated_app_database)
    lid = listed(client, db)
    may_review(db)
    row = review(client, lid).json()
    assert decide(client, row["id"], "reject", "Names a member of staff").json()["status"] == "rejected"
    assert published(client, lid).json()["items"] == []
    mine = client.get("/api/directory/reviews/mine", headers=h(OWNER)).json()["items"][0]
    assert (mine["status"], mine["decision"]["decision"], mine["decision"]["reason"]) == (
        "rejected", "reject", "Names a member of staff")


def test_no_admin_decides_a_review_of_their_own_listing_or_their_own_review(client, isolated_app_database,
                                                                            reviews_on, step_ups):
    db = seed(isolated_app_database)
    lid = listed(client, db)
    may_review(db)
    row = review(client, lid).json()
    db.users.update_one({"id": VET}, {"$set": {"platform_role": "platform_admin"}})   # a provider who also moderates
    own_listing = decide(client, row["id"], uid=VET)
    assert own_listing.status_code == 403 and "own listing" in own_listing.json()["detail"]
    assert row["id"] not in str(client.get(QUEUE, headers=h(VET)).json()["held_reviews"])
    db.users.update_one({"id": ADMIN}, {"$set": {"minor_status": "adult"}})
    invoice(db, owner=ADMIN)                         # the admin paid one of the vet's invoices
    mine = review(client, lid, uid=ADMIN).json()
    own_review = decide(client, mine["id"])
    assert own_review.status_code == 403 and "own review" in own_review.json()["detail"]
    assert db.provider_listing_reviews.find_one({"id": mine["id"]})["status"] == "held"


def test_held_reviews_come_with_the_queue_with_their_author_for_the_moderators(client, isolated_app_database,
                                                                               reviews_on, step_ups):
    db = seed(isolated_app_database)
    lid = listed(client, db)
    may_review(db)
    row = review(client, lid).json()
    held = client.get(QUEUE, headers=h(ADMIN)).json()["held_reviews"]
    assert [(r["id"], r["author_user_id"], r["author_name"], r["listing_name"], r["checked"]) for r in held] == [
        (row["id"], OWNER, "Pd-Owner", "Bluegrass Equine Vet", True)]
    decide(client, row["id"])
    assert client.get(QUEUE, headers=h(ADMIN)).json()["held_reviews"] == []


def test_a_review_from_before_the_rule_can_be_rejected_but_not_published(client, isolated_app_database, reviews_on,
                                                                         step_ups):
    """Before FF-27-R005 any signed-in user could leave a held review, and a later one superseded it; those rows have
    no recorded basis."""
    db = seed(isolated_app_database)
    lid = listed(client, db)
    db.provider_listing_reviews.insert_one({
        "id": "plr_before", "listing_id": lid, "author_user_id": OWNER, "rating": 3, "text": "Old", "status": "held",
        "superseded_by": None, "supersedes": None, "created_at": "2026-11-01T09:00:00+00:00",
        "note": "Held: review eligibility, moderation and publication rules are the founder's to set."})
    held = client.get(QUEUE, headers=h(ADMIN)).json()["held_reviews"]
    assert [(r["id"], r["checked"]) for r in held] == [("plr_before", False)]
    r = decide(client, "plr_before")
    assert r.status_code == 409 and r.json()["detail"] == pd.REVIEW_UNCHECKED
    assert decide(client, "plr_before", "reject", "Left before reviews were checked").status_code == 200
    may_review(db)
    again = review(client, lid)                      # still one review per person per listing
    assert again.status_code == 409 and again.json()["detail"] == pd.REVIEW_ALREADY


def test_a_published_review_is_read_only_while_search_shows_the_listing(client, isolated_app_database, reviews_on,
                                                                        step_ups):
    db = seed(isolated_app_database)
    lid = listed(client, db)
    may_review(db)
    decide(client, review(client, lid).json()["id"])
    assert len(published(client, lid).json()["items"]) == 1
    assert client.post(f"/api/admin/provider-directory/listings/{lid}/restrict", headers=h(ADMIN),
                       json={"reason": "r", "notice": "n"}).status_code == 200
    assert published(client, lid).status_code == 404
    assert published(client, "pl_no_such_listing").status_code == 404


def test_a_decision_on_a_review_that_is_gone_or_decided_is_refused_in_a_full_sentence(client, isolated_app_database,
                                                                                      reviews_on, step_ups):
    """The held-review block shows these words and then a second sentence about its re-read
    (AdminDirectoryReview.jsx noticeWords), so they end with a full stop."""
    db = seed(isolated_app_database)
    lid = listed(client, db)
    r = decide(client, "plr_no_such_review")
    assert (r.status_code, r.json()["detail"]) == (404, "Review not found.")
    may_review(db)
    row = review(client, lid).json()
    decide(client, row["id"], "reject", "No")
    r = decide(client, row["id"])
    assert (r.status_code, r.json()["detail"]) == (409, "Only a held review is decided.")
    assert pd.REVIEW_UNCHECKED.endswith(".")
