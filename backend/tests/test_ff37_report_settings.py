"""FF-37 PR 2a: report periods, views, columns, named settings and the authorized preview (R002, R014).

Real MongoDB, both report routers. Behind ``COMMS_FEATURES=report_settings``: off, the family downloads are exactly as
before and every new surface answers 404 (or 422 for a setting sent to a download); on:

* a period is judged on the barn's local date (here America/Chicago), so a record from 22:30 on 31 October in the barn
  is October's, though it is 1 November in UTC; a source with no event date is not narrowed, and the file says so;
* Summary counts records by a permitted column; Detail keeps the chosen permitted columns; anything else is refused;
* the file says its period, time zone, view and as-of;
* a named setting is one person's own, holds the definition only, and every run re-checks the reader's access;
* R014: a record captured through its module screen's route shows in the authorized preview and in the native
  download, the same row; someone who is not a party previews nothing.
"""
import asyncio
import io
import uuid
import zipfile
from datetime import datetime, timezone

import html
import httpx
import pytest
from fastapi import FastAPI

from core.mongo import mongo_client_kwargs

BARN, OTHER = "barn-rs", "barn-rs-other"
MANAGER = {"id": "mgr-rs", "role": "barn_manager", "barn_id": BARN, "minor_status": "adult"}
PEER = {**MANAGER, "id": "mgr-rs-peer"}
TRAINER = {**MANAGER, "role": "trainer"}
OTHER_MANAGER = {**MANAGER, "id": "mgr-rs-other", "barn_id": OTHER}
OWNER = {"id": "own-rs", "role": "horse_owner", "barn_id": BARN, "minor_status": "adult"}
MINOR = {**MANAGER, "id": "mgr-rs-minor", "minor_status": "minor"}
NOW = datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc)  # 12:00 on 20 November in Chicago


def reminder(rid, due, status="due", barn_id=BARN):
    return {"id": rid if barn_id == BARN else f"o-{rid}", "barn_id": barn_id, "created_at": "2026-09-01T00:00:00+00:00",
            "updated_at": "2026-09-01T00:00:00+00:00",
            "data": {"horse_name": "Bella", "reminder_type": "coggins", "status": status,
                     **({"due_date": due} if due is not None else {})}}


async def seed(db, barn_id=BARN):
    await db.barns.insert_one({"id": barn_id, "name": "Willow", "status": "active", "timezone": "America/Chicago"})
    await db.health_reminders.insert_many([
        reminder("hr-oct-late", "2026-11-01T03:30:00+00:00", barn_id=barn_id),     # 31 Oct, 22:30 in Chicago
        reminder("hr-nov-first", "2026-11-01T06:00:00Z", "done", barn_id=barn_id),  # 1 Nov, 00:00 in Chicago
        reminder("hr-nov-mid", "2026-11-15", barn_id=barn_id),                      # a plain date is that day
        reminder("hr-oct-mid", "2026-10-15", barn_id=barn_id),
        reminder("hr-undated", None, barn_id=barn_id),
    ])
    await db.horses.insert_one({"id": "h-1", "barn_id": barn_id, "name": "Bella", "status": "active"})
    await db.tasks.insert_one({"id": "t-1", "barn_id": barn_id, "title": "Muck out", "status": "scheduled",
                               "scheduled_at": "2026-11-10T14:00:00+00:00"})
    await db.staff_shifts.insert_one({"id": "sh-1", "barn_id": barn_id, "created_at": "2026-11-10T00:00:00+00:00",
                                      "data": {"staff_name": "Sam", "shift_start": "2026-11-10T13:00:00+00:00"}})


@pytest.fixture
def switch_on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_settings")


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    audits = []

    async def record(**kwargs):
        audits.append(kwargs)
    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("routes.report_exports._now", lambda: NOW)

    def run(scenario, user=MANAGER):
        state = {"user": user}

        async def current_user():
            return dict(state["user"])

        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_ff37_settings_" + uuid.uuid4().hex]
            try:
                from routes.backlog import build_router as backlog_router
                from routes.report_exports import build_router as exports_router
                app = FastAPI()
                ids = iter(range(10**6))
                app.include_router(backlog_router(db=db, get_current_user=current_user,
                                                  new_id=lambda: f"n{next(ids)}"), prefix="/api")
                app.include_router(exports_router(db=db, get_current_user=current_user), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                             timeout=120) as api:
                    await scenario(db, api, state)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    run.audits = audits
    return run


def export(api, family="horse", fmt="manifest", **settings):
    return api.post(f"/api/reports/families/{family}/export", json={"format": fmt, **settings})


