"""G-113: a guardian's contact restriction (core/minor_contact_restrictions, FD-2026-09-20-02) holds on owner updates.

An update's author is an adult writing to the horse's owners. When a restriction names the author, or covers the
update's barn as a whole, the minor it protects does not read the author's updates, in the app or by email, digest or
bell, whether COMMS_FEATURES=minor_sender_policy is on or off. The restriction is read when the update is read, never
stamped at publish: one recorded after the publish holds too. The minor's guardians still read the update in their own
view of the horse, since that is not contact with the minor, and nobody is told in the minor's place. Anyone else the
update reaches is unaffected, and a withdrawn restriction, or one naming another adult, hides nothing.

Real Mongo, private database: the owner-update router in process, and the reads, audiences and digest called directly.
"""
from datetime import timedelta

import pytest

from core import owner_update_email as oue
import test_c47_owner_update_email_readers as mail
from test_c47_owner_update_readers import BARN, PEOPLE, _publish, _scenario


@pytest.fixture(autouse=True, scope="module")
def _mongo_for_this_module(_require_mongo):
    """Every scenario here runs on a real MongoDB: the shared gate skips locally without one and fails in CI."""


def _user(uid):
    return {"id": uid, "barn_id": BARN, **PEOPLE[uid]}


async def _restrict(db, barn, *, scope="adult", adult="tr", status="active"):
    """The restriction the guardian (mom) records for Tia (sp-kid): on one adult, or on the barn as a whole."""
    await db.minor_contact_restrictions.insert_one({
        "id": f"restriction-{scope}-{adult}-{status}", "student_profile_id": "sp-kid", "barn_id": barn, "scope": scope,
        "adult_user_id": adult if scope == "adult" else None, "guardian_user_id": "mom", "status": status,
        "created_at": "2026-12-25T00:00:00+00:00"})


@pytest.mark.parametrize("c47", [True, False])
@pytest.mark.parametrize("scope", ["adult", "organization"])
def test_a_restricted_authors_update_is_not_shown_to_the_minor_in_the_list_or_alone(c47, scope):
    async def check(db, as_):
        by_tr, for_adult = await _publish(as_, "tr"), await _publish(as_, "tr", horse="h2")
        await _restrict(db, BARN, adult="mgr")         # one naming another adult hides nothing
        assert [u["id"] for u in (await as_("kid").get("/api/owner-updates")).json()] == [by_tr["id"]]
        await _restrict(db, BARN, scope=scope)        # recorded after the publish
        assert (await as_("kid").get("/api/owner-updates")).json() == []
        assert (await as_("kid").get(f"/api/owner-updates/{by_tr['id']}")).status_code == 404
        assert [u["id"] for u in (await as_("adult").get("/api/owner-updates")).json()] == [for_adult["id"]]
        if c47:   # the guardian still reads it in their own view of the horse
            listed = (await as_("mom").get("/api/owner-updates")).json()
            assert [(u["id"], u["body"]) for u in listed] == [(by_tr["id"], "For Tia: A good session.")]
            assert (await as_("mom").get(f"/api/owner-updates/{by_tr['id']}")).status_code == 200
    _scenario(check, c47=c47)


def test_a_withdrawn_restriction_shows_the_update_again():
    async def check(db, as_):
        by_tr = await _publish(as_, "tr")
        await _restrict(db, BARN)
        assert (await as_("kid").get("/api/owner-updates")).json() == []
        await db.minor_contact_restrictions.update_one({"adult_user_id": "tr"}, {"$set": {"status": "withdrawn"}})
        assert [u["id"] for u in (await as_("kid").get("/api/owner-updates")).json()] == [by_tr["id"]]
        assert (await as_("kid").get(f"/api/owner-updates/{by_tr['id']}")).status_code == 200
    _scenario(check)


