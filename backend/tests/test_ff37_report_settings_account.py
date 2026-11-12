"""FF-37: a person's saved report settings (``report_settings``) follow their account (lead, 12 Nov 2026).

A setting holds a name the person typed and a report definition. With ``COMMS_FEATURES=report_settings`` on, deleting an
account would otherwise leave those rows behind, the personal download would omit them, and the deletion preview would
not mention them. So, whether or not the switch is on today:

* the personal download (core.account_lifecycle.export_user_data) lists the person's own settings, in every barn, by
  name and definition, never another person's and never the store key;
* deleting the account (anonymize_and_deactivate_user) removes them, in every barn, and leaves everyone else's;
* a removal that fails is stamped and finished by the hourly sweep (finish_removals_of_deleted_accounts), as the
  deletion preview promises; DELETION_PREVIEW lists them under "removed";
* switch off with nothing saved: no section, nothing to remove, nothing stamped. Settings saved while the switch was on
  are still exported and removed after it is turned off.

Real MongoDB; settings are saved through the real route (routes/report_exports.py), not seeded.
"""
import asyncio
import uuid
from decimal import Decimal

import httpx
import pytest
from bson.decimal128 import Decimal128
from fastapi import FastAPI

from core import account_lifecycle as al
from core import report_settings as rs
from core.mongo import mongo_client_kwargs

BARN, OTHER = "barn-rsa", "barn-rsa-other"
MANAGER = {"id": "mgr-rsa", "role": "barn_manager", "barn_id": BARN, "minor_status": "adult",
           "email": "mgr-rsa@example.test", "full_name": "Synthetic Manager"}
PEER = {**MANAGER, "id": "mgr-rsa-peer", "email": "peer-rsa@example.test"}
SETTING_FIELDS = {"id", "barn_id", "name", "definition", "created_at", "updated_at"}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient

    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)

    def run(scenario):
        state = {"user": MANAGER}

        async def current_user():
            return dict(state["user"])

        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_ff37_rsa_" + uuid.uuid4().hex]
            try:
                from routes.report_exports import build_router as exports_router
                app = FastAPI()
                app.include_router(exports_router(db=db, get_current_user=current_user), prefix="/api")
                for barn_id in (BARN, OTHER):
                    await db.barns.insert_one({"id": barn_id, "name": "Willow", "status": "active",
                                               "timezone": "America/Chicago"})
                for person in (MANAGER, PEER):
                    await db.users.insert_one({**person, "account_status": "active"})
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                             timeout=120) as api:
                    await scenario(db, api, state)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def save(api, state, user, name, **body):
    state["user"] = user
    r = await api.post("/api/reports/settings", json={"name": name, "family": "horse", **body})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def save_three(api, state):
    """The manager saves two settings in their barn and one after switching to another barn; a peer saves one."""
    mine = [await save(api, state, MANAGER, "Zebra reminders", view="summary", group_by="status"),
            await save(api, state, MANAGER, "alpha horses", period={"kind": "last_30_days"})]
    mine.append(await save(api, state, {**MANAGER, "barn_id": OTHER}, "Other barn", view="detail"))
    theirs = await save(api, state, PEER, "Zebra reminders")
    state["user"] = MANAGER
    return mine, theirs


async def user_row(db, person):
    return await db.users.find_one({"id": person["id"]}, {"_id": 0})


