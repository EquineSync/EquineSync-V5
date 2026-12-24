"""The provider directory (core/provider_directory.py): FF-27-R001, R003, R004,
R005, R011, behind PROVIDER_FEATURES=directory. Founder decision 27 Oct 2026,
"Build dormant now". Real application, normal JWT, test DB; the privileged
session is stubbed as in test_provider_credentials.py."""
import pytest

from core import privileged_session
from core.auth import create_token

BARN = "pd-barn"
VET, VET2, FARRIER, OWNER, ADMIN = "pd-vet", "pd-vet2", "pd-farrier", "pd-owner", "pd-admin"
ROLES = {VET: "veterinarian", VET2: "veterinarian", FARRIER: "farrier", OWNER: "horse_owner", ADMIN: "admin"}
PROVIDER_ROLES = ("veterinarian", "farrier", "service_provider")


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "directory")


@pytest.fixture
def step_ups(monkeypatch):
    calls = []
    monkeypatch.setattr(privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(privileged_session, "touch_activity", lambda user, db=None: None)
    monkeypatch.setattr(privileged_session, "enforce_step_up",
                        lambda user, now=None: calls.append(user.get("id")) or {"ok": True})
    return calls


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Directory barn", "status": "active"})
    for uid, role in ROLES.items():
        row = {"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(), "email": uid + "@example.invalid",
               "email_verified": True, "account_status": "active", "role_status": "active"}
        if uid == ADMIN:
            row["platform_role"] = "platform_admin"
        if role in PROVIDER_ROLES:   # FF-27-R001: a listing is for providers on the Provider plan
            row.update(subscription_plan_code="service_provider_premium", subscription_status="active")
        db.users.insert_one(row)
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    return db


def may_review(db, uid=OWNER, provider=VET, horse="pd-horse"):
    """FF-27-R005: an adult owner whose horse the provider has completed a visit with may review the provider. The
    visit is as core/provider_visits.py writes one once a result is recorded: still ``planned``, its result versioned."""
    db.users.update_one({"id": uid}, {"$set": {"minor_status": "adult"}})
    db.horses.insert_one({"id": horse, "barn_id": BARN, "name": "Dobbin", "owner_id": uid})
    db.provider_visits.insert_one({
        "id": f"pv-{horse}-{provider}", "provider_user_id": provider, "barn_id": BARN, "horse_ids": [horse],
        "status": "planned", "created_at": "2026-12-01T09:00:00+00:00",
        "results": [{"horse_id": horse, "outcome": "completed", "version": 1, "recorded_at": "2026-12-01T11:00:00+00:00"}]})


def fields(name="Bluegrass Equine Vet", phone_public=False, states=("KY", "TN"), states_public=True):
    return {"display_name": {"value": name, "public": True},
            "bio": {"value": "Ambulatory equine practice", "public": True},
            "phone": {"value": "555-0100", "public": phone_public},
            "service_area_states": {"value": list(states), "public": states_public}}


def draft(client, uid=VET, **kw):
    return client.put("/api/service-provider/directory/listing/draft", headers=h(uid), json={"fields": fields(**kw)})


def submit(client, uid=VET):
    return client.post("/api/service-provider/directory/listing/submit", headers=h(uid))


def decide(client, version_id, decision="publish", reason="Meets the listing rules"):
    return client.post(f"/api/admin/provider-directory/versions/{version_id}/decision", headers=h(ADMIN),
                       json={"decision": decision, "reason": reason})


def publish(client, uid=VET, **kw):
    vid = draft(client, uid, **kw).json()["id"]
    assert submit(client, uid).status_code == 200
    assert decide(client, vid).status_code == 200
    return vid


def search(client, **params):
    return client.get("/api/directory/providers", headers=h(OWNER), params=params)


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert search(client).status_code == 404
    assert client.put("/api/service-provider/directory/listing/draft", headers=h(VET), json={"x": 1}).status_code == 404
    assert client.get("/api/admin/provider-directory/queue", headers=h(ADMIN)).status_code == 404


def test_only_public_fields_of_the_published_version_are_ever_shown(client, isolated_app_database, enabled,
                                                                    step_ups):
    seed(isolated_app_database)
    vid = draft(client).json()["id"]
    assert search(client).json()["items"] == []                        # a draft is not listed
    submit(client)
    assert search(client).json()["items"] == []                        # nor is a submission
    assert decide(client, vid).json()["status"] == "published"
    items = search(client).json()["items"]
    assert len(items) == 1
    shown = items[0]
    assert shown["display_name"] == "Bluegrass Equine Vet" and shown["category"] == "vet"
    assert "phone" not in shown and shown["service_area_states"] == ["KY", "TN"]
    assert set(shown) == {"listing_id", "category", "display_name", "bio", "service_area_states"}
    assert step_ups == [ADMIN]
    versions = client.get("/api/service-provider/directory/listing", headers=h(VET)).json()["versions"]
    assert "by" not in versions[0]["decision"] and versions[0]["decision"]["reason"]   # which reviewer stays internal


def test_ordering_is_one_neutral_explained_order_with_no_paid_placement(client, isolated_app_database, enabled,
                                                                        step_ups):
    db = seed(isolated_app_database)
    publish(client, VET, name="zebra Vets")
    publish(client, VET2, name="Alpine Vets")
    publish(client, FARRIER, name="Mid Farrier", states=("OH",))
    db.provider_listings.update_many({}, {"$set": {"sponsored": True, "boost": 99}})   # nothing reads these
    out = search(client).json()
    assert [i["display_name"] for i in out["items"]] == ["Alpine Vets", "Mid Farrier", "zebra Vets"]
    assert out["ordering"]["paid_placement"] is False and "alphabetical" in out["ordering"]["explanation"]
    assert [i["display_name"] for i in search(client, category="farrier").json()["items"]] == ["Mid Farrier"]
    assert [i["display_name"] for i in search(client, state="ky").json()["items"]] == ["Alpine Vets", "zebra Vets"]
    page = search(client, limit=2).json()
    assert len(page["items"]) == 2 and page["next"]
    rest = search(client, limit=2, after=page["next"]).json()
    assert [i["display_name"] for i in rest["items"]] == ["zebra Vets"]
    assert search(client, category="dentist").status_code == 422
    assert search(client, state="Kentucky").status_code == 422


def test_a_hidden_service_area_is_not_searchable(client, isolated_app_database, enabled, step_ups):
    seed(isolated_app_database)
    publish(client, states_public=False)
    assert search(client, state="KY").json()["items"] == []
    assert "service_area_states" not in search(client).json()["items"][0]


def test_revisions_supersede_and_keep_every_version(client, isolated_app_database, enabled, step_ups):
    seed(isolated_app_database)
    first = publish(client)
    second = draft(client, name="Bluegrass Equine Veterinary").json()["id"]
    assert second != first
    assert search(client).json()["items"][0]["display_name"] == "Bluegrass Equine Vet"   # a draft changes nothing
    submit(client)
    assert submit(client).status_code == 409                                  # nothing left to submit
    draft(client, name="A third try")
    r = submit(client)
    assert r.status_code == 409 and "already waiting" in r.json()["detail"]   # one waiting at a time
    decide(client, second)
    assert search(client).json()["items"][0]["display_name"] == "Bluegrass Equine Veterinary"
    versions = client.get("/api/service-provider/directory/listing", headers=h(VET)).json()["versions"]
    assert [(v["number"], v["status"]) for v in versions] == [(3, "draft"), (2, "published"), (1, "superseded")]


def test_a_rejection_records_its_reason_and_changes_nothing_shown(client, isolated_app_database, enabled, step_ups):
    seed(isolated_app_database)
    vid = draft(client).json()["id"]
    submit(client)
    assert decide(client, vid, decision="maybe").status_code == 422
    out = decide(client, vid, decision="reject", reason="Display name does not match the practice").json()
    assert out["status"] == "rejected" and out["decision"]["reason"].startswith("Display name")
    assert decide(client, vid).status_code == 409
    assert search(client).json()["items"] == []


def test_withdrawing_is_immediate_and_revocable(client, isolated_app_database, enabled, step_ups):
    seed(isolated_app_database)
    publish(client)
    out = client.post("/api/service-provider/directory/listing/withdraw", headers=h(VET))
    assert out.status_code == 200 and out.json()["listing"]["state"] == "withdrawn"
    assert search(client).json()["items"] == []
    assert client.post("/api/service-provider/directory/listing/withdraw", headers=h(VET)).status_code == 409
    vid = draft(client).json()["id"]
    submit(client)
    decide(client, vid)                                           # opting back in goes through review again
    assert len(search(client).json()["items"]) == 1


def test_a_restriction_hides_the_listing_and_tells_the_provider(client, isolated_app_database, enabled, step_ups):
    seed(isolated_app_database)
    publish(client)
    lid = search(client).json()["items"][0]["listing_id"]
    url = f"/api/admin/provider-directory/listings/{lid}"
    assert client.post(url + "/restrict", headers=h(ADMIN), json={"reason": "x", "notice": " "}).status_code == 422
    r = client.post(url + "/restrict", headers=h(ADMIN),
                    json={"reason": "Licence lapsed on record", "notice": "Your listing is hidden while we check"})
    assert r.status_code == 200 and r.json()["state"] == "restricted"
    assert search(client).json()["items"] == []
    own = client.get("/api/service-provider/directory/listing", headers=h(VET)).json()["listing"]
    assert own["restrictions"][0]["notice"] == "Your listing is hidden while we check"
    assert "reason" not in own["restrictions"][0]                    # the internal reason stays with reviewers
    vid = draft(client).json()["id"]
    submit(client)
    assert decide(client, vid).status_code == 409                    # no publishing round a restriction
    assert client.post(url + "/restrict", headers=h(ADMIN), json={"reason": "x", "notice": "y"}).status_code == 409
    lifted = client.post(url + "/lift", headers=h(ADMIN), json={"reason": "Licence renewed"}).json()
    assert lifted["state"] == "listed" and lifted["restrictions"][0]["state"] == "lifted"
    assert len(search(client).json()["items"]) == 1
    again = client.post(url + "/lift", headers=h(ADMIN), json={"reason": "again"})
    assert again.status_code == 409 and again.json()["detail"] == "The listing is not restricted."


def test_a_restricted_listing_without_its_record_is_refused_not_a_500(client, isolated_app_database, enabled,
                                                                      step_ups):
    db = seed(isolated_app_database)
    publish(client)
    lid = search(client).json()["items"][0]["listing_id"]
    db.provider_listings.update_one({"id": lid}, {"$set": {"state": "restricted", "restrictions": []}})
    r = client.post(f"/api/admin/provider-directory/listings/{lid}/lift", headers=h(ADMIN), json={"reason": "x"})
    assert r.status_code == 409 and "operator attention" in r.json()["detail"]


def test_reviews_are_held_and_never_shown(client, isolated_app_database, enabled, step_ups, monkeypatch):
    db = seed(isolated_app_database)
    monkeypatch.setenv("PROVIDER_FEATURES", "directory,directory_reviews")
    publish(client)
    lid = search(client).json()["items"][0]["listing_id"]
    url = f"/api/directory/providers/{lid}/reviews"
    for bad in ({"rating": 0}, {"rating": 6}, {"rating": True}):
        assert client.post(url, headers=h(OWNER), json=bad).status_code == 422
    assert client.post(url, headers=h(OWNER), json={"rating": 5}).status_code == 403   # FF-27-R005: no visit, no invoice
    may_review(db)
    first = client.post(url, headers=h(OWNER), json={"rating": 5, "text": "Came out at 2am"}).json()
    assert first["status"] == "held"
    again = client.post(url, headers=h(OWNER), json={"rating": 4, "text": "Edited"})
    assert again.status_code == 409                                    # FF-27-R005: one review per person per listing
    assert client.post(url, headers=h(VET), json={"rating": 5}).status_code == 403          # not their own
    assert "rating" not in str(search(client).json()) and "Came out" not in str(search(client).json())
    assert "reviews" not in client.get("/api/service-provider/directory/listing", headers=h(VET)).json()
    held = client.get(f"/api/admin/provider-directory/listings/{lid}/reviews", headers=h(ADMIN)).json()["items"]
    assert [r["rating"] for r in held] == [5]
    assert client.get(url, headers=h(OWNER)).json()["items"] == []     # held: nothing published
    assert len(client.get("/api/directory/reviews/mine", headers=h(OWNER)).json()["items"]) == 1


@pytest.mark.parametrize("bad", [
    {},                                                                       # nothing
    {"display_name": {"value": "x", "public": False}},                        # the name is always public
    {"display_name": {"value": "x", "public": True}, "ranking_boost": {"value": 9, "public": True}},
    {"display_name": {"value": " ", "public": True}},
    {"display_name": {"value": "x", "public": "yes"}},
    {"display_name": {"value": "x", "public": True}, "service_area_states": {"value": ["Kentucky"], "public": True}},
    {"display_name": {"value": "x", "public": True}, "services": {"value": [], "public": True}},
])
def test_what_a_draft_refuses(client, isolated_app_database, enabled, bad):
    db = seed(isolated_app_database)
    r = client.put("/api/service-provider/directory/listing/draft", headers=h(VET), json={"fields": bad})
    assert r.status_code == 422
    assert db.provider_listing_versions.count_documents({}) == 0


def test_who_may_do_what(client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    assert draft(client, OWNER).status_code == 403                           # only providers list
    vid = draft(client).json()["id"]
    submit(client)
    assert client.get("/api/admin/provider-directory/queue", headers=h(OWNER)).status_code == 403
    assert client.post(f"/api/admin/provider-directory/versions/{vid}/decision", headers=h(VET),
                       json={"decision": "publish", "reason": "self"}).status_code == 403
    db.users.update_one({"id": VET}, {"$set": {"platform_role": "platform_admin"}})   # a provider who also reviews
    assert client.post(f"/api/admin/provider-directory/versions/{vid}/decision", headers=h(VET),
                       json={"decision": "publish", "reason": "self"}).status_code == 403
    db.users.update_one({"id": VET}, {"$unset": {"platform_role": ""}, "$set": {"role_status": "rejected"}})
    assert decide(client, vid).status_code == 409                            # not a current provider any more
    assert [v["id"] for v in client.get("/api/admin/provider-directory/queue", headers=h(ADMIN)).json()["items"]] \
        == [vid]


def test_a_publish_that_loses_a_race_changes_nothing(client, isolated_app_database, enabled, step_ups, monkeypatch):
    from core import provider_directory as pd
    db = seed(isolated_app_database)
    vid = draft(client).json()["id"]
    submit(client)
    real = pd._projection

    def racing(fields_in):
        db.provider_listings.update_one({"provider_user_id": VET}, {"$inc": {"revision": 1}})   # moved meanwhile
        return real(fields_in)
    monkeypatch.setattr(pd, "_projection", racing)
    assert decide(client, vid).status_code == 409
    assert db.provider_listing_versions.find_one({"id": vid})["status"] == "submitted"     # rolled back together
    assert db.provider_listings.find_one({"provider_user_id": VET})["state"] == "unlisted"


def test_withdrawing_cancels_a_waiting_version_so_nothing_relists_it(client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    publish(client)
    waiting = draft(client, name="Second").json()["id"]
    submit(client)
    out = client.post("/api/service-provider/directory/listing/withdraw", headers=h(VET)).json()
    assert out["listing"]["withdrawn"] is True and search(client).json()["items"] == []
    assert db.provider_listing_versions.find_one({"id": waiting})["status"] == "withdrawn"
    assert decide(client, waiting).status_code == 409                     # the reviewer cannot publish it now
    assert search(client).json()["items"] == []


def test_a_first_submission_can_be_withdrawn_before_review(client, isolated_app_database, enabled, step_ups):
    seed(isolated_app_database)
    vid = draft(client).json()["id"]
    submit(client)
    assert client.post("/api/service-provider/directory/listing/withdraw", headers=h(VET)).status_code == 200
    assert decide(client, vid).status_code == 409
    assert client.post("/api/service-provider/directory/listing/withdraw", headers=h(VET)).status_code == 409


def test_a_restricted_provider_can_withdraw_and_lifting_does_not_relist(client, isolated_app_database, enabled,
                                                                        step_ups):
    seed(isolated_app_database)
    publish(client)
    lid = search(client).json()["items"][0]["listing_id"]
    url = f"/api/admin/provider-directory/listings/{lid}"
    client.post(url + "/restrict", headers=h(ADMIN), json={"reason": "r", "notice": "n"})
    assert client.post("/api/service-provider/directory/listing/withdraw", headers=h(VET)).status_code == 200
    lifted = client.post(url + "/lift", headers=h(ADMIN), json={"reason": "ok"}).json()
    assert lifted["state"] == "withdrawn" and search(client).json()["items"] == []
    vid = draft(client).json()["id"]
    submit(client)                                                         # opting in again
    assert decide(client, vid).status_code == 200 and len(search(client).json()["items"]) == 1


def test_a_withdrawal_during_a_restriction_survives_a_later_submit(client, isolated_app_database, enabled,
                                                                   step_ups):
    seed(isolated_app_database)
    publish(client, name="Old Name", phone_public=True)
    lid = search(client).json()["items"][0]["listing_id"]
    url = f"/api/admin/provider-directory/listings/{lid}"
    client.post(url + "/restrict", headers=h(ADMIN), json={"reason": "r", "notice": "n"})
    client.post("/api/service-provider/directory/listing/withdraw", headers=h(VET))
    draft(client, name="New Name")
    submit(client)                                                          # waiting, not reviewed
    lifted = client.post(url + "/lift", headers=h(ADMIN), json={"reason": "ok"}).json()
    assert lifted["state"] == "withdrawn"
    assert search(client).json()["items"] == []                             # the withdrawn Old Name stays hidden


def test_a_refused_withdrawal_cancels_nothing(client, isolated_app_database, enabled, step_ups, monkeypatch):
    from core import provider_directory as pd
    db = seed(isolated_app_database)
    publish(client)
    waiting = draft(client, name="Second").json()["id"]
    submit(client)
    real = pd._listing_for

    async def racing(dbx, user, **kw):
        row = await real(dbx, user, **kw)
        db.provider_listings.update_one({"provider_user_id": VET}, {"$inc": {"revision": 1}})   # moved meanwhile
        return row
    monkeypatch.setattr(pd, "_listing_for", racing)
    assert client.post("/api/service-provider/directory/listing/withdraw", headers=h(VET)).status_code == 409
    assert db.provider_listing_versions.find_one({"id": waiting})["status"] == "submitted"
    assert db.provider_listings.find_one({"provider_user_id": VET})["withdrawn"] is False


def test_a_reviewer_never_lifts_or_reads_reviews_of_their_own_listing(client, isolated_app_database, enabled,
                                                                      step_ups, monkeypatch):
    db = seed(isolated_app_database)
    monkeypatch.setenv("PROVIDER_FEATURES", "directory,directory_reviews")
    publish(client)
    lid = search(client).json()["items"][0]["listing_id"]
    client.post(f"/api/directory/providers/{lid}/reviews", headers=h(OWNER), json={"rating": 2, "text": "late"})
    client.post(f"/api/admin/provider-directory/listings/{lid}/restrict", headers=h(ADMIN),
                json={"reason": "r", "notice": "n"})
    # A decider (Q24-1: support admins don't decide), so the refusal is the own-listing rule's, not the role's.
    db.users.update_one({"id": VET}, {"$set": {"platform_role": "platform_admin"}})
    assert client.post(f"/api/admin/provider-directory/listings/{lid}/lift", headers=h(VET),
                       json={"reason": "mine"}).status_code == 403
    assert client.get(f"/api/admin/provider-directory/listings/{lid}/reviews", headers=h(VET)).status_code == 403


def test_reviews_have_their_own_switch(client, isolated_app_database, enabled, step_ups):
    seed(isolated_app_database)
    publish(client)
    lid = search(client).json()["items"][0]["listing_id"]
    assert client.post(f"/api/directory/providers/{lid}/reviews", headers=h(OWNER),
                       json={"rating": 5}).status_code == 404
    assert client.get("/api/directory/reviews/mine", headers=h(OWNER)).status_code == 404
    assert client.get(f"/api/admin/provider-directory/listings/{lid}/reviews", headers=h(ADMIN)).status_code == 404
    assert client.get(f"/api/directory/providers/{lid}/reviews", headers=h(OWNER)).status_code == 404
    r = client.post("/api/admin/provider-directory/reviews/plr_any/decision", headers=h(ADMIN),
                    json={"decision": "publish", "reason": "x"})
    assert (r.status_code, r.json()["detail"]) == (404, "Not found")   # the switch's answer, not "Review not found."
    r = client.post("/api/directory/reviews/plr_any/appeal", headers=h(OWNER), json={"text": "Please look again"})
    assert (r.status_code, r.json()["detail"]) == (404, "Not found")   # FF-27-R011: the review appeal waits on it too
    queue = client.get("/api/admin/provider-directory/queue", headers=h(ADMIN)).json()
    assert "held_reviews" not in queue and queue["appeals"] == []


def test_paging_survives_a_pipe_and_breaks_ties_by_id(client, isolated_app_database, enabled, step_ups):
    seed(isolated_app_database)
    publish(client, VET, name="A|B Vets")
    publish(client, VET2, name="Same Name")
    publish(client, FARRIER, name="Same Name")
    seen, after = [], None
    for _ in range(5):
        page = search(client, limit=1, **({"after": after} if after else {})).json()
        seen += [i["listing_id"] for i in page["items"]]
        after = page["next"]
        if not after:
            break
    assert len(seen) == 3 and len(set(seen)) == 3
    names = [i["display_name"] for i in search(client).json()["items"]]
    assert names == ["A|B Vets", "Same Name", "Same Name"]


def test_a_provider_who_is_no_longer_current_is_not_shown(client, isolated_app_database, enabled, step_ups):
    db = seed(isolated_app_database)
    publish(client)
    db.users.update_one({"id": VET}, {"$set": {"account_status": "suspended"}})
    assert search(client).json()["items"] == []
    db.users.update_one({"id": VET}, {"$set": {"account_status": "active"}})
    assert len(search(client).json()["items"]) == 1
    db.users.update_one({"id": VET}, {"$set": {"role": "horse_owner"}})     # no longer a provider
    assert search(client).json()["items"] == []


@pytest.mark.parametrize("bad", [
    {"website": {"value": "javascript:alert(1)", "public": True}},
    {"email": {"value": "not an email", "public": True}},
    {"bio": {"value": "x" * 1001, "public": True}},
    {"services": {"value": ["y" * 81], "public": True}},
])
def test_contact_fields_are_checked_not_silently_cut(client, isolated_app_database, enabled, bad):
    seed(isolated_app_database)
    body = {"display_name": {"value": "Vet", "public": True}, **bad}
    r = client.put("/api/service-provider/directory/listing/draft", headers=h(VET), json={"fields": body})
    assert r.status_code == 422


def test_concurrent_first_drafts_make_one(client, isolated_app_database, enabled):
    from concurrent.futures import ThreadPoolExecutor
    db = seed(isolated_app_database)
    draft(client, VET2)                                                      # creates the indexes
    with ThreadPoolExecutor(4) as pool:
        codes = sorted(pool.map(lambda _: draft(client).status_code, range(4)))
    assert set(codes) <= {200, 409} and 200 in codes, codes
    listing = db.provider_listings.find_one({"provider_user_id": VET})
    assert db.provider_listing_versions.count_documents({"listing_id": listing["id"], "status": "draft"}) == 1


def test_restrict_and_lift_step_up(client, isolated_app_database, enabled, step_ups):
    seed(isolated_app_database)
    publish(client)
    lid = search(client).json()["items"][0]["listing_id"]
    step_ups.clear()
    client.post(f"/api/admin/provider-directory/listings/{lid}/restrict", headers=h(ADMIN),
                json={"reason": "r", "notice": "n"})
    client.post(f"/api/admin/provider-directory/listings/{lid}/lift", headers=h(ADMIN), json={"reason": "ok"})
    assert step_ups == [ADMIN, ADMIN]


def test_a_stale_step_up_changes_nothing(client, isolated_app_database, enabled, step_ups, monkeypatch):
    from fastapi import HTTPException
    db = seed(isolated_app_database)
    vid = draft(client).json()["id"]
    submit(client)

    def stale(user, now=None):
        raise HTTPException(403, "Step-up required")
    monkeypatch.setattr(privileged_session, "enforce_step_up", stale)
    assert decide(client, vid).status_code == 403
    assert db.provider_listing_versions.find_one({"id": vid})["status"] == "submitted"


def test_a_withdrawn_listing_is_never_published_even_with_a_version_waiting(client, isolated_app_database, enabled,
                                                                            step_ups):
    db = seed(isolated_app_database)
    vid = draft(client).json()["id"]
    submit(client)
    db.provider_listings.update_one({"provider_user_id": VET}, {"$set": {"withdrawn": True}})   # stored state
    assert decide(client, vid).status_code == 409
    assert db.provider_listing_versions.find_one({"id": vid})["status"] == "submitted"


def test_the_store_allows_one_draft_and_one_waiting_version_per_listing(client, isolated_app_database, enabled):
    from pymongo.errors import DuplicateKeyError
    db = seed(isolated_app_database)
    first = draft(client).json()
    for status in ("draft", "submitted"):
        doc = {**first, "_id": None, "id": f"plv_dup_{status}", "number": 90 + len(status), "status": status}
        doc.pop("_id")
        if status == "submitted":
            db.provider_listing_versions.insert_one({**doc, "id": "plv_sub_1", "number": 80})
        with pytest.raises(DuplicateKeyError):
            db.provider_listing_versions.insert_one(doc)


def test_the_admin_routes_are_named_outside_p01e_and_step_up_before_any_read():
    import inspect

    from core import audit_policy
    from routes import provider_directory as routes
    base = "/api/admin/provider-directory"
    for method, path in (("GET", base + "/queue"), ("POST", base + "/versions/{version_id}/decision"),
                         ("POST", base + "/listings/{listing_id}/restrict"),
                         ("POST", base + "/listings/{listing_id}/lift"),
                         ("GET", base + "/listings/{listing_id}/reviews"),
                         ("POST", base + "/reviews/{review_id}/decision"),
                         ("POST", base + "/appeals/{appeal_id}/decision")):
        assert audit_policy.classify(method, path) == "outside_p01e", (method, path)
    src = inspect.getsource(routes.build_router)
    helper = src[src.index("def _reviewer("):src.index("async def _audit(")]
    assert "privileged_session.enforce_step_up(user)" in helper
    for start, end in (("async def decision(", "async def restrict("), ("async def restrict(", "async def lift("),
                       ("async def lift(", "async def held_reviews("),
                       ("async def review_decision(", "async def appeal_decision("),
                       ("async def appeal_decision(", "return router")):
        body = src[src.index(start):src.index(end)]
        assert body.index("_reviewer(user, step_up=True)") < body.index("await "), start


def test_a_decision_on_a_version_that_is_gone_is_refused_in_a_full_sentence(client, isolated_app_database, enabled,
                                                                            step_ups):
    """The admin queue shows these words and then a second sentence about its re-read
    (AdminDirectoryReview.jsx noticeWords), so they end with a full stop."""
    seed(isolated_app_database)
    r = decide(client, "plv_no_such_version")
    assert (r.status_code, r.json()["detail"]) == (404, "Version not found.")


def test_a_decision_on_a_listing_that_is_gone_is_refused_in_a_full_sentence(client, isolated_app_database, enabled,
                                                                            step_ups):
    """As above, for decide()'s check of the version's listing."""
    db = seed(isolated_app_database)
    vid = draft(client).json()["id"]
    assert submit(client).status_code == 200
    # Nothing in the application removes a listing row; it is removed here by hand to reach decide()'s own check.
    listing_id = db.provider_listing_versions.find_one({"id": vid})["listing_id"]
    assert db.provider_listings.delete_one({"id": listing_id}).deleted_count == 1
    r = decide(client, vid)
    assert (r.status_code, r.json()["detail"]) == (404, "Listing not found.")
