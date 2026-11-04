"""POST /messages with no horse: someone who isn't barn staff writes only inside a conversation (lead, 4 Nov 2026).

A fresh message to any id stopped being possible for them; a reply to someone who wrote to them keeps working. Starting one
takes a route that checks standing (core.owner_conversations). Real MongoDB and the real route.
"""
import pytest

from test_broadcast_audiences import BARN, membership, user
from test_message_corrections import on_mongo  # noqa: F401


async def written(db, sender, to, barn=BARN, **extra):
    await db.messages.insert_one({"id": f"m-{sender}-{to}", "barn_id": barn, "from_user_id": sender, "to_user_id": to,
                                  "subject": "Trim", "body": "Done", "created_at": "2026-11-01T10:00:00+00:00", **extra})


def send(api, to, **extra):
    return api.post("/api/messages", json={"subject": "s", "body": "b", "to_user_id": to, **extra})


async def mine(db, sender):
    return await db.messages.count_documents({"from_user_id": sender})


@pytest.mark.parametrize("sender", ["owner-1", "aunt-1", "vet-1"])
def test_a_fresh_message_to_any_id_is_refused_and_stores_nothing(on_mongo, sender):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        response = await send(as_(sender), "mgr")
        assert response.status_code == 422 and response.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
        assert await mine(db, sender) == 0
    on_mongo(scenario)


@pytest.mark.parametrize("sender", ["owner-1", "aunt-1", "vet-1"])
def test_a_reply_to_someone_who_wrote_to_them_goes_out(on_mongo, sender):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        await written(db, "mgr", sender)
        response = await send(as_(sender), "mgr")
        assert response.status_code == 200, response.text
        assert await mine(db, sender) == 1
    on_mongo(scenario)


def test_being_a_participant_on_what_they_wrote_counts_and_so_does_everyone_on_it(on_mongo):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        await written(db, "mgr", "trainer-1", participant_user_ids=["trainer-1", "owner-1"])
        api = as_("owner-1")
        assert (await send(api, "mgr", participant_user_ids=["mgr", "trainer-1"])).status_code == 200
    on_mongo(scenario)


def test_nobody_outside_that_message_comes_along(on_mongo):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        await written(db, "mgr", "owner-1")
        assert (await send(as_("owner-1"), "mgr", participant_user_ids=["mgr", "owner-2"])).status_code == 422
        assert await mine(db, "owner-1") == 0
    on_mongo(scenario)


@pytest.mark.parametrize("prior", [
    {"barn": "barn-b"},
    {"to": None},
    {"sender": "owner-1", "to": "mgr"},      # their own message doesn't open the door
    {"sender": "trainer-1", "to": "owner-1"},    # someone else wrote to them
])
def test_what_does_not_count_as_a_conversation(on_mongo, prior):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        await written(db, prior.get("sender", "mgr"), prior["to"] if "to" in prior else "owner-1", barn=prior.get("barn", BARN))
        assert (await send(as_("owner-1"), "mgr")).status_code == 422
    on_mongo(scenario)


@pytest.mark.parametrize("sender,to", [("trainer-1", "owner-1"), ("groom-1", "owner-2"), ("mgr", "owner-1")])
def test_barn_staff_write_as_they_did(on_mongo, sender, to):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        assert (await send(as_(sender), to)).status_code == 200
    on_mongo(scenario)


@pytest.mark.parametrize("record", [{"minor_status": "minor_13_to_17"}, {"minor_status": "under_13"}, {"birthdate": "2012-05-01"}])
def test_a_minor_recorded_only_on_their_account_never_writes_alone_even_in_reply(on_mongo, record):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        seed["users"].append(user("young", "horse_owner", **record))
        await db.users.insert_one(user("young", "horse_owner", **record))
        await db.account_memberships.insert_one(membership("young", "horse_owner"))
        await written(db, "mgr", "young")
        assert (await send(as_("young"), "mgr")).status_code == 422
        assert await mine(db, "young") == 0
    on_mongo(scenario)


def test_a_minor_with_a_guardian_replies_with_the_guardian_copied(on_mongo):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        await written(db, "trainer-1", "teen-1", participant_user_ids=["teen-1", "aunt-1"], guardian_user_ids=["aunt-1"])
        response = await send(as_("teen-1"), "trainer-1", participant_user_ids=["trainer-1", "aunt-1"], guardian_user_ids=["aunt-1"])
        assert response.status_code == 200, response.text
        row = await db.messages.find_one({"from_user_id": "teen-1"}, {"_id": 0})
        assert "aunt-1" in row["guardian_user_ids"]
    on_mongo(scenario)


def test_a_reply_to_a_minor_still_answers_to_the_c47_rules(on_mongo):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        await written(db, "teen-1", "owner-1")
        response = await send(as_("owner-1"), "teen-1")
        assert response.status_code == 403 and response.json()["detail"]["code"] == "MINOR_MESSAGING_NOT_PERMITTED"
        assert await mine(db, "owner-1") == 0
    on_mongo(scenario)


def test_the_refused_send_can_be_checked_by_its_receipt_and_retried_as_a_reply(on_mongo):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        api = as_("owner-1")
        assert (await send(api, "mgr", request_id="send-000001")).status_code == 422
        assert (await api.get("/api/messages/send-receipts/send-000001")).json()["state"] == "rejected"
        await written(db, "mgr", "owner-1")
        assert (await send(api, "mgr", request_id="send-000002")).status_code == 200
    on_mongo(scenario)
