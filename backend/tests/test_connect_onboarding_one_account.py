"""Two payout-onboarding requests at once leave one Stripe account on the row, and updates for the other are ignored.

Each of the four onboarding routes makes a Stripe account when the row has none. Two requests that both read the row
first made two accounts; the row kept the last one saved, while the person could finish onboarding on the link for the
first. Updates for that first account then reached the row through the metadata EquineSync stamps at creation, and
replaced what Stripe had said about the account the row really names.

The overlap is built by running the whole second request inside the first one's call to Stripe, before or after the
first one's account is made. The barn cases also run on a real MongoDB, because
``barns.id`` is not always indexed as unique.
"""
from __future__ import annotations

import asyncio
import copy
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import DuplicateKeyError

BACKEND = Path(__file__).resolve().parents[1]
for path in (BACKEND, BACKEND / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import test_barn_invoice_payments as B  # noqa: E402
import test_provider_kyc_eligibility as K  # noqa: E402
import test_provider_practices as P  # noqa: E402
from core import provider_kyc as kyc  # noqa: E402
from routes.barn_invoice_payments import build_router as build_barn_webhook  # noqa: E402
from routes.provider_practices import build_router as build_practice_router  # noqa: E402
from routes.service_provider_payments import build_router as build_provider_router  # noqa: E402
from routes.trainer_billing_packages import build_router as build_trainer_router  # noqa: E402
from test_onboarding_recovery_commands import run_db  # noqa: E402

ROUTES = ("trainer", "provider", "practice", "barn", "barn_without_a_row")
WEBHOOKS = {"trainer": ("stripe-trainer-packages", "trainer_package_billing_events"),
            "provider": ("stripe-provider-payments", "provider_billing_events"),
            "practice": ("stripe-provider-payments", "provider_billing_events"),
            "barn": ("stripe-barn-invoices", "barn_invoice_billing_events"),
            "barn_without_a_row": ("stripe-barn-invoices", "barn_invoice_billing_events")}
MODULES = ("trainer_billing_packages", "service_provider_payments", "provider_practices", "billing")
DUE = {"currently_due": ["individual.id_number"]}


class _Stripe:
    """Makes acct_1, acct_2, ... and runs ``during`` once, before or after the first account is made."""

    def __init__(self):
        self.made, self.links, self.during, self.when, self.link_error = [], [], None, "after", None
        self.v1 = self
        self.accounts = SimpleNamespace(create=self._account)
        self.account_links = SimpleNamespace(create=self._link)

    def _overlap(self, when):
        if self.during and self.when == when:
            run, self.during = self.during, None
            run()

    def _account(self, params):
        self._overlap("before")
        account = f"acct_{len(self.made) + 1}"
        self.made.append(account)
        self._overlap("after")
        return {"id": account}

    def _link(self, params):
        if self.link_error:
            raise self.link_error
        self.links.append((params["account"], params["type"]))
        return {"url": f"https://connect.example.test/{params['account']}"}


@pytest.fixture
def stripe(monkeypatch):
    fake = _Stripe()
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_one_account")
    for module in MODULES:
        monkeypatch.setattr(f"routes.{module}.stripe_client", lambda api_key=None: fake)
    return fake


@pytest.fixture(params=ROUTES)
def case(request, monkeypatch, stripe):
    """One onboarding route, its row with no Stripe account, and a ``post`` that signs the person in afresh."""
    audits, db, kind = K._capture_audit(monkeypatch), K._DB(), request.param
    if kind in ("trainer", "provider"):
        user, build, path = ((K.TRAINER, build_trainer_router, "/api/trainer") if kind == "trainer"
                             else (K.VET, build_provider_router, "/api/service-provider"))
        db.users.rows.append({**user, "account_status": "active"})
        rows, row_id, key, target = db.users, user["id"], "equinesync_user_id", "users"

        def post():  # the signed-in person is the row, as get_current_user reads it
            return K._client(build, copy.deepcopy(rows.rows[0]), db).post(f"{path}/connect/onboarding-link")
    elif kind == "practice":
        P._on(monkeypatch)
        P._seed_users(db, P.VET)
        row_id = P._create(db)
        P._attest(db, row_id)
        rows, key, target = db.provider_practices, "equinesync_practice_id", "provider_practices"

        def post():
            return K._client(build_practice_router, P.VET, db).post(
                f"/api/service-provider/practices/{row_id}/connect/onboarding-link")
    else:
        rows, row_id, key, target = db.barns, "barn-1", "equinesync_barn_id", "barns"
        if kind == "barn":
            rows.rows.append({"id": row_id, "name": "Willow Creek"})

        def post():
            return B._billing_client(B._admin(), db)[0].post("/api/billing/connect/onboarding-link")
        # who a barn's account notice would go to, so that "nobody told" means something
        db.users.rows.append({**B._admin(), "full_name": "M", "account_status": "active", "role_status": "active",
                              "status": "active"})
    audits.clear()
    db.notifications.rows.clear()
    return SimpleNamespace(kind=kind, db=db, rows=rows, id=row_id, key=key, target=target, audits=audits, post=post,
                           row=lambda: next(r for r in rows.rows if r["id"] == row_id))


def _overlap(case, stripe, when, then=lambda: None):
    """Run two onboarding requests at once; the second is saved first. Returns (first, second) responses."""
    second = []

    def during():
        second.append(case.post())
        then()
    stripe.during, stripe.when = during, when
    first = case.post()
    assert first.status_code == second[0].status_code == 200, (first.text, second[0].text)
    return first.json(), second[0].json()


def _update(case, account, **fields):
    """Apply one account update. In its own thread: some tests call this while a request's event loop is running."""
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(lambda: asyncio.run(kyc.apply_account_update(
            case.db, K._account(id=account, metadata={case.key: case.id}, **fields), now=K.NOW))).result()


# before: the second request's account is the older one. after: the first request's is.
@pytest.mark.parametrize("when, kept, unused", [("before", "acct_1", "acct_2"), ("after", "acct_2", "acct_1")])
def test_two_requests_at_once_keep_the_first_account_saved_and_both_links_open_it(case, stripe, when, kept, unused):
    first, second = _overlap(case, stripe, when)
    assert stripe.made == ["acct_1", "acct_2"]
    assert first["stripe_connect_account_id"] == second["stripe_connect_account_id"] == kept
    assert first["url"] == second["url"] == f"https://connect.example.test/{kept}"
    assert stripe.links == [(kept, "account_onboarding")] * 2
    assert [r["stripe_connect_account_id"] for r in case.rows.rows if r["id"] == case.id] == [kept]
    # the unused account's id is in the audit row of the request that made it, and only there
    winner, loser = case.audits
    assert winner["resource_id"] == loser["resource_id"] == kept
    assert "unused_stripe_account_id" not in winner["metadata"]
    assert loser["metadata"]["unused_stripe_account_id"] == unused
    if case.kind == "practice":
        assert (winner["metadata"]["account_created"], loser["metadata"]["account_created"]) == (True, False)


@pytest.mark.parametrize("when, kept, unused", [("before", "acct_1", "acct_2"), ("after", "acct_2", "acct_1")])
def test_the_unused_accounts_updates_change_nothing_and_tell_nobody(case, stripe, when, kept, unused):
    _overlap(case, stripe, when)
    case.audits.clear()
    before = copy.deepcopy(case.row())
    assert _update(case, unused, requirements=DUE) is None
    assert case.row() == before and case.audits == [] and case.db.notifications.rows == []
    # the account the row names is still followed
    assert _update(case, kept)["stripe_status"] == kyc.ELIGIBLE
    assert case.row()["payout_eligibility"]["status"] == kyc.ELIGIBLE


def test_the_webhook_records_the_unused_accounts_update_as_ignored(case, stripe, monkeypatch):
    for tier in ("TRAINER_PACKAGE", "PROVIDER", "BARN_INVOICE"):
        for name in (f"STRIPE_{tier}_WEBHOOK_SECRET", f"STRIPE_{tier}_CONNECT_WEBHOOK_SECRET"):
            monkeypatch.delenv(name, raising=False)
    _overlap(case, stripe, "after")
    case.audits.clear()
    before, (path, ledger) = copy.deepcopy(case.row()), WEBHOOKS[case.kind]

    async def nobody():
        return {}
    app = FastAPI()
    for router in (build_trainer_router(db=case.db, get_current_user=nobody),
                   build_provider_router(db=case.db, get_current_user=nobody), build_barn_webhook(db=case.db)):
        app.include_router(router, prefix="/api")

    def send(event, account, **fields):
        body = K._account(id=account, metadata={case.key: case.id}, **fields)
        r = TestClient(app).post(f"/api/webhook/{path}", json={
            "id": event, "type": "account.updated", "data": {"object": {"object": "account", **body}}})
        assert r.status_code == 200, r.text
        return [(row["processing_status"], row["summary"]) for row in case.db[ledger].rows]
    assert send("evt_1", "acct_1", requirements=DUE) == [("ok", "account_ignored acct_1")]
    assert case.row() == before and case.audits == [] and case.db.notifications.rows == []
    assert send("evt_2", "acct_2", requirements=DUE)[1] == ("ok", "account_synced acct_2")
    assert case.db.notifications.rows  # the same notice for the account the row names does reach someone


def test_a_hold_placed_between_the_two_saves_survives(case, stripe):
    def hold():
        row = case.row()
        row["payout_eligibility"] = kyc.place_hold(row["payout_eligibility"], reason="Identity report",
                                                   actor_id="operator-1", action_id="ba_hold_1", expires_at=None, now=K.NOW)
    _overlap(case, stripe, "after", then=hold)
    elig = case.row()["payout_eligibility"]
    assert (elig["status"], elig["admin_hold"]["active"], elig["last_admin_action_id"]) == (
        kyc.ADMIN_HOLD, True, "ba_hold_1")


def test_details_the_kept_account_already_gave_decide_the_later_requests_link(case, stripe):
    _overlap(case, stripe, "after", then=lambda: _update(case, "acct_2"))
    assert case.row()["payout_eligibility"]["status"] == kyc.ELIGIBLE
    assert stripe.links == [("acct_2", "account_onboarding"), ("acct_2", "account_update")]


def test_one_request_alone_names_no_unused_account(case, stripe):
    assert case.post().json()["stripe_connect_account_id"] == "acct_1"
    assert case.post().json()["stripe_connect_account_id"] == "acct_1"
    assert stripe.made == ["acct_1"] and case.row()["stripe_connect_status"] == "not_started"
    assert case.row()["payout_eligibility"]["status"] == kyc.ONBOARDING
    assert not any("unused_stripe_account_id" in a["metadata"] for a in case.audits)


def test_the_unused_account_is_logged_even_when_its_link_fails(case, stripe, caplog):
    def links_fail():
        stripe.link_error = RuntimeError("Stripe is down")
    stripe.during = lambda: (case.post(), links_fail())
    with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError):
        case.post()
    assert case.row()["stripe_connect_account_id"] == "acct_2" and len(case.audits) == 1
    assert "connect onboarding left Stripe account acct_1 unused" in caplog.text


