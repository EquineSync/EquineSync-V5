"""FF-14-R006: expired credits confirmed as account credit (31 Oct 2026).

Founder, 31 Oct 05:29Z: a refund may be issued as account credit; the trainer
chooses what it may be spent on; no fee is charged for using it. What a credit is
worth and the spend scopes wait on founder question C14, so both are refused by
default; tests that issue credit set the rule they exercise. Real Mongo
(transactions need a replica set), private database per test; no Stripe.
"""
import asyncio
import os
import uuid

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI

from core import trainer_credit_ledger as L
from routes import trainer_billing_packages as R

TRAINER = {"id": "trainer-1", "role": "trainer", "barn_id": "barn-1", "minor_status": "adult"}
OWNER = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1", "minor_status": "adult"}


def _held(entries, pid="tpp-c", **over):
    due = sum(e["credits"] for e in entries if e.get("state", "due") == "due")
    row = {"id": pid, "barn_id": "barn-1", "status": "depleted", "trainer_user_id": "trainer-1",
           "purchased_by_user_id": "owner-1", "package_name": "Ten lessons", "lesson_credits_total": 10,
           "lesson_credits_remaining": 0, "refunded_credits": 0, "amount_cents": 16050,
           "trainer_proceeds_cents": 15000, "platform_service_fee_cents": 1050, "stripe_payment_intent_id": "pi_c",
           "refund_due_credits": due, "financial_effect": None,
           "refund_due": [{"state": "due", "refund_form": "account_credit", **e} for e in entries]}
    row.update(over)
    return row


def _scenario(callback, *, enabled=True, monkeypatch=None, rule="proceeds", scopes=()):
    if monkeypatch is not None:
        monkeypatch.setenv("FINANCE_FEATURES", "account_credit" if enabled else "")
        monkeypatch.setattr(L, "CREDIT_VALUE_RULE", rule)
        monkeypatch.setattr(L, "SPEND_SCOPES", scopes)

    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_credit_{uuid.uuid4().hex[:8]}"]
        actor = {"value": TRAINER}

        async def current():
            return dict(actor["value"])
        app = FastAPI()
        app.include_router(R.build_router(db=db, get_current_user=current), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                await callback(c, db, actor)
        finally:
            L._indexed.discard(db.name)
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


def test_confirming_as_credit_credits_the_proceeds_and_settles_the_held_entries(_require_mongo, monkeypatch):
    async def check(c, db, actor):
        await db.trainer_package_purchases.insert_one(_held([{"id": "due-7", "credits": 7}]))  # 3 of 10 used
        r = await c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                         json={"refund_due_entry_id": "due-7", "reason": "Expired; credit per my terms"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["credit_cents"], body["credits"], body["refund_due_entry_ids"]) == (10500, 7, ["due-7"])
        row = await db.trainer_package_purchases.find_one({"id": "tpp-c"})
        assert (row["refund_due_credits"], row["refunded_credits"], row["status"]) == (0, 7, "refunded")
        assert row["refund_due"][0]["state"] == "credited" and row["refund_due"][0]["credit_cents"] == 10500
        assert "refunded_amount_cents" not in row  # no cash moved
        wallet = await db[L.WALLETS].find_one({"_id": L.wallet_id("barn-1", "trainer-1", "owner-1")})
        assert wallet["balance_cents"] == 10500
        [entry] = await db[L.ENTRIES].find({}, {"_id": 0}).to_list(5)
        assert entry["kind"] == "issue" and entry["spend_scope"] is None and entry["id"] == body["entry_id"]
        note = await db.notifications.find_one({"event_type": "trainer_package.account_credit"})
        assert note["user_id"] == "owner-1" and "$105.00" in note["summary"]
        assert note["_id"] == note["id"] == f"trainer-package-account-credit-{entry['id']}"
        owed_after = (await db.trainer_package_purchases.find_one({"id": "tpp-c"})).get(L.NOTICES_OWED)
        assert not owed_after  # written, so nothing is owed
        audit = await db.audit_log.find_one({"action": "trainer_package.account_credit"})
        assert audit and audit["resource_id"] == "tpp-c" and audit["metadata"]["credit_cents"] == 10500
        again = await c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                             json={"refund_due_entry_id": "due-7", "reason": "again"})
        assert again.status_code == 409
        assert (await db[L.WALLETS].find_one({}))["balance_cents"] == 10500  # credited once
    _scenario(check, monkeypatch=monkeypatch)


