"""FF-28-R008 PR 3 (#1701 item 14), switched behind COMMS_FEATURES=current_contact_replies: a reply from someone who isn't
barn staff goes out only while the addressee and everyone named still has a current tie to the sender (the lead's ruling,
#1701 comment 7666995650). Today's two conditions stay: the addressee wrote to the sender in this barn, and everyone named
is on what the addressee wrote.

A tie, read at the send: barn staff of this barn (management included); a horse both stand on now (an owner or co-owner,
or a provider with a current grant for it, and never a removed custodian); or a guardian link as the minor rules resolve
it, with a minor's guardian counting alongside that minor. A refusal answers exactly as today's does, saying nothing about
why. A relation read that fails is a server error: nothing is sent.

Every refused case that had a tie loses it through a change of state (a grant ended, a co-owner removed, a horse moved, a
staff member no longer staff), never by editing the old message; the rest never had one. Real MongoDB and the real route,
as test_participant_send_standing.
"""
import pytest

from test_broadcast_audiences import BARN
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

@pytest.mark.parametrize("read,to", [("core.owner_conversations.own_horses", "owner-2"),
                                     ("core.message_recipients.members", "owner-2"),
                                     ("core.minor_communication.resolve_minor_recipients", "owner-2"),
                                     ("core.provider_access.provider_grants", "vet-1")])
def test_a_relation_read_that_fails_stores_nothing_and_says_so_never_as_a_refusal(on_mongo, switched, monkeypatch, read, to):  # noqa: F811
    """A tie read that fails answers as the route's own "couldn't be stored just now" (503), never as the refusal, and
    its send command is declined as not stored, so the draft can be sent again. Only the tie's own read fails (the route
    reads some of these earlier for other checks, which go on as normal)."""
    switched(ON)
    import importlib
    import sys
    from pymongo.errors import AutoReconnect
    module, name = read.rsplit(".", 1)
    real = getattr(importlib.import_module(module), name)
    failed = []

    async def broken(*args, **kwargs):
        if sys._getframe(1).f_globals.get("__name__") == "core.current_contact_replies":
            failed.append(name)
            raise AutoReconnect("the read failed")
        return await real(*args, **kwargs)

    async def scenario(db, as_, seed, audits):
        await grant(db, "h-2")           # the provider is a member here, holding no grant on owner-1's horse
        await written(db, to, "owner-1")
        monkeypatch.setattr(read, broken)
        response = await send(as_("owner-1"), to, request_id="send-000009")
        assert response.status_code == 503 and response.json()["detail"]["code"] == "message_not_sent", response.text
        assert failed == [name]
        assert await mine(db, "owner-1") == 0
        command = await db.message_send_commands.find_one({}, {"_id": 0})
        assert command["state"] == "rejected" and command.get("reason") == "not_stored", command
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


# --- review 1 -------------------------------------------------------------------------------------------------------

def test_a_minors_guardian_counts_alongside_a_minor_tied_as_barn_staff(on_mongo, switched):  # noqa: F811
    """A teen who works here (a working student) is barn staff; their guardian, copied as the minor rules add them,
    comes along with them as with any tied minor."""
    switched("message_corrections,current_contact_replies")

    async def scenario(db, as_, seed, audits):
        await db.users.update_one({"id": "teen-1"}, {"$set": {"role": "working_student"}})
        await db.account_memberships.update_one({"user_id": "teen-1"}, {"$set": {"role": "working_student"}})
        await written(db, "teen-1", "owner-1", participant_user_ids=["owner-1", "aunt-1"], guardian_user_ids=["aunt-1"])
        response = await send(as_("owner-1"), "teen-1", participant_user_ids=["teen-1", "aunt-1"],
                              guardian_user_ids=["aunt-1"])
        assert response.status_code == 200, response.text
    on_mongo(scenario)


