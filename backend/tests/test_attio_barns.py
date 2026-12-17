"""Barn accounts go one way to Attio (core/attio_barns.py): who is sent, what is sent, and what is taken back.

Attio is a mock transport that keeps what it is sent; the database is real MongoDB.
"""
import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from core import attio_barns as ab
from core.mongo import mongo_client_kwargs

ON = {"ENABLE_ATTIO_BARN_SYNC": "true", "ATTIO_API_KEY": "test-attio-key", "ATTIO_CUSTOMERS_LIST": "customers"}
OFF = {**ON, "ENABLE_ATTIO_BARN_SYNC": "false"}
LONG_AGO = datetime(2000, 1, 1, tzinfo=timezone.utc)
BARN = {"id": "barn-1", "name": "Rivers Farm", "population": "customer", "subscription_id": "sub-1",
        "contact_email": "Dana@Example.com", "created_at": "2026-11-02T23:30:00+00:00", "address": "SECRET 1 Lane",
        "phone": "SECRET 555", "contact_phone": "SECRET 556", "notes": "SECRET note", "stripe_customer_id": "SECRET cus"}
SUB = {"id": "sub-1", "barn_id": "barn-1", "owner_user_id": "u-dana", "status": "active", "plan_tier_code": "barn_pro",
       "amount_cents": 14950, "currency": "usd", "billing_cycle": "monthly", "trial_end": None,
       "current_period_end": "2027-01-02T00:00:00+00:00", "entitlements_snapshot": {"horses": 40, "users": None},
       "stripe_subscription_id": "SECRET sub"}
DANA = {"id": "u-dana", "email": "dana@example.com", "full_name": "SECRET Dana Rivers", "role": "barn_owner",
        "barn_id": "barn-1"}


class FakeAttio:
    """Companies and one list. ``answer`` can replace any answer; ``lose`` stores the write, then answers 503."""

    def __init__(self):
        self.calls, self.companies, self.entries, self.lose, self.answer = [], {}, [], None, lambda m, p, b: None

    def handler(self, request):
        body, path, method = json.loads(request.content or b"{}"), request.url.path, request.method
        self.calls.append((method, path, body))
        assert request.headers["authorization"] == "Bearer test-attio-key"
        forced = self.answer(method, path, body)
        if forced is not None:
            return forced
        result = self._do(method, path, body)
        if self.lose and (method, path) == self.lose:
            self.lose = None
            return httpx.Response(503, json={})
        return result

    def _company(self, record_id):
        values = {slug: [] for slug, _ in ab.FIELDS}
        values.update({k: [{"value": x, "active_until": None} for x in v] for k, v in self.companies[record_id].items()})
        return httpx.Response(200, json={"data": {"id": {"record_id": record_id}, "values": values}})

    def _do(self, method, path, body):
        base = "/v2/objects/companies/records"
        if (method, path) == ("POST", f"{base}/query"):
            want = body["filter"][ab.BARN_ID]
            hits = [r for r, v in self.companies.items() if v.get(ab.BARN_ID) == [want]]
            return httpx.Response(200, json={"data": [{"id": {"record_id": r}} for r in hits]})
        if (method, path) == ("POST", base):
            record_id = f"co-{len(self.companies) + 1}"
            self.companies[record_id] = dict(body["data"]["values"])
            return self._company(record_id)
        if method == "PUT" and path.startswith(base):
            record_id = path.rsplit("/", 1)[1]
            if record_id not in self.companies:
                return httpx.Response(404, json={})
            self.companies[record_id].update(body["data"]["values"])
            return self._company(record_id)
        if method == "GET" and path.startswith(base) and not path.endswith("/entries"):
            record_id = path.rsplit("/", 1)[1]
            return self._company(record_id) if record_id in self.companies else httpx.Response(404, json={})
        if method == "GET" and path.endswith("/entries"):
            record_id = path.split("/")[-2]
            return httpx.Response(200, json={"data": [{"list_id": "uuid", "list_api_slug": "customers"}
                                                      for e in self.entries if e["parent_record_id"] == record_id]})
        if (method, path) == ("POST", "/v2/lists/customers/entries"):
            self.entries.append(body["data"])
            return httpx.Response(200, json={"data": {}})
        raise AssertionError(f"no fake for {method} {path}")

    def writes(self):
        return [(m, p) for m, p, _ in self.calls if m != "GET" and not p.endswith("/query")]


