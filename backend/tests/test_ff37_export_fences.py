"""FF-37 PR 1, export truth and fences (lead rulings, 11 Nov 2026). Real MongoDB, both report routers.

* 1c: a report of health or financial records releases only the fields the people who may read them already see on
  their screens (core/report_exports.ALLOWED_FIELDS). Each path keeps every one of those fields for that party, and
  someone who is not a party (another barn, a horse owner, a minor) gets none of them.
* 1c+, ruling 4b: owners and staff never read a provider's account id. No sheet of any family, custom module or the
  legacy manifest carries ``provider_user_id``; an assignment names its provider by name and role.
* 1b: the AI drafts' fixed numbers are not a confidence, so no export has a "confidence" column or those numbers.
* 1a: the legacy ``/reports/export`` reads the account again before it releases, like the native files do.
* 1d: with ``report_release_integrity`` on, the release audit carries the sha256 of the bytes sent and a rows digest
  that is the same for every format; off, neither appears.
"""
import asyncio
import hashlib
import html
import io
import json
import re
import uuid
import zipfile
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import FastAPI

from core import report_exports as rx
from core.mongo import mongo_client_kwargs

BARN, OTHER = "barn-ff37", "barn-ff37-other"
MANAGER = {"id": "mgr-ff37", "role": "barn_manager", "barn_id": BARN, "minor_status": "adult"}
OTHER_MANAGER = {**MANAGER, "id": "mgr-ff37-other", "barn_id": OTHER}
OWNER = {"id": "own-ff37", "role": "horse_owner", "barn_id": BARN, "minor_status": "adult"}
MINOR_MANAGER = {**MANAGER, "id": "mgr-ff37-minor", "minor_status": "minor"}
VET = "acct-vet-7f3a91"          # the provider's account id
STAFF = "acct-staff-55c2d0"      # whoever typed a record in
LEAK = "LEAK-not-on-any-screen"  # a stored field no screen shows
STAMP = "2026-11-01T09:00:00+00:00"

# Each fenced source: where it is exported (family, custom module) and the fields its screens show today.
FENCED = {
    "payments": ("finance", None, ("subscription_id", "amount_cents", "currency", "status", "processed_at",
                                   "failure_message", "stripe_amount_refunded_cents", "stripe_refunded_at",
                                   "refunded_amount_cents", "last_refunded_at", "stripe_dispute_status",
                                   "stripe_disputed_at")),
    "expenses": ("finance", "expenses", ("vendor", "category", "amount", "spent_at", "receipt_url", "notes",
                                         # FF-36-R005 server fields, seeded on the record itself (seed_row)
                                         "original", "correction_count", "review_status")),
    "payment_profiles": (None, "payments", ("owner_name", "provider", "autopay_status", "customer_ref", "notes")),
    "recurring_billing_rules": (None, "recurring-billing", ("name", "owner_name", "horse_name", "amount",
                                                            "frequency", "next_run_date", "status")),
    "health_reminders": ("horse", "health-reminders", ("horse_name", "reminder_type", "due_date", "provider",
                                                       "status", "notes")),
    "health_documents": ("compliance", "health-documents", ("horse_name", "document_type", "document_url",
                                                            "shared_with", "expires_at", "notes")),
    "farrier_history": ("horse", "farrier-history", ("horse_name", "farrier_name", "service_type", "scheduled_at",
                                                     "status", "notes")),
    "medication_administration_logs": ("horse", "medication-logs", ("horse_name", "medication_name", "dosage",
                                                                    "administered_by", "administered_at", "status",
                                                                    "notes")),
    "injury_lameness_cases": ("horse", "injury-tracking", ("case_title", "horse_name", "severity", "observed_at",
                                                           "status", "care_plan", "notes")),
    "weight_condition_entries": (None, "weight-trends", ("horse_name", "recorded_at", "notes", "weight_lbs",
                                                         "body_condition")),
    "automation_suggestions": (None, "ai-automation", ("suggestion_type", "subject", "summary", "status")),
    "service_providers": ("provider", None, ("name", "company", "category", "email", "phone", "address", "notes",
                                             "status")),
    "horse_provider_assignments": ("provider", None, ("category", "status", "notes")),
}
TOP_LEVEL = {"payments", "service_providers", "horse_provider_assignments"}
FIXED = {"suggestion_type": "care_summary"}  # an operational draft type (core/automation_visibility.py)