async def provider_answers_owner(db, as_, change):
    """vet-1, holding grants on h-1 (owner-1's) and h-2, wrote by owner-1; then ``change`` leaves the h-1 grant standing
    on nothing here, and vet-1 answers owner-1."""
    await grant(db, "h-1")
    await grant(db, "h-2")
    await written(db, "owner-1", "vet-1")
    await change(db)
    return await send(as_("vet-1"), "owner-1")


@pytest.mark.parametrize("case", ["fenced", "moved", "archived", "merged", "old_barn_grant"])
def test_a_provider_answering_stands_on_no_horse_it_was_taken_off_moved_or_ended(on_mongo, switched, case):  # noqa: F811
    switched(ON)
    changes = {
        "fenced": lambda db: db.horses.update_one({"id": "h-1"}, {"$addToSet": {"removed_custodian_user_ids": "vet-1"}}),
        "moved": lambda db: db.horses.update_one({"id": "h-1"}, {"$set": {"barn_id": "barn-b"}}),
        "archived": lambda db: db.horses.update_one({"id": "h-1"}, {"$set": {"archived_at": "2026-12-01T00:00:00+00:00"}}),
        "merged": lambda db: db.horses.update_one({"id": "h-1"}, {"$set": {"lifecycle_state": "merged"}}),
        # A grant made while the horse stood in another barn names that barn: it ties nobody here.
        "old_barn_grant": lambda db: db.horse_provider_assignments.update_one({"horse_id": "h-1"}, {"$set": {"barn_id": "barn-b"}}),
    }

    async def scenario(db, as_, seed, audits):
        assert refused(await provider_answers_owner(db, as_, changes[case]))
        assert await mine(db, "vet-1") == 0
    on_mongo(scenario)


def test_an_owner_answering_a_provider_whose_grant_on_their_horse_names_another_barn_is_refused(on_mongo, switched):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await grant(db, "h-1")
        await grant(db, "h-2")
        await written(db, "vet-1", "owner-1")
        await db.horse_provider_assignments.update_one({"horse_id": "h-1"}, {"$set": {"barn_id": "barn-b"}})
        assert refused(await send(as_("owner-1"), "vet-1"))
        assert await mine(db, "owner-1") == 0
    on_mongo(scenario)


# --- review 2 -------------------------------------------------------------------------------------------------------

def tie_reads(monkeypatch, read, fail=None):
    """Record (and with ``fail``, fail) the calls of ``read`` made from the tie step itself, never the route's own."""
    import importlib
    import sys
    module, name = read.rsplit(".", 1)
    real = getattr(importlib.import_module(module), name)
    calls = []

    async def spy(*args, **kwargs):
        if sys._getframe(1).f_globals.get("__name__") == "core.current_contact_replies":
            calls.append(name)
            if fail is not None:
                raise fail
        return await real(*args, **kwargs)
    monkeypatch.setattr(read, spy)
    return calls


def test_provider_access_unavailable_during_a_tie_read_stores_nothing_and_says_so(on_mongo, switched, monkeypatch):  # noqa: F811
    """Provider access's own 503 (its barns read failed) answers as "couldn't be stored", never as the refusal."""
    from fastapi import HTTPException
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await grant(db, "h-2")
        await written(db, "vet-1", "owner-1")
        calls = tie_reads(monkeypatch, "core.provider_access.provider_grants",
                          HTTPException(503, "Provider access is temporarily unavailable"))
        response = await send(as_("owner-1"), "vet-1", request_id="send-000010")
        assert response.status_code == 503 and response.json()["detail"]["code"] == "message_not_sent", response.text
        assert calls == ["provider_grants"]
        assert await mine(db, "owner-1") == 0
        command = await db.message_send_commands.find_one({}, {"_id": 0})
        assert command["state"] == "rejected" and command.get("reason") == "not_stored", command
    on_mongo(scenario)


