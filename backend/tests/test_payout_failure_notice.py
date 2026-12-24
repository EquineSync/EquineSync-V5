"""FF-33-R007 PR 2 (item 17 on #1670): a failed payout tells the payee in the app and raises an admin alert.

Q13 on #1670 (7093829558): "an in-app notice to the payee, plus an admin alert"; new charges are not blocked (checkout
already refuses while payouts are disabled). The readings this is built on are posted on #1670 (8031184504):
- Who is told: the people the step-up notice tells (core/provider_kyc.recipients_for): the provider, the practice's
  representative (or else its owners), the barn's admins, owners and managers. Once for each payout and person,
  whichever of the three Connect webhooks delivers the event, and however often.
- Only Stripe's ``payout.failed`` event tells. An operator's backfill of old payouts records them quietly.
- The notice is a ``billing`` one (C77's account-and-billing rule applies to it).
- The alert (``provider_payout_failed``) lists a payee while it has a failed payout newer than its last paid one, so it
  ends by itself once a later payout is paid. Billing admins see it too.
- Behind FINANCE_FEATURES=payout_failure_notice. Off, nobody is told and nothing is listed; payouts are recorded as
  before.

The real app over a real MongoDB; the webhooks take unsigned events where no signing secret is set (outside
production), as test_provider_payouts does.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

import pytest

from core.auth import hash_pwd
from core.mongo import mongo_client_kwargs
from privileged_session_support import establish_privileged_session

WEBHOOKS = ("/api/webhook/stripe-provider-payments", "/api/webhook/stripe-barn-invoices",
            "/api/webhook/stripe-trainer-packages")
PROVIDER_WEBHOOK = WEBHOOKS[0]
SECRETS = ("STRIPE_PROVIDER_WEBHOOK_SECRET", "STRIPE_PROVIDER_CONNECT_WEBHOOK_SECRET",
           "STRIPE_BARN_INVOICE_WEBHOOK_SECRET", "STRIPE_BARN_INVOICE_CONNECT_WEBHOOK_SECRET",
           "STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", "STRIPE_TRAINER_PACKAGE_CONNECT_WEBHOOK_SECRET")
SWITCH = "payout_failure_notice"
EVENT_TYPE = "provider.payout.failed"
KEY = "provider_payout_failed"
TITLE = "Payout Failed"
VET_ACCOUNT, PRACTICE_ACCOUNT, BARN_ACCOUNT = "acct_vet", "acct_practice", "acct_barn"


def words(*, amount="$24.63", where="Provider > Payments", name=None):
    prefix = f"{name}: " if name else ""
    return f"{prefix}Stripe could not send a payout of {amount}. Open {where} to check your payout details."


def _ts(year, month, day):
    return int(datetime(year, month, day, tzinfo=timezone.utc).timestamp())


def _iso(stamp):
    return datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat()


def payout_event(event_id, event_type, *, account=VET_ACCOUNT, payout_id="po_1", created=None, **obj):
    body = {"id": payout_id, "object": "payout", "amount": 2463, "currency": "usd", "status": "pending",
            "arrival_date": _ts(2026, 12, 2), "created": created or _ts(2026, 12, 1), "method": "standard",
            "type": "bank_account", "automatic": True, "destination": {"object": "bank_account", "last4": "6789"}}
    body.update(obj)
    return {"id": event_id, "type": event_type, "account": account, "data": {"object": body}}


def failed(event_id, **changes):
    return payout_event(event_id, "payout.failed", status="failed", failure_code="account_closed",
                        failure_message="The bank account has been closed.", **changes)


def paid(event_id, **changes):
    return payout_event(event_id, "payout.paid", status="paid", **changes)


@pytest.fixture
def on(monkeypatch):
    for name in SECRETS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FINANCE_FEATURES", SWITCH)


def _person(db, user_id, role, **extra):
    db.users.insert_one({"id": user_id, "email": f"{user_id}@example.com", "full_name": user_id.title(), "role": role,
                         "password_hash": hash_pwd("securepass1"), "email_verified": True, **extra})


def _vet(db):
    _person(db, "vet-1", "vet", stripe_connect_account_id=VET_ACCOUNT, stripe_connect_status="active")


def _practice(db):
    _person(db, "rep-1", "vet")
    db.provider_practices.insert_one({"id": "practice-1", "name": "Valley Equine",
                                      "stripe_connect_account_id": PRACTICE_ACCOUNT,
                                      "authorized_representative": {"user_id": "rep-1"}})


def _barn(db):
    db.barns.insert_one({"id": "barn-1", "name": "Oak Hill", "stripe_connect_account_id": BARN_ACCOUNT})
    _person(db, "owner-1", "barn_owner", barn_id="barn-1")
    _person(db, "manager-1", "barn_manager", barn_id="barn-1")
    _person(db, "rider-1", "rider", barn_id="barn-1")


def told(db, user_id=None):
    query = {"event_type": EVENT_TYPE, **({"user_id": user_id} if user_id else {})}
    return list(db.notifications.find(query, {"_id": 0}))


def deliver(client, event, webhook=PROVIDER_WEBHOOK):
    answer = client.post(webhook, json=event)
    assert answer.status_code == 200, answer.text
    return answer.json()


def alerts(client, db, platform_role="super_admin"):
    """This kind's rows of the admin Alerts tab, as the admin page reads them."""
    admin_id = f"plat_{uuid.uuid4().hex[:8]}"
    db.users.insert_one({"id": admin_id, "email": f"{admin_id}@example.com", "full_name": "Platform", "role": "admin",
                         "platform_role": platform_role, "barn_id": None, "password_hash": hash_pwd("securepass1"),
                         "email_verified": True})
    token = establish_privileged_session(db, admin_id)
    answer = client.get("/api/admin/portal/alerts", headers={"Authorization": f"Bearer {token}"})
    assert answer.status_code == 200, answer.text
    return [row for row in answer.json()["items"] if row["key"] == KEY]


