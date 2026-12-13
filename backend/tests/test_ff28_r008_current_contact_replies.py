"""FF-28-R008 PR 3 (#1701 item 14), switched behind COMMS_FEATURES=current_contact_replies: a reply from someone who isn't
barn staff goes out only while the addressee and everyone named still has a current tie to the sender (the lead's ruling,
#1701 comment 7666995650). Today's two conditions stay: the addressee wrote to the sender in this barn, and everyone named
is on what the addressee wrote.

A tie, read at the send: barn staff of this barn (management included); a horse both stand on now (an owner or co-owner,
or a provider with a current grant for it, and never a removed custodian); or a guardian link as the minor rules resolve
it, with a minor's guardian counting alongside that minor. A refusal answers exactly as today's does, saying nothing about
why. A relation read that fails is a server error: nothing is sent.

Every refused case is reached through a change of state (a grant ended, a co-owner removed, a horse moved, a staff member
no longer staff), never by editing the old message. Real MongoDB and the real route, as test_participant_send_standing.
"""
import pytest

from test_broadcast_audiences import BARN, membership, user
from test_message_corrections import on_mongo  # noqa: F401
from test_participant_send_standing import mine, send, written

ON = "message_corrections,minor_sender_policy,current_contact_replies"
OFF = "message_corrections,minor_sender_policy"
NO_ELIGIBLE = "NO_ELIGIBLE_RECIPIENT"


@pytest.fixture
def switched(monkeypatch):
    def turn(value):
        monkeypatch.setenv("COMMS_FEATURES", value)
    return turn


async def grant(db, horse, provider="vet-1", status="active", gid=None):
    await db.horse_provider_assignments.insert_one({"id": gid or f"hpa-{provider}-{horse}", "status": status,
                                                    "provider_user_id": provider, "horse_id": horse, "barn_id": BARN,
                                                    "category": "vet"})


async def end_grant(db, horse, provider="vet-1"):
    await db.horse_provider_assignments.update_one({"provider_user_id": provider, "horse_id": horse},
                                                   {"$set": {"status": "ended"}})


async def co_own(db, horse, uid):
    await db.horses.update_one({"id": horse}, {"$addToSet": {"secondary_owner_ids": uid}})


async def remove_custodian(db, horse, uid):
    """The owner takes this person off the horse: no longer an owner of it, and fenced from it (FD-27)."""
    await db.horses.update_one({"id": horse}, {"$pull": {"secondary_owner_ids": uid},
                                               "$addToSet": {"removed_custodian_user_ids": uid}})


def refused(response):
    return response.status_code == 422 and response.json()["detail"]["code"] == NO_ELIGIBLE


# --- what must still go out, switched on ------------------------------------------------------------------------------

def test_an_owner_answers_a_provider_with_a_current_grant_on_their_horse_and_back(on_mongo, switched):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await grant(db, "h-1")
        await written(db, "vet-1", "owner-1")
        await written(db, "owner-1", "vet-1")
        assert (await send(as_("owner-1"), "vet-1")).status_code == 200
        assert (await send(as_("vet-1"), "owner-1", request_id="send-000002")).status_code == 200
    on_mongo(scenario)


def test_an_owner_answers_a_co_owner(on_mongo, switched):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await co_own(db, "h-1", "owner-2")
        await written(db, "owner-2", "owner-1")
        assert (await send(as_("owner-1"), "owner-2")).status_code == 200
    on_mongo(scenario)


def test_a_guardian_answers_the_trainer(on_mongo, switched):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await written(db, "trainer-1", "aunt-1")
        assert (await send(as_("aunt-1"), "trainer-1")).status_code == 200
    on_mongo(scenario)


def test_a_minor_answers_the_trainer_with_their_guardian_copied(on_mongo, switched):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await written(db, "trainer-1", "teen-1", participant_user_ids=["teen-1", "aunt-1"], guardian_user_ids=["aunt-1"])
        response = await send(as_("teen-1"), "trainer-1", participant_user_ids=["trainer-1", "aunt-1"],
                              guardian_user_ids=["aunt-1"])
        assert response.status_code == 200, response.text
    on_mongo(scenario)


@pytest.mark.parametrize("sender", ["owner-2", "aunt-1", "vet-1"])
def test_anyone_answers_management(on_mongo, switched, sender):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        if sender == "vet-1":
            await grant(db, "h-1")
        await written(db, "mgr", sender)
        assert (await send(as_(sender), "mgr")).status_code == 200
    on_mongo(scenario)


def test_any_current_barn_staff_member_counts_for_a_reply(on_mongo, switched):  # noqa: F811
    """Not only management: a groom who has no part in this owner's horse is still the barn's own staff (the lead, Q3)."""
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await written(db, "groom-1", "owner-2")
        assert (await send(as_("owner-2"), "groom-1")).status_code == 200
    on_mongo(scenario)


