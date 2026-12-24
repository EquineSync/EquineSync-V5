"""FF-34-R004 PR 1 (item 6 on #1670): a transfer waiting for the payer's answer names who would receive the credit.

The lead's answer (7899468255, option 1): accepting moves the payer's credit to someone, so the payer must see who.
GET /billing/barn-credit-transfers adds the recipient's name, read when the payer reads the list (not when the barn
proposed it), the name only: no email or other account field. An empty name is None, and the screen says "another
person at this barn". It stays behind barn_credit, like every route here, and a transfer is still the payer's alone.

Real loopback routes and Mongo, the harness of test_barn_credit.py.
"""
import asyncio

from tests.test_barn_credit import _seed_credit, _transfer
from tests.test_financial_allocation_and_disclosure import invoice
from tests.test_trainer_billing_authority import scenario

PROPOSE = "/api/invoices/invoice/barn-credit-transfers"
MINE = "/api/billing/barn-credit-transfers"
# The transfer view as it was before this change, and the one key it adds for the payer.
VIEW_KEYS = {"id", "barn_id", "payer_user_id", "recipient_user_id", "amount_cents", "reason", "status", "proposed_at",
             "expires_at", "decided_at"}


async def _proposed(c, db, actors, holder, *, name="Jordan Guardian"):
    await db.invoices.insert_one(invoice(total=100))
    await _seed_credit(db)
    await db.users.update_one({"id": "guardian"}, {"$set": {"full_name": name, "email": "guardian@example.invalid",
                                                            "phone": "+15555550100"}})
    holder["actor"] = actors["facility"]
    proposed = await c.post(PROPOSE, json=_transfer())
    assert proposed.status_code == 200, proposed.text
    return proposed.json()


def test_the_payer_sees_who_would_receive_the_credit_and_nothing_else_about_them(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _proposed(c, db, actors, holder)
        holder["actor"] = actors["payer"]
        [row] = (await c.get(MINE)).json()["transfers"]
        assert row["recipient_name"] == "Jordan Guardian"
        assert set(row) == VIEW_KEYS | {"recipient_name"}      # the name only: no email, phone or other user field
        assert "guardian@example.invalid" not in str(row) and "+15555550100" not in str(row)
    asyncio.run(scenario(run, monkeypatch))


def test_the_name_is_the_one_the_recipient_has_when_the_payer_reads_it(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _proposed(c, db, actors, holder)
        await db.users.update_one({"id": "guardian"}, {"$set": {"full_name": "Jordan Smith"}})
        holder["actor"] = actors["payer"]
        [row] = (await c.get(MINE)).json()["transfers"]
        assert row["recipient_name"] == "Jordan Smith"
    asyncio.run(scenario(run, monkeypatch))


def test_an_empty_or_missing_name_is_none_so_the_screen_says_another_person(monkeypatch):
    for name in ("", "   ", None):
        async def run(c, db, actors, holder, name=name):
            monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
            await _proposed(c, db, actors, holder, name="placeholder")
            if name is None:
                await db.users.update_one({"id": "guardian"}, {"$unset": {"full_name": ""}})
            else:
                await db.users.update_one({"id": "guardian"}, {"$set": {"full_name": name}})
            holder["actor"] = actors["payer"]
            [row] = (await c.get(MINE)).json()["transfers"]
            assert "recipient_name" in row and row["recipient_name"] is None, (name, row)
        asyncio.run(scenario(run, monkeypatch))


def test_a_transfer_is_still_the_payers_alone_to_read_and_to_answer(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        tid = (await _proposed(c, db, actors, holder))["id"]
        for who in ("guardian", "groom", "facility"):
            holder["actor"] = actors[who]
            assert (await c.get(MINE)).json()["transfers"] == [], who
            answer = await c.post(f"{MINE}/{tid}/accept", json={"confirmed": True})
            assert answer.status_code == 404, (who, answer.text)
        holder["actor"] = actors["payer"]
        assert [t["id"] for t in (await c.get(MINE)).json()["transfers"]] == [tid]
    asyncio.run(scenario(run, monkeypatch))


def test_switched_off_the_named_list_is_absent(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _proposed(c, db, actors, holder)
        monkeypatch.setenv("FINANCE_FEATURES", "")
        holder["actor"] = actors["payer"]
        assert (await c.get(MINE)).status_code == 404
    asyncio.run(scenario(run, monkeypatch))


def test_the_barns_own_answers_keep_the_view_they_had(monkeypatch):
    """Only the payer's list gains the name: the propose and answer routes return the view as it was."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        proposed = await _proposed(c, db, actors, holder)
        assert set(proposed) == VIEW_KEYS
        holder["actor"] = actors["payer"]
        accepted = await c.post(f"{MINE}/{proposed['id']}/accept", json={"confirmed": True})
        assert accepted.status_code == 200, accepted.text
        assert set(accepted.json()) == VIEW_KEYS
    asyncio.run(scenario(run, monkeypatch))


def test_a_deleted_or_unreadable_recipient_is_never_named(monkeypatch):
    """A deleted account keeps a placeholder name ("Deleted User"), and a stored name may not be text: neither is shown
    as the person, and neither fails the list."""
    for change in ({"account_status": "deleted", "full_name": "Deleted User"}, {"full_name": 12345},
                   {"full_name": {"first": "Jordan"}}):
        async def run(c, db, actors, holder, change=change):
            monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
            await _proposed(c, db, actors, holder)
            await db.users.update_one({"id": "guardian"}, {"$set": change})
            holder["actor"] = actors["payer"]
            listed = await c.get(MINE)
            assert listed.status_code == 200, (change, listed.text)
            [row] = listed.json()["transfers"]
            assert row["recipient_name"] is None, (change, row)
        asyncio.run(scenario(run, monkeypatch))


def test_the_payers_notice_opens_my_bills_where_the_answer_is_given(monkeypatch):
    """The card that answers a transfer is on My Bills, which a payer can open; /billing is the barn's own page."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        tid = (await _proposed(c, db, actors, holder))["id"]
        notice = await db.notifications.find_one({"user_id": "payer", "event_id": tid}, {"_id": 0})
        assert notice["link"] == "/my-bills", notice
    asyncio.run(scenario(run, monkeypatch))