@pytest.fixture
def world(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setattr(ab, "CALL_GAP_SECONDS", 0)

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db, attio = client["es_attio_barns_test_" + uuid.uuid4().hex], FakeAttio()

            async def sync(env=ON, **more):
                async with httpx.AsyncClient(transport=httpx.MockTransport(attio.handler)) as http:
                    return await ab.run_pass(db, started_by="test", env={**env, **more}, client=http)
            try:
                await scenario(db, attio, sync)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def seed(db, barn=None, sub=None, user=None):
    await db.barns.insert_one({**BARN, **(barn or {})})
    await db.subscriptions.insert_one({**SUB, **(sub or {})})
    await db.users.insert_one({**DANA, **(user or {})})


async def due(db):
    await db[ab.ROWS].update_many({}, {"$set": {"next_attempt_at": LONG_AGO}})


async def delete_account(db):
    """What account deletion leaves (core/account_lifecycle.py): the row, with another address, and the barn as is."""
    await db.users.update_one({"id": "u-dana"}, {"$set": {"email": "deleted-u-dana@deleted.invalid",
                                                          "deleted_at": "2026-12-01T00:00:00+00:00"}})


CLEARED = {**{slug: [] for slug, _ in ab.FIELDS}, "name": ["Rivers Farm"], ab.STATUS: [ab.GONE]}


def test_a_customer_barn_becomes_a_company_on_the_list_with_only_the_named_fields(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await db.horses.insert_many([{"barn_id": "barn-1", "name": "SECRET Comet"}, {"barn_id": "barn-1"},
                                     {"barn_id": "barn-2"}])
        await db.users.insert_many([{"barn_id": "barn-1", "role": "groom", "email": "a@x.test"},
                                    {"barn_id": "barn-1", "role": "rider", "email": "b@x.test"},
                                    {"barn_id": "barn-1", "role": "groom", "role_status": "rejected", "email": "c@x.test"}])
        stats = await sync()
        assert attio.companies == {"co-1": {
            "name": ["Rivers Farm"], "equinesync_barn_id": ["barn-1"], "equinesync_plan": ["barn_pro"],
            "equinesync_billing_status": ["active"], "equinesync_price": [149.5], "equinesync_currency": ["USD"],
            "equinesync_billing_cycle": ["monthly"], "equinesync_period_ends": ["2027-01-02"],
            "equinesync_signed_up": ["2026-11-02"], "equinesync_horses_used": [2], "equinesync_horses_limit": [40],
            "equinesync_people_used": [2], "equinesync_contact_email": ["Dana@Example.com"]}}
        assert attio.entries == [{"parent_record_id": "co-1", "parent_object": "companies",
                                  "entry_values": {"stage": ["Onboarding"]}}]
        assert "SECRET" not in json.dumps(attio.calls)
        # What is not sent is not read either.
        why, sub = await ab._standing(db, await db.barns.find_one({"id": "barn-1"}), set())
        assert why == "send" and sub["status"] == "active" and "SECRET" not in json.dumps(sub, default=str)
        assert (stats["sent"], stats["failed"], stats["started_by"], stats["outcome"]) == (1, 0, "test", "done")
        # Neither what we keep nor what we report holds a name or an address.
        kept = json.dumps([await db[ab.ROWS].find().to_list(9), stats], default=str).lower()
        assert "rivers" not in kept and "example.com" not in kept
    world(scenario)


def test_nothing_is_written_again_until_something_changes(world):
    async def scenario(db, attio, sync):
        await seed(db, sub={"status": "trialing", "trial_end": "2026-12-20T00:00:00+00:00"})
        await sync()
        assert attio.entries[0]["entry_values"] == {"stage": ["In trial"]}
        attio.calls.clear()
        assert (await sync())["sent"] == 0 and attio.calls == []
        await db.subscriptions.update_one({"id": "sub-1"}, {"$set": {"status": "active"}})
        assert (await sync())["sent"] == 1
        assert attio.companies["co-1"]["equinesync_billing_status"] == ["active"]
        assert len(attio.entries) == 1 and len(attio.companies) == 1       # the team's stage is never touched again
    world(scenario)


@pytest.mark.parametrize("barn, sub, why", [
    ({"population": None}, {}, "unclassified"),
    ({"population": "demo"}, {}, "excluded"),
    ({"population": None, "uat_seed": True}, {}, "excluded"),
    ({"population": None}, {"population": "founder"}, "excluded"),
    ({"demo_seed": True}, {}, "conflict"),
    ({}, {"population": "synthetic"}, "conflict"),
    ({"account_type": "individual_owner"}, {}, "personal"),
    ({"billing_scope": "standalone_individual_owner"}, {}, "personal"),
    ({}, {"barn_id": "barn-2"}, "unread"),
    ({"name": " "}, {}, "no_name")])
def test_a_barn_that_may_not_be_sent_is_counted_and_never_sent(world, barn, sub, why):
    async def scenario(db, attio, sync):
        await seed(db, barn=barn, sub=sub)
        stats = await sync()
        assert attio.calls == [] and stats["skipped"][why] == 1 and sum(stats["skipped"].values()) == 1
        # The list can send a barn nobody has classified, and nothing else.
        listed = await sync(ATTIO_BARN_INCLUDE=" barn-1 ,")
        assert listed["sent"] == (why == "unclassified") and bool(attio.calls) == (why == "unclassified")
        assert listed["include_problems"] == (why not in ("unclassified", "no_name"))
    world(scenario)


def test_the_list_cannot_overrule_a_label_this_code_does_not_know(world):
    async def scenario(db, attio, sync):
        await seed(db, barn={"population": "some new label"})
        stats = await sync(ATTIO_BARN_INCLUDE="barn-1")
        assert (stats["sent"], stats["include_problems"]) == (0, 1) and attio.calls == []
    world(scenario)


def test_a_listed_id_that_matches_no_barn_is_a_problem(world):
    async def scenario(db, attio, sync):
        assert (await sync(ATTIO_BARN_INCLUDE="barn-9"))["include_problems"] == 1 and attio.calls == []
    world(scenario)


@pytest.mark.parametrize("change", ["gone", "relabelled"])
def test_a_barn_that_is_gone_or_excluded_has_its_fields_cleared_and_stays_on_the_list(world, change):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        if change == "gone":
            await db.barns.delete_one({"id": "barn-1"})
        else:
            await db.barns.update_one({"id": "barn-1"}, {"$set": {"population": "demo"}})
        attio.calls.clear()
        assert (await sync())["cleared"] == 1
        assert attio.companies == {"co-1": CLEARED} and len(attio.entries) == 1
        assert attio.writes() == [("PUT", "/v2/objects/companies/records/co-1")] * 2      # the barn's id goes last
        attio.calls.clear()
        await sync()
        assert attio.calls == []
    world(scenario)


def test_a_barn_that_comes_back_gets_its_own_company_again(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"population": "demo"}})
        await sync()
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"population": "customer"}})
        assert (await sync())["sent"] == 1
        assert list(attio.companies) == ["co-1"] and attio.companies["co-1"]["equinesync_barn_id"] == ["barn-1"]
    world(scenario)