def test_a_provider_answers_an_owner_whose_horse_they_hold_a_grant_for_with_the_trainer_named(on_mongo, switched):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await grant(db, "h-1")
        await written(db, "owner-1", "vet-1", participant_user_ids=["vet-1", "trainer-1"])
        response = await send(as_("vet-1"), "owner-1", participant_user_ids=["owner-1", "trainer-1"])
        assert response.status_code == 200, response.text
    on_mongo(scenario)


def test_a_guardian_answers_the_minor_they_guard(on_mongo, switched):  # noqa: F811
    """Without C47 (a parent never starts a message to a minor under it), so only the tie is in question."""
    switched("message_corrections,current_contact_replies")

    async def scenario(db, as_, seed, audits):
        await written(db, "teen-1", "aunt-1")
        response = await send(as_("aunt-1"), "teen-1", participant_user_ids=["teen-1", "aunt-1"],
                              guardian_user_ids=["aunt-1"])
        assert response.status_code == 200, response.text
    on_mongo(scenario)


def test_a_minors_guardian_counts_alongside_that_minor(on_mongo, switched):  # noqa: F811
    """The owner shares a horse with the teen; the aunt, whom they share nothing with, comes along as the teen's guardian."""
    switched("message_corrections,current_contact_replies")

    async def scenario(db, as_, seed, audits):
        await co_own(db, "h-1", "teen-1")
        await written(db, "teen-1", "owner-1", participant_user_ids=["owner-1", "aunt-1"], guardian_user_ids=["aunt-1"])
        response = await send(as_("owner-1"), "teen-1", participant_user_ids=["teen-1", "aunt-1"],
                              guardian_user_ids=["aunt-1"])
        assert response.status_code == 200, response.text
    on_mongo(scenario)


# --- what it newly refuses, switched on, each storing nothing -------------------------------------------------------

def test_an_owner_cannot_answer_a_provider_whose_grant_is_for_another_horse_here(on_mongo, switched):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await grant(db, "h-1")
        await grant(db, "h-2")
        await written(db, "vet-1", "owner-1")
        await end_grant(db, "h-1")
        assert refused(await send(as_("owner-1"), "vet-1"))
        assert await mine(db, "owner-1") == 0
    on_mongo(scenario)


def test_a_provider_cannot_answer_an_owner_none_of_whose_horses_they_hold_a_grant_for(on_mongo, switched):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await grant(db, "h-1")
        await grant(db, "h-2")
        await written(db, "owner-1", "vet-1")
        await end_grant(db, "h-1")
        assert refused(await send(as_("vet-1"), "owner-1"))
        assert await mine(db, "vet-1") == 0
    on_mongo(scenario)


def test_an_owner_cannot_answer_an_owner_they_share_no_horse_with(on_mongo, switched):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await written(db, "owner-2", "owner-1")
        assert refused(await send(as_("owner-1"), "owner-2"))
        assert await mine(db, "owner-1") == 0
    on_mongo(scenario)


@pytest.mark.parametrize("removed", ["owner-2", "owner-1"])
def test_a_co_owner_taken_off_the_horse_they_shared_is_no_longer_answered_either_way(on_mongo, switched, removed):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await co_own(db, "h-1", "owner-2")
        await written(db, "owner-2", "owner-1")
        await written(db, "owner-1", "owner-2")
        assert (await send(as_("owner-1"), "owner-2")).status_code == 200
        if removed == "owner-1":   # the horse's first owner hands it to the co-owner, and is taken off it
            await db.horses.update_one({"id": "h-1"}, {"$set": {"owner_id": "owner-2"}})
        await remove_custodian(db, "h-1", removed)
        before = await db.messages.count_documents({})
        assert refused(await send(as_("owner-1"), "owner-2", request_id="send-000002"))
        assert refused(await send(as_("owner-2"), "owner-1", request_id="send-000003"))
        assert await db.messages.count_documents({}) == before
    on_mongo(scenario)


def test_a_provider_fenced_from_the_horse_stands_on_nothing_for_it(on_mongo, switched):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await grant(db, "h-1")
        await grant(db, "h-2")    # still a provider here, so only the tie is in question
        await written(db, "vet-1", "owner-1")
        await db.horses.update_one({"id": "h-1"}, {"$addToSet": {"removed_custodian_user_ids": "vet-1"}})
        assert refused(await send(as_("owner-1"), "vet-1"))
        assert await mine(db, "owner-1") == 0
    on_mongo(scenario)


def test_a_horse_moved_to_another_barn_ties_nobody_here(on_mongo, switched):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await grant(db, "h-1")
        await grant(db, "h-2")
        await written(db, "vet-1", "owner-1")
        await db.horses.update_one({"id": "h-1"}, {"$set": {"barn_id": "barn-b"}})
        assert refused(await send(as_("owner-1"), "vet-1"))
        assert await mine(db, "owner-1") == 0
    on_mongo(scenario)