@pytest.mark.parametrize("empty", ["missing", None, ""])
@pytest.mark.parametrize("target", kyc.TARGETS, ids=lambda t: t["kind"])
def test_the_first_update_for_a_row_with_no_account_still_applies(monkeypatch, target, empty):
    K._capture_audit(monkeypatch)
    db = K._DB()
    row = {"id": "row-1", **({} if empty == "missing" else {"stripe_connect_account_id": empty})}
    db[target["collection"]].rows.append(row)
    account = K._account(id="acct_1", metadata={target["metadata_key"]: "row-1"})
    assert asyncio.run(kyc.apply_account_update(db, account, now=K.NOW))["stripe_status"] == kyc.ELIGIBLE
    assert row["payout_eligibility"]["status"] == kyc.ELIGIBLE


@pytest.mark.parametrize("target", kyc.TARGETS, ids=lambda t: t["kind"])
def test_an_update_read_before_another_account_is_saved_writes_nothing(monkeypatch, target):
    audits, db = K._capture_audit(monkeypatch), K._DB()
    coll, row = db[target["collection"]], {"id": "row-1", "stripe_connect_account_id": None}
    coll.rows.append(row)
    update, saved = coll.update_one, kyc.initial_eligibility(K.NOW)

    async def update_one(query, change, upsert=False):
        if row["stripe_connect_account_id"] is None:  # the other request's save lands between the read and this write
            row.update(stripe_connect_account_id="acct_2", payout_eligibility=copy.deepcopy(saved))
        return await update(query, change, upsert=upsert)
    monkeypatch.setattr(coll, "update_one", update_one)
    account = K._account(id="acct_1", metadata={target["metadata_key"]: "row-1"}, requirements=DUE)
    assert asyncio.run(kyc.apply_account_update(db, account, now=K.NOW)) is None
    assert row == {"id": "row-1", "stripe_connect_account_id": "acct_2", "payout_eligibility": saved}
    assert audits == [] and db.notifications.rows == []