def test_a_deleted_account_takes_the_contact_back_and_it_is_never_sent_again(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await delete_account(db)
        stats = await sync()
        assert attio.companies["co-1"][ab.CONTACT] == []
        assert (stats["contacts_cleared"], stats["contacts_held_back"], stats["sent"]) == (1, 1, 0)
        assert attio.companies["co-1"]["equinesync_plan"] == ["barn_pro"]
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"name": "Rivers Stables"}})
        assert (await sync())["sent"] == 1
        assert attio.companies["co-1"]["name"] == ["Rivers Stables"] and attio.companies["co-1"][ab.CONTACT] == []
        attio.calls.clear()
        await sync()
        assert attio.calls == []                             # settled: not cleared and sent again in turns
    world(scenario)


@pytest.mark.parametrize("user, sent", [
    ({}, True),
    ({"barn_id": "barn-2"}, True),                                      # an invited manager, at home elsewhere
    ({"email": "someone@else.test"}, False),                            # a shared address: nobody's account
    ({"minor_status": "minor"}, False),
    ({"email": "deleted-x@deleted.invalid", "deleted_at": "2026-12-01", "barn_id": "barn-2"}, False),
    ({"deleted_at": "2026-12-01"}, False)])
def test_only_a_live_adult_accounts_address_is_sent(world, user, sent):
    """A deleted person's address matches nobody, as a shared one does, and their home barn can be another one."""
    async def scenario(db, attio, sync):
        await seed(db, user=user)
        stats = await sync()
        # A new company is made without the fields we have no value for.
        assert attio.companies["co-1"].get(ab.CONTACT, []) == (["Dana@Example.com"] if sent else [])
        assert stats["contacts_held_back"] == (not sent)
    world(scenario)


@pytest.mark.parametrize("env", [ON, OFF], ids=["on", "off"])
@pytest.mark.parametrize("deleted", [False, True], ids=["live", "deleted"])
def test_a_contact_already_sent_is_cleared_when_the_barns_contact_is_now_blank(world, env, deleted):
    """Someone empties the field, or deleting the account empties it. A blank contact is not one held back."""
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        before = dict(attio.companies["co-1"])
        assert before[ab.CONTACT] == ["Dana@Example.com"]
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"contact_email": ""}})
        if deleted:
            await delete_account(db)
        stats = await sync(env)
        assert (stats["contacts_cleared"], stats["contacts_held_back"], stats["sent"]) == (1, 0, 0)
        assert attio.companies == {"co-1": {**before, ab.CONTACT: []}} and len(attio.entries) == 1
        await sync(env)
        filled = {slug: value for slug, value in attio.companies["co-1"].items() if value}
        assert filled == {slug: value for slug, value in before.items() if value and slug != ab.CONTACT}
        attio.calls.clear()
        await sync(env)
        assert attio.calls == []
    world(scenario)