def test_until_c14_is_answered_crediting_and_the_scope_setting_are_refused(_require_mongo, monkeypatch):
    async def check(c, db, actor):
        await db.trainer_package_purchases.insert_one(_held([{"id": "due-7", "credits": 7}]))
        before = await db.trainer_package_purchases.find_one({"id": "tpp-c"}, {"_id": 0})
        r = await c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                         json={"refund_due_entry_id": "due-7", "reason": "Expired"})
        assert r.status_code == 409 and "C14" in r.json()["detail"]
        assert await db.trainer_package_purchases.find_one({"id": "tpp-c"}, {"_id": 0}) == before
        assert await db[L.ENTRIES].count_documents({}) == 0 and await db[L.WALLETS].count_documents({}) == 0
        put = await c.put("/api/trainer/credit-settings", json={"spend_scope": "packages"})
        assert put.status_code == 409 and "C14" in put.json()["detail"]
        assert (await c.get("/api/trainer/credit-wallets")).json() == {"wallets": [], "spend_scope": None}
    _scenario(check, monkeypatch=monkeypatch, rule=None)


def test_a_whole_unused_package_is_worth_what_the_c14_answer_says(_require_mongo, monkeypatch):
    for rule, cents in (("proceeds", 15000), ("cash_refund", 16050)):  # (a) without the fee, (b) with it
        async def check(c, db, actor):
            await db.trainer_package_purchases.insert_one(_held([{"id": "due-a", "credits": 9}, {"id": "due-b", "credits": 1}]))
            r = await c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                             json={"refund_due_entry_id": "due-a", "reason": "Expired"})
            assert r.status_code == 200, r.text
            assert r.json()["credit_cents"] == cents and r.json()["refund_due_entry_ids"] == ["due-a", "due-b"]
        _scenario(check, monkeypatch=monkeypatch, rule=rule)


def test_a_mixed_purchase_credits_only_its_account_credit_share(_require_mongo, monkeypatch):
    async def check(c, db, actor):
        # 3 of 10 used; at expiry 2 are held as cash and 5 as account credit.
        await db.trainer_package_purchases.insert_one(
            _held([{"id": "due-cash", "credits": 2, "refund_form": "cash"}, {"id": "due-cr", "credits": 5}]))
        r = await c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                         json={"refund_due_entry_id": "due-cr", "reason": "Expired"})
        assert r.status_code == 200, r.text
        assert (r.json()["credit_cents"], r.json()["refund_due_entry_ids"]) == (7500, ["due-cr"])
        row = await db.trainer_package_purchases.find_one({"id": "tpp-c"})
        assert (row["refund_due_credits"], row["refunded_credits"], row["status"]) == (2, 5, "depleted")
        assert [e["state"] for e in row["refund_due"]] == ["due", "credited"]
    _scenario(check, monkeypatch=monkeypatch)


def test_concurrent_confirmations_credit_once(_require_mongo, monkeypatch):
    async def check(c, db, actor):
        await db.trainer_package_purchases.insert_one(_held([{"id": "due-7", "credits": 7}]))
        results = await asyncio.gather(*[c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                                                json={"refund_due_entry_id": "due-7", "reason": "race"}) for _ in range(4)])
        assert sorted(r.status_code for r in results).count(200) == 1
        assert await db[L.ENTRIES].count_documents({}) == 1
        assert (await db[L.WALLETS].find_one({}))["balance_cents"] == 10500
    _scenario(check, monkeypatch=monkeypatch)


def test_a_purchase_changed_after_the_read_is_not_credited(_require_mongo, monkeypatch):
    """The transaction pins every field the write was decided from: here a lesson undone
    between the read and the write gives a credit back (remaining 0 -> 1, active), which
    would otherwise be stamped "refunded" with a usable credit on it."""
    async def check(c, db, actor):
        await db.trainer_package_purchases.insert_one(_held([{"id": "due-7", "credits": 7}]))
        real = L.spend_scope

        async def undo_lands_meanwhile(db_, trainer):
            await db.trainer_package_purchases.update_one(
                {"id": "tpp-c"}, {"$set": {"lesson_credits_remaining": 1, "status": "active"}})
            return await real(db_, trainer)
        monkeypatch.setattr(L, "spend_scope", undo_lands_meanwhile)
        r = await c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                         json={"refund_due_entry_id": "due-7", "reason": "x"})
        assert r.status_code == 409, r.text
        row = await db.trainer_package_purchases.find_one({"id": "tpp-c"})
        assert (row["status"], row["refund_due"][0]["state"], row["refunded_credits"]) == ("active", "due", 0)
        assert await db[L.ENTRIES].count_documents({}) == 0 and await db[L.WALLETS].count_documents({}) == 0
    _scenario(check, monkeypatch=monkeypatch)