def value(collection, field, tag="v"):
    return FIXED.get(field) or f"{tag}-{collection}-{field}"


def seed_row(collection, barn_id=BARN, tag="v"):
    shown = {f: value(collection, f, tag) for f in FENCED[collection][2]}
    rid = f"{collection}-1"
    if collection == "automation_suggestions":  # the stored fixed number, never exported (1b)
        return {"id": rid, "barn_id": barn_id, "created_at": STAMP, "updated_at": STAMP, "created_by": STAFF,
                "updated_by": STAFF, "data": {**shown, "confidence": 0.68}}
    if collection in TOP_LEVEL:
        row = {"id": rid, "barn_id": barn_id, "created_at": STAMP, **shown, "private_memo": LEAK,
               "provider_user_id": VET, "created_by": STAFF}
        if collection == "service_providers":
            row.update(id="sp-1", user_id=VET, linked_user_id=VET)
        if collection == "horse_provider_assignments":
            row.update(horse_id="h-1", provider_id="sp-1", revoked_by_user_id=STAFF, revoked_for_user_id=STAFF)
        return row
    data = {**shown, "private_memo": LEAK, "owner_user_id": STAFF, "source": {"provider_user_id": VET}}
    row = {"id": rid, "barn_id": barn_id, "created_at": STAMP, "updated_at": STAMP, "created_by": STAFF,
           "updated_by": STAFF, "data": data}
    if collection == "expenses":
        # FF-36-R005: the kept original, the correction count and the review state are server fields beside data;
        # the copies typed into data above never stand in for them. What no screen shows (the corrections, the
        # original's other values, how it was entered) and every account id are seeded too, and never leave.
        for field in rx.SERVER_FIELDS["expenses"]:
            data[field] = LEAK
        row.update(entered_by=STAFF, reviewed_by=STAFF, entry_source=LEAK,
                   review_status=value(collection, "review_status", tag),
                   correction_count=value(collection, "correction_count", tag),
                   original={"amount": value(collection, "original", tag), "currency": "USD", "basis": "as_entered",
                             "vendor": LEAK, "notes": LEAK, "recorded_by": STAFF, "recorded_at": STAMP},
                   corrections=[{"at": STAMP, "by": STAFF, "reason": LEAK, "fields": ["amount"],
                                 "before": {"amount": LEAK, "owner_user_id": STAFF}, "after": {"amount": LEAK}}])
    if collection == "medication_administration_logs":
        row.update(recorded_by=STAFF, recorded_at=STAMP, corrections=[
            {"id": "c-1", "action": "corrected", "reason": "v-typo-fixed", "at": STAMP, "by_user_id": STAFF,
             "before": {"dosage": "v-dose-before", "owner_user_id": STAFF},
             "after": {"dosage": "v-dose-after", "owner_user_id": None}}])
    return row


