"""G-113: a guardian's contact restriction (core/minor_contact_restrictions, FD-2026-09-20-02) holds on owner updates.

An update's author is an adult writing to the horse's owners. When a restriction names the author, or covers the
update's barn as a whole, the minor it protects does not read the author's updates, in the app or through the update's
dispatcher event (its email and in-app notice) or digest, whether COMMS_FEATURES=minor_sender_policy is on or off. The
restriction is read when the update is read, never stamped at publish: one recorded after the publish holds too, and
one standing at the publish keeps the minor a recorded reader, who reads it once the restriction is withdrawn. With
C47 on, the minor's guardians still read the update in their own view of the horse, since that is not contact with
the minor; with it off there is no guardian view. Nobody is told in the minor's place. An adult co-owner of the same
horse, and anyone else the update reaches, is unaffected, and a withdrawn restriction, or one naming another adult,
hides nothing. An update with no recorded author, or one migrated without it, is held from the minor while a
restriction naming any adult, or one on the update's barn, protects them.

Real Mongo, private database: the owner-update router in process, and the reads, audiences and digest called directly.
"""
from datetime import timedelta

import pytest

from core import owner_update_email as oue
import test_c47_owner_update_email_readers as mail
from test_c47_owner_update_readers import BARN, PEOPLE, _as_reviewed, _publish, _scenario


@pytest.fixture(autouse=True, scope="module")
def _mongo_for_this_module(_require_mongo):
    """Every scenario here runs on a real MongoDB: the shared gate skips locally without one and fails in CI."""


def _user(uid):
    return {"id": uid, "barn_id": BARN, **PEOPLE[uid]}


async def _co_owned(db):
    """The adult co-owns Tia's horse h1, so every update to it is published to them too."""
    await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["adult"]}})


async def _restrict(db, barn, *, scope="adult", adult="tr", status="active"):
    """The restriction the guardian (mom) records for Tia (sp-kid): on one adult, or on the barn as a whole."""
    await db.minor_contact_restrictions.insert_one({
        "id": f"restriction-{scope}-{adult}-{status}", "student_profile_id": "sp-kid", "barn_id": barn, "scope": scope,
        "adult_user_id": adult if scope == "adult" else None, "guardian_user_id": "mom", "status": status,
        "created_at": "2026-12-25T00:00:00+00:00"})


def _words(value):
    """Every string in a stored row, nested ones too."""
    if isinstance(value, dict):
        return {word for item in value.values() for word in _words(item)}
    if isinstance(value, list):
        return {word for item in value for word in _words(item)}
    return {value} if isinstance(value, str) else set()


async def _ids(as_, uid):
    return sorted(u["id"] for u in (await as_(uid).get("/api/owner-updates")).json())


@pytest.mark.parametrize("c47", [True, False])
@pytest.mark.parametrize("scope", ["adult", "organization"])
def test_a_restricted_authors_update_is_not_shown_to_the_minor_in_the_list_or_alone(c47, scope):
    async def check(db, as_):
        by_tr, for_adult = await _publish(as_, "tr"), await _publish(as_, "tr", horse="h2")
        await _restrict(db, BARN, adult="mgr")         # one naming another adult hides nothing
        assert await _ids(as_, "kid") == [by_tr["id"]]
        assert (await as_("kid").get(f"/api/owner-updates/{by_tr['id']}")).status_code == 200
        await _restrict(db, BARN, scope=scope)        # recorded after the publish
        assert (await as_("kid").get("/api/owner-updates")).json() == []
        assert (await as_("kid").get(f"/api/owner-updates/{by_tr['id']}")).status_code == 404
        assert await _ids(as_, "adult") == sorted([by_tr["id"], for_adult["id"]])   # the co-owner of h1 reads it
        assert (await as_("adult").get(f"/api/owner-updates/{by_tr['id']}")).status_code == 200
        if c47:   # the guardian still reads it in their own view of the horse
            listed = (await as_("mom").get("/api/owner-updates")).json()
            assert [(u["id"], u["body"]) for u in listed] == [(by_tr["id"], "For Tia: A good session.")]
            assert (await as_("mom").get(f"/api/owner-updates/{by_tr['id']}")).status_code == 200
    _scenario(check, c47=c47, seed=_co_owned)


