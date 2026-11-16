"""G1 WS-D5: the CSV import kinds beyond horses and owners.

Each kind previews without writing, commits only what the review showed,
and the rider kind holds anyone who is not a proven adult. Runs against an
in-memory fake of the collections the import touches, so it needs no Mongo.
"""
from __future__ import annotations

import os
from pathlib import Path
from copy import deepcopy
from types import SimpleNamespace
from pymongo.errors import DuplicateKeyError

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")

from core.onboarding_import_kinds import (  # noqa: E402
    DEFERRED_IMPORT_KINDS,
    IMPORT_KINDS,
    normalize_import_kind,
    rider_minor_status,
)
from routes.onboarding import build_router  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
COLLECTIONS = [
    "barn", "feed_templates", "horses", "inventory", "invites", "locations", "medications",
    "onboarding_progress", "owners", "recurring_schedules", "riders", "service_providers",
    "staff_invites", "training", "users",
]


class FakeCursor:
    def __init__(self, rows):
        self.rows = list(rows)

    def sort(self,key,direction):
        self.rows.sort(key=lambda row:row.get(key),reverse=direction<0);return self
    async def to_list(self, length=100):
        return deepcopy(self.rows[:length])


def _matches(row, filt):
    for key, expected in (filt or {}).items():
        actual = row.get(key)
        if isinstance(expected, dict):
            if "$in" in expected and actual not in expected["$in"]:
                return False
            if "$ne" in expected and actual == expected["$ne"]:
                return False
            if "$nin" in expected and any(v in expected["$nin"] for v in (actual if isinstance(actual, list) else [actual])):
                return False
            if "$exists" in expected and (key in row) != expected["$exists"]:
                return False
        elif key == "$or":
            if not any(_matches(row, alt) for alt in expected):
                return False
        elif key == "$and":
            if not all(_matches(row, part) for part in expected):
                return False
        elif actual != expected:
            return False
    return True


class FakeCollection:
    def __init__(self):
        self.rows = []

    async def find_one(self, filt, projection=None):
        for row in self.rows:
            if _matches(row, filt):
                return dict(row)
        return None

    def find(self, filt, projection=None):
        return FakeCursor([r for r in self.rows if _matches(r, filt)])

    async def insert_one(self, doc):
        if '_id' in doc and any(r.get('_id')==doc['_id'] for r in self.rows):raise DuplicateKeyError('duplicate primary key')
        self.rows.append(deepcopy(doc))

    async def update_one(self, filt, update, upsert=False):
        for row in self.rows:
            if _matches(row,filt):
                row.update(deepcopy(update.get('$set',{})))
                for key in update.get('$unset',{}):row.pop(key,None)
                return SimpleNamespace(matched_count=1,modified_count=1,upserted_id=None)
        if upsert:
            row={**filt,**deepcopy(update.get('$setOnInsert',{})),**deepcopy(update.get('$set',{}))};self.rows.append(row)
            return SimpleNamespace(matched_count=0,modified_count=0,upserted_id=row.get('_id'))
        return SimpleNamespace(matched_count=0,modified_count=0,upserted_id=None)

    async def delete_one(self, filt):
        self.rows = [r for r in self.rows if not _matches(r, filt)]


class FakeDb:
    def __init__(self):
        for name in COLLECTIONS:
            setattr(self, name, FakeCollection())

    def __getattr__(self,name):
        if name.startswith('_'):raise AttributeError(name)
        value=FakeCollection();setattr(self,name,value);return value
    def __getitem__(self, name):
        return getattr(self, name)