def test_any_other_failure_of_a_tie_read_stores_nothing_and_says_so(on_mongo, switched, monkeypatch):  # noqa: F811
    """As compose_message does before its commit: whatever a tie read raises, nothing was stored, and it says so."""
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await written(db, "owner-2", "owner-1")
        calls = tie_reads(monkeypatch, "core.owner_conversations.own_horses", TypeError("a horse id that won't sort"))
        response = await send(as_("owner-1"), "owner-2", request_id="send-000011")
        assert response.status_code == 503 and response.json()["detail"]["code"] == "message_not_sent", response.text
        assert calls == ["own_horses"]
        assert await mine(db, "owner-1") == 0
        command = await db.message_send_commands.find_one({}, {"_id": 0})
        assert command["state"] == "rejected" and command.get("reason") == "not_stored", command
    on_mongo(scenario)


def test_a_reply_to_staff_alone_reads_no_minor_or_horse(on_mongo, switched, monkeypatch):  # noqa: F811
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await written(db, "mgr", "owner-2", participant_user_ids=["owner-2", "groom-1"])
        minors = tie_reads(monkeypatch, "core.minor_communication.resolve_minor_recipients")
        horses = tie_reads(monkeypatch, "core.owner_conversations.own_horses")
        assert (await send(as_("owner-2"), "mgr", participant_user_ids=["mgr", "groom-1"])).status_code == 200
        assert minors == [] and horses == []
    on_mongo(scenario)


@pytest.mark.parametrize("guardians", [["teen-1"], ["kid-1"]])
def test_a_minor_with_no_tie_is_never_tied_by_being_named_as_a_guardian(on_mongo, switched, guardians):  # noqa: F811
    """Odd guardian data (a minor recorded as their own guardian, or as another named minor's) never ties that minor:
    only a minor who is tied brings their guardians along."""
    switched("message_corrections,current_contact_replies")

    async def scenario(db, as_, seed, audits):
        for i, guardian in enumerate(guardians):
            await db.guardian_links.insert_one({"id": f"gl-odd-{i}", "barn_id": BARN, "student_profile_id": "sp-teen",
                                                "guardian_user_id": guardian, "status": "active",
                                                "authority_scopes": ["COMMUNICATION"], "version": 1})
        if guardians == ["kid-1"]:
            await db.guardian_links.insert_one({"id": "gl-odd-k", "barn_id": BARN, "student_profile_id": "sp-kid",
                                                "guardian_user_id": "teen-1", "status": "active",
                                                "authority_scopes": ["COMMUNICATION"], "version": 1})
        from core.current_contact_replies import untied
        owner = next(u for u in seed["users"] if u["id"] == "owner-1")
        named = {"teen-1"} if guardians == ["teen-1"] else {"teen-1", "kid-1"}
        assert await untied(db, owner, named, BARN) == named
    on_mongo(scenario)


# --- review 3 -------------------------------------------------------------------------------------------------------

def test_a_tied_minor_never_brings_along_another_minor_recorded_as_their_guardian(on_mongo, switched):  # noqa: F811
    switched("message_corrections,current_contact_replies")

    async def scenario(db, as_, seed, audits):
        await co_own(db, "h-1", "kid-1")                 # kid-1 is tied to owner-1 by the horse
        await db.guardian_links.insert_one({"id": "gl-odd-teen", "barn_id": BARN, "student_profile_id": "sp-kid",
                                            "guardian_user_id": "teen-1", "status": "active",
                                            "authority_scopes": ["COMMUNICATION"], "version": 1})
        from core.current_contact_replies import untied
        owner = next(u for u in seed["users"] if u["id"] == "owner-1")
        assert await untied(db, owner, {"teen-1", "kid-1"}, BARN) == {"teen-1"}
        assert await untied(db, owner, {"kid-1", "mom-1"}, BARN) == set()     # kid-1's real guardian still comes along
    on_mongo(scenario)