def test_a_withdrawn_restriction_shows_the_update_again():
    async def check(db, as_):
        by_tr = await _publish(as_, "tr")
        await _restrict(db, BARN)
        assert (await as_("kid").get("/api/owner-updates")).json() == []
        await db.minor_contact_restrictions.update_one({"adult_user_id": "tr"}, {"$set": {"status": "withdrawn"}})
        assert await _ids(as_, "kid") == [by_tr["id"]]
        assert (await as_("kid").get(f"/api/owner-updates/{by_tr['id']}")).status_code == 200
    _scenario(check)


@pytest.mark.parametrize("c47", [True, False])
def test_an_update_published_while_a_restriction_stands_keeps_the_minor_a_reader_who_reads_it_once_withdrawn(c47):
    """The preview and the publication's answer name only who reads the update now, so not the minor; the readers it
    is published to still include them."""
    async def check(db, as_):
        await _restrict(db, BARN)
        made = (await as_("tr").post("/api/owner-updates", json={"horse_id": "h1", "body": "A good session."})).json()
        shown = (await as_("tr").get(f"/api/owner-updates/{made['id']}/publication-preview")).json()
        assert "kid" in shown["audience_user_ids"]
        assert [r["id"] for r in shown["audience"]] == ["adult"]
        published = await _as_reviewed(as_("tr"), made["id"], "publish")
        assert published.status_code == 200, published.text
        assert [r["id"] for r in published.json()["audience"]] == ["adult"]
        assert (await as_("kid").get("/api/owner-updates")).json() == []
        await db.minor_contact_restrictions.update_one({"adult_user_id": "tr"}, {"$set": {"status": "withdrawn"}})
        assert await _ids(as_, "kid") == [made["id"]]
    _scenario(check, c47=c47, seed=_co_owned)


@pytest.mark.parametrize("c47", [True, False])
def test_a_restricted_authors_training_update_is_not_shown_to_the_minor(c47):
    async def check(db, as_):
        from core import training_program_updates as tpu
        base = {"barn_id": BARN, "horse_id": "h1", "superseded_by": None, "audience_user_ids": ["kid", "adult"],
                "revision": 1, "date": "2026-10-02", "text": "Worked well.",
                "delivery": {"state": "published", "visible_in_app": True}}
        await db[tpu.UPDATES].insert_many([
            {**base, "id": "t-tr", "work_id": "w1", "published_by_user_id": "tr", "author_may_reach_minors": True},
            {**base, "id": "t-tr2", "work_id": "w2", "published_by_user_id": "tr2", "author_may_reach_minors": True}])
        kid = await tpu.owner_updates(db, _user("kid"), "h1")
        assert sorted(i["id"] for i in kid["items"]) == ["t-tr", "t-tr2"]
        await _restrict(db, BARN)
        assert [i["id"] for i in (await tpu.owner_updates(db, _user("kid"), "h1"))["items"]] == ["t-tr2"]
        adult = await tpu.owner_updates(db, _user("adult"), "h1")          # the co-owner's history is as before
        assert sorted(i["id"] for i in adult["items"]) == ["t-tr", "t-tr2"]
        counted = await db.audit_log.find({"metadata.kind": "training"}, {"_id": 0, "action": 1, "metadata": 1}).to_list(5)
        assert counted == [{"action": "minor_communication.owner_update_restricted",
                            "metadata": {"kind": "training", "restricted": 1, "shown": 1}}]
        if c47:   # the guardian's own view is as before
            mom = await tpu.owner_updates(db, _user("mom"), "h1")
            assert sorted(i["id"] for i in mom["items"]) == ["t-tr", "t-tr2"]
    _scenario(check, c47=c47, seed=_co_owned)