def test_switched_off_with_nothing_ever_sent_there_is_no_call_and_no_row(world):
    async def scenario(db, attio, sync):
        await seed(db)
        stats = await sync(OFF)
        assert stats["outcome"] == "nothing_to_do" and attio.calls == []
        assert await db[ab.ROWS].count_documents({}) == 0 and await db[ab.PASS].count_documents({}) == 0
    world(scenario)


def test_switched_off_it_still_takes_back_what_it_owes_and_sends_nothing_new(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await db.barns.insert_one({**BARN, "id": "barn-2", "subscription_id": None, "contact_email": ""})
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"name": "New name"}})
        attio.calls.clear()
        await sync(OFF)
        assert attio.calls == [] and await db[ab.ROWS].count_documents({}) == 1
        await delete_account(db)
        assert (await sync(OFF))["contacts_cleared"] == 1
        assert attio.companies["co-1"][ab.CONTACT] == [] and attio.companies["co-1"]["name"] == ["Rivers Farm"]
        await db.barns.delete_one({"id": "barn-1"})
        assert (await sync(OFF))["cleared"] == 1 and attio.companies == {"co-1": CLEARED}
        attio.calls.clear()
        await sync(OFF)
        assert attio.calls == []
    world(scenario)


def test_switched_off_a_replaced_contact_is_taken_back_once_the_old_account_is_deleted(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await db.users.insert_one({"id": "u-new", "email": "new@example.com", "barn_id": "barn-1", "role": "admin"})
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"contact_email": "new@example.com"}})
        await sync(OFF)
        assert attio.companies["co-1"][ab.CONTACT] == ["Dana@Example.com"]
        await delete_account(db)
        await sync(OFF)
        assert attio.companies["co-1"][ab.CONTACT] == []
    world(scenario)


def test_a_deleted_contact_is_taken_back_even_when_every_send_is_refused(world):
    """A second company with the barn's id stops sends for good, and a failed send waits hours for its next try."""
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        attio.companies["co-2"] = {ab.BARN_ID: ["barn-1"], ab.CONTACT: ["Dana@Example.com"]}
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"name": "Rivers Stables"}})
        assert (await sync())["duplicates"] == 1
        await delete_account(db)
        attio.answer = lambda m, p, b: httpx.Response(503, json={}) if m == "PUT" else None
        for _ in range(3):
            assert (await sync())["failed"] == 1
        attio.answer = lambda m, p, b: None
        assert (await sync())["contacts_cleared"] == 1       # the next pass, however many tries failed
        assert [c[ab.CONTACT] for c in attio.companies.values()] == [[], []]
    world(scenario)


def test_when_a_new_contacts_send_failed_the_old_contact_is_still_taken_back(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await db.users.insert_one({"id": "u-new", "email": "new@example.com", "barn_id": "barn-1", "role": "admin"})
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"contact_email": "new@example.com"}})
        attio.answer = lambda m, p, b: httpx.Response(503, json={}) if m == "PUT" else None
        assert (await sync())["failed"] == 1 and attio.companies["co-1"][ab.CONTACT] == ["Dana@Example.com"]
        attio.answer = lambda m, p, b: None
        await delete_account(db)
        assert (await sync(OFF))["contacts_cleared"] == 1 and attio.companies["co-1"][ab.CONTACT] == []
    world(scenario)


def test_without_a_key_or_a_list_nothing_is_called_and_the_run_says_so(world):
    async def scenario(db, attio, sync):
        await seed(db)
        for missing in ("ATTIO_API_KEY", "ATTIO_CUSTOMERS_LIST"):
            stats = await sync(**{missing: ""})
            assert (stats["outcome"], stats["failed"]) == ("not_configured", 1)
        assert attio.calls == []
    world(scenario)