async def seed(db, barn_id=BARN, tag="v"):
    await db.barns.insert_one({"id": barn_id, "name": "Willow", "status": "active"})
    for collection in FENCED:
        row = seed_row(collection, barn_id, tag)
        if barn_id != BARN:
            row["id"] = f"{row['id']}-{tag}"
        await db[collection].insert_one(row)
    if barn_id != BARN:
        return
    # An unfenced module row (stall map) with a provider account nested in its data: dropped at depth on every path.
    await db.stall_assignments.insert_one({"id": "stall-1", "barn_id": barn_id, "created_at": STAMP, "updated_at": STAMP,
                                           "data": {"stall_id": "S1", "horse_name": "Bella", "status": "occupied",
                                                    "source": {"kind": "provider_visit", "provider_user_id": VET}}})
    # The horse roster is an operations source (not fenced here); it still names no provider account.
    await db.horses.insert_one({"id": "h-1", "barn_id": barn_id, "name": "Bella", "provider_user_ids": [VET],
                                "care_team": {"vet": {"provider_user_id": VET, "name": "Dr. Avery"}}})
    await db.service_requests.insert_one({"id": "sr-1", "barn_id": barn_id, "horse_id": "h-1", "provider_id": "sp-1",
                                          "provider_user_id": VET, "type": "vet", "created_at": STAMP})
    await db.provider_invoices.insert_one({"id": "pinv-1", "barn_id": barn_id, "provider_user_id": VET,
                                           "provider_id": "sp-1", "notes": LEAK,
                                           "provider_name": "Dr. Avery", "billed_by": "Willow Vet Group",
                                           "horse_name": "Bella", "status": "paid", "total": 100.0,
                                           "created_at": STAMP})


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    audits = []

    async def record(**kwargs):
        audits.append(kwargs)
    monkeypatch.setattr("core.audit.record", record)

    def run(scenario, user=MANAGER, users=None):
        state = {"user": user}

        async def current_user():
            return dict(state["user"])

        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_ff37_fences_" + uuid.uuid4().hex]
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


def text_of(response):
    """Everything a released file says, as text: the JSON, every XLSX part, or the PDF's text."""
    body = response.content
    if body[:2] == b"PK":
        zf = zipfile.ZipFile(io.BytesIO(body))
        return html.unescape("\n".join(zf.read(n).decode("utf-8") for n in zf.namelist()))
    if body[:4] == b"%PDF":
        import pymupdf
        return "\n".join(page.get_text() for page in pymupdf.open(stream=body, filetype="pdf"))
    return body.decode("utf-8")


def family(api, key, fmt="manifest"):
    return api.post(f"/api/reports/families/{key}/export", json={"format": fmt})


def custom(api, module_key, fmt="xlsx"):
    return api.post("/api/reports/export/file", json={"name": "R", "module_keys": [module_key], "format": fmt})


def legacy(api, module_key):
    return api.post("/api/reports/export", json={"name": "R", "module_keys": [module_key], "format": "xlsx"})


def paths(collection):
    fam, module, _ = FENCED[collection]
    return ([("family", lambda api: family(api, fam))] if fam else []) + (
        [("custom", lambda api: custom(api, module)), ("legacy", lambda api: legacy(api, module))] if module else [])


# --- 1c: the party keeps every screen field; nothing else leaves ----------------------------------------------------

@pytest.mark.parametrize("collection", sorted(FENCED))
def test_each_export_of_a_fenced_source_keeps_its_screen_fields_and_nothing_else(on_mongo, collection):
    async def scenario(db, api, state):
        await seed(db)
        for name, call in paths(collection):
            r = await call(api)
            assert r.status_code == 200, (name, r.text)
            text = text_of(r)
            for field in FENCED[collection][2]:
                assert value(collection, field) in text, (name, field)
            assert LEAK not in text and STAFF not in text and VET not in text, name
    on_mongo(scenario)


def test_the_allowlists_name_every_screen_field_and_no_account_id():
    for collection, (_, _, shown) in FENCED.items():
        assert set(shown) <= set(rx.ALLOWED_FIELDS[collection]), collection
    for collection, allowed in rx.ALLOWED_FIELDS.items():
        for key in allowed:
            assert not re.search(r"(_user_ids?$|^created_by$|^updated_by$|^recorded_by$)", key), (collection, key)


def test_a_dose_correction_shows_what_changed_and_why_but_not_who(on_mongo):
    async def scenario(db, api, state):
        await seed(db)
        # The legacy manifest releases a record's ``data`` only, so corrections (kept beside it) are not in it.
        for name, call in paths("medication_administration_logs")[:2]:
            text = text_of(await call(api))
            for shown in ("v-typo-fixed", "v-dose-before", "v-dose-after"):
                assert shown in text, (name, shown)
            assert STAFF not in text and "by_user_id" not in text, name
    on_mongo(scenario)


