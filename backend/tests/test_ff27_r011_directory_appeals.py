"""FF-27-R011: appeals in the provider directory (the founder, 24 Dec 2026: "one written appeal per restriction or
rejected review, decided by a different admin than the one who decided first. A second appeal is refused. Record both
decisions with reasons."). core/provider_directory.py appeal_restriction, appeal_review, waiting_appeals and
decide_appeal. Real application, normal JWT, test DB; the seed and helpers are test_provider_directory.py's and
test_ff27_r005_directory_reviews.py's."""
import pytest

from core import provider_directory as pd
from core.auth import create_token
from tests.test_ff27_r005_directory_reviews import decide as decide_review
from tests.test_ff27_r005_directory_reviews import listed, published, review
from tests.test_provider_directory import (ADMIN, BARN, OWNER, VET, h, may_review, search, seed,  # noqa: F401
                                           step_ups)

ADMIN2 = "pd-admin2"
QUEUE = "/api/admin/provider-directory/queue"
OWN = "/api/service-provider/directory/listing"
MINE = "/api/directory/reviews/mine"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "directory")


@pytest.fixture
def reviews_on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "directory,directory_reviews")


def second_admin(db):
    """Another platform admin: an appeal is decided by an admin other than the one who decided first."""
    db.users.insert_one({"id": ADMIN2, "barn_id": BARN, "role": "admin", "platform_role": "platform_admin",
                         "full_name": "Pd-Admin2", "email": ADMIN2 + "@example.invalid", "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": f"m-{ADMIN2}", "user_id": ADMIN2, "account_id": BARN, "barn_id": BARN,
                                       "account_type": "facility", "role": "admin", "role_status": "active",
                                       "membership_status": "active"})


def hh(uid):
    if uid == ADMIN2:
        return {"Authorization": "Bearer " + create_token(ADMIN2, "admin", BARN), "X-Active-Barn": BARN}
    return h(uid)


def restrict(client, lid, uid=ADMIN, reason="Licence lapsed on record", notice="Hidden while we check your licence"):
    return client.post(f"/api/admin/provider-directory/listings/{lid}/restrict", headers=hh(uid),
                       json={"reason": reason, "notice": notice})


def appeal_restriction(client, uid=VET, text="My licence was renewed on 1 December; the certificate is attached."):
    return client.post(OWN + "/appeal", headers=hh(uid), json={"text": text})


def appeal_review(client, review_id, uid=OWNER, text="The visit did happen; the invoice is in my account."):
    return client.post(f"/api/directory/reviews/{review_id}/appeal", headers=hh(uid), json={"text": text})


def decide(client, appeal_id, outcome="uphold", reason="The record still shows the licence lapsed", uid=ADMIN2):
    return client.post(f"/api/admin/provider-directory/appeals/{appeal_id}/decision", headers=hh(uid),
                       json={"outcome": outcome, "reason": reason})


def appeals(client, uid=ADMIN2):
    return client.get(QUEUE, headers=hh(uid)).json()["appeals"]


def own(client, uid=VET):
    return client.get(OWN, headers=hh(uid)).json()


def restricted(client, db):
    second_admin(db)
    lid = listed(client, db)
    assert restrict(client, lid).status_code == 200
    return lid


def rejected(client, db, reason="Names a person"):
    second_admin(db)
    lid = listed(client, db)
    may_review(db)
    row = review(client, lid, rating=2, text="Late twice").json()
    assert decide_review(client, row["id"], "reject", reason).status_code == 200
    return lid, row["id"]