def _app(db: FakeDb, *, role="admin", user_id="u_admin", full_name="Admin User") -> TestClient:
    async def get_current_user():
        return {"id": user_id, "role": role, "barn_id": "barn_a", "full_name": full_name, "email": f"{user_id}@example.test"}

    def require_setup_role(user):
        if user.get("role") not in {"admin", "barn_manager", "barn_owner"}:
            raise HTTPException(403, "Setup role required")

    async def list_collection(name, filt, sort_field=None):
        return await getattr(db, name).find(filt).to_list(1000)

    counter = {"n": 0}

    def new_id():
        counter["n"] += 1
        return f"id_{counter['n']}"

    app = FastAPI()
    app.include_router(build_router(
        db=db, get_current_user=get_current_user, require_setup_role=require_setup_role,
        roles=["admin", "barn_manager", "barn_owner", "trainer", "groom"],
        list_collection=list_collection, clean=lambda d: dict(d), new_id=new_id,
    ))
    return TestClient(app)


def _preview(client, kind, csv_text):
    r = client.post("/onboarding/csv-preview", json={"kind": kind, "csv_text": csv_text})
    assert r.status_code == 200, r.text
    return r.json()


def _commit(client, kind, rows):
    r = client.post("/onboarding/csv-commit", json={"kind": kind, "rows": rows, "reviewed": True})
    assert r.status_code == 200, r.text
    return r.json()


def _seed_horse(db, name="Valencia", hid="h1"):
    db.horses.rows.append({"id": hid, "barn_id": "barn_a", "name": name})


# ---------------------------------------------------------------- registry

def test_every_g0_kind_is_active_and_aliases_resolve():
    assert set(IMPORT_KINDS) >= {"riders", "staff", "feed_templates", "medications", "inventory",
                                 "recurring_schedules", "training", "service_providers"}
    assert normalize_import_kind("Supplies") == "inventory"
    assert normalize_import_kind("calendars") == "recurring_schedules"
    assert normalize_import_kind("training-logs") == "training"
    assert normalize_import_kind("providers") == "service_providers"
    assert "guardian_links" in DEFERRED_IMPORT_KINDS


@pytest.mark.parametrize("kind", sorted(IMPORT_KINDS))
def test_template_header_matches_registry(kind):
    r = _app(FakeDb()).get(f"/onboarding/csv-template?kind={kind}")
    assert r.status_code == 200, r.text
    assert r.json()["text"].strip().split(",") == list(IMPORT_KINDS[kind].template)


def test_kind_catalog_lists_active_and_deferred():
    data = _app(FakeDb()).get("/onboarding/csv-kinds").json()["kinds"]
    by_kind = {k["kind"]: k for k in data}
    assert by_kind["staff"]["setup_role_required"] is True
    assert by_kind["guardian_links"]["status"] == "deferred"


# ---------------------------------------------------------------- riders

def test_rider_minor_status_is_conservative():
    assert rider_minor_status({"age": "30"}) == "adult"
    assert rider_minor_status({"age": "16"}) == "minor_13_to_17"
    assert rider_minor_status({"birthdate": "2018-01-01"}) == "under_13"
    assert rider_minor_status({}) == "unknown"
    # a stated adult status never loosens a minor birthdate
    assert rider_minor_status({"minor_status": "adult", "birthdate": "2015-06-01"}) == "under_13"


def test_riders_import_holds_minors_and_unknown_ages_and_creates_adults():
    db = FakeDb()
    db.users.rows.append({"id": "t1", "barn_id": "barn_a", "role": "trainer", "full_name": "Avery Trainer"})
    client = _app(db)
    csv_text = (
        "full_name,age,birthdate,skill_level,trainer\n"
        "Grown Rider,34,,advanced,Avery Trainer\n"
        "Teen Rider,15,,beginner,\n"
        "Mystery Rider,,,intermediate,\n"
        "Young Rider,,2018-04-02,beginner,\n"
    )
    preview = _preview(client, "riders", csv_text)
    statuses = [r["status"] for r in preview["row_reviews"]]
    assert statuses == ["ready", "hold", "hold", "hold"]
    assert preview["review_summary"] == {"ready": 1, "warnings": 0, "holds": 3, "errors": 0}
    assert preview["commit_allowed"] is True
    assert "Guardian review required" in preview["row_reviews"][1]["messages"][0]
    assert db.riders.rows == []

    result = _commit(client, "riders", preview["rows"])
    assert {k:result[k] for k in ('created','skipped','held','errors','reviewed','review_required','kind')} == {"created": 1, "skipped": 0, "held": 3, "errors": 0, "reviewed": True,
                      "review_required": True, "kind": "riders"}
    assert [r["full_name"] for r in db.riders.rows] == ["Grown Rider"]
    created = db.riders.rows[0]
    assert created["minor_status"] == "adult"
    assert created["trainer_id"] == "t1"
    assert created["barn_id"] == "barn_a"
    assert created["source"] == "csv_import"