def test_a_row_deleted_meanwhile_is_refused_and_no_link_is_made(monkeypatch, stripe):
    K._capture_audit(monkeypatch)
    db = K._DB()  # the person is signed in, but their row is gone
    r = K._client(build_provider_router, K.VET, db).post("/api/service-provider/connect/onboarding-link")
    assert r.status_code == 409 and r.json()["detail"] == "Payout onboarding could not be started. Try again."
    assert stripe.links == [] and db.users.rows == []


def test_a_barn_row_made_by_the_other_request_meanwhile_is_used(monkeypatch, stripe):
    K._capture_audit(monkeypatch)
    db = K._DB()
    update = db.barns.update_one

    async def update_one(query, change, upsert=False):
        if upsert:  # what MongoDB answers when the other request's row has just taken the fixed _id
            assert change == {"$setOnInsert": {"_id": "connect-onboarding:barn-1"}} and query == {"id": "barn-1"}
            db.barns.rows.append({"id": "barn-1", "stripe_connect_account_id": "acct_other"})
            raise DuplicateKeyError("E11000 duplicate key")
        return await update(query, change)
    monkeypatch.setattr(db.barns, "update_one", update_one)
    r = B._billing_client(B._admin(), db)[0].post("/api/billing/connect/onboarding-link")
    assert r.status_code == 200 and r.json()["stripe_connect_account_id"] == "acct_other"
    assert len(db.barns.rows) == 1 and stripe.links == [("acct_other", "account_onboarding")]