def test_an_unread_plan_neither_sends_nor_clears_but_still_gives_up_a_deleted_contact(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        before = json.dumps(attio.companies)
        await db.subscriptions.delete_many({})
        assert (await sync())["skipped"]["unread"] == 1 and json.dumps(attio.companies) == before
        await delete_account(db)
        assert (await sync())["contacts_cleared"] == 1
        assert attio.companies["co-1"][ab.CONTACT] == [] and attio.companies["co-1"]["equinesync_plan"] == ["barn_pro"]
    world(scenario)


def test_a_count_that_cannot_be_read_is_left_out_not_sent_as_zero(world, monkeypatch):
    async def scenario(db, attio, sync):
        class Broken:
            async def count_documents(self, *a):
                raise RuntimeError("down")

        class Db:
            horses, users = Broken(), db.users
        stats = {"counts_unread": 0}
        counts = await ab._counts(Db(), "barn-1", SUB, stats)
        assert "horses_used" not in counts and counts["people_used"] == 0 and stats["counts_unread"] == 1
    world(scenario)


def test_two_companies_with_one_barns_id_are_not_written_but_both_are_cleared(world):
    async def scenario(db, attio, sync):
        await seed(db)
        attio.companies = {r: {ab.BARN_ID: ["barn-1"], ab.CONTACT: ["x@x.test"]} for r in ("co-a", "co-b")}
        stats = await sync()
        assert (stats["duplicates"], stats["failed"], stats["sent"]) == (1, 1, 0) and attio.writes() == []
        await db.barns.delete_one({"id": "barn-1"})
        assert (await sync())["cleared"] == 1
        assert all(c[ab.CONTACT] == [] and c[ab.STATUS] == [ab.GONE] for c in attio.companies.values())
    world(scenario)


def test_a_create_whose_answer_was_lost_makes_no_second_company(world):
    async def scenario(db, attio, sync):
        await seed(db)
        attio.lose = ("POST", "/v2/objects/companies/records")
        assert (await sync())["failed"] == 1 and len(attio.companies) == 1
        assert (await sync())["waiting"] == 1                # not tried again before its time
        await due(db)
        assert (await sync())["sent"] == 1 and list(attio.companies) == ["co-1"] and len(attio.entries) == 1
    world(scenario)


def test_a_create_whose_answer_was_lost_is_still_taken_back_when_the_barn_goes(world):
    async def scenario(db, attio, sync):
        await seed(db)
        attio.lose = ("POST", "/v2/objects/companies/records")
        await sync()
        await db.barns.delete_one({"id": "barn-1"})
        assert (await sync(OFF))["cleared"] == 1             # new work does not wait for the failed send's turn
        assert attio.companies["co-1"][ab.CONTACT] == []
    world(scenario)


def test_a_list_add_whose_answer_was_lost_adds_no_second_entry(world):
    async def scenario(db, attio, sync):
        await seed(db)
        attio.lose = ("POST", "/v2/lists/customers/entries")
        await sync()
        await due(db)
        assert (await sync())["sent"] == 1 and len(attio.entries) == 1
    world(scenario)


@pytest.mark.parametrize("change", ["gone", "contact"])
def test_a_returned_barn_whose_send_was_not_confirmed_is_still_taken_back(world, change):
    """The row said "cleared" from the first time, while Attio held the barn's details again."""
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"population": "demo"}})
        await sync()
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"population": "customer"}})
        attio.lose = ("PUT", "/v2/objects/companies/records/co-1")
        assert (await sync())["failed"] == 1 and attio.companies["co-1"][ab.CONTACT] == ["Dana@Example.com"]
        if change == "gone":
            await db.barns.delete_one({"id": "barn-1"})
        else:
            await delete_account(db)
        await sync(OFF)
        assert attio.companies["co-1"][ab.CONTACT] == []
        assert attio.companies["co-1"][ab.STATUS] == ([ab.GONE] if change == "gone" else ["active"])
    world(scenario)


def test_a_change_that_was_not_confirmed_and_then_undone_is_sent_again(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"name": "Wrong name"}})
        attio.lose = ("PUT", "/v2/objects/companies/records/co-1")
        await sync()
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"name": "Rivers Farm"}})
        await due(db)
        assert attio.companies["co-1"]["name"] == ["Wrong name"]
        assert (await sync())["sent"] == 1 and attio.companies["co-1"]["name"] == ["Rivers Farm"]
    world(scenario)


@pytest.mark.parametrize("named", ["customers", "uuid"])         # the setting may hold the list's slug or its id
def test_a_company_already_on_the_list_keeps_its_stage(world, named):
    async def scenario(db, attio, sync):
        await seed(db)
        attio.companies = {"co-a": {ab.BARN_ID: ["barn-1"]}}
        attio.entries = [{"parent_record_id": "co-a", "entry_values": {"stage": ["Champion"]}}]
        assert (await sync(ATTIO_CUSTOMERS_LIST=named))["sent"] == 1
        assert [e["entry_values"] for e in attio.entries] == [{"stage": ["Champion"]}]
    world(scenario)


def test_a_refused_stage_still_puts_the_company_on_the_list(world):
    async def scenario(db, attio, sync):
        await seed(db)
        attio.answer = lambda m, p, b: httpx.Response(400, json={}) if p.endswith(
            "/customers/entries") and b["data"]["entry_values"] else None
        stats = await sync()
        assert (stats["stage_refused"], stats["sent"]) == (1, 1) and attio.entries[0]["entry_values"] == {}
    world(scenario)


@pytest.mark.parametrize("left", [[{"value": "x", "active_until": None}], None])
def test_a_field_attio_did_not_clear_stays_owed(world, left):
    """Attio's docs do not say how one value is cleared, so only its own answer settles it."""
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await db.barns.delete_one({"id": "barn-1"})
        values = {slug: [] for slug, _ in ab.FIELDS}
        values[ab.CONTACT] = left
        attio.answer = lambda m, p, b: httpx.Response(200, json={"data": {"values": values}}) if m == "PUT" else None
        assert (await sync())["failed"] == 1
        row = await db[ab.ROWS].find_one({"_id": "barn-1"})
        assert (row["owed"], row["state"], row["last_error"]) == ("clear", "sent", "company_write:not_cleared")
        attio.answer = lambda m, p, b: None
        assert (await sync())["cleared"] == 1                # the next pass: taking back does not wait longer each time
    world(scenario)