def test_a_provider_appeals_a_restriction_once_and_another_admin_upholds_it(client, isolated_app_database, on,
                                                                            step_ups):
    db = seed(isolated_app_database)
    lid = restricted(client, db)
    first = db.provider_listings.find_one({"id": lid})["restrictions"][0]
    sent = appeal_restriction(client)
    assert sent.status_code == 201, sent.text
    assert {k: sent.json()[k] for k in ("status", "decision")} == {"status": "waiting", "decision": None}
    again = appeal_restriction(client, text="And again")
    assert again.status_code == 409 and again.json()["detail"] == pd.RESTRICTION_APPEAL_ALREADY
    assert db.provider_directory_appeals.count_documents({}) == 1
    shown = own(client)["listing"]["restrictions"][0]
    assert (shown["index"], shown["appeal"]["status"], shown["appeal"]["text"]) == (0, "waiting", sent.json()["text"])
    assert "first" not in shown["appeal"] and "reason" not in shown              # the internal reason stays inside
    assert appeals(client, ADMIN) == []                                          # the first decider never sees it
    [row] = appeals(client)
    assert (row["kind"], row["listing_id"], row["appellant_user_id"], row["appellant_name"], row["listing_name"]) == (
        "restriction", lid, VET, "Pd-Vet", "Bluegrass Equine Vet")
    assert row["first"]["reason"] == "Licence lapsed on record"
    assert row["first"]["notice"] == "Hidden while we check your licence" and "by" not in row["first"]
    same = decide(client, row["id"], uid=ADMIN)
    assert same.status_code == 403 and same.json()["detail"] == pd.APPEAL_SAME_ADMIN
    before = len(step_ups)
    done = decide(client, row["id"])
    assert done.status_code == 200 and done.json()["status"] == "upheld", done.text
    assert step_ups[before:] == [ADMIN2]                                         # the decision stepped up
    assert (done.json()["decision"]["by"], done.json()["decision"]["outcome"]) == (ADMIN2, "uphold")
    assert db.provider_listings.find_one({"id": lid})["state"] == "restricted" and search(client).json()["items"] == []
    assert db.provider_listings.find_one({"id": lid})["restrictions"][0] == first   # the first decision as recorded
    told = own(client)["listing"]["restrictions"][0]["appeal"]
    assert (told["status"], told["decision"]["outcome"], told["decision"]["reason"]) == (
        "upheld", "uphold", "The record still shows the licence lapsed")
    assert "by" not in told["decision"]                                          # not which admin decided
    twice = decide(client, row["id"], "overturn")
    assert twice.status_code == 409 and twice.json()["detail"] == "Only a waiting appeal is decided."
    assert appeals(client) == []


def test_overturning_a_restriction_appeal_lifts_the_restriction_with_the_decision(client, isolated_app_database, on,
                                                                                  step_ups):
    db = seed(isolated_app_database)
    lid = restricted(client, db)
    appeal_id = appeal_restriction(client).json()["id"]
    done = decide(client, appeal_id, "overturn", "The renewal is on file")
    assert done.status_code == 200 and done.json()["status"] == "overturned", done.text
    listing = db.provider_listings.find_one({"id": lid})
    entry = listing["restrictions"][0]
    assert listing["state"] == "listed" and len(search(client).json()["items"]) == 1
    assert (entry["state"], entry["lifted_by"], entry["lift_reason"], entry["lifted_by_appeal"]) == (
        "lifted", ADMIN2, "The renewal is on file", appeal_id)
    assert (entry["by"], entry["reason"]) == (ADMIN, "Licence lapsed on record")   # the first decision is kept
    told = own(client)["listing"]["restrictions"][0]
    assert told["state"] == "lifted" and told["appeal"]["status"] == "overturned"


def test_each_restriction_is_appealed_on_its_own(client, isolated_app_database, on, step_ups):
    db = seed(isolated_app_database)
    lid = restricted(client, db)
    decide(client, appeal_restriction(client).json()["id"], "overturn", "Renewed")
    assert restrict(client, lid, reason="A complaint on record", notice="Hidden while we look into a complaint"
                    ).status_code == 200
    assert appeal_restriction(client, text="The complaint was withdrawn.").status_code == 201
    shown = own(client)["listing"]["restrictions"]
    assert [(r["index"], r["appeal"]["status"]) for r in shown] == [(0, "overturned"), (1, "waiting")]
    assert [row["first"]["reason"] for row in appeals(client)] == ["A complaint on record"]


def test_there_is_nothing_to_appeal_without_a_restriction_in_force(client, isolated_app_database, on, step_ups):
    db = seed(isolated_app_database)
    none = appeal_restriction(client)                                            # no listing at all
    assert none.status_code == 409 and none.json()["detail"] == pd.NOTHING_TO_APPEAL
    lid = listed(client, db)
    shown = appeal_restriction(client)                                           # listed, not restricted
    assert shown.status_code == 409 and shown.json()["detail"] == pd.NOTHING_TO_APPEAL
    restrict(client, lid)
    for blank in ("   ", "\n"):
        r = appeal_restriction(client, text=blank)
        assert r.status_code == 422 and r.json()["detail"] == pd.APPEAL_TEXT_NEEDED
    assert appeal_restriction(client, uid=OWNER).status_code == 403              # only a provider has a listing
    assert db.provider_directory_appeals.count_documents({}) == 0


def test_a_restriction_lifted_another_way_closes_its_appeal(client, isolated_app_database, on, step_ups):
    db = seed(isolated_app_database)
    lid = restricted(client, db)
    appeal_id = appeal_restriction(client).json()["id"]
    assert client.post(f"/api/admin/provider-directory/listings/{lid}/lift", headers=hh(ADMIN2),
                       json={"reason": "Renewal arrived"}).status_code == 200
    assert appeals(client) == []                                                 # nothing is left to decide
    r = decide(client, appeal_id, "overturn", "x")
    assert r.status_code == 409 and r.json()["detail"] == pd.APPEAL_LIFTED
    assert db.provider_directory_appeals.find_one({"id": appeal_id})["status"] == "waiting"
    assert own(client)["listing"]["restrictions"][0]["appeal"]["status"] == "closed"