# ---------------------------------------------------------------------------
# On a real MongoDB

@pytest.mark.requires_mongo
@pytest.mark.parametrize("start", ["no_row", "no_row_unique_id", "no_account", "null", "empty", "row_made_then_stopped"])
def test_on_mongodb_two_barn_requests_at_once_end_with_one_row_and_one_account(_require_mongo, monkeypatch, stripe, start):
    audits, real, waiting = K._capture_audit(monkeypatch), AsyncIOMotorCollection.update_one, []

    async def update_one(self, query, change, *args, **kwargs):
        if self.name == "barns" and kwargs.get("upsert"):  # both have read the barn before either writes
            waiting.append(asyncio.get_running_loop().create_future())
            if len(waiting) == 2:
                for other in waiting:
                    other.set_result(None)
            await waiting[len(waiting) - 1]
        return await real(self, query, change, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)

    async def check(db):
        async def admin():
            return B._admin()
        app = FastAPI()
        app.include_router(B.build_billing_router(db=db, get_current_user=admin, list_collection=B._list_collection,
                                                  clean=B.clean, new_id=B.new_id), prefix="/api")
        if start == "no_row_unique_id":  # some saves make this index the first time they run
            await db.barns.create_index([("id", 1)], unique=True)
        if not start.startswith("no_row"):
            # row_made_then_stopped: an earlier request made the barn's row and stopped before saving its account
            fixed = {"_id": "connect-onboarding:barn-1"} if start == "row_made_then_stopped" else {}
            await db.barns.insert_one({**fixed, "id": "barn-1", "name": "Willow Creek", **(
                {"null": {"stripe_connect_account_id": None}, "empty": {"stripe_connect_account_id": ""}}.get(start, {}))})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for _ in range(8 if start.startswith("no_row") else 1):
                waiting.clear(), audits.clear(), stripe.made.clear()
                answers = await asyncio.gather(*(client.post("/api/billing/connect/onboarding-link") for _ in range(2)))
                assert [r.status_code for r in answers] == [200, 200], [r.text for r in answers]
                rows = await db.barns.find({}).to_list(None)
                assert len(rows) == 1 and len(stripe.made) == 2
                kept = rows[0]["stripe_connect_account_id"]
                assert {r.json()["stripe_connect_account_id"] for r in answers} == {kept}
                unused = [a["metadata"]["unused_stripe_account_id"] for a in audits if "unused_stripe_account_id" in a["metadata"]]
                assert sorted([kept, *unused]) == ["acct_1", "acct_2"]
                if start.startswith("no_row"):
                    assert rows[0]["_id"] == "connect-onboarding:barn-1"
                    await db.barns.delete_many({})
                else:
                    assert rows[0]["name"] == "Willow Creek"

    run_db(check)