@pytest.mark.parametrize("who", ["another barn's manager", "a horse owner", "a minor manager"])
def test_someone_who_is_not_a_party_gets_none_of_it(on_mongo, who):
    user = {"another barn's manager": OTHER_MANAGER, "a horse owner": OWNER, "a minor manager": MINOR_MANAGER}[who]
    financial = {"payments", "expenses", "payment_profiles", "recurring_billing_rules"}

    async def scenario(db, api, state):
        await seed(db)
        await seed(db, OTHER, tag="w")  # the other barn's own records, so its manager's exports really run
        for collection in FENCED:
            if who == "a minor manager" and collection not in financial:
                continue  # minors are fenced from money; their health reading is the health fence's (FD-27)
            for name, call in paths(collection):
                r = await call(api)
                if who == "a horse owner" or (who == "a minor manager" and name != "family"):
                    assert r.status_code == 403, (collection, name, r.status_code)
                    continue
                if who == "another barn's manager":  # their own barn's rows, through the same fences
                    assert r.status_code == 200, (collection, name, r.text)
                    assert value(collection, FENCED[collection][2][-1], "w") in text_of(r), (collection, name)
                else:  # a minor's finance family: every source is financial, so none is read
                    assert r.status_code == 403, (collection, name, r.text)
                text = text_of(r) if r.status_code == 200 else ""
                for field in FENCED[collection][2]:
                    if field not in FIXED:
                        assert f"v-{collection}-{field}" not in text, (collection, name, field)
    on_mongo(scenario, user=user)


# --- 1c+: no provider account id, anywhere ------------------------------------------------------------------------

def test_no_report_of_any_family_module_or_format_carries_a_provider_account_id(on_mongo):
    from routes.backlog import MODULES

    async def scenario(db, api, state):
        await seed(db)
        released = []
        for key in rx.FAMILY_KEYS:
            for fmt in ("manifest", "xlsx", "pdf"):
                released.append((key, fmt, await family(api, key, fmt)))
        for module_key in MODULES:
            released.append((module_key, "xlsx", await custom(api, module_key)))
            released.append((module_key, "legacy", await legacy(api, module_key)))
        for key, fmt, r in released:
            assert r.status_code == 200, (key, fmt, r.text)
            text = text_of(r)
            assert VET not in text and "provider_user_id" not in text, (key, fmt)
    on_mongo(scenario)


def test_an_assignment_names_its_provider_and_role_not_an_account(on_mongo):
    async def scenario(db, api, state):
        await seed(db)
        r = await family(api, "provider")
        section = next(s for s in r.json()["sections"] if s["source_key"] == "horse_provider_assignments")
        row = section["rows"][0]
        assert row["provider_name"] == "v-service_providers-name" and row["category"] == "v-horse_provider_assignments-category"
        assert not [c for c in section["columns"] if c.endswith("_user_id") or c.endswith("_user_ids")]
    on_mongo(scenario)


# --- 1b: no fabricated confidence -------------------------------------------------------------------------------------

# The export's context carries the read and generation times with microseconds. They are fixed here to an instant
# whose digits hold the draft's number (40.688809), so the check below must tell that number from a longer one.
CLOCK = datetime(2026, 12, 25, 9, 32, 40, 688809, tzinfo=timezone.utc)
# The draft's number as a value of its own (a JSON number, a sheet cell, a word of the PDF), not digits inside a
# longer number such as those seconds.
DRAFT_NUMBER = re.compile(r"(?<![\d.])0\.680*(?!\d)")