def test_the_personal_download_lists_the_persons_own_saved_settings_in_every_barn(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_settings")

    async def scenario(db, api, state):
        mine, theirs = await save_three(api, state)
        out = await al.export_user_data(db, await user_row(db, MANAGER))
        rows = out["report_settings"]
        assert sorted(r["id"] for r in rows) == sorted(mine) and theirs not in {r["id"] for r in rows}
        assert all(set(r) == SETTING_FIELDS for r in rows), rows  # no store key, lowered name or owner id
        # By barn, then by name as typed, ignoring case.
        expected = [(BARN, "alpha horses"), (BARN, "Zebra reminders"), (OTHER, "Other barn")]
        assert [(r["barn_id"], r["name"]) for r in rows] == expected
        assert rows[1]["definition"]["group_by"] == "status"
        assert rows[0]["definition"]["period"] == {"kind": "last_30_days"}
        assert out["cut_off"]["report_settings"] is False
        assert "saved report settings" in out["note"]
    on_mongo(scenario)


def test_a_cut_off_download_says_so(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_settings")
    monkeypatch.setattr(al, "EXPORT_CAP", 2)

    async def scenario(db, api, state):
        await save_three(api, state)
        out = await al.export_user_data(db, await user_row(db, MANAGER))
        assert out["cut_off"]["report_settings"] is True and len(out["report_settings"]) == 2
    on_mongo(scenario)


def test_deleting_the_account_removes_its_saved_settings_in_every_barn_and_no_one_elses(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_settings")

    async def scenario(db, api, state):
        _, theirs = await save_three(api, state)
        await al.anonymize_and_deactivate_user(db, await user_row(db, MANAGER), performed_by=MANAGER)
        assert await db.report_settings.count_documents({"owner_user_id": MANAGER["id"]}) == 0
        assert [r["id"] async for r in db.report_settings.find({}, {"_id": 0, "id": 1})] == [theirs]
        row = await user_row(db, MANAGER)
        assert row["account_status"] == "deleted" and not row.get("deletion_cleanup_incomplete")
        assert "report_settings" not in await al.export_user_data(db, row)
    on_mongo(scenario)


def test_the_deletion_preview_lists_saved_report_settings_as_removed():
    removed = next(s for s in al.DELETION_PREVIEW if s["kind"] == "removed")["items"]
    assert any("the report settings you saved" in line for line in removed), removed
    assert al.REPORT_SETTINGS_STEP in al._PERSONAL_LIST_STEPS  # the retry the preview promises covers them


class _FailingSettings:
    """The real database, except that removing report settings fails."""

    def __init__(self, real):
        self._real = real

    def __getitem__(self, name):
        return self._real[name]

    def __getattr__(self, name):
        real = getattr(self._real, name)
        if name != "report_settings":
            return real

        class _Failing:
            async def delete_many(self, *args, **kwargs):
                raise RuntimeError("synthetic database failure")

            def __getattr__(self, attr):
                return getattr(real, attr)
        return _Failing()


def test_a_failed_removal_is_stamped_and_finished_by_the_hourly_sweep(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_settings")

    async def scenario(db, api, state):
        _, theirs = await save_three(api, state)
        await al.anonymize_and_deactivate_user(_FailingSettings(db), await user_row(db, MANAGER), performed_by=MANAGER)
        stamped = await user_row(db, MANAGER)
        assert stamped["account_status"] == "deleted"
        assert stamped["deletion_cleanup_incomplete"] == [al.REPORT_SETTINGS_STEP]
        assert await db.report_settings.count_documents({"owner_user_id": MANAGER["id"]}) == 3

        dry = await al.finish_removals_of_deleted_accounts(db, apply=False)
        assert dry["accounts"] == 1 and dry["removed"] == 0
        done = await al.finish_removals_of_deleted_accounts(db)
        assert done["accounts"] == 1 and done["removed"] == 3 and done["failed"] == 0
        assert await db.report_settings.count_documents({"owner_user_id": MANAGER["id"]}) == 0
        assert not (await user_row(db, MANAGER)).get("deletion_cleanup_incomplete")
        assert [r["id"] async for r in db.report_settings.find({}, {"_id": 0, "id": 1})] == [theirs], "a live account's"

        # A setting a save racing the deletion wrote after it, with no step stamped, goes on the next pass too.
        await db.report_settings.insert_one({"id": "rset_raced", "owner_user_id": MANAGER["id"], "barn_id": BARN,
                                             "name": "Raced", "name_key": "raced", "definition": {"family": "horse"}})
        assert (await al.finish_removals_of_deleted_accounts(db))["removed"] == 1
        assert await db.report_settings.count_documents({"owner_user_id": MANAGER["id"]}) == 0
    on_mongo(scenario)


def test_switch_off_nothing_saved_nothing_exported_nothing_removed_nothing_stamped(on_mongo, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)

    async def scenario(db, api, state):
        refused = await api.post("/api/reports/settings", json={"name": "x", "family": "horse"})
        assert refused.status_code == 404
        assert await db.report_settings.count_documents({}) == 0
        out = await al.export_user_data(db, await user_row(db, MANAGER))
        assert "report_settings" not in out and out["cut_off"]["report_settings"] is False
        await al.anonymize_and_deactivate_user(db, await user_row(db, MANAGER), performed_by=MANAGER)
        assert (await user_row(db, MANAGER))["account_status"] == "deleted"
        assert not (await user_row(db, MANAGER)).get("deletion_cleanup_incomplete")
        assert (await al.finish_removals_of_deleted_accounts(db))["accounts"] == 0
    on_mongo(scenario)


def test_settings_saved_while_the_switch_was_on_still_follow_the_account_after_it_is_off(on_mongo, monkeypatch):
    async def scenario(db, api, state):
        monkeypatch.setenv("COMMS_FEATURES", "report_settings")
        mine, theirs = await save_three(api, state)
        monkeypatch.delenv("COMMS_FEATURES")
        assert (await api.get("/api/reports/settings")).status_code == 404  # off: no screen reads them
        out = await al.export_user_data(db, await user_row(db, MANAGER))
        assert sorted(r["id"] for r in out["report_settings"]) == sorted(mine)
        await al.anonymize_and_deactivate_user(db, await user_row(db, MANAGER), performed_by=MANAGER)
        assert [r["id"] async for r in db.report_settings.find({}, {"_id": 0, "id": 1})] == [theirs]
    on_mongo(scenario)


def test_summary_groups_order_numbers_as_numbers_then_text():
    """The low from the #1398 review: Summary labels were sorted as text, so 10 came before 2."""
    records = [{"n": 10}, {"n": 2}, {"n": "b"}, {"n": None}, {"n": 2}, {"n": "a"}, {"n": 1.5}, {"n": True}]
    defn = rs.Definition(view="summary", group_by="n")
    sheet = rs.summary_sheet("T", records, defn, ["n"], source_key="s", collection="c")
    # A yes/no is not a number: its cell reads "yes", sorted with the text.
    assert sheet.rows == [["1.5", 1], ["2", 2], ["10", 1], [rs.NOT_RECORDED, 1], ["a", 1], ["b", 1], ["yes", 1]]
    detail = rs.shape_rows(records, rs.Definition(view="detail", group_by="n"), "s", ["n"])
    assert [r["n"] for r in detail] == [1.5, 2, 2, 10, None, "a", "b", True]
    # A number kept as text or as a Decimal is still a number, in both views; NaN and infinity are not.
    mixed = [{"n": "10"}, {"n": Decimal("2")}, {"n": " 3 "}, {"n": float("nan")}, {"n": "1e3"}, {"n": Decimal128("12")}]
    assert [r["n"] for r in rs.shape_rows(mixed, rs.Definition(view="detail", group_by="n"), "s", ["n"])][:4] == [
        Decimal("2"), " 3 ", "10", Decimal128("12")]
    sheet = rs.summary_sheet("T", mixed, defn, ["n"], source_key="s", collection="c")
    assert [g for g, _ in sheet.rows][:4] == ["2", " 3 ", "10", "12"]
    # Exact, not through a float: past 2**53 a float makes neighbours equal, and a huge Decimal would read as infinity.
    big = [{"n": "-9007199254740992"}, {"n": "-9007199254740993"}, {"n": 2**53 + 1}, {"n": 2**53},
           {"n": Decimal("1e400")}, {"n": Decimal("sNaN")}]
    assert [r["n"] for r in rs.shape_rows(big, rs.Definition(view="detail", group_by="n"), "s", ["n"])][:5] == [
        "-9007199254740993", "-9007199254740992", 2**53, 2**53 + 1, Decimal("1e400")]
    labels = [g for g, _ in rs.summary_sheet("T", big[:4], defn, ["n"], source_key="s", collection="c").rows]
    assert labels == ["-9007199254740993", "-9007199254740992", str(2**53), str(2**53 + 1)]
    # A huge Decimal is still a number in Summary: after 2**53 (as text "1E+400" would come first), before any text.
    huge = [{"n": "zz"}, {"n": Decimal("1e400")}, {"n": Decimal("sNaN")}, {"n": 2**53}]
    labels = [g for g, _ in rs.summary_sheet("T", huge, defn, ["n"], source_key="s", collection="c").rows]
    assert labels == [str(2**53), "1E+400", "sNaN", "zz"]