@pytest.mark.requires_mongo
def test_on_mongodb_the_later_account_never_lands_on_a_second_row_for_the_same_barn(_require_mongo, monkeypatch):
    K._capture_audit(monkeypatch)

    async def check(db):
        await db.barns.insert_many([{"id": "barn-1", "name": "read"}, {"id": "barn-1", "name": "never read"}])
        row, unused = await kyc.save_new_account(db.barns, "barn-1", "acct_1", {})
        assert (row["stripe_connect_account_id"], unused) == ("acct_1", None)
        row, unused = await kyc.save_new_account(db.barns, "barn-1", "acct_2", {})
        assert (row["stripe_connect_account_id"], unused) == ("acct_1", "acct_2")
        assert await db.barns.count_documents({"stripe_connect_account_id": "acct_2"}) == 0
        assert await kyc.apply_account_update(
            db, K._account(id="acct_2", metadata={"equinesync_barn_id": "barn-1"}), now=K.NOW) is None

    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("start", ["missing", "null"])
def test_on_mongodb_a_first_update_applies_and_another_accounts_does_not(_require_mongo, monkeypatch, start):
    K._capture_audit(monkeypatch)

    async def check(db):
        await db.barns.insert_one({"id": "barn-1", **({} if start == "missing" else {"stripe_connect_account_id": None})})

        def account(name):
            return K._account(id=name, metadata={"equinesync_barn_id": "barn-1"})
        assert (await kyc.apply_account_update(db, account("acct_1"), now=K.NOW))["stripe_status"] == kyc.ELIGIBLE
        await db.barns.update_one({"id": "barn-1"}, {"$set": {"stripe_connect_account_id": "acct_2"}})
        before = await db.barns.find_one({"id": "barn-1"})
        assert await kyc.apply_account_update(db, account("acct_1"), now=K.NOW) is None
        assert await db.barns.find_one({"id": "barn-1"}) == before

    run_db(check)