def test_an_overturn_that_loses_a_race_changes_nothing(client, isolated_app_database, on, step_ups, monkeypatch):
    db = seed(isolated_app_database)
    lid = restricted(client, db)
    appeal_id = appeal_restriction(client).json()["id"]
    real = pd._restriction_open

    def changed_meanwhile(listing, index):          # another change lands after the checks, before the decision
        db.provider_listings.update_one({"id": listing["id"]}, {"$inc": {"revision": 1}})
        return real(listing, index)

    monkeypatch.setattr(pd, "_restriction_open", changed_meanwhile)
    r = decide(client, appeal_id, "overturn", "Renewed")
    assert r.status_code == 409 and r.json()["detail"] == "The listing changed. Reload it and try again."
    monkeypatch.setattr(pd, "_restriction_open", real)
    assert db.provider_directory_appeals.find_one({"id": appeal_id})["status"] == "waiting"   # rolled back together
    assert db.provider_listings.find_one({"id": lid})["state"] == "restricted"


def test_no_admin_decides_an_appeal_on_their_own_listing_or_their_own_appeal(client, isolated_app_database,
                                                                             reviews_on, step_ups):
    db = seed(isolated_app_database)
    lid, review_id = rejected(client, db)                                        # rejected by ADMIN
    owner_appeal = appeal_review(client, review_id).json()["id"]
    restrict(client, lid)
    listing_appeal = appeal_restriction(client).json()["id"]
    db.users.update_one({"id": VET}, {"$set": {"platform_role": "platform_admin"}})   # a provider who also moderates
    for appeal_id in (listing_appeal, owner_appeal):                             # both are on the vet's listing
        mine = decide(client, appeal_id, uid=VET)
        assert mine.status_code == 403 and "own listing" in mine.json()["detail"]
    assert appeals(client, VET) == []
    db.users.update_one({"id": OWNER}, {"$set": {"platform_role": "platform_admin"}})  # the writer also moderates
    theirs = decide(client, owner_appeal, uid=OWNER)
    assert theirs.status_code == 403 and "own appeal" in theirs.json()["detail"]
    assert [row["id"] for row in appeals(client, OWNER)] == [listing_appeal]
    assert db.provider_directory_appeals.count_documents({"status": "waiting"}) == 2


def test_a_support_admin_reads_appeals_but_never_decides(client, isolated_app_database, on, step_ups):
    db = seed(isolated_app_database)
    restricted(client, db)
    appeal_id = appeal_restriction(client).json()["id"]
    db.users.update_one({"id": ADMIN2}, {"$set": {"platform_role": "support_admin"}})
    assert [row["id"] for row in appeals(client)] == [appeal_id]
    assert decide(client, appeal_id).status_code == 403
    assert db.provider_directory_appeals.find_one({"id": appeal_id})["status"] == "waiting"


def test_an_appeal_decision_names_its_outcome_and_its_reason(client, isolated_app_database, on, step_ups):
    db = seed(isolated_app_database)
    restricted(client, db)
    appeal_id = appeal_restriction(client).json()["id"]
    assert decide(client, appeal_id, "lift").status_code == 422
    assert decide(client, appeal_id, reason="").status_code == 422
    blank = decide(client, appeal_id, reason="   ")
    assert blank.status_code == 422 and blank.json()["detail"] == "Record the reason for the decision."
    gone = decide(client, "pda_no_such_appeal")
    assert gone.status_code == 404 and gone.json()["detail"] == "Appeal not found."
    assert db.provider_directory_appeals.find_one({"id": appeal_id})["status"] == "waiting"