def test_a_company_deleted_in_attio_is_made_again_for_a_customer_and_left_alone_for_a_closed_barn(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        attio.companies = {}
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"name": "Rivers Stables"}})
        assert (await sync())["sent"] == 1 and len(attio.companies) == 1
        attio.companies = {}
        await db.barns.delete_one({"id": "barn-1"})
        assert (await sync())["cleared"] == 1 and attio.companies == {}
    world(scenario)


COMPANY = "/v2/objects/companies/records/"
EMPTY = {slug: [] for slug, _ in ab.FIELDS}
REFUSED = {"error": lambda: httpx.Response(503, json={}),
           "not_cleared": lambda: httpx.Response(200, json={"data": {"values": {
               **EMPTY, ab.CONTACT: [{"value": "x", "active_until": None}]}}})}


async def move_the_id(db, attio):
    """A person in Attio moves the barn's id from our company to another; then something about the barn changes."""
    attio.companies["co-1"][ab.BARN_ID] = []
    attio.companies["co-9"] = {"name": ["Their own"], ab.BARN_ID: ["barn-1"]}
    await db.barns.update_one({"id": "barn-1"}, {"$set": {"name": "Rivers Stables"}})
    attio.calls.clear()


def test_when_the_id_is_moved_the_old_company_is_emptied_first_and_both_end_without_a_deleted_contact(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await move_the_id(db, attio)
        assert (await sync())["sent"] == 1
        assert attio.companies["co-1"] == {"name": ["Rivers Farm"], **EMPTY}        # its name and list place are left
        assert attio.companies["co-9"]["name"] == ["Rivers Stables"]
        assert attio.companies["co-9"][ab.CONTACT] == ["Dana@Example.com"]
        assert attio.writes()[:2] == [("PUT", COMPANY + "co-1"), ("PUT", COMPANY + "co-9")]
        assert [e["parent_record_id"] for e in attio.entries] == ["co-1", "co-9"]
        await delete_account(db)
        assert (await sync())["contacts_cleared"] == 1
        assert [attio.companies[c][ab.CONTACT] for c in ("co-1", "co-9")] == [[], []]
    world(scenario)


@pytest.mark.parametrize("how", sorted(REFUSED))
def test_a_moved_id_waits_until_the_old_company_is_empty(world, how):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await move_the_id(db, attio)
        attio.answer = lambda m, p, b: REFUSED[how]() if (m, p) == ("PUT", COMPANY + "co-1") else None
        assert (await sync())["failed"] == 1
        row = await db[ab.ROWS].find_one({"_id": "barn-1"})
        assert (row["owed"], row["company_id"], row["listed"]) == ("send", "co-1", True)
        assert attio.companies["co-9"] == {"name": ["Their own"], ab.BARN_ID: ["barn-1"]}   # not written to yet
        attio.answer = lambda m, p, b: None
        await due(db)
        assert (await sync())["sent"] == 1
        assert attio.companies["co-1"][ab.CONTACT] == [] and attio.companies["co-9"][ab.CONTACT] == ["Dana@Example.com"]
        assert (await db[ab.ROWS].find_one({"_id": "barn-1"}))["company_id"] == "co-9"
    world(scenario)


def test_the_old_company_still_gives_up_a_deleted_contact_while_its_emptying_is_owed(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await move_the_id(db, attio)
        attio.answer = lambda m, p, b: httpx.Response(503, json={}) if m == "PUT" else None
        await sync()
        await delete_account(db)
        attio.answer = lambda m, p, b: None
        assert (await sync())["contacts_cleared"] == 1 and attio.companies["co-1"][ab.CONTACT] == []
    world(scenario)


def test_a_moved_id_whose_old_company_was_deleted_goes_to_the_new_one(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await move_the_id(db, attio)
        del attio.companies["co-1"]
        assert (await sync())["sent"] == 1 and list(attio.companies) == ["co-9"]
        assert attio.companies["co-9"][ab.CONTACT] == ["Dana@Example.com"]
    world(scenario)


def test_the_new_company_is_named_before_it_is_written_to(world):
    """The write lands but its answer is lost, and the id is moved away again: only the row still knows co-9."""
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await move_the_id(db, attio)
        attio.lose = ("PUT", COMPANY + "co-9")
        assert (await sync())["failed"] == 1 and attio.companies["co-9"][ab.CONTACT] == ["Dana@Example.com"]
        assert (await db[ab.ROWS].find_one({"_id": "barn-1"}))["company_id"] == "co-9"
        attio.companies["co-9"][ab.BARN_ID] = []
        await db.barns.delete_one({"id": "barn-1"})
        assert (await sync())["cleared"] == 1 and attio.companies["co-9"][ab.CONTACT] == []
    world(scenario)


async def second_barn(db):
    await db.barns.insert_one({**BARN, "id": "barn-2", "name": "Hill Farm", "subscription_id": "sub-2"})
    await db.subscriptions.insert_one({**SUB, "id": "sub-2", "barn_id": "barn-2", "amount_cents": 9900})


def holds(attio, company):
    values = attio.companies[company]
    return values["name"], values[ab.BARN_ID], values["equinesync_price"], values[ab.CONTACT]


async def settle(sync):
    """Barns are visited in no fixed order, so one that is sent again may have to wait for the next pass."""
    for _ in range(3):
        await sync()


RIVERS = (["Rivers Stables"], ["barn-1"], [149.5], ["Dana@Example.com"])
HILL = (["Hill Farm"], ["barn-2"], [99.0], ["Dana@Example.com"])


@pytest.mark.parametrize("change", ["moved", "gone", "contact"])
def test_an_old_company_that_is_now_another_barns_keeps_that_id_and_is_sent_again(world, change):
    """Our company was the wrong match: a person moves barn-1's id to co-9 and puts barn-2's on co-1."""
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await move_the_id(db, attio)
        attio.companies["co-1"][ab.BARN_ID] = ["barn-2"]
        await second_barn(db)
        if change == "moved":
            await settle(sync)
            assert holds(attio, "co-9") == RIVERS
        else:
            attio.companies["co-9"][ab.BARN_ID] = []             # barn-1 has no company of its own now
            await db.barns.update_one({"id": "barn-1"}, {"$set": {"population": "demo"}} if change == "gone"
                                      else {"$set": {"contact_email": " ", "name": "Rivers Farm"}})
            await settle(sync)
        assert holds(attio, "co-1") == HILL and attio.companies["co-1"][ab.STATUS] == ["active"]
        attio.calls.clear()
        await sync()
        assert attio.writes() == []                               # settled: the two do not overwrite each other
    world(scenario)


def test_an_id_that_is_no_barns_is_a_slip_and_the_company_stays_ours(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        attio.companies["co-1"][ab.BARN_ID] = ["bran-1"]
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"name": "Rivers Stables"}})
        await sync()
        assert holds(attio, "co-1") == RIVERS and list(attio.companies) == ["co-1"]
    world(scenario)


def test_two_barns_whose_ids_were_swapped_settle_on_their_new_companies(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await second_barn(db)
        await sync()
        attio.companies["co-1"][ab.BARN_ID], attio.companies["co-2"][ab.BARN_ID] = ["barn-2"], ["barn-1"]
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"name": "Rivers Stables"}})
        await settle(sync)
        assert (holds(attio, "co-1"), holds(attio, "co-2"), len(attio.companies)) == (HILL, RIVERS, 2)
        attio.calls.clear()
        await sync()
        assert attio.writes() == []
    world(scenario)