def test_a_reply_naming_someone_who_now_has_no_tie_is_refused_whole_and_goes_out_without_them(on_mongo, switched):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await grant(db, "h-1")
        await written(db, "vet-1", "owner-1", participant_user_ids=["owner-1", "owner-2"])
        response = await send(as_("owner-1"), "vet-1", participant_user_ids=["vet-1", "owner-2"])
        assert refused(response)
        assert await mine(db, "owner-1") == 0
        assert (await send(as_("owner-1"), "vet-1", request_id="send-000002")).status_code == 200
        assert await mine(db, "owner-1") == 1
    on_mongo(scenario)


def test_a_former_staff_member_still_a_member_here_and_sharing_no_horse_is_not_answered(on_mongo, switched):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await written(db, "groom-1", "owner-2")
        await db.users.update_one({"id": "groom-1"}, {"$set": {"role": "horse_owner"}})
        await db.account_memberships.update_one({"user_id": "groom-1"}, {"$set": {"role": "horse_owner"}})
        assert refused(await send(as_("owner-2"), "groom-1"))
        assert await mine(db, "owner-2") == 0
    on_mongo(scenario)


def test_the_refusal_says_nothing_about_why(on_mongo, switched):  # noqa: F811
    """The same body as every other refusal on this route: their grants and horses are not the sender's to learn."""
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await written(db, "owner-2", "owner-1")
        untied = await send(as_("owner-1"), "owner-2")
        made_up = await send(as_("owner-1"), "nobody-here", request_id="send-000002")
        assert untied.status_code == made_up.status_code == 422
        assert untied.json() == made_up.json()
    on_mongo(scenario)


# --- a read that fails is a server error, never a refusal ------------------------------------------------------------

@pytest.mark.parametrize("read", ["core.owner_conversations.own_horses", "core.message_recipients.members",
                                  "core.minor_communication.resolve_minor_recipients"])
def test_a_relation_read_that_fails_sends_nothing_and_is_not_a_refusal(on_mongo, switched, monkeypatch, read):  # noqa: F811
    """Only the tie's own read fails (the route reads some of these earlier for other checks, which go on as normal)."""
    switched(ON)
    import importlib
    import sys
    module, name = read.rsplit(".", 1)
    real = getattr(importlib.import_module(module), name)
    failed = []

    async def broken(*args, **kwargs):
        if sys._getframe(1).f_globals.get("__name__") == "core.current_contact_replies":
            failed.append(name)
            raise RuntimeError("the read failed")
        return await real(*args, **kwargs)

    async def scenario(db, as_, seed, audits):
        await written(db, "owner-2", "owner-1")
        monkeypatch.setattr(read, broken)
        with pytest.raises(RuntimeError, match="the read failed"):
            await send(as_("owner-1"), "owner-2")
        assert failed == [name]
        assert await mine(db, "owner-1") == 0
    on_mongo(scenario)


# --- switched off: as today -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", ["grant_elsewhere", "no_shared_horse", "former_staff", "moved_horse"])
def test_switched_off_each_newly_refused_reply_still_goes_out_as_today(on_mongo, switched, case):  # noqa: F811
    switched(OFF)

    async def scenario(db, as_, seed, audits):
        if case in ("grant_elsewhere", "moved_horse"):
            await grant(db, "h-1")
            await grant(db, "h-2")
            await written(db, "vet-1", "owner-1")
            if case == "grant_elsewhere":
                await end_grant(db, "h-1")
            else:
                await db.horses.update_one({"id": "h-1"}, {"$set": {"barn_id": "barn-b"}})
            sender, to = "owner-1", "vet-1"
        elif case == "no_shared_horse":
            await written(db, "owner-2", "owner-1")
            sender, to = "owner-1", "owner-2"
        else:
            await written(db, "groom-1", "owner-2")
            await db.users.update_one({"id": "groom-1"}, {"$set": {"role": "horse_owner"}})
            await db.account_memberships.update_one({"user_id": "groom-1"}, {"$set": {"role": "horse_owner"}})
            sender, to = "owner-2", "groom-1"
        response = await send(as_(sender), to)
        assert response.status_code == 200, response.text
    on_mongo(scenario)


def test_switched_off_no_tie_is_read(on_mongo, switched, monkeypatch):  # noqa: F811
    """Off, the reply makes the reads it makes today and nothing more."""
    switched(OFF)
    from core import current_contact_replies

    async def never(*args, **kwargs):
        raise AssertionError("a tie was read with the switch off")
    monkeypatch.setattr(current_contact_replies, "untied", never)

    async def scenario(db, as_, seed, audits):
        await written(db, "owner-2", "owner-1")
        assert (await send(as_("owner-1"), "owner-2")).status_code == 200
    on_mongo(scenario)