def test_an_ai_draft_export_has_no_confidence_column_or_number(on_mongo, monkeypatch):
    monkeypatch.setattr("routes.report_exports._now", lambda: CLOCK)
    monkeypatch.setattr("core.report_selection.utc", lambda: CLOCK.isoformat())

    async def scenario(db, api, state):
        await seed(db)
        texts = []
        for name, call in paths("automation_suggestions"):
            text = text_of(await call(api))
            assert "confidence" not in text.lower() and not DRAFT_NUMBER.search(text), name
            texts.append(text)
        assert any(CLOCK.isoformat() in text for text in texts)   # the fixed instant is in a released file
        module = (await api.get("/api/feature-modules/ai-automation")).json()["module"]
        assert "confidence" not in [f["key"] for f in module["fields"]]
    on_mongo(scenario)


# --- 1a: the legacy manifest reads the account again before release -----------------------------------------------

def test_the_legacy_manifest_stops_when_access_changes_while_it_reads(on_mongo, monkeypatch):
    from core import report_selection as selection
    real = selection.select_records

    async def scenario(db, api, state):
        await seed(db)

        async def then_demoted(*args, **kwargs):
            out = await real(*args, **kwargs)
            state["user"] = {**MANAGER, "role": "horse_owner"}  # removed from the barn's staff mid-export
            return out
        monkeypatch.setattr(selection, "select_records", then_demoted)
        r = await legacy(api, "health-reminders")
        assert r.status_code == 403, r.text
        assert "v-health_reminders" not in r.text
    on_mongo(scenario)


def test_the_legacy_manifest_stops_when_access_changes_after_its_first_check(on_mongo, monkeypatch):
    """Access that changes after the first re-check (while the audit entry is written) is caught by the last one,
    just before the rows leave."""
    from core import report_selection as selection
    real = selection.current_actor

    async def scenario(db, api, state):
        await seed(db)
        calls = []

        async def first_passes_then_demoted(*args, **kwargs):
            fresh = await real(*args, **kwargs)
            calls.append(1)
            if len(calls) == 1:
                state["user"] = {**MANAGER, "role": "horse_owner"}
            return fresh
        monkeypatch.setattr(selection, "current_actor", first_passes_then_demoted)
        r = await legacy(api, "health-reminders")
        assert r.status_code == 403, r.text
        assert len(calls) == 1 and "v-health_reminders" not in r.text
    on_mongo(scenario)


def test_an_invoice_filter_sees_only_what_the_invoice_report_releases(on_mongo):
    """Invoices are released through their own projection; a filter on a stored field it leaves out (who raised the
    invoice) matches nothing, while a released field still filters."""
    async def scenario(db, api, state):
        await seed(db)
        await db.invoices.insert_one({"id": "inv-1", "barn_id": BARN, "owner_id": "own-1", "status": "open",
                                      "total": 50.0, "created_at": STAMP, "created_by_user_id": STAFF,
                                      "notes": LEAK})
        for filters, expected in (({"created_by_user_id": STAFF}, 0), ({"notes": LEAK}, 0),
                                  ({"provider_id": "sp-1"}, 0), ({"owner_id": "own-1"}, 1)):
            r = await api.post("/api/reports/families/finance/export", json={"format": "manifest", "filters": filters})
            rows = {s["source_key"]: s["row_count"] for s in r.json()["sections"]}
            assert rows["invoices"] == expected, (filters, rows)
        r = await api.post("/api/reports/families/finance/export",
                           json={"format": "manifest", "filters": {"provider_id": "sp-1"}})
        assert {s["source_key"]: s["row_count"] for s in r.json()["sections"]}["provider_invoices"] == 0
    on_mongo(scenario)


def test_the_legacy_manifest_still_releases_when_access_holds(on_mongo):
    async def scenario(db, api, state):
        await seed(db)
        r = await legacy(api, "health-reminders")
        assert r.status_code == 200 and r.json()["row_count"] == 1
    on_mongo(scenario)


# --- 1d: report_release_integrity -----------------------------------------------------------------------------------