def test_a_refusal_raised_inside_a_tie_read_stays_a_refusal(on_mongo, switched, monkeypatch):  # noqa: F811
    from fastapi import HTTPException
    switched(ON)

    async def scenario(db, as_, seed, audits):
        await written(db, "owner-2", "owner-1")
        tie_reads(monkeypatch, "core.owner_conversations.own_horses", HTTPException(403, "Not yours"))
        response = await send(as_("owner-1"), "owner-2", request_id="send-000012")
        assert response.status_code == 403, response.text
        assert await mine(db, "owner-1") == 0
    on_mongo(scenario)


@pytest.mark.parametrize("failure,level,said", [
    ("database", "WARNING", r"AutoReconnect code=None labels=\[\]$"),
    ("labelled", "WARNING", r"OperationFailure code=91 labels=\['RetryableWriteError'\]$"),
    ("provider_access", "WARNING", r"HTTPException code=503 labels=\[\]$"),
    ("bson", "WARNING", r"InvalidDocument raised at \S+\.py:\d+"),
    ("fault", "ERROR", r"TypeError raised at \S+\.py:\d+"),
], ids=["database", "labelled", "provider_access", "bson", "fault"])
def test_a_failed_tie_read_is_logged_by_class_never_by_its_text(on_mongo, switched, monkeypatch, caplog, failure, level, said):  # noqa: F811
    """A database-side failure (the database, or provider access's own 503 on a failed read) is a warning with its
    class, code and labels; anything else is a fault, an error with where it was raised. Never the text, nor a trace."""
    import logging
    import re
    from fastapi import HTTPException
    from bson.errors import InvalidDocument
    from pymongo.errors import AutoReconnect, OperationFailure
    switched(ON)
    raised = {"database": AutoReconnect("db-7.internal:27017 holds owner-2's key"),
              "labelled": OperationFailure("db-7.internal:27017 holds owner-2's key", code=91,
                                           details={"errorLabels": ["RetryableWriteError"]}),
              "provider_access": HTTPException(503, "db-7.internal:27017 holds owner-2's key"),
              "bson": InvalidDocument("db-7.internal:27017 holds owner-2's key"),
              "fault": TypeError("owner-2's horse ids won't sort")}[failure]

    async def scenario(db, as_, seed, audits):
        await written(db, "owner-2", "owner-1")
        tie_reads(monkeypatch, "core.owner_conversations.own_horses", raised)
        with caplog.at_level(logging.WARNING, logger="core.current_contact_replies"):
            response = await send(as_("owner-1"), "owner-2", request_id="send-000013")
        assert response.status_code == 503
        [record] = [r for r in caplog.records if r.name == "core.current_contact_replies"]
        assert record.levelname == level and re.search(said, record.getMessage()), record.getMessage()
        assert "db-7.internal" not in caplog.text and "won't sort" not in caplog.text
        assert record.exc_info is None
    on_mongo(scenario)



# --- review 4 -------------------------------------------------------------------------------------------------------

def test_a_guardian_of_unknown_age_still_comes_along_with_the_tied_minor(on_mongo, switched):  # noqa: F811
    """Only a guardian recorded as a known minor is left out. One whose own age isn't on file is still a guardian the
    minor rules add, so they count alongside the minor, as the lead's rule says."""
    switched("message_corrections,current_contact_replies")

    async def scenario(db, as_, seed, audits):
        await co_own(db, "h-1", "kid-1")
        await db.student_profiles.insert_one({"id": "sp-mom", "barn_id": BARN, "user_id": "mom-1", "minor_status": "unknown"})
        from core.current_contact_replies import untied
        owner = next(u for u in seed["users"] if u["id"] == "owner-1")
        assert await untied(db, owner, {"kid-1", "mom-1"}, BARN) == set()
    on_mongo(scenario)