def on_motor(mongo_url, db_name, scenario):
    """Run ``scenario(db)`` on a Motor handle to the app's database, for calls no route makes. Their audit rows go
    there too, and the app's own handle is put back afterwards."""
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import audit

    async def go():
        motor = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
        app_handle, audit.db = audit.db, motor[db_name]
        try:
            return await scenario(motor[db_name])
        finally:
            audit.db = app_handle
            motor.close()
    return asyncio.run(go())


# --- the payee's notice -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("webhook", WEBHOOKS)
def test_a_failed_payout_tells_the_provider_once_in_the_app(client, isolated_app_database, on, webhook):
    db = isolated_app_database
    _vet(db)
    deliver(client, payout_event("evt_created", "payout.created"), webhook)
    assert told(db) == []                                   # a payout on its way tells nobody

    deliver(client, failed("evt_failed"), webhook)
    [notice] = told(db)
    assert notice["user_id"] == "vet-1" and notice["title"] == TITLE and notice["summary"] == words()
    assert notice["category"] == "billing" and notice["event_id"] == "po_1" and notice["read_at"] is None
    assert db.provider_payouts.find_one({"id": "po_1"})["status"] == "failed"   # recorded as before

    # Stripe sends a connected account's event to every subscribed endpoint, and again when one does not answer:
    # the person is told once.
    for again in WEBHOOKS:
        client.post(again, json=failed("evt_failed"))
    assert len(told(db)) == 1


def test_a_practice_tells_its_representative_and_a_barn_its_managers_each_named(client, isolated_app_database, on):
    db = isolated_app_database
    _practice(db)
    _barn(db)
    deliver(client, failed("evt_practice", account=PRACTICE_ACCOUNT, payout_id="po_practice"))
    deliver(client, failed("evt_barn", account=BARN_ACCOUNT, payout_id="po_barn"), WEBHOOKS[1])

    [rep] = told(db, "rep-1")
    assert rep["summary"] == words(name="Valley Equine", where="Provider > Payments > Practice")
    for person in ("owner-1", "manager-1"):
        [notice] = told(db, person)
        assert notice["summary"] == words(name="Oak Hill", where="Billing > Payouts") and notice["event_id"] == "po_barn"
    assert told(db, "rider-1") == []                         # only the people who may run the barn's payouts
    assert len(told(db)) == 3