def test_writes_landing_between_the_read_and_the_transaction_are_not_overwritten(_require_mongo, monkeypatch):
    """Each case changes only fields the in-transaction filter pins (not the ones the
    route checks before it): a cash refund claimed meanwhile (financial_effect), and a
    lesson undone after expiry, which returns a credit as a new held entry
    (returned_credit's $inc/$push) and touches neither remaining nor status."""
    returned = {"id": "due-back", "credits": 1, "state": "due", "refund_form": "account_credit"}
    cases = {
        "cash refund claimed": {"$set": {"financial_effect": {"id": "fx-1", "state": "pending"}}},
        "lesson undone after expiry": {"$inc": {"refund_due_credits": 1}, "$push": {"refund_due": returned}},
    }
    real = L.spend_scope
    for name, meanwhile in cases.items():
        async def check(c, db, actor):
            await db.trainer_package_purchases.insert_one(_held([{"id": "due-7", "credits": 7}]))

            async def lands_meanwhile(db_, trainer):
                await db.trainer_package_purchases.update_one({"id": "tpp-c"}, meanwhile)
                return await real(db_, trainer)
            monkeypatch.setattr(L, "spend_scope", lands_meanwhile)
            r = await c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                             json={"refund_due_entry_id": "due-7", "reason": "x"})
            assert r.status_code == 409, (name, r.text)
            row = await db.trainer_package_purchases.find_one({"id": "tpp-c"})
            assert row["refund_due"][0]["state"] == "due" and row["refunded_credits"] == 0, name
            assert row["refund_due_credits"] == (8 if "undone" in name else 7), name
            assert await db[L.ENTRIES].count_documents({}) == 0 and await db[L.WALLETS].count_documents({}) == 0
        _scenario(check, monkeypatch=monkeypatch)


def test_credit_worth_nothing_is_refused(_require_mongo, monkeypatch):
    async def check(c, db, actor):
        await db.trainer_package_purchases.insert_one(
            _held([{"id": "due-7", "credits": 7}], amount_cents=0, trainer_proceeds_cents=0, platform_service_fee_cents=0))
        r = await c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                         json={"refund_due_entry_id": "due-7", "reason": "x"})
        assert r.status_code == 409, r.text
        assert (await db.trainer_package_purchases.find_one({"id": "tpp-c"}))["refund_due"][0]["state"] == "due"
        assert await db[L.ENTRIES].count_documents({}) == 0
    _scenario(check, monkeypatch=monkeypatch)


def test_a_cash_refund_in_flight_blocks_crediting(_require_mongo, monkeypatch):
    async def check(c, db, actor):
        await db.trainer_package_purchases.insert_one(
            _held([{"id": "due-7", "credits": 7}], financial_effect={"id": "fx-1", "state": "pending"}))
        r = await c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                         json={"refund_due_entry_id": "due-7", "reason": "x"})
        assert r.status_code == 409
        assert await db[L.ENTRIES].count_documents({}) == 0
    _scenario(check, monkeypatch=monkeypatch)


def test_refusals_and_the_switch(_require_mongo, monkeypatch):
    async def check(c, db, actor):
        await db.trainer_package_purchases.insert_one(
            _held([{"id": "due-cash", "credits": 2, "refund_form": "cash"}, {"id": "due-cr", "credits": 1}]))

        def post(eid):
            return c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                          json={"refund_due_entry_id": eid, "reason": "x"})
        assert (await post("due-cash")).status_code == 409  # a cash refund is not credited
        assert (await post("nope")).status_code == 409
        actor["value"] = {**TRAINER, "id": "other-trainer"}
        assert (await post("due-cr")).status_code == 404  # not this trainer's purchase
        actor["value"] = OWNER
        assert (await post("due-cr")).status_code == 403
        assert await db[L.ENTRIES].count_documents({}) == 0
    _scenario(check, monkeypatch=monkeypatch)

    async def off(c, db, actor):
        await db.trainer_package_purchases.insert_one(_held([{"id": "due-cr", "credits": 1}]))
        r = await c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                         json={"refund_due_entry_id": "due-cr", "reason": "x"})
        assert r.status_code == 404 and (await c.get("/api/trainer/credit-wallets")).status_code == 404
    _scenario(off, enabled=False, monkeypatch=monkeypatch)