def test_riders_commit_recheck_holds_a_row_edited_into_a_minor():
    # The client sends back the previewed rows; commit re-classifies them, so a
    # row altered after preview cannot slip a minor through.
    db = FakeDb()
    client = _app(db)
    result = _commit(client, "riders", [{"full_name": "Edited Rider", "age": "12"}])
    assert result["held"] == 1 and result["created"] == 0
    assert db.riders.rows == []


# ---------------------------------------------------------------- staff

def test_staff_import_creates_unsent_pending_invites_and_needs_a_setup_role():
    db = FakeDb()
    db.invites.rows.append({"id": "inv0", "barn_id": "barn_a", "email": "already@example.test", "status": "pending"})
    db.users.rows.append({"id": "u9", "email": "member@example.test"})
    client = _app(db)
    csv_text = (
        "email,full_name,role\n"
        "new@example.test,New Groom,groom\n"
        "already@example.test,Dup Person,trainer\n"
        "member@example.test,Existing Member,trainer\n"
        "bad-role@example.test,Bad Role,ceo\n"
        "not-an-email,No At,groom\n"
    )
    preview = _preview(client, "staff", csv_text)
    assert [r["status"] for r in preview["row_reviews"]] == ["ready", "warning", "ready", "error", "error"]
    assert preview["commit_allowed"] is False
    assert "not one of" in preview["row_reviews"][3]["messages"][0]

    good_rows = preview["rows"][:3]
    result = _commit(client, "staff", good_rows)
    assert result["created"] == 2 and result["skipped"] == 1
    created = [i for i in db.invites.rows if i.get("source") == "csv_import"]
    assert {i["email"] for i in created} == {"new@example.test", "member@example.test"}
    for invite in created:
        assert invite["status"] == "pending"
        assert invite["sends"] == []                # nothing mailed by import
        assert len(invite["token_hash"]) == 64      # sha256 of a token nobody saw
        assert invite["invited_by_id"] == "u_admin"
    # R1(b), lead 12 Nov 2026: whether the address already has an account is neither shown nor stored.
    assert preview["row_reviews"][2]["messages"] == []
    assert all("existing_user_id" not in invite for invite in created)

    denied = _app(FakeDb(), role="trainer", user_id="u_t").post(
        "/onboarding/csv-preview", json={"kind": "staff", "csv_text": "email,role\nx@example.test,groom\n"})
    assert denied.status_code == 403


# ---------------------------------------------------------------- medications

def test_medications_import_resolves_horse_and_validates_dosage():
    db = FakeDb()
    _seed_horse(db)
    db.medications.rows.append({"id": "m0", "barn_id": "barn_a", "horse_id": "h1", "name": "Bute"})
    client = _app(db)
    csv_text = (
        "horse,name,dosage,route,frequency,times\n"
        "Valencia,Bute,2 g,oral,daily,08:00;18:00\n"
        "Valencia,Equioxx,57 mg,oral,daily,08:00\n"
        "Nobody,Equioxx,57 mg,oral,daily,\n"
        "Valencia,Banamine,lots,oral,as needed,\n"
    )
    preview = _preview(client, "medications", csv_text)
    assert [r["status"] for r in preview["row_reviews"]] == ["warning", "ready", "error", "error"]
    assert "not found" in preview["row_reviews"][2]["messages"][0]
    assert "Dosage" in preview["row_reviews"][3]["messages"][0]
    assert db.medications.rows[-1]["id"] == "m0"

    result = _commit(client, "medications", preview["rows"][:2])
    assert result["created"] == 1 and result["skipped"] == 1
    new = db.medications.rows[-1]
    assert new["name"] == "Equioxx" and new["horse_id"] == "h1" and new["times"] == ["08:00"]
    assert new["route"] == "oral"   # what the sheet said


