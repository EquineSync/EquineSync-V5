"""The automatic monthly pass tells a barn's managers it has no time zone, once, and never holds an invoice.

Off unless TRAINING_FEATURES names zone_notice, because it messages real managers.

An invoice issued with no zone can't show overdue status, even if a zone is set later, and this pass has no review step
where the screen's warning would be read. Real app and MongoDB, run on the app's own loop.
"""
from __future__ import annotations

import asyncio
import time
from datetime import date
from functools import partial

import pytest
from fastapi import HTTPException

import routes.recurring_charges as recurring
from core import barn_members, in_app_notices, invoice_aging
from test_lesson_booking_requests import BARN, db  # noqa: F401 (shared fixtures)

EVENT = "barn.zone_missing_for_invoices"
DAY = date(2026, 3, 10)


def run_pass(client):
    return client.portal.call(partial(recurring.run_daily_recurring_automation, None, today=DAY))


def notices(database):
    return list(database.notifications.find({"event_type": EVENT}))


def settings(database, barn=BARN):
    return database.barns.find_one({"id": barn}).get("billing_settings") or {}


@pytest.fixture(autouse=True)
def switched_on(db, monkeypatch):  # noqa: F811 (after db, which sets the same variable)
    monkeypatch.setenv("TRAINING_FEATURES", "zone_notice")


@pytest.fixture(autouse=True)
def real_pass(client):
    """Whichever test built the router last owns the pass, and some build it on a fake store. This one is the app's."""
    import server
    kept = dict(recurring._AUTOMATION)
    recurring.build_router(db=server.db, get_current_user=server.get_current_user, clean=server.clean, new_id=server.new_id)
    yield
    recurring._AUTOMATION.update(kept)