def test_the_words_give_the_amount_in_its_currency_and_never_a_stripe_id(client, isolated_app_database, on):
    db = isolated_app_database
    _vet(db)
    deliver(client, failed("evt_large", payout_id="po_large", amount=120000, destination="ba_hidden"))
    deliver(client, failed("evt_small", payout_id="po_small", amount=5))
    deliver(client, failed("evt_eur", payout_id="po_eur", amount=990, currency="eur"))
    deliver(client, failed("evt_jpy", payout_id="po_jpy", amount=1000, currency="jpy"))   # yen have no cents
    by_payout = {row["event_id"]: row["summary"] for row in told(db)}
    assert by_payout == {"po_large": words(amount="$1,200.00"), "po_small": words(amount="$0.05"),
                         "po_eur": words(amount="9.90 EUR"), "po_jpy": words(amount="1,000 JPY")}
    assert not any("ba_" in summary or "6789" in summary for summary in by_payout.values())


def test_the_notice_opens_the_billing_page_as_the_step_up_notice_does(client, isolated_app_database, on):
    from core.notification_links import link_for
    db = isolated_app_database
    _vet(db)
    deliver(client, failed("evt_failed"))
    [notice] = told(db)
    assert link_for(notice, db.users.find_one({"id": "vet-1"}, {"_id": 0})) == ("/billing", "Open billing")