@pytest.mark.parametrize("c47", [True, False])
def test_the_horse_week_summary_does_not_take_a_restricted_authors_update(c47):
    async def check(db, as_):
        from core import ai_horse_week
        by_tr = await _publish(as_, "tr")
        await _restrict(db, BARN, adult="mgr")         # one naming another adult hides nothing
        before = await ai_horse_week.sources(db, _user("kid"), "h1")
        assert "update:" + by_tr["id"] in {row["id"] for row in before["sources"]}
        await _restrict(db, BARN)
        after = await ai_horse_week.sources(db, _user("kid"), "h1")
        assert "update:" + by_tr["id"] not in {row["id"] for row in after["sources"]}
        adult = await ai_horse_week.sources(db, _user("adult"), "h1")      # the co-owner's week still takes it
        assert "update:" + by_tr["id"] in {row["id"] for row in adult["sources"]}
    _scenario(check, c47=c47, seed=_co_owned)


@pytest.mark.parametrize("unreadable", ["active_for_students", "find_violations"])
def test_a_failed_restriction_read_withholds_the_update(monkeypatch, unreadable):
    """The minor's restrictions can't be read, or one stands and whether it covers the author can't be read."""
    async def check(db, as_):
        from core import minor_contact_restrictions
        by_tr, for_adult = await _publish(as_, "tr"), await _publish(as_, "tr", horse="h2")
        if unreadable == "find_violations":
            await _restrict(db, BARN, adult="mgr")

        async def broken(*_args, **_kwargs):
            raise RuntimeError("restrictions unreadable")
        monkeypatch.setattr(minor_contact_restrictions, unreadable, broken)
        assert (await as_("kid").get("/api/owner-updates")).json() == []
        assert (await as_("kid").get(f"/api/owner-updates/{by_tr['id']}")).status_code == 404
        assert await _ids(as_, "adult") == [for_adult["id"]]
    _scenario(check, c47=False)


@pytest.mark.parametrize("scope", ["adult", "organization"])
@pytest.mark.parametrize("author", ["none", "migrated"])
def test_an_update_with_no_recorded_author_is_held_from_a_minor_any_restriction_protects(scope, author):
    """It can't be shown not to be the restricted adult's, so one naming any adult holds it too. So does one on the
    update's barn. The launch migration records a row that had no author as core/launch_migrations.ACTOR. C47 is off:
    with it on, the sender rule already hides an update with no author."""
    async def check(db, as_):
        by_tr = await _publish(as_, "tr")
        change = ({"$unset": {"author_user_id": ""}} if author == "none"
                  else {"$set": {"author_user_id": "system:launch_migration"}})
        await db.owner_updates.update_one({"id": by_tr["id"]}, change)
        assert await _ids(as_, "kid") == [by_tr["id"]]
        await _restrict(db, BARN, scope=scope, adult="mgr")
        assert (await as_("kid").get("/api/owner-updates")).json() == []
        assert await _ids(as_, "adult") == [by_tr["id"]]
    _scenario(check, c47=False, seed=_co_owned)


@pytest.mark.parametrize("c47", [True, False])
def test_a_restriction_hide_is_counted_apart_from_the_sender_rule(c47):
    """Each read that hides any leaves ids-free rows: the sender rule's count (C47 on: the manager's update) and the
    restriction's (the trainer's update), each in its own row. The list counts them, and so does a single read."""
    async def check(db, as_):
        by_mgr = await _publish(as_, "mgr")
        by_tr = await _publish(as_, "tr")
        await _restrict(db, BARN)
        assert await _ids(as_, "kid") == ([] if c47 else [by_mgr["id"]])
        assert (await as_("kid").get(f"/api/owner-updates/{by_tr['id']}")).status_code == 404
        hidden = await db.audit_log.find({"action": "minor_communication.owner_update_hidden"}, {"_id": 0}).to_list(5)
        held = await db.audit_log.find({"action": "minor_communication.owner_update_restricted"}, {"_id": 0}).to_list(5)
        assert [r["metadata"] for r in hidden] == ([{"kind": "care", "hidden": 1, "shown": 0}] if c47 else [])
        assert [r["metadata"] for r in held] == [{"kind": "care", "restricted": 1, "shown": 0 if c47 else 1},
                                                {"kind": "care", "restricted": 1, "shown": 0}]
        assert not _words(hidden + held) & {"kid", "tr", "mgr", "sp-kid", by_tr["id"], by_mgr["id"]}   # ids-free
    _scenario(check, c47=c47)