def test_with_the_switch_on_each_release_is_fingerprinted(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_release_integrity")

    async def scenario(db, api, state):
        await seed(db)
        digests = set()
        for fmt in ("xlsx", "pdf", "manifest"):
            on_mongo.audits.clear()
            r = await family(api, "horse", fmt)
            meta = on_mongo.audits[-1]["metadata"]
            assert meta["released_sha256"] == "sha256:" + hashlib.sha256(r.content).hexdigest(), fmt
            digests.add(meta["rows_digest"])
            if fmt == "manifest":
                assert r.json()["context"]["rows_digest"] == meta["rows_digest"]
            elif fmt == "xlsx":  # a PDF may wrap the line
                assert "Rows digest: " + meta["rows_digest"] in text_of(r), fmt
        assert len(digests) == 1  # the same rows, whatever the format
    on_mongo(scenario)


def test_with_the_switch_off_nothing_is_fingerprinted(on_mongo, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)

    async def scenario(db, api, state):
        await seed(db)
        for fmt in ("xlsx", "manifest"):
            on_mongo.audits.clear()
            r = await family(api, "horse", fmt)
            meta = on_mongo.audits[-1]["metadata"]
            assert "released_sha256" not in meta and "rows_digest" not in meta
            assert "Rows digest" not in text_of(r) and "rows_digest" not in text_of(r)
    on_mongo(scenario)


def test_the_rows_digest_changes_when_a_cell_changes():
    a = rx.Sheet("S", ["id", "x"], [["1", "a"]])
    b = rx.Sheet("S", ["id", "x"], [["1", "b"]])
    assert rx.rows_digest([a]) != rx.rows_digest([b]) and rx.rows_digest([a]) == rx.rows_digest([a])


# --- a filter sees only what the report releases ------------------------------------------------------------------

@pytest.mark.parametrize("hidden", [{"provider_user_id": VET}, {"private_memo": LEAK}, {"recorded_by": STAFF},
                                    {"confidence": 0.68}])
def test_a_filter_on_a_withheld_field_matches_nothing(on_mongo, hidden):
    """A filter on a field the report withholds would otherwise tell, by which rows come back, whether a guessed
    value is right. It matches nothing; a filter on a shown field still works."""
    async def scenario(db, api, state):
        await seed(db)
        calls = {
            "family": lambda f: api.post("/api/reports/families/provider/export", json={"format": "manifest", "filters": f}),
            "custom": lambda f: api.post("/api/reports/export/file", json={"name": "R", "format": "xlsx", "filters": f,
                                         "module_keys": ["medication-logs", "ai-automation", "stall-map"]}),
            "legacy": lambda f: api.post("/api/reports/export", json={"name": "R", "format": "xlsx", "filters": f,
                                         "module_keys": ["medication-logs", "ai-automation", "stall-map"]}),
        }
        for name, call in calls.items():
            shown = await call({"status": value("medication_administration_logs", "status")
                                if name != "family" else value("horse_provider_assignments", "status")})
            assert shown.status_code == 200 and int(shown.headers.get("x-equinesync-row-count")
                                                    or shown.json()["row_count"]) >= 1, name
            r = await call(hidden)
            assert r.status_code == 200, (name, r.text)
            assert int(r.headers.get("x-equinesync-row-count") or r.json()["row_count"]) == 0, (name, hidden)
    on_mongo(scenario)


def test_an_expense_export_shows_its_screen_and_no_account_at_any_level(on_mongo):
    """FF-36-R005: every path shows a corrected expense's original amount, its basis, the correction count and the
    review state, as its screens do; never the corrections, the original's other values, how it was entered, or an
    account id at any level (entered_by, reviewed_by, the original's recorded_by, a correction's by)."""
    async def scenario(db, api, state):
        await seed(db)
        for name, call in paths("expenses"):
            text = text_of(await call(api))
            for shown in ("v-expenses-original", "as_entered", "v-expenses-correction_count",
                          "v-expenses-review_status"):
                assert shown in text, (name, shown)
            assert STAFF not in text and LEAK not in text, name
            for key in ("recorded_by", "entered_by", "reviewed_by", "entry_source", "recorded_at"):
                assert key not in text, (name, key)
    on_mongo(scenario)