def preview(api, family="horse", **settings):
    return api.post(f"/api/reports/families/{family}/preview", json=settings)


def section(body, key):
    return next(s for s in body["sections"] if s["source_key"] == key)


def ids(body, key):
    return sorted(r["id"] for r in section(body, key)["rows"])


def xlsx_text(content):
    zf = zipfile.ZipFile(io.BytesIO(content))
    return html.unescape("\n".join(zf.read(n).decode("utf-8") for n in zf.namelist()))


# --- off: nothing changes ------------------------------------------------------------------------------------------

def test_with_the_switch_off_nothing_new_is_offered_or_honoured(on_mongo, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)

    async def scenario(db, api, state):
        await seed(db)
        listing = (await api.get("/api/reports/families")).json()
        assert "settings" not in listing
        assert all("permitted_columns" not in s for f in listing["items"] for s in f["sources"])
        r = await export(api, period={"kind": "this_month"})
        assert r.status_code == 422  # refused, not quietly ignored
        for call in (preview(api), api.get("/api/reports/settings"),
                     api.post("/api/reports/settings", json={"name": "x", "family": "horse"}),
                     api.delete("/api/reports/settings/anything")):
            assert (await call).status_code == 404
        plain = (await export(api)).json()
        assert "period" not in plain["context"] and "view" not in plain["context"]
        assert ids(plain, "health_reminders") == ["hr-nov-first", "hr-nov-mid", "hr-oct-late", "hr-oct-mid",
                                                  "hr-undated"]
    on_mongo(scenario)


# --- periods in the barn's time zone ---------------------------------------------------------------------------------