# --- review 5 -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("fold", ["account_unknown", "unreadable_birthdate"])
def test_a_guardian_recorded_as_a_minor_never_comes_along_even_when_the_rules_read_them_as_unknown(on_mongo, switched, fold):  # noqa: F811
    """The minor rules fold some recorded minors into "unknown age" (an account that says unknown beside a 13-17 profile,
    or a 13-17 profile whose birthdate can't be read). Each record is read on its own (leasee_grants._known_minor), so
    a recorded minor is still no guardian who comes along."""
    switched("message_corrections,current_contact_replies")

    async def scenario(db, as_, seed, audits):
        await co_own(db, "h-1", "kid-1")
        await db.guardian_links.insert_one({"id": "gl-odd-teen", "barn_id": BARN, "student_profile_id": "sp-kid",
                                            "guardian_user_id": "teen-1", "status": "active",
                                            "authority_scopes": ["COMMUNICATION"], "version": 1})
        if fold == "account_unknown":
            await db.users.update_one({"id": "teen-1"}, {"$set": {"minor_status": "unknown"}})
            await db.student_profiles.update_one({"id": "sp-teen"}, {"$unset": {"birthdate": ""}})
        else:
            await db.student_profiles.update_one({"id": "sp-teen"}, {"$set": {"birthdate": "not a date"}})
        from core import minor_communication
        [teen] = await minor_communication.resolve_minor_recipients(db, barn_id=BARN, user_ids=["teen-1"])
        assert teen["minor_status"] == "unknown"          # the fold this test is about
        from core.current_contact_replies import untied
        owner = next(u for u in seed["users"] if u["id"] == "owner-1")
        assert await untied(db, owner, {"teen-1", "kid-1"}, BARN) == {"teen-1"}
    on_mongo(scenario)



def test_untied_names_exactly_who_has_no_tie(on_mongo, switched):  # noqa: F811
    """An untied minor brings nobody along: both they and their guardian are named as untied."""
    switched("message_corrections,current_contact_replies")

    async def scenario(db, as_, seed, audits):
        from core.current_contact_replies import untied
        owner = next(u for u in seed["users"] if u["id"] == "owner-1")
        assert await untied(db, owner, {"teen-1", "aunt-1"}, BARN) == {"teen-1", "aunt-1"}
    on_mongo(scenario)


# --- review 6 -------------------------------------------------------------------------------------------------------

def test_a_guardian_recorded_as_a_minor_never_comes_along_even_when_the_rules_read_another_record_as_adult(on_mongo, switched):  # noqa: F811
    """The minor rules read one age record per person (the account's linked profile first): here an adult profile, so
    they don't list teen-1 at all. Another live record says 13 to 17, so teen-1 is still a recorded minor, and no
    guardian who comes along."""
    switched("message_corrections,current_contact_replies")

    async def scenario(db, as_, seed, audits):
        await co_own(db, "h-1", "kid-1")
        await db.guardian_links.insert_one({"id": "gl-odd-teen", "barn_id": BARN, "student_profile_id": "sp-kid",
                                            "guardian_user_id": "teen-1", "status": "active",
                                            "authority_scopes": ["COMMUNICATION"], "version": 1})
        await db.student_profiles.insert_one({"id": "sp-teen-adult", "barn_id": BARN, "minor_status": "adult",
                                              "birthdate": "1990-01-01"})
        await db.users.update_one({"id": "teen-1"}, {"$set": {"student_profile_id": "sp-teen-adult"}})
        from core import minor_communication
        assert await minor_communication.resolve_minor_recipients(db, barn_id=BARN, user_ids=["teen-1"]) == []
        from core.current_contact_replies import untied
        owner = next(u for u in seed["users"] if u["id"] == "owner-1")
        assert await untied(db, owner, {"teen-1", "kid-1"}, BARN) == {"teen-1"}
    on_mongo(scenario)