@pytest.mark.parametrize("c47", [True, False])
def test_a_restricted_authors_training_update_is_not_shown_to_the_minor(c47):
    async def check(db, as_):
        from core import training_program_updates as tpu
        base = {"barn_id": BARN, "horse_id": "h1", "superseded_by": None, "audience_user_ids": ["kid"], "revision": 1,
                "date": "2026-10-02", "text": "Worked well.",
                "delivery": {"state": "published", "visible_in_app": True}}
        await db[tpu.UPDATES].insert_many([
            {**base, "id": "t-tr", "work_id": "w1", "published_by_user_id": "tr", "author_may_reach_minors": True},
            {**base, "id": "t-tr2", "work_id": "w2", "published_by_user_id": "tr2", "author_may_reach_minors": True}])
        kid = await tpu.owner_updates(db, _user("kid"), "h1")
        assert sorted(i["id"] for i in kid["items"]) == ["t-tr", "t-tr2"]
        await _restrict(db, BARN)
        assert [i["id"] for i in (await tpu.owner_updates(db, _user("kid"), "h1"))["items"]] == ["t-tr2"]
        if c47:   # the guardian's own view is as before
            mom = await tpu.owner_updates(db, _user("mom"), "h1")
            assert sorted(i["id"] for i in mom["items"]) == ["t-tr", "t-tr2"]
    _scenario(check, c47=c47)


@pytest.mark.parametrize("c47", [True, False])
def test_the_horse_week_summary_does_not_take_a_restricted_authors_update(c47):
    async def check(db, as_):
        from core import ai_horse_week
        by_tr = await _publish(as_, "tr")
        before = await ai_horse_week.sources(db, _user("kid"), "h1")
        assert "update:" + by_tr["id"] in {row["id"] for row in before["sources"]}
        await _restrict(db, BARN)
        after = await ai_horse_week.sources(db, _user("kid"), "h1")
        assert "update:" + by_tr["id"] not in {row["id"] for row in after["sources"]}
    _scenario(check, c47=c47)


def test_a_failed_restriction_read_withholds_the_update(monkeypatch):
    async def check(db, as_):
        from core import minor_contact_restrictions
        by_tr, for_adult = await _publish(as_, "tr"), await _publish(as_, "tr", horse="h2")

        async def broken(*_args, **_kwargs):
            raise RuntimeError("restrictions unreadable")
        monkeypatch.setattr(minor_contact_restrictions, "find_violations", broken)
        assert (await as_("kid").get("/api/owner-updates")).json() == []
        assert (await as_("kid").get(f"/api/owner-updates/{by_tr['id']}")).status_code == 404
        assert [u["id"] for u in (await as_("adult").get("/api/owner-updates")).json()] == [for_adult["id"]]
    _scenario(check, c47=False)


@pytest.mark.parametrize("c47", [True, False])
def test_the_minor_is_not_told_by_email_or_bell_and_nobody_is_told_in_their_place(c47):
    async def check(db):
        doc = mail._care("u-tr", "tr", author_may_reach_minors=True)
        assert await oue.care_update_audience(db, doc) == ["adult", "kid"]
        await _restrict(db, mail.BARN)
        assert await oue.care_update_audience(db, doc) == ["adult"]
        await _restrict(db, mail.BARN, scope="organization")
        assert await oue.care_update_audience(db, doc) == ["adult"]
    mail._run(check, c47=c47)


def test_the_training_audience_follows_the_restriction(monkeypatch):
    monkeypatch.setattr(oue, "TRAINING_UPDATES_AVAILABLE", True)
    from core import training_features
    monkeypatch.setattr(training_features, "enabled", lambda *_a, **_k: True)

    async def check(db):
        doc = mail._training("t-tr", "tr", author_may_reach_minors=True)
        assert await oue.training_update_audience(db, doc) == ["adult", "kid"]
        await _restrict(db, mail.BARN)
        assert await oue.training_update_audience(db, doc) == ["adult"]
    mail._run(check)


@pytest.mark.parametrize("c47", [True, False])
def test_the_minors_digest_leaves_the_update_out_and_the_guardians_does_not_take_it(c47):
    async def check(db):
        await db.owner_updates.insert_many([mail._care("u-tr", "tr", author_may_reach_minors=True),
                                            mail._care("u-tr2", "tr2", author_may_reach_minors=True)])
        await _restrict(db, mail.BARN)
        since, until = mail._iso(mail.NOW - timedelta(days=1)), mail._iso(mail.NOW)
        assert [i["owner_update_id"] for i in await oue.digest_updates(db, "kid", {}, since, until)] == ["u-tr2"]
        assert await oue.digest_updates(db, "mom", {}, since, until) == []
        adult = await oue.digest_updates(db, "adult", {}, since, until)
        assert [i["owner_update_id"] for i in adult] == ["u-tr", "u-tr2"]
    mail._run(check, c47=c47)
