"""FF-29-R009 part (b2), QR-029 (2 Oct), lead ruling 31 Oct: published training
owner updates reach their readers by email as each chose (each update, the
daily digest, or none), under Training's conditions (FF-13-R007):

- only an update whose record says owners are told by email
  (delivery.notice "per_reader_choice", fixed when it was published);
- only the current revision, read again when the email goes;
- only readers it was published to who are still current owners;
- titles only, a correction titled "Updated: <horse>";
- the owner's "changed since shared" flag never blocks an email.

Real Mongo, behind COMMS_FEATURES=owner_update_email with dispatch_ledger.
"""
from datetime import datetime, timezone

import pytest

import notifications as N
import owner_digest as D
from core import owner_update_email as oue
from test_owner_update_email import ON, _choose, _scenario
from test_training_program_updates import EMAIL_ON, _dates_now, act, done, ok, preview, publish  # noqa: F401


@pytest.fixture(autouse=True)
def _programs_on(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "programs")


def _training_doc(uid="tou_1", horse="h1", audience=("own1", "lease1"), revision=1, notice=oue.TRAINING_NOTICE, **extra):
    return {"id": uid, "barn_id": "barn-a", "work_id": "w1", "horse_id": horse, "date": "2026-10-31", "text": "PRIVATE ride notes",
            "revision": revision, "superseded_by": None, "audience_user_ids": list(audience),
            "published_at": datetime.now(timezone.utc).isoformat(),
            "delivery": {"state": "published", "visible_in_app": True, "notice": notice}, **extra}


async def _emit(db, doc):
    await db[oue.TRAINING_UPDATES].insert_one(dict(doc))
    return await oue.emit_training_update(db, doc, "trainer1")


async def _digest(db, uid):
    payload = await D.build_digest_for_owner(db, uid)
    return [(i["source"], i["owner_update_id"]) for i in (payload or {}).get("owner_updates") or []]


# --------------------------------------------------------------- through the real app (Training's route)