def test_the_writer_appeals_a_review_that_was_not_published_once(client, isolated_app_database, reviews_on, step_ups):
    db = seed(isolated_app_database)
    lid, review_id = rejected(client, db)
    [before] = client.get(MINE, headers=h(OWNER)).json()["items"]
    assert (before["appealable"], before["appeal"]) == (True, None)
    sent = appeal_review(client, review_id)
    assert sent.status_code == 201, sent.text
    again = appeal_review(client, review_id, text="Again")
    assert again.status_code == 409 and again.json()["detail"] == pd.REVIEW_APPEAL_ALREADY
    [after] = client.get(MINE, headers=h(OWNER)).json()["items"]
    assert (after["appealable"], after["appeal"]["status"]) == (False, "waiting")
    assert appeals(client, ADMIN) == []                                          # the admin who rejected it
    [row] = appeals(client)
    assert (row["kind"], row["appellant_user_id"], row["appellant_name"], row["first"]["reason"]) == (
        "review", OWNER, "Pd-Owner", "Names a person")
    assert row["review"] == {"rating": 2, "text": "Late twice", "month": after["created_at"][:7]}
    assert decide(client, row["id"], reason="It still names a person").status_code == 200
    [upheld] = client.get(MINE, headers=h(OWNER)).json()["items"]
    assert (upheld["status"], upheld["decision"]["reason"]) == ("rejected", "Names a person")   # the first, as kept
    assert (upheld["appeal"]["status"], upheld["appeal"]["decision"]["reason"]) == ("upheld", "It still names a person")
    assert "by" not in upheld["appeal"]["decision"] and published(client, lid).json()["items"] == []


def test_overturning_a_review_appeal_publishes_the_review(client, isolated_app_database, reviews_on, step_ups):
    db = seed(isolated_app_database)
    lid, review_id = rejected(client, db)
    appeal_id = appeal_review(client, review_id).json()["id"]
    assert decide(client, appeal_id, "overturn", "No person is named").status_code == 200
    assert [r["text"] for r in published(client, lid).json()["items"]] == ["Late twice"]
    kept = db.provider_listing_reviews.find_one({"id": review_id})["decisions"]
    assert [(d["by"], d["decision"], d["reason"], d.get("appeal_id")) for d in kept] == [
        (ADMIN, "reject", "Names a person", None), (ADMIN2, "publish", "No person is named", appeal_id)]
    [mine] = client.get(MINE, headers=h(OWNER)).json()["items"]
    assert (mine["status"], mine["appeal"]["status"], mine["appealable"]) == ("published", "overturned", False)


def test_only_the_writer_appeals_and_only_a_review_that_was_not_published(client, isolated_app_database, reviews_on,
                                                                          step_ups):
    db = seed(isolated_app_database)
    second_admin(db)
    lid = listed(client, db)
    may_review(db)
    row = review(client, lid).json()
    held = appeal_review(client, row["id"])
    assert held.status_code == 409 and held.json()["detail"] == pd.REVIEW_NOT_REJECTED
    decide_review(client, row["id"], "reject", "r")
    other = appeal_review(client, row["id"], uid=VET)
    assert other.status_code == 404 and other.json()["detail"] == "Review not found."
    missing = appeal_review(client, "plr_no_such_review")
    assert missing.status_code == 404 and missing.json()["detail"] == "Review not found."
    blank = appeal_review(client, row["id"], text="  ")
    assert blank.status_code == 422 and blank.json()["detail"] == pd.APPEAL_TEXT_NEEDED
    assert db.provider_directory_appeals.count_documents({}) == 0


def test_a_review_from_before_the_rule_is_not_appealed(client, isolated_app_database, reviews_on, step_ups):
    """A review left before FF-27-R005 has no recorded basis, so it can't be published, and an appeal couldn't. The row
    is seeded as such rows were left (held, no basis) and rejected through the route."""
    db = seed(isolated_app_database)
    lid = listed(client, db)
    db.provider_listing_reviews.insert_one({
        "id": "plr_before", "listing_id": lid, "author_user_id": OWNER, "rating": 3, "text": "Old", "status": "held",
        "superseded_by": None, "supersedes": None, "created_at": "2026-11-01T09:00:00+00:00",
        "note": "Held: review eligibility, moderation and publication rules are the founder's to set."})
    assert decide_review(client, "plr_before", "reject", "Left before reviews were checked").status_code == 200
    [row] = client.get(MINE, headers=h(OWNER)).json()["items"]
    assert row["appealable"] is False
    r = appeal_review(client, "plr_before")
    assert r.status_code == 409 and r.json()["detail"] == pd.REVIEW_APPEAL_UNCHECKED


def test_review_appeals_wait_on_the_reviews_switch(client, isolated_app_database, reviews_on, step_ups, monkeypatch):
    db = seed(isolated_app_database)
    lid, review_id = rejected(client, db)
    appeal_id = appeal_review(client, review_id).json()["id"]
    restrict(client, lid)
    listing_appeal = appeal_restriction(client).json()["id"]
    monkeypatch.setenv("PROVIDER_FEATURES", "directory")
    assert [row["id"] for row in appeals(client)] == [listing_appeal]            # restriction appeals still come
    r = decide(client, appeal_id, "overturn", "x")
    assert (r.status_code, r.json()["detail"]) == (404, "Not found")
    assert db.provider_directory_appeals.find_one({"id": appeal_id})["status"] == "waiting"