def test_the_trainer_chooses_the_spend_scope_and_issued_credit_keeps_its_own(_require_mongo, monkeypatch):
    async def check(c, db, actor):
        await db.trainer_package_purchases.insert_many([_held([{"id": "d1", "credits": 1}], pid="tpp-1"),
                                                        _held([{"id": "d2", "credits": 1}], pid="tpp-2")])
        assert (await c.put("/api/trainer/credit-settings", json={"spend_scope": "everything"})).status_code == 422
        assert (await c.post("/api/trainer/package-purchases/tpp-1/refund-due/credit",
                             json={"refund_due_entry_id": "d1", "reason": "x"})).status_code == 200
        assert (await c.put("/api/trainer/credit-settings",
                            json={"spend_scope": "packages_and_invoices"})).json()["spend_scope"] == "packages_and_invoices"
        assert (await c.post("/api/trainer/package-purchases/tpp-2/refund-due/credit",
                             json={"refund_due_entry_id": "d2", "reason": "x"})).status_code == 200
        scopes = [e["spend_scope"] for e in await db[L.ENTRIES].find({}, {"_id": 0}).sort("source_ref", 1).to_list(5)]
        assert scopes == ["packages", "packages_and_invoices"]
        await db.users.insert_many([{"id": "owner-1", "full_name": "Olive Owner"}, {"id": "trainer-1", "full_name": "Tess Trainer"}])
        mine = (await c.get("/api/trainer/credit-wallets")).json()
        assert mine["spend_scope"] == "packages_and_invoices" and mine["wallets"][0]["balance_cents"] == 3000
        assert mine["wallets"][0]["payer_name"] == "Olive Owner"
        actor["value"] = OWNER
        held = (await c.get("/api/trainer-credit-wallets")).json()["wallets"]
        assert [(w["trainer_user_id"], w["trainer_name"], w["balance_cents"]) for w in held] == [("trainer-1", "Tess Trainer", 3000)]
    # Once C14 names the scopes (the candidates stand in here), the first is the default.
    _scenario(check, monkeypatch=monkeypatch, scopes=L.CANDIDATE_SPEND_SCOPES)


def test_issue_is_idempotent_on_its_source(_require_mongo):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_issue_{uuid.uuid4().hex[:8]}"]
        try:
            await L.ensure_indexes(db)
            for _ in range(2):
                async def apply(session):
                    return await L.issue(db, session, barn_id="b", trainer_user_id="t", payer_user_id="p",
                                         amount_cents=500, source_ref="src-1", reason="r", at="2026-10-31T00:00:00+00:00",
                                         actor_id="t")
                await L.in_transaction(db, apply)
            assert await db[L.ENTRIES].count_documents({}) == 1
            assert (await db[L.WALLETS].find_one({}))["balance_cents"] == 500

            async def again(session):
                return await L.issue(db, session, barn_id="b", trainer_user_id="t", payer_user_id="p",
                                     amount_cents=500, source_ref="src-1", reason="r", at="x", actor_id="t",
                                     require_new=True)
            with pytest.raises(L.DuplicateSource):
                await L.in_transaction(db, again)
            with pytest.raises(ValueError):
                await L.in_transaction(db, lambda s: L.issue(db, s, barn_id="b", trainer_user_id="t", payer_user_id="p",
                                                             amount_cents=-1, source_ref="src-2", reason="r",
                                                             at="x", actor_id="t"))
        finally:
            L._indexed.discard(db.name)
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