def test_publishing_through_trainings_route_queues_the_update_and_a_correction_is_titled_updated(client, done, isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", EMAIL_ON)
    first = ok(publish(client, done, ok(preview(client, done))["preview_version"]))
    event = isolated_app_database.task_events.find_one({"id": oue.training_event_id(first["id"])}, {"_id": 0})
    assert event["recipient_user_ids"] == ["owner_pu"] and event["payload_snapshot"]["title"] == "New update about Apple"
    assert "ride" not in str(event["payload_snapshot"])                       # titles only, never the text
    fixed = ok(act(client, done, "correction", "pu-fix", field="segments", value=[{"category": "lunge", "measured_minutes": 20}],
                   reason="It was a lunge"))
    redone = ok(act(client, fixed, "brief-update", "pu-brief-2", decision="accept"))
    second = ok(publish(client, redone, ok(preview(client, redone))["preview_version"], rid="pu-pub-2"))
    event2 = isolated_app_database.task_events.find_one({"id": oue.training_event_id(second["id"])}, {"_id": 0})
    assert second["revision"] == 2 and event2["payload_snapshot"]["title"] == "Updated: Apple"
    # An exact replay of the publish adds no second event.
    replay = ok(publish(client, redone, second["preview_version"], rid="pu-pub-2"))
    assert replay["id"] == second["id"]
    assert isolated_app_database.task_events.count_documents({"payload_snapshot.training_update_id": second["id"]}) == 1


def test_an_update_published_while_its_record_said_no_notice_is_never_queued(client, done, isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "")
    published = ok(publish(client, done, ok(preview(client, done))["preview_version"]))
    assert published["delivery"]["notice"] == "not_sent"
    assert isolated_app_database.task_events.count_documents({"id": oue.training_event_id(published["id"])}) == 0


# --------------------------------------------------------------- sending and the digest

def test_each_update_reaches_current_owners_it_was_published_to(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        await _choose(as_, "lease1", "each")
        eid = await _emit(db, _training_doc())
        event = await db.task_events.find_one({"id": eid}, {"_id": 0})
        assert event["recipient_user_ids"] == ["own1"]                    # lease1 is not an owner of Halo
        assert event["payload_snapshot"] == {"title": "New update about Halo", "training_update_id": "tou_1", "priority": "routine"}
        await N.drain_once(db)
        assert sent == [("own1", None)]
    _scenario(check)


def test_a_revision_superseded_before_its_email_goes_reaches_no_one(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        await _emit(db, _training_doc())
        await db[oue.TRAINING_UPDATES].update_one({"id": "tou_1"}, {"$set": {"superseded_by": "tou_2"}})
        await N.drain_once(db)
        assert sent == []
        assert await _digest(db, "own1") == []
    _scenario(check)


def test_an_owner_no_longer_on_the_horse_gets_no_email_or_digest_line(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        await _emit(db, _training_doc())
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "own2"}})
        await N.drain_once(db)
        assert sent == [] and await _digest(db, "own1") == []
    _scenario(check)


def test_daily_readers_get_training_updates_in_the_digest_and_a_correction_reads_updated(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _emit(db, _training_doc(uid="tou_r2", revision=2))
        await N.drain_once(db)
        assert sent == []                                                  # own1 is on the default, daily
        assert await _digest(db, "own1") == [("training", "tou_r2")]
        payload = await D.build_digest_for_owner(db, "own1")
        text = D.render_digest_text(payload)
        assert "Updated: Halo" in text and "PRIVATE" not in text
    _scenario(check)


def test_a_record_that_said_no_notice_is_never_emailed_late(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        assert await _emit(db, _training_doc(notice="not_sent")) is None
        assert await db.task_events.count_documents({}) == 0
        assert await _digest(db, "own1") == []
    _scenario(check)


def test_the_changed_since_shared_flag_never_blocks(monkeypatch):
    """Training's owner view flags a current revision whose session was corrected but not re-published;
    the email names the horse only, so it still goes."""
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await db.training_program_work.insert_one({"id": "w1", "barn_id": "barn-a",
                                                   "completion": {"brief_update": {"stale": True}}})
        await _choose(as_, "own1", "each")
        await _emit(db, _training_doc())
        await N.drain_once(db)
        assert sent == [("own1", None)]
    _scenario(check)


def test_care_and_training_updates_share_one_digest_in_publishing_order(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        from test_owner_update_email import _publish
        care = await _publish(as_)
        await _emit(db, _training_doc())
        assert await _digest(db, "own1") == [("care", care), ("training", "tou_1")]
    _scenario(check)


def test_without_communications_training_sender_nothing_is_sent(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    monkeypatch.setattr(oue, "TRAINING_UPDATES_AVAILABLE", False)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        assert await _emit(db, _training_doc()) is None
        assert await _digest(db, "own1") == []
    _scenario(check)


def test_the_daily_pass_reaches_an_owner_whose_account_role_is_not_owner(monkeypatch):
    """A minor whose login came from a student profile is a rider; they own the horse."""
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await db.users.insert_one({"id": "rider1", "barn_id": "barn-a", "email": "rider1@example.com", "full_name": "Rider",
                                   "role": "rider", "minor_status": "adult"})
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["rider1"]}})
        await _emit(db, _training_doc(audience=("own1", "rider1")))
        mails = []

        async def send(**kw):
            mails.append(kw)
            return {"id": "m"}
        await D.run_daily_digest_pass(db, {"send": send})
        mine = [m for m in mails if m["to"] == "rider1@example.com"]
        assert len(mine) == 1 and "New update about Halo" in mine[0]["text"]
    _scenario(check)


def test_someone_named_on_the_horse_who_cannot_be_in_its_barn_gets_nothing(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await db.users.insert_one({"id": "away1", "barn_id": "barn-z", "email": "away1@example.com", "full_name": "Away",
                                   "role": "horse_owner", "minor_status": "adult"})
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["away1"]}})
        doc = _training_doc(audience=("own1", "away1"))
        await db[oue.TRAINING_UPDATES].insert_one(dict(doc))
        assert await oue.training_update_audience(db, doc) == ["own1"]
        await db.account_memberships.insert_one({"user_id": "away1", "barn_id": "barn-a", "account_type": "facility",
                                                 "role": "horse_owner", "membership_status": "active", "source": "invite"})
        assert await oue.training_update_audience(db, doc) == ["away1", "own1"]
    _scenario(check)


def test_with_training_programs_off_nothing_goes(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    monkeypatch.delenv("TRAINING_FEATURES")

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        assert await _emit(db, _training_doc()) is None
        assert await _digest(db, "own1") == []
    _scenario(check)


def test_switched_off_nothing_is_queued(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger")

    async def check(db, as_, sent):
        assert await _emit(db, _training_doc()) is None
        assert await db.task_events.count_documents({}) == 0
    _scenario(check)