def test_a_delivery_stopped_part_way_through_the_people_tells_each_once_on_the_retry(client, isolated_app_database, on,
                                                                                     monkeypatch):
    from core import in_app_notices
    db = isolated_app_database
    _barn(db)
    real, calls = in_app_notices.update_one, []

    async def second_stops(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("the process stopped here")
        return await real(*args, **kwargs)
    monkeypatch.setattr(in_app_notices, "update_one", second_stops)
    event = failed("evt_barn", account=BARN_ACCOUNT, payout_id="po_barn")
    assert client.post(WEBHOOKS[1], json=event).status_code != 200               # Stripe will send it again
    assert len(told(db)) == 1                                                       # one of the two was told

    monkeypatch.setattr(in_app_notices, "update_one", real)
    deliver(client, event, WEBHOOKS[1])
    assert sorted(row["user_id"] for row in told(db)) == ["manager-1", "owner-1"]  # each once


def test_a_repeat_after_the_notice_is_written_does_no_more_work(client, isolated_app_database, on, monkeypatch):
    from core import payout_failure_notice as notice
    db = isolated_app_database
    _vet(db)
    deliver(client, failed("evt_failed"))
    calls = []
    real = notice.tell

    async def counted(*args, **kwargs):
        calls.append(kwargs["payout"]["id"])
        return await real(*args, **kwargs)
    monkeypatch.setattr(notice, "tell", counted)
    for webhook in WEBHOOKS:
        client.post(webhook, json=failed("evt_failed"))
    deliver(client, failed("evt_again"))              # another failed event of the same payout
    assert calls == [] and len(told(db)) == 1


def test_a_notice_only_guardians_got_is_audited_as_theirs(monkeypatch):
    from core import audit, in_app_notices
    from core import payout_failure_notice as notice
    rows = []

    async def record(**kwargs):
        rows.append(kwargs)

    async def update_one(db, filter, update, **kwargs):
        minor = update["$setOnInsert"]["user_id"] == "minor-1"
        return in_app_notices._Result(upserted_id="copy" if minor else "row", guardian_only=minor)
    monkeypatch.setattr(audit, "record", record)
    monkeypatch.setattr(in_app_notices, "update_one", update_one)
    target = {"kind": "barn", "where": "Billing > Payouts"}
    told_now = asyncio.run(notice.tell(None, payout={"id": "po_1", "amount_cents": 100, "currency": "usd"},
                                       target=target, owner={"id": "barn-1", "name": "Oak Hill"},
                                       recipients=[{"id": "owner-1"}, {"id": "minor-1"}],
                                       now=datetime(2026, 12, 1, tzinfo=timezone.utc)))
    assert told_now == 2
    [row] = rows
    assert row["metadata"]["recipient_user_ids"] == ["owner-1"]
    assert row["metadata"]["guardian_only_user_ids"] == ["minor-1"]


def test_each_failed_payout_tells_once_and_nothing_else_does(client, isolated_app_database, on):
    db = isolated_app_database
    _vet(db)
    deliver(client, paid("evt_paid", payout_id="po_paid"))
    deliver(client, payout_event("evt_canceled", "payout.canceled", payout_id="po_canceled", status="canceled"))
    assert told(db) == []
    deliver(client, failed("evt_1", payout_id="po_1"))
    deliver(client, failed("evt_2", payout_id="po_2"))
    # A later event of a payout that already failed (Stripe's own updates of the row) tells nobody again.
    deliver(client, payout_event("evt_late", "payout.updated", payout_id="po_1", status="failed"))
    # Only payout.failed tells: an update that already carries the failed status waits for it.
    deliver(client, payout_event("evt_early", "payout.updated", payout_id="po_3", status="failed"))
    assert sorted(row["event_id"] for row in told(db)) == ["po_1", "po_2"]
    deliver(client, failed("evt_3", payout_id="po_3"))
    assert sorted(row["event_id"] for row in told(db)) == ["po_1", "po_2", "po_3"]


def test_a_delivery_stopped_before_the_notice_is_finished_by_stripes_retry(client, isolated_app_database, on,
                                                                            monkeypatch):
    from core import payout_failure_notice as notice
    db = isolated_app_database
    _vet(db)
    real = notice.tell

    async def stops(*args, **kwargs):
        raise RuntimeError("the process stopped here")
    monkeypatch.setattr(notice, "tell", stops)
    assert client.post(PROVIDER_WEBHOOK, json=failed("evt_failed")).status_code != 200   # Stripe will send it again
    assert db.provider_payouts.find_one({"id": "po_1"})["status"] == "failed" and told(db) == []

    monkeypatch.setattr(notice, "tell", real)
    deliver(client, failed("evt_failed"))
    assert len(told(db)) == 1


def test_a_failed_payout_on_an_account_nobody_owns_tells_nobody(client, isolated_app_database, on):
    db = isolated_app_database
    _vet(db)
    deliver(client, failed("evt_stray", account="acct_nobody", payout_id="po_stray"))
    assert told(db) == [] and db.provider_payouts.find_one({"id": "po_stray"})["owner_id"] is None
    assert alerts(client, db) == []


def test_two_deliveries_at_once_tell_once(client, isolated_app_database, on, mongo_url):
    db = isolated_app_database
    _vet(db)

    async def scenario(motor_db):
        from core import provider_payouts as payouts
        event = failed("evt_race")
        await asyncio.gather(*(payouts.record_payout_event(motor_db, dict(event)) for _ in range(4)))
    on_motor(mongo_url, db.name, scenario)
    assert len(told(db)) == 1


def test_an_operator_backfill_records_old_failures_quietly(client, isolated_app_database, on, mongo_url):
    db = isolated_app_database
    _vet(db)

    async def scenario(motor_db):
        from core import provider_payouts as payouts
        return await payouts.record_listed_payouts(motor_db, VET_ACCOUNT, [failed("unused")["data"]["object"]])
    [recorded] = on_motor(mongo_url, db.name, scenario)
    assert recorded["status"] == "failed" and told(db) == []
    # The alert reads the rows, whoever recorded them: support still sees the payee has a failure.
    assert [row["count"] for row in alerts(client, db)] == [1]


def test_a_failed_payout_never_blocks_new_charges(client, isolated_app_database, on):
    from core import provider_kyc as kyc
    db = isolated_app_database
    _vet(db)
    deliver(client, failed("evt_failed"))
    assert told(db) and kyc.checkout_block_reason(db.users.find_one({"id": "vet-1"}, {"_id": 0})) is None


# --- the admin alert ----------------------------------------------------------------------------------------------

def test_the_alert_lists_a_payee_while_a_failure_is_newer_than_its_last_paid_payout(client, isolated_app_database, on):
    db = isolated_app_database
    _vet(db)
    _barn(db)
    day = {n: _ts(2026, 12, n) for n in range(1, 8)}
    deliver(client, paid("evt_1", payout_id="po_1", created=day[1]))
    deliver(client, failed("evt_2", payout_id="po_2", created=day[2]))
    deliver(client, failed("evt_3", payout_id="po_3", created=day[3]))
    deliver(client, failed("evt_barn", account=BARN_ACCOUNT, payout_id="po_barn", created=day[4]), WEBHOOKS[1])

    rows = {row["drill_in"]["admin_ref"] if row["drill_in"] else row["facility_id"]: row for row in alerts(client, db)}
    assert set(rows) == {"vet-1", "barn-1"}
    vet = rows["vet-1"]
    assert (vet["severity"], vet["count"], vet["facility_id"]) == ("warning", 2, None)
    assert (vet["oldest_at"], vet["newest_at"]) == (_iso(day[2]), _iso(day[3]))
    assert vet["drill_in"] == {"kind": "user", "admin_ref": "vet-1"}
    barn = rows["barn-1"]
    assert (barn["count"], barn["facility_name"], barn["drill_in"]) == (1, "Oak Hill", None)

    # Billing admins see it too.
    assert len(alerts(client, db, "billing_admin")) == 2

    # A later payout that is paid ends it by itself; one still on its way does not.
    deliver(client, payout_event("evt_5", "payout.created", payout_id="po_5", created=day[5]))
    assert {row["count"] for row in alerts(client, db) if row["drill_in"]} == {2}
    deliver(client, paid("evt_5_paid", payout_id="po_5", created=day[5]))
    assert [row["facility_id"] for row in alerts(client, db)] == ["barn-1"]

    # A failure after that is listed again, counted from the last paid payout.
    deliver(client, failed("evt_6", payout_id="po_6", created=day[6]))
    assert {row["count"] for row in alerts(client, db) if row["drill_in"]} == {1}


def test_a_payout_with_no_creation_time_is_placed_by_when_it_was_first_seen(client, isolated_app_database, on):
    db = isolated_app_database
    _vet(db)

    def row(payout_id, status, created, first_seen):
        db.provider_payouts.insert_one({"id": payout_id, "account_id": VET_ACCOUNT, "owner_kind": "individual",
                                        "owner_id": "vet-1", "status": status, "created": created,
                                        "first_seen_at": first_seen})
    row("po_paid_dec1", "paid", _iso(_ts(2026, 12, 1)), _iso(_ts(2026, 12, 1)))
    row("po_failed_dec5", "failed", _iso(_ts(2026, 12, 5)), _iso(_ts(2026, 12, 5)))
    row("po_paid_unknown", "paid", None, _iso(_ts(2026, 12, 10)))     # paid after the failure, by when it was seen
    assert alerts(client, db) == []


def test_the_alert_reads_the_payouts_in_two_queries_however_many_accounts(monkeypatch):
    from core import payout_failure_notice as notice
    calls = []

    class Rows:
        def __init__(self, rows):
            self.rows = rows

        async def to_list(self, length):
            return self.rows

    class Payouts:
        async def distinct(self, key, query):
            calls.append("distinct")
            return [f"acct_{n}" for n in range(50)]

        def aggregate(self, pipeline):
            calls.append("aggregate")
            return Rows([])

        def __getattr__(self, name):
            raise AssertionError(f"the alert read the payouts with {name}")
    asyncio.run(notice.failing_payees({notice.COLLECTION: Payouts()}))
    assert calls == ["distinct", "aggregate"]


def test_a_practice_is_named_in_its_alert(client, isolated_app_database, on):
    db = isolated_app_database
    _practice(db)
    deliver(client, failed("evt_practice", account=PRACTICE_ACCOUNT, payout_id="po_practice"))
    [row] = alerts(client, db)
    assert row["drill_in"] == {"kind": "practice", "admin_ref": "practice-1"} and row["count"] == 1


# --- switched off ---------------------------------------------------------------------------------------------------

def test_switched_off_nobody_is_told_and_nothing_is_listed(client, isolated_app_database, on, monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
    db = isolated_app_database
    _vet(db)
    deliver(client, failed("evt_failed"))
    assert db.provider_payouts.find_one({"id": "po_1"})["status"] == "failed"   # recorded as before
    assert told(db) == [] and db.notifications.count_documents({}) == 0
    assert alerts(client, db) == []