def test_a_company_the_row_does_not_name_keeps_the_id_until_the_rest_is_empty(world):
    """Only the id leads back to it, so a removal that did not empty the contact must not have taken the id."""
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        attio.companies["co-9"] = dict(attio.companies["co-1"])
        attio.companies["co-1"][ab.BARN_ID] = []
        await db.barns.delete_one({"id": "barn-1"})

        def keeps_the_contact(method, path, body):
            if (method, path) == ("PUT", COMPANY + "co-9"):
                kept = attio.companies["co-9"][ab.CONTACT]
                attio.companies["co-9"].update({**body["data"]["values"], ab.CONTACT: kept})
                return attio._company("co-9")
        attio.answer = keeps_the_contact
        assert (await sync())["failed"] == 1
        attio.answer = lambda m, p, b: None
        assert (await sync())["cleared"] == 1
        assert [attio.companies[c][ab.CONTACT] for c in ("co-1", "co-9")] == [[], []]
        assert attio.companies["co-9"][ab.BARN_ID] == []
    world(scenario)


def test_a_company_that_cannot_be_read_is_not_emptied_and_the_send_waits(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await move_the_id(db, attio)
        for answer in (httpx.Response(503, json={}), httpx.Response(200, json={"data": {"values": {}}})):
            attio.answer = lambda m, p, b: answer if (m, p) == ("GET", COMPANY + "co-1") else None
            await due(db)
            assert (await sync())["failed"] == 1 and attio.writes() == []
            assert (await db[ab.ROWS].find_one({"_id": "barn-1"}))["company_id"] == "co-1"
    world(scenario)


@pytest.mark.parametrize("new, change", [("co-9", "moved"), ("co-2", "remade")])
def test_a_new_company_whose_list_add_failed_is_put_on_the_list_next_time(world, new, change):
    async def scenario(db, attio, sync):
        await seed(db)
        await sync()
        await move_the_id(db, attio)
        if change == "remade":
            attio.companies = {"other": {}}                  # ours was deleted, and no company has the id
        attio.answer = lambda m, p, b: httpx.Response(503, json={}) if (m, p) == (
            "POST", "/v2/lists/customers/entries") else None
        assert (await sync())["failed"] == 1 and len(attio.entries) == 1
        row = await db[ab.ROWS].find_one({"_id": "barn-1"})
        assert (row["company_id"], row["listed"], row["owed"]) == (new, False, "send")
        attio.answer = lambda m, p, b: None
        await due(db)
        assert (await sync())["sent"] == 1
        assert [e["parent_record_id"] for e in attio.entries] == ["co-1", new]
        assert (await db[ab.ROWS].find_one({"_id": "barn-1"}))["listed"] is True
    world(scenario)


def test_a_rate_limit_stops_the_pass_until_the_time_attio_names(world):
    async def scenario(db, attio, sync):
        await seed(db)
        await db.barns.insert_one({**BARN, "id": "barn-2", "subscription_id": None})
        later = (datetime.now(timezone.utc) + timedelta(minutes=10)).strftime("%a, %d %b %Y %H:%M:%S GMT")
        attio.answer = lambda m, p, b: httpx.Response(429, headers={"Retry-After": later}, json={})
        stats = await sync()
        assert (stats["outcome"], stats["failed"]) == ("rate_limit", 0) and len(attio.calls) == 1
        assert (await db[ab.ROWS].find_one({}))["attempts"] == 0                  # a wait costs no try
        assert (await sync())["outcome"] == "held" and len(attio.calls) == 1
        attio.answer = lambda m, p, b: None
        await db[ab.PASS].update_one({}, {"$set": {"until": LONG_AGO}})
        assert (await sync())["sent"] == 2
    world(scenario)


def test_one_pass_runs_at_a_time_and_a_pass_that_lost_its_turn_stops(world):
    async def scenario(db, attio, sync):
        await seed(db)
        first = await ab._take_pass(db)
        assert first and await ab._take_pass(db) is None
        assert (await sync())["outcome"] == "held" and attio.calls == []
        await db[ab.PASS].update_one({}, {"$set": {"until": LONG_AGO}})
        assert await ab._take_pass(db)
        with pytest.raises(ab._Held):
            await ab._renew(db, first)
    world(scenario)


def test_one_barns_failure_does_not_stop_the_others(world, monkeypatch):
    async def scenario(db, attio, sync):
        await seed(db)
        await db.barns.insert_one({**BARN, "id": "barn-2", "subscription_id": None})
        real = ab._standing

        async def standing(db_, barn, include):
            if barn["id"] == "barn-1":
                raise RuntimeError("down")
            return await real(db_, barn, include)
        monkeypatch.setattr(ab, "_standing", standing)
        stats = await sync()
        assert (stats["failed"], stats["sent"]) == (1, 1)
    world(scenario)


def test_the_contact_name_is_the_plan_owners_only_when_they_own_the_barn_and_is_not_sent(world):
    async def scenario(db, attio, sync):
        await seed(db)
        assert await ab.contact_name(db, BARN, SUB) == "SECRET Dana Rivers"
        for change in ({"role": "barn_manager"}, {"barn_id": "barn-2"}, {"deleted_at": "2026-12-01"},
                       {"minor_status": "minor"}):
            await db.users.replace_one({"id": "u-dana"}, {**DANA, **change})
            assert await ab.contact_name(db, BARN, SUB) is None, change
        assert "contact_name" not in dict(ab.FIELDS).values()
    world(scenario)


@pytest.mark.parametrize("value, day", [
    ("2026-11-02T23:30:00-05:00", "2026-11-03"), (1767225600, "2026-01-01"), (datetime(2026, 5, 4), "2026-05-04"),
    ("2026-05-04T00:00:00Z", "2026-05-04"), (None, None), ("soon", None), (True, None)])
def test_dates_are_sent_as_utc_days(value, day):
    assert ab._day(value) == day


@pytest.mark.parametrize("header, seconds", [("30", 30), (None, 60), ("rubbish", 60), ("999999", 3600),
                                             ("Tue, 23 May 2023 14:42:01 GMT", 1)])
def test_a_wait_is_read_and_bounded(header, seconds):
    assert abs((ab._wait_until(header) - datetime.now(timezone.utc)).total_seconds() - seconds) < 5


def test_the_digest_is_keyed():
    """Without the key, a row could be used to check a guessed name or address."""
    values = {"name": ["Rivers Farm"]}
    assert ab._digest(values, "a") != ab._digest(values, "b") and ab._digest(values, "a") == ab._digest(values, "a")