def test_this_month_is_the_barns_month(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        body = (await export(api, period={"kind": "this_month"})).json()
        # 22:30 on 31 Oct in Chicago is October's, though it is 1 Nov in UTC; a reminder with no date is left out
        assert ids(body, "health_reminders") == ["hr-nov-first", "hr-nov-mid"]
        assert ids(body, "horses") == ["h-1"]  # the roster has no event date: not narrowed
        p = body["context"]["period"]
        assert (p["kind"], p["start_local"], p["end_local"], p["timezone"]) == (
            "this_month", "2026-11-01", "2026-11-30", "America/Chicago")  # the whole month
        basis = {s["source_key"]: s["date_basis"] for s in body["context"]["sources"]}
        assert basis["horses"]["rule"] == "No event date; not narrowed by a period"
        assert "America/Chicago" in basis["health_reminders"]["rule"]
        assert body["context"]["as_of"].startswith(body["context"]["read_completed_at_utc"])
        assert "America/Chicago" in body["context"]["timezone_basis"]
    on_mongo(scenario)


def test_last_30_days_and_custom_dates_include_both_ends(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        last30 = (await export(api, period={"kind": "last_30_days"})).json()  # 22 Oct to 20 Nov
        assert ids(last30, "health_reminders") == ["hr-nov-first", "hr-nov-mid", "hr-oct-late"]
        custom = (await export(api, period={"kind": "custom", "start": "2026-10-15", "end": "2026-10-31"})).json()
        assert ids(custom, "health_reminders") == ["hr-oct-late", "hr-oct-mid"]
        for bad in ({"kind": "custom", "start": "2026-11-02", "end": "2026-11-01"},
                    {"kind": "custom", "start": "2026-02-30", "end": "2026-03-01"},
                    {"kind": "custom", "start": "11/01/2026", "end": "2026-11-02"},
                    {"kind": "fortnight"}):
            assert (await export(api, period=bad)).status_code == 422, bad
    on_mongo(scenario)


def test_a_period_and_a_filter_narrow_together(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        body = (await export(api, period={"kind": "this_month"}, filters={"status": "due"})).json()
        assert ids(body, "health_reminders") == ["hr-nov-mid"]
    on_mongo(scenario)


# --- views, columns, grouping -------------------------------------------------------------------------------------

def test_summary_counts_by_a_permitted_column(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        body = (await export(api, view="summary")).json()
        s = section(body, "health_reminders")
        assert s["columns"] == ["status", "records"]
        assert s["rows"] == [{"status": "done", "records": 1}, {"status": "due", "records": 4}]
        assert body["context"]["view"]["group_by"] == "status"
        by_type = section((await export(api, view="summary", group_by="reminder_type")).json(), "health_reminders")
        assert by_type["rows"] == [{"reminder_type": "coggins", "records": 5}]
        horses = section((await export(api, view="summary", group_by="reminder_type")).json(), "horses")
        assert horses["rows"] == [{"group": "All records", "records": 1}]  # cannot be grouped by it: one total
    on_mongo(scenario)


def test_detail_keeps_only_the_chosen_permitted_columns(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        body = (await export(api, columns={"health_reminders": ["due_date", "status"]})).json()
        s = section(body, "health_reminders")
        assert s["columns"] == ["due_date", "status"]
        assert all(set(r) <= {"due_date", "status"} for r in s["rows"])
        for bad in ({"health_reminders": ["created_by"]}, {"health_reminders": ["private_memo"]},
                    {"not_a_source": ["id"]}, {"health_reminders": []}):
            assert (await export(api, columns=bad)).status_code == 422, bad
        assert (await export(api, view="summary", group_by="created_by")).status_code == 422
        assert (await export(api, view="pivot")).status_code == 422
    on_mongo(scenario)


def test_the_file_states_its_period_time_zone_and_view(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        r = await export(api, fmt="xlsx", period={"kind": "this_month"}, view="summary")
        assert r.status_code == 200
        text = xlsx_text(r.content)
        assert "Period: This month (2026-11-01 to 2026-11-30); time zone America/Chicago" in text
        assert "View: summary, grouped by status" in text
        assert "when the read completed; no atomic snapshot" in text
    on_mongo(scenario)


# --- preview (R014) ------------------------------------------------------------------------------------------------

def test_capture_then_authorized_preview_then_native_download_hold_the_same_row(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        created = await api.post("/api/feature-modules/health-reminders/records", json={"data": {
            "horse_name": "Bella", "reminder_type": "rabies", "due_date": "2026-11-18", "status": "due",
            "provider": "R014-captured-vet", "notes": "R014-captured-note"}})
        assert created.status_code in (200, 201), created.text
        shown = await preview(api, period={"kind": "this_month"})
        assert shown.status_code == 200 and shown.json()["preview"] is True
        row = next(r for r in section(shown.json(), "health_reminders")["rows"] if r.get("provider") == "R014-captured-vet")
        assert on_mongo.audits[-1]["action"] == "report_preview.generated"
        file = await export(api, fmt="xlsx", period={"kind": "this_month"})
        assert file.status_code == 200
        text = xlsx_text(file.content)
        for value in (row["id"], "R014-captured-vet", "R014-captured-note", "2026-11-18", "rabies"):
            assert value in text, value
        manifest = (await export(api, period={"kind": "this_month"})).json()
        assert section(shown.json(), "health_reminders")["row_count"] == section(manifest, "health_reminders")["row_count"]
    on_mongo(scenario)


def test_a_preview_shows_the_first_rows_and_every_count(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        await db.health_reminders.insert_many([reminder(f"hr-bulk-{i:02d}", "2026-11-05") for i in range(30)])
        body = (await preview(api, period={"kind": "this_month"})).json()
        s = section(body, "health_reminders")
        assert s["row_count"] == 32 and len(s["rows"]) == 20
    on_mongo(scenario)


@pytest.mark.parametrize("who", ["another barn's manager", "a horse owner", "a minor manager"])
def test_someone_who_is_not_a_party_previews_nothing(on_mongo, switch_on, who):
    user = {"another barn's manager": OTHER_MANAGER, "a horse owner": OWNER, "a minor manager": MINOR}[who]

    async def scenario(db, api, state):
        await seed(db)
        await db.invoices.insert_one({"id": "inv-rs", "barn_id": BARN, "status": "open", "total": 10.0,
                                      "created_at": "2026-11-02T00:00:00+00:00"})
        if who == "another barn's manager":
            await seed(db, OTHER)
            body = (await preview(api)).json()
            assert ids(body, "health_reminders") == ["o-hr-nov-first", "o-hr-nov-mid", "o-hr-oct-late",
                                                     "o-hr-oct-mid", "o-hr-undated"]  # their own barn's only
            finance = await preview(api, family="finance")
            assert finance.status_code == 200 and "inv-rs" not in finance.text
            return
        family = "finance" if who == "a minor manager" else "horse"
        r = await preview(api, family=family)
        assert r.status_code == 403, r.text
        assert "inv-rs" not in r.text and "hr-" not in r.text
    on_mongo(scenario, user=user)


@pytest.mark.parametrize("after_calls", [1, 2])
def test_a_preview_stops_when_access_changes_before_it_is_shown(on_mongo, switch_on, monkeypatch, after_calls):
    """1: changed while the rows were shaped; 2: changed while the audit was written (only the last check sees it)."""
    from core import report_selection as selection
    real = selection.current_actor

    async def scenario(db, api, state):
        await seed(db)
        calls = []

        async def first_passes_then_demoted(*args, **kwargs):
            fresh = await real(*args, **kwargs)
            calls.append(1)
            if len(calls) == after_calls:
                state["user"] = {**MANAGER, "role": "horse_owner"}
            return fresh
        monkeypatch.setattr(selection, "current_actor", first_passes_then_demoted)
        r = await preview(api)
        assert r.status_code == 403 and "hr-" not in r.text
        assert len(calls) == after_calls
    on_mongo(scenario)


# --- named settings -------------------------------------------------------------------------------------------------

def test_a_named_setting_is_its_owners_own_and_keeps_the_definition_only(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        saved = await api.post("/api/reports/settings", json={
            "name": "  November  reminders ", "family": "horse", "view": "summary", "group_by": "reminder_type",
            "period": {"kind": "this_month", "start": {"x": 1}}, "filters": {"status": "due"},
            "columns": {"health_reminders": ["due_date", "status"]}})
        assert saved.status_code == 200, saved.text
        item = saved.json()
        assert item["name"] == "November reminders" and item["readable"] is True
        assert item["definition"] == {"family": "horse", "view": "summary", "period": {"kind": "this_month"},
                                      "filters": {"status": "due"}, "group_by": "reminder_type",
                                      "columns": {"health_reminders": ["due_date", "status"]}}
        stored = await db.report_settings.find_one({"id": item["id"]}, {"_id": 0})
        assert "rows" not in str(stored) and "hr-" not in str(stored)  # never a result
        refused = await api.post("/api/reports/settings", json={"name": "Wider", "family": "horse",
                                                                "filters": {"private_memo": "x"}})
        assert refused.status_code == 422  # a narrowing it cannot keep is refused, not dropped
        dup = await api.post("/api/reports/settings", json={"name": "november REMINDERS", "family": "horse"})
        assert dup.status_code == 409
        assert [i["id"] for i in (await api.get("/api/reports/settings")).json()["items"]] == [item["id"]]
        for other in (PEER, OTHER_MANAGER):
            state["user"] = other
            assert (await api.get("/api/reports/settings")).json()["items"] == []
            assert (await api.delete(f"/api/reports/settings/{item['id']}")).status_code == 404
        state["user"] = MANAGER
        assert (await api.delete(f"/api/reports/settings/{item['id']}")).status_code == 200
        assert (await api.get("/api/reports/settings")).json()["items"] == []
    on_mongo(scenario)


def test_a_setting_is_checked_when_saved_and_rerun_under_todays_access(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        bad = await api.post("/api/reports/settings", json={"name": "Bad", "family": "horse",
                                                            "columns": {"health_reminders": ["created_by"]}})
        assert bad.status_code == 422
        state["user"] = TRAINER  # a source they cannot read is still checked, then left out
        unreadable = await api.post("/api/reports/settings", json={"name": "Bad shifts", "family": "task",
                                                                   "columns": {"staff_shifts": ["created_by"]}})
        assert unreadable.status_code == 422
        state["user"] = MANAGER
        saved = (await api.post("/api/reports/settings", json={
            "name": "Shifts and tasks", "family": "task", "columns": {"staff_shifts": ["staff_name"],
                                                                     "tasks": ["title", "status"]}})).json()
        definition = {k: v for k, v in saved["definition"].items() if k != "family"}
        state["user"] = TRAINER  # can read tasks but not staff shifts any more
        run = await export(api, family="task", **definition)
        assert run.status_code == 200, run.text
        body = run.json()
        assert body["skipped_sources"] == ["staff_shifts"]
        assert section(body, "tasks")["columns"] == ["title", "status"]
        state["user"] = OWNER  # no report access at all
        assert (await export(api, family="task", **definition)).status_code == 403
    on_mongo(scenario)


def test_the_listing_offers_each_sources_permitted_columns(on_mongo, switch_on):
    async def scenario(db, api, state):
        listing = (await api.get("/api/reports/families")).json()
        assert listing["settings"]["periods"] == ["all", "this_month", "last_30_days", "custom"]
        horse = next(f for f in listing["items"] if f["key"] == "horse")
        reminders = next(s for s in horse["sources"] if s["key"] == "health_reminders")
        assert "due_date" in reminders["permitted_columns"] and "created_by" not in reminders["permitted_columns"]
        assert reminders["date_fields"] == ["due_date"]
        roster = next(s for s in horse["sources"] if s["key"] == "horses")
        assert roster["date_fields"] == []
    on_mongo(scenario)


# --- review fixes ---------------------------------------------------------------------------------------------------

def test_this_month_runs_to_the_end_of_the_month_and_last_30_days_to_today(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        await db.health_reminders.insert_one(reminder("hr-nov-late", "2026-11-28"))  # due after today
        assert "hr-nov-late" in ids((await export(api, period={"kind": "this_month"})).json(), "health_reminders")
        assert "hr-nov-late" not in ids((await export(api, period={"kind": "last_30_days"})).json(), "health_reminders")
    on_mongo(scenario)


def test_a_time_typed_without_an_offset_is_barn_time(on_mongo, switch_on):
    """A shift typed as 01:00 on 1 November is the barn's 1 November, not 31 October 20:00 read as UTC."""
    async def scenario(db, api, state):
        await seed(db)
        await db.staff_shifts.insert_one({"id": "sh-typed", "barn_id": BARN, "created_at": "2026-10-20T00:00:00+00:00",
                                          "data": {"staff_name": "Ana", "shift_start": "2026-11-01T01:00"}})
        nov = (await export(api, family="task", period={"kind": "this_month"})).json()
        assert "sh-typed" in ids(nov, "staff_shifts")
        october = (await export(api, family="task", period={"kind": "custom", "start": "2026-10-01",
                                                             "end": "2026-10-31"})).json()
        assert "sh-typed" not in ids(october, "staff_shifts")
    on_mongo(scenario)


def test_a_group_label_never_shows_what_its_cell_would_not(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        row = reminder("hr-nested", "2026-11-03")
        row["data"]["provider"] = {"name": "Dr Avery", "provider_user_id": "acct-vet-nested-9"}
        await db.health_reminders.insert_one(row)
        for r in (await export(api, view="summary", group_by="provider"),
                  await export(api, fmt="xlsx", view="summary", group_by="provider"),
                  await preview(api, view="summary", group_by="provider")):
            assert r.status_code == 200, r.text
            text = xlsx_text(r.content) if r.content[:2] == b"PK" else r.text
            assert "Dr Avery" in text and "acct-vet-nested-9" not in text
    on_mongo(scenario)


def test_grouping_orders_rows_even_when_its_column_is_not_chosen(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        body = (await export(api, group_by="status", columns={"health_reminders": ["due_date"]})).json()
        rows = section(body, "health_reminders")["rows"]
        assert rows[0] == {"due_date": "2026-11-01T06:00:00Z"}  # the one "done" reminder sorts before "due"
    on_mongo(scenario)


def test_finance_columns_are_what_the_invoice_report_releases(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        await db.invoices.insert_one({"id": "inv-cols", "barn_id": BARN, "owner_id": "own-1", "status": "open",
                                      "total": 50.0, "created_at": "2026-11-02T00:00:00+00:00"})
        r = await export(api, family="finance", columns={"invoices": ["id", "status", "currency",
                                                                      "issued_service_amount_cents"]})
        assert r.status_code == 200, r.text
        s = section(r.json(), "invoices")
        assert s["columns"] == ["id", "status", "currency", "issued_service_amount_cents"]
        assert (await export(api, family="finance", columns={"invoices": ["total"]})).status_code == 422
        assert (await export(api, family="finance", columns={"provider_invoices": ["provider_user_id"]})).status_code == 422
        listing = (await api.get("/api/reports/families")).json()
        finance = next(f for f in listing["items"] if f["key"] == "finance")
        cols = next(x for x in finance["sources"] if x["key"] == "provider_invoices")["permitted_columns"]
        assert "provider_user_id" not in cols and "issuer_id" not in cols and "provider_name" in cols
    on_mongo(scenario)


def test_a_setting_keeps_several_values_and_a_group_by_from_a_source_read_later(on_mongo, switch_on):
    async def scenario(db, api, state):
        await seed(db)
        several = await api.post("/api/reports/settings", json={"name": "Due or done", "family": "horse",
                                                                "filters": {"status": ["due", "done"]}})
        assert several.status_code == 200, several.text
        assert several.json()["definition"]["filters"] == {"status": ["due", "done"]}
        assert (await api.post("/api/reports/settings", json={"name": "Too many", "family": "horse",
                                                              "filters": {"status": [str(i) for i in range(21)]}})
                ).status_code == 422
        grouped = (await api.post("/api/reports/settings", json={"name": "By staff", "family": "task",
                                                                 "view": "summary", "group_by": "staff_name"})).json()
        definition = {k: v for k, v in grouped["definition"].items() if k != "family"}
        state["user"] = TRAINER  # cannot read staff shifts today: the setting still runs, one total per source
        run = await export(api, family="task", **definition)
        assert run.status_code == 200, run.text
        assert section(run.json(), "tasks")["rows"] == [{"group": "All records", "records": 1}]
    on_mongo(scenario)