def test_a_lost_buyer_notice_stays_owed_and_the_expiry_sweep_resends_it_once(_require_mongo, monkeypatch):
    """FU-FIN-01: the credit commits with its notice recorded as owed. If writing the notice
    fails, the trainer still gets 200 and the expiry sweep (TRAINING_FEATURES=packages) resends
    it, whatever the purchase's status now; a second resend never duplicates it."""
    from core import package_expiry_sweep as sweep

    async def check(c, db, actor):
        await db.trainer_package_purchases.insert_one(_held([{"id": "due-7", "credits": 7}]))
        real, calls = L._write_notice, {"n": 0}

        async def lost_once(db_, notice):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("notification store unavailable")
            return await real(db_, notice)
        monkeypatch.setattr(L, "_write_notice", lost_once)
        r = await c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                         json={"refund_due_entry_id": "due-7", "reason": "Expired"})
        assert r.status_code == 200, r.text
        assert await db.notifications.count_documents({}) == 0
        row = await db.trainer_package_purchases.find_one({"id": "tpp-c"})
        assert row["status"] == "refunded" and [o["entry_id"] for o in row[L.NOTICES_OWED]] == [r.json()["entry_id"]]
        assert row[L.NOTICES_OWED][0]["credit_cents"] == 10500

        monkeypatch.setenv("TRAINING_FEATURES", "packages")
        counts = await sweep.sweep(db)  # the purchase is refunded, but a notice is owed
        assert not sweep.failed(counts) and sum(counts.values()) == 1
        [note] = await db.notifications.find({}).to_list(5)
        assert note["user_id"] == "owner-1" and "$105.00" in note["summary"]
        assert not (await db.trainer_package_purchases.find_one({"id": "tpp-c"})).get(L.NOTICES_OWED)
        assert await sweep.sweep(db) == {}  # nothing left to select
    _scenario(check, monkeypatch=monkeypatch)


def test_a_notice_that_still_cannot_be_written_fails_the_sweep_pass(_require_mongo, monkeypatch):
    from core import package_expiry_sweep as sweep

    async def check(c, db, actor):
        owed = {"entry_id": "led-1", "purchase_id": "tpp-c", "payer_user_id": "owner-1", "credit_cents": 500,
                "credits": 1, "package_name": "Ten lessons", "at": "2026-11-01T00:00:00+00:00"}
        await db.trainer_package_purchases.insert_one(
            {**_held([{"id": "d1", "credits": 1, "state": "credited"}]), "status": "refunded",
             L.NOTICES_OWED: [owed, {"entry_id": "", "purchase_id": "tpp-c"}]})  # the second is unreadable
        monkeypatch.setenv("TRAINING_FEATURES", "packages")
        counts = await sweep.sweep(db)
        assert sweep.failed(counts) and counts.get(sweep.NOTICE_PENDING) == 1
        # The readable one was written and pulled; the unreadable one stays for a person.
        assert await db.notifications.count_documents({"_id": "trainer-package-account-credit-led-1"}) == 1
        left = (await db.trainer_package_purchases.find_one({"id": "tpp-c"}))[L.NOTICES_OWED]
        assert left == [{"entry_id": "", "purchase_id": "tpp-c"}]
    _scenario(check, monkeypatch=monkeypatch)


def test_a_notice_written_but_still_owed_is_not_written_twice(_require_mongo, monkeypatch):
    """The notice lands but pulling its owed record fails: the resend finds the notice already
    there (keyed on the ledger entry), writes no second one, and pulls the record."""
    from core import package_expiry_sweep as sweep

    async def check(c, db, actor):
        await db.trainer_package_purchases.insert_one(_held([{"id": "due-7", "credits": 7}]))
        real, calls = L._pull_owed, {"n": 0}

        async def lost_once(db_, purchase_id, entry_id):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("purchase store unavailable")
            return await real(db_, purchase_id, entry_id)
        monkeypatch.setattr(L, "_pull_owed", lost_once)
        r = await c.post("/api/trainer/package-purchases/tpp-c/refund-due/credit",
                         json={"refund_due_entry_id": "due-7", "reason": "Expired"})
        assert r.status_code == 200, r.text
        assert await db.notifications.count_documents({}) == 1
        assert len((await db.trainer_package_purchases.find_one({"id": "tpp-c"}))[L.NOTICES_OWED]) == 1
        monkeypatch.setenv("TRAINING_FEATURES", "packages")
        assert not sweep.failed(await sweep.sweep(db))
        assert await db.notifications.count_documents({}) == 1
        assert not (await db.trainer_package_purchases.find_one({"id": "tpp-c"})).get(L.NOTICES_OWED)
    _scenario(check, monkeypatch=monkeypatch)