def test_a_guardian_already_tied_is_not_read_again(on_mongo, switched, monkeypatch):  # noqa: F811
    """Only a guardian who still needs the minor's tie is checked for a minor record: one already tied (here a co-owner)
    costs no reads, and so no failure of them."""
    switched("message_corrections,current_contact_replies")
    from core import leasee_grants
    real, read = leasee_grants._known_minor, []

    async def counted(db, uid, barn_id):
        read.append(uid)
        return await real(db, uid, barn_id)
    monkeypatch.setattr(leasee_grants, "_known_minor", counted)

    async def scenario(db, as_, seed, audits):
        await co_own(db, "h-1", "kid-1")
        await co_own(db, "h-1", "mom-1")
        from core.current_contact_replies import untied
        owner = next(u for u in seed["users"] if u["id"] == "owner-1")
        assert await untied(db, owner, {"kid-1", "mom-1"}, BARN) == set()
        assert read == []
    on_mongo(scenario)



# --- review 7 -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("ended", ["inactive", "archived"])
def test_a_guardian_whose_only_minor_record_has_ended_still_comes_along(on_mongo, switched, ended):  # noqa: F811
    """An ended record says nothing about the person now (the Training ruling, as core.leasee_grants reads "a known minor
    is no guardian"). The minor rules still read it and list mom-1 as 13 to 17, but no live record says so, so mom-1 is a
    guardian the rules add and comes along with the tied minor. (Whether this step should read ended records as the
    message rules do is asked of the lead on #1701; this pins the reading it has now.)"""
    switched("message_corrections,current_contact_replies")

    async def scenario(db, as_, seed, audits):
        await co_own(db, "h-1", "kid-1")
        profile = {"id": "sp-mom", "barn_id": BARN, "user_id": "mom-1", "minor_status": "minor_13_to_17"}
        profile.update({"status": "inactive"} if ended == "inactive" else {"archived_at": "2026-11-01T10:00:00+00:00"})
        await db.student_profiles.insert_one(profile)
        from core import minor_communication
        [mom] = await minor_communication.resolve_minor_recipients(db, barn_id=BARN, user_ids=["mom-1"])
        assert mom["minor_status"] == "minor_13_to_17"     # the rules read the ended record: the shape this test is about
        from core.current_contact_replies import untied
        owner = next(u for u in seed["users"] if u["id"] == "owner-1")
        assert await untied(db, owner, {"kid-1", "mom-1"}, BARN) == set()
    on_mongo(scenario)


def test_a_failed_known_minor_read_stores_nothing_and_says_so(on_mongo, switched, monkeypatch):  # noqa: F811
    """The check for a guardian recorded as a minor is a tie read like the others: when it fails, the guardian is never
    taken for "comes along" or for "refused". The reply answers "couldn't be stored just now" (503) and its send command
    is declined as not stored."""
    switched("message_corrections,current_contact_replies")
    import sys
    from pymongo.errors import AutoReconnect
    from core import leasee_grants
    real, failed = leasee_grants._known_minor, []

    async def broken(db, uid, barn_id):
        if sys._getframe(1).f_globals.get("__name__") == "core.current_contact_replies":
            failed.append(uid)
            raise AutoReconnect("the read failed")
        return await real(db, uid, barn_id)

    async def scenario(db, as_, seed, audits):
        await co_own(db, "h-1", "teen-1")
        await written(db, "teen-1", "owner-1", participant_user_ids=["owner-1", "aunt-1"], guardian_user_ids=["aunt-1"])
        monkeypatch.setattr(leasee_grants, "_known_minor", broken)
        response = await send(as_("owner-1"), "teen-1", participant_user_ids=["teen-1", "aunt-1"],
                              guardian_user_ids=["aunt-1"], request_id="send-000014")
        assert response.status_code == 503 and response.json()["detail"]["code"] == "message_not_sent", response.text
        assert failed == ["aunt-1"]
        assert await mine(db, "owner-1") == 0
        command = await db.message_send_commands.find_one({}, {"_id": 0})
        assert command["state"] == "rejected" and command.get("reason") == "not_stored", command
    on_mongo(scenario)