def test_a_medication_row_with_no_route_imports_with_none():
    """Founder C54 (3 Nov 2026): a blank route cell stays blank; the import never writes "oral" for the person."""
    db = FakeDb()
    _seed_horse(db)
    client = _app(db)
    preview = _preview(client, "medications", "horse,name,dosage,route,frequency\nValencia,Equioxx,57 mg,,daily\n")
    assert [r["status"] for r in preview["row_reviews"]] == ["ready"]
    _commit(client, "medications", preview["rows"])
    assert db.medications.rows[-1]["route"] is None


# ---------------------------------------------------------------- feed, inventory, schedules

def test_feed_templates_validate_meal_and_dedupe_on_meal_and_types():
    db = FakeDb()
    db.feed_templates.rows.append({"id": "f0", "barn_id": "barn_a", "meal": "morning", "hay_type": "Timothy", "grain_type": "Senior"})
    client = _app(db)
    preview = _preview(client, "feed", "meal,hay_type,hay_lbs,grain_type,grain_lbs\nmorning,Timothy,10,Senior,2\nevening,Timothy,12,,\nbrunch,,,,\n")
    assert [r["status"] for r in preview["row_reviews"]] == ["warning", "ready", "error"]
    result = _commit(client, "feed_templates", preview["rows"][:2])
    assert result["created"] == 1 and result["skipped"] == 1
    assert db.feed_templates.rows[-1]["meal"] == "evening" and db.feed_templates.rows[-1]["hay_lbs"] == 12.0


def test_supplies_alias_writes_inventory_rows():
    db = FakeDb()
    client = _app(db)
    preview = _preview(client, "supplies", "category,name,quantity,unit,reorder_at\nmedical,Vet wrap,24,rolls,6\n,Fly spray,3,bottles,1\n")
    assert preview["kind"] == "inventory"
    assert all(r["status"] == "ready" for r in preview["row_reviews"])
    _commit(client, "supplies", preview["rows"])
    assert [(i["category"], i["name"], i["quantity"]) for i in db.inventory.rows] == [("medical", "Vet wrap", 24.0), ("supplies", "Fly spray", 3.0)]


def test_calendars_alias_resolves_location_and_days():
    db = FakeDb()
    db.locations.rows.append({"id": "loc1", "barn_id": "barn_a", "name": "North Pasture"})
    client = _app(db)
    preview = _preview(client, "calendars",
                       "type,name,time,days_of_week,location\n"
                       "turnout,Morning turnout,07:30,Mon;Tue;Wed,North Pasture\n"
                       "turnout,Weekend turnout,08:00,Sat/Sun,South Field\n"
                       "party,Bad type,,,\n"
                       "feed,Bad time,7am,,\n")
    assert [r["status"] for r in preview["row_reviews"]] == ["ready", "ready", "error", "error"]
    assert "not found" in preview["row_reviews"][1]["messages"][0]
    _commit(client, "recurring_schedules", preview["rows"][:2])
    first, second = db.recurring_schedules.rows
    assert first["days_of_week"] == ["mon", "tue", "wed"] and first["location_id"] == "loc1"
    assert second["days_of_week"] == ["sat", "sun"] and second["location_id"] is None


# ---------------------------------------------------------------- training and providers