def manager(database, user_id, role, barn=BARN):
    database.users.insert_one({"id": user_id, "email": f"{user_id}@example.test", "full_name": user_id, "role": role, "barn_id": barn,
                               "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})


@pytest.fixture
def no_zone(db):  # noqa: F811
    db.barns.update_one({"id": BARN}, {"$set": {"billing_settings": {"auto_generate_monthly": True}}, "$unset": {"timezone": ""}})
    return db


def test_the_managers_are_told_once_and_can_act_on_it(client, no_zone):
    assert run_pass(client)["errors"] == 0
    rows = notices(no_zone)
    assert [r["user_id"] for r in rows] == ["manager_br"], "a manager of this barn, and nobody else on it"
    row = rows[0]
    assert (row["barn_id"], row["category"], row["link"], row["read_at"]) == (BARN, "billing", "/settings", None)
    assert "time zone" in row["title"] and "overdue" in row["summary"]
    run_pass(client)
    assert len(notices(no_zone)) == 1


def test_off_it_reads_and_writes_nothing_and_turning_it_on_tells_the_barn(client, no_zone, monkeypatch):
    real_basis, real_members, reads = invoice_aging.current_basis, barn_members.member_ids, []

    async def basis(*args, **kwargs):
        reads.append("basis")
        return await real_basis(*args, **kwargs)

    async def members(*args, **kwargs):
        reads.append("members")
        return await real_members(*args, **kwargs)

    monkeypatch.setattr(invoice_aging, "current_basis", basis)
    monkeypatch.setattr(barn_members, "member_ids", members)
    monkeypatch.delenv("TRAINING_FEATURES")
    assert run_pass(client)["barns"] == 1
    assert notices(no_zone) == [] and "zone_notice_at" not in settings(no_zone)
    assert reads == ["basis"], "only the invoice run's own read: the notice asks nothing while off"
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,practice")
    run_pass(client)
    assert notices(no_zone) == []
    monkeypatch.setenv("TRAINING_FEATURES", "zone_notice")
    run_pass(client)
    assert [r["user_id"] for r in notices(no_zone)] == ["manager_br"]


def test_everyone_who_can_set_the_zone_is_told(client, no_zone):
    manager(no_zone, "the_admin", "admin")
    manager(no_zone, "the_owner", "barn_owner")
    run_pass(client)
    assert sorted(r["user_id"] for r in notices(no_zone)) == ["manager_br", "the_admin", "the_owner"]


def test_a_manager_here_by_membership_is_told_and_the_notice_names_the_barn(client, no_zone):
    no_zone.barns.insert_one({"id": "barn_home", "name": "Home", "status": "active"})
    manager(no_zone, "away_mgr", "trainer", barn="barn_home")
    no_zone.account_memberships.insert_one({"id": "m_away", "user_id": "away_mgr", "barn_id": BARN, "role": "barn_manager",
                                            "membership_status": "active", "account_type": "facility", "source": "invitation"})
    run_pass(client)
    row = next(r for r in notices(no_zone) if r["user_id"] == "away_mgr")
    assert row["title"].startswith("BR: ")


def test_it_is_once_per_barn_so_a_manager_who_joins_later_isn_t_told_again(client, no_zone):
    run_pass(client)
    assert settings(no_zone).get("zone_notice_at")
    no_zone.users.update_one({"id": "trainer_2"}, {"$set": {"role": "barn_manager"}})
    run_pass(client)
    assert [r["user_id"] for r in notices(no_zone)] == ["manager_br"]


def test_a_pass_that_stopped_before_its_mark_tells_nobody_twice(client, no_zone):
    run_pass(client)
    no_zone.barns.update_one({"id": BARN}, {"$unset": {"billing_settings.zone_notice_at": ""}})
    run_pass(client)
    assert len(notices(no_zone)) == 1
    assert settings(no_zone).get("zone_notice_at"), "a row already there counts as told, so the barn is marked again"


def test_the_pass_keeps_its_own_record_beside_the_notice(client, no_zone):
    run_pass(client)
    kept = settings(no_zone)
    assert kept["auto_generate_monthly"] is True and kept["last_auto_run"]["period"] == "2026-03" and kept["zone_notice_at"]


def test_a_barn_with_a_zone_hears_nothing(client, db):  # noqa: F811
    db.barns.update_one({"id": BARN}, {"$set": {"billing_settings": {"auto_generate_monthly": True}}})
    run_pass(client)
    assert notices(db) == [] and "zone_notice_at" not in settings(db)


def test_a_barn_that_didn_t_turn_the_pass_on_hears_nothing(client, db):  # noqa: F811
    db.barns.update_one({"id": BARN}, {"$unset": {"timezone": ""}})
    run_pass(client)
    assert notices(db) == []


def test_a_private_workspace_has_no_clock_to_set_and_hears_nothing(client, db):  # noqa: F811
    barn = "acct_owner_someone"
    db.barns.insert_one({"id": barn, "name": "Own", "status": "active", "billing_settings": {"auto_generate_monthly": True}})
    db.users.update_one({"id": "manager_br"}, {"$set": {"barn_id": barn}})
    run_pass(client)
    assert notices(db) == [] and "zone_notice_at" not in settings(db, barn)


def test_a_notice_that_can_t_be_sent_never_holds_the_pass_and_is_tried_again(client, no_zone, monkeypatch):
    async def down(*args, **kwargs):
        raise RuntimeError("no notices today")

    with monkeypatch.context() as broken:
        broken.setattr(in_app_notices, "update_one", down)
        result = run_pass(client)
    assert (result["barns"], result["errors"]) == (1, 0)
    assert settings(no_zone)["last_auto_run"]["period"] == "2026-03", "the invoices step ran"
    assert notices(no_zone) == [] and "zone_notice_at" not in settings(no_zone)
    run_pass(client)
    assert len(notices(no_zone)) == 1


def test_the_invoices_run_before_the_notice(client, no_zone, monkeypatch):
    seen = []
    real = barn_members.member_ids

    async def watching(*args, **kwargs):
        seen.append(settings(no_zone).get("last_auto_run"))
        return await real(*args, **kwargs)

    monkeypatch.setattr(barn_members, "member_ids", watching)
    run_pass(client)
    assert seen and seen[0]["period"] == "2026-03"


def test_a_stuck_lookup_can_t_hold_the_pass(client, no_zone, monkeypatch):
    async def stuck(*args, **kwargs):
        await asyncio.sleep(3)
        return []

    monkeypatch.setattr(barn_members, "member_ids", stuck)
    monkeypatch.setattr(recurring, "_ZONE_NOTICE_SECONDS", 0.05)
    started = time.monotonic()
    assert run_pass(client)["barns"] == 1
    assert time.monotonic() - started < 2


def test_a_barn_whose_run_failed_still_hears(client, no_zone, monkeypatch):
    real, calls = invoice_aging.current_basis, []

    async def fails_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the run stops here")
        return await real(*args, **kwargs)

    monkeypatch.setattr(invoice_aging, "current_basis", fails_once)
    assert run_pass(client)["errors"] == 1
    assert len(notices(no_zone)) == 1


def test_a_store_that_can_t_answer_about_the_zone_doesn_t_stop_the_pass(client, no_zone, monkeypatch):
    async def down(*args, **kwargs):
        raise HTTPException(503, "The facility timezone could not be checked.")

    monkeypatch.setattr(invoice_aging, "current_basis", down)
    assert run_pass(client)["errors"] == 1
    assert notices(no_zone) == []


def test_a_notice_held_for_everyone_doesn_t_mark_the_barn_told(client, no_zone, monkeypatch):
    class Held:
        held = True

    async def held(*args, **kwargs):
        return Held()

    monkeypatch.setattr(in_app_notices, "update_one", held)
    run_pass(client)
    assert "zone_notice_at" not in settings(no_zone)


def test_a_recipient_lookup_that_fails_never_holds_the_pass(client, no_zone, monkeypatch):
    async def down(*args, **kwargs):
        raise RuntimeError("no members today")

    monkeypatch.setattr(barn_members, "member_ids", down)
    assert run_pass(client)["barns"] == 1


def test_a_barn_with_nobody_to_tell_is_tried_again_when_someone_arrives(client, no_zone):
    no_zone.users.update_one({"id": "manager_br"}, {"$set": {"role": "trainer"}})
    run_pass(client)
    assert notices(no_zone) == [] and "zone_notice_at" not in settings(no_zone)
    no_zone.users.update_one({"id": "manager_br"}, {"$set": {"role": "barn_manager"}})
    run_pass(client)
    assert [r["user_id"] for r in notices(no_zone)] == ["manager_br"]


def test_the_notice_s_link_is_a_real_screen():
    from pathlib import Path
    app = (Path(__file__).resolve().parents[2] / "frontend/src/App.js").read_text()
    assert '<Route path="/settings" element={permit(<Settings />' in app