@pytest.mark.parametrize("c47", [True, False])
@pytest.mark.parametrize("scope", ["adult", "organization"])
def test_the_minor_is_left_out_of_the_updates_dispatcher_event_and_nobody_is_told_in_their_place(c47, scope):
    """care_update_audience is who the update's event reaches (its email and in-app notice), who is checked again when
    the email goes out, and who reads it in a digest."""
    async def check(db):
        doc = mail._care("u-tr", "tr", author_may_reach_minors=True)
        await _restrict(db, mail.BARN, adult="mgr")    # one naming another adult hides nothing
        assert await oue.care_update_audience(db, doc) == ["adult", "kid"]
        await _restrict(db, mail.BARN, scope=scope)
        assert await oue.care_update_audience(db, doc) == ["adult"]
        eid = await oue.emit_care_update(db, doc, "tr")
        event = await db.task_events.find_one({"_id": eid}, {"_id": 0, "recipient_user_ids": 1})
        assert event == {"recipient_user_ids": ["adult"]}
    mail._run(check, c47=c47)


@pytest.mark.parametrize("c47", [True, False])
def test_each_minor_is_judged_on_their_own_restrictions(c47):
    """Two minors co-own the horse and a restriction protects one, Tia: only she is left out. The other is judged
    first, so an answer kept for one minor and reused for the next would tell Tia."""
    async def check(db):
        await db.users.insert_one({"id": "bro", "barn_id": mail.BARN, "email": "bro@example.test",
                                   "account_status": "active", "role_status": "active", "full_name": "Sam Rider",
                                   "role": "horse_owner", "birthdate": "2012-05-01", "minor_status": "minor_13_to_17"})
        await db.student_profiles.insert_one({"id": "sp-bro", "barn_id": mail.BARN, "user_id": "bro",
                                              "birthdate": "2012-05-01", "minor_status": "minor_13_to_17"})
        await db.guardian_links.insert_one({"id": "gl-mom-bro", "barn_id": mail.BARN, "student_profile_id": "sp-bro",
                                            "guardian_user_id": "mom", "status": "active", "version": 1,
                                            "authority_scopes": ["COMMUNICATION"]})
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["adult", "bro"]}})
        doc = mail._care("u-tr", "tr", author_may_reach_minors=True, audience_user_ids=["adult", "bro", "kid"])
        assert await oue.care_update_audience(db, doc) == ["adult", "bro", "kid"]
        await _restrict(db, mail.BARN)
        assert await oue.care_update_audience(db, doc) == ["adult", "bro"]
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
@pytest.mark.parametrize("scope", ["adult", "organization"])
def test_the_minors_digest_leaves_the_update_out_and_the_guardians_does_not_take_it(c47, scope):
    async def check(db):
        await db.owner_updates.insert_many([mail._care("u-tr", "tr", author_may_reach_minors=True),
                                            mail._care("u-tr2", "tr2", author_may_reach_minors=True)])
        await _restrict(db, mail.BARN, scope=scope)
        since, until = mail._iso(mail.NOW - timedelta(days=1)), mail._iso(mail.NOW)
        expected = ["u-tr2"] if scope == "adult" else []      # a barn-wide restriction covers both trainers
        assert [i["owner_update_id"] for i in await oue.digest_updates(db, "kid", {}, since, until)] == expected
        assert await oue.digest_updates(db, "mom", {}, since, until) == []
        adult = await oue.digest_updates(db, "adult", {}, since, until)
        assert [i["owner_update_id"] for i in adult] == ["u-tr", "u-tr2"]
    mail._run(check, c47=c47)