def test_training_import_is_internal_and_resolves_trainer_by_name():
    db = FakeDb()
    _seed_horse(db)
    db.users.rows.append({"id": "t1", "barn_id": "barn_a", "role": "trainer", "full_name": "Avery Trainer"})
    client = _app(db)
    preview = _preview(client, "training_logs",
                       "horse,date,trainer,discipline,rating,notes\n"
                       "Valencia,2026-09-01,Avery Trainer,flatwork,4,Soft in the bridle\n"
                       "Valencia,2026-09-02,Nobody Here,jumping,,\n"
                       "Valencia,Sept 3,Avery Trainer,,,\n")
    assert [r["status"] for r in preview["row_reviews"]] == ["ready", "error", "error"]
    _commit(client, "training", preview["rows"][:1])
    doc = db.training.rows[0]
    assert doc["trainer_id"] == "t1" and doc["horse_name"] == "Valencia"
    assert doc["owner_visible"] is False and doc["safety_stop"] is False and doc["student_profile_id"] is None


def test_trainer_importing_training_can_only_log_their_own_sessions():
    db = FakeDb()
    _seed_horse(db)
    client = _app(db, role="trainer", user_id="t1", full_name="Avery Trainer")
    preview = _preview(client, "training", "horse,date,trainer\nValencia,2026-09-01,Someone Else\nValencia,2026-09-02,\n")
    assert [r["status"] for r in preview["row_reviews"]] == ["error", "ready"]
    _commit(client, "training", preview["rows"][1:])
    assert db.training.rows[0]["trainer_id"] == "t1"


def test_service_providers_require_a_known_category_and_dedupe_on_email():
    db = FakeDb()
    db.service_providers.rows.append({"id": "sp_0", "barn_id": "barn_a", "category": "vet", "name": "Dr Old", "email": "vet@example.test"})
    client = _app(db)
    preview = _preview(client, "providers",
                       "name,category,email,is_primary_for_barn\n"
                       "Dr New,vet,vet@example.test,yes\n"
                       "Sam Shoes,farrier,,\n"
                       "Someone,plumber,,\n")
    assert [r["status"] for r in preview["row_reviews"]] == ["warning", "ready", "error"]
    _commit(client, "service_providers", preview["rows"][:2])
    new = db.service_providers.rows[-1]
    assert new["name"] == "Sam Shoes" and new["id"].startswith("sp_") and new["status"] == "active"
    assert new["provider_user_id"] is None


# ---------------------------------------------------------------- contracts

def test_preview_never_writes_for_any_kind():
    db = FakeDb()
    _seed_horse(db)
    client = _app(db)
    samples = {
        "riders": "full_name,age\nA,30\n", "staff": "email,role\na@example.test,groom\n",
        "feed_templates": "meal\nmorning\n", "medications": "horse,name,dosage,frequency\nValencia,X,1 ml,daily\n",
        "inventory": "name\nHay\n", "recurring_schedules": "type,name\nfeed,AM\n",
        "training": "horse,date\nValencia,2026-09-01\n", "service_providers": "name,category\nA,vet\n",
    }
    for kind, text in samples.items():
        assert _preview(client, kind, text)["review_summary"]["ready"] == 1, kind
    for name in COLLECTIONS:
        if name != "horses":
            assert getattr(db, name).rows == [], name


def test_frontend_mounts_the_import_panel_on_every_expanded_step():
    records = (ROOT / "frontend/src/components/onboarding/RecordsStep.jsx").read_text(encoding="utf-8")
    crud = (ROOT / "frontend/src/components/onboarding/CrudStep.jsx").read_text(encoding="utf-8")
    staff = (ROOT / "frontend/src/components/onboarding/StaffStep.jsx").read_text(encoding="utf-8")
    bulk = (ROOT / "frontend/src/pages/BulkImport.jsx").read_text(encoding="utf-8")
    assert "export const CsvImportPanel" in records
    assert "noCsv" not in records.split("export const RidersStep")[1]
    assert "<CsvImportPanel" in crud and 'csvKind: "recurring_schedules"' in crud
    assert '<CsvImportPanel kind="staff"' in staff
    assert 'api.get("/onboarding/csv-kinds", config)' in bulk
