"""Local ASGI read projection with an injected in-memory collection reader.
No server module, real Mongo, runtime, or provider is invoked.
"""
from copy import deepcopy
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from routes.onboarding import build_router, InventoryIn
from pydantic import ValidationError

@pytest.mark.parametrize("quantity,expected", [(None, None), (False, None), ([], None), ("", None), (" ", None), ("unknown", None), ("0x10", None), ("0b10", None), ("0o10", None), ("1_000", None), ("١٢", None), (0, True), (2, True), (8, False)])
def test_read_projection_does_not_turn_unknown_stock_into_low_stock(quantity, expected):
    observed = []
    actor = {"id": "manager-1", "role": "barn_manager", "barn_id": "barn-1"}
    source = {"id": "item-1", "barn_id": "barn-1", "name": "Reviewed hay", "quantity": quantity, "reorder_at": 3}
    async def user(): return actor
    async def read(collection, query):
        observed.append((collection, query)); return [deepcopy(source)]
    app = FastAPI()
    app.include_router(build_router(db=None, get_current_user=user, require_setup_role=lambda _: None, roles=[], list_collection=read, clean=lambda doc: doc, new_id=lambda: "unused"), prefix="/api")
    with TestClient(app) as client:
        response = client.get("/api/inventory")
    assert response.status_code == 200, response.text
    row = response.json()[0]
    assert row["quantity"] == (None if expected is None else quantity)
    assert row["low_stock"] is expected
    assert observed == [("inventory", {"barn_id": "barn-1", "archived_at": {"$exists": False}})]
    assert source["quantity"] == quantity


@pytest.mark.parametrize("value", [None, "", " "])
def test_inventory_input_preserves_deliberately_unknown_current_stock(value):
    assert InventoryIn(category="hay", name="Reviewed hay", quantity=value).quantity is None


def test_missing_current_stock_is_unknown_but_explicit_zero_is_retained():
    assert InventoryIn(category="hay", name="Reviewed hay").quantity is None
    assert InventoryIn(category="hay", name="Reviewed hay", quantity=0).quantity == 0


@pytest.mark.parametrize("value", [False, "not a number", "0x10", "0b10", "0o10", "1_000", "١٢", float("nan"), float("inf")])
def test_inventory_input_refuses_nonfinite_or_invalid_current_stock(value):
    with pytest.raises(ValidationError):
        InventoryIn(category="hay", name="Reviewed hay", quantity=value)


@pytest.mark.parametrize("quantity_fields, expected", [({}, None), ({"quantity": ""}, None), ({"quantity": 0}, 0)])
def test_create_then_read_preserves_unknown_and_explicit_zero(quantity_fields, expected):
    from test_ai_draft_pipeline import FakeDb
    db = FakeDb()
    actor = {"id": "manager-1", "role": "barn_manager", "barn_id": "barn-1"}
    async def user(): return actor
    async def read(collection, query):
        return [deepcopy(row) for row in db[collection].rows if row.get("barn_id") == query["barn_id"]]
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=user, require_setup_role=lambda _: None, roles=[], list_collection=read, clean=lambda doc: doc, new_id=lambda: "created-stock-1"), prefix="/api")
    with TestClient(app) as client:
        created = client.post("/api/inventory", json={"category": "hay", "name": "Reviewed hay", "reorder_at": 3, **quantity_fields})
        assert created.status_code == 200, created.text
        assert created.json()["quantity"] == expected
        row = client.get("/api/inventory").json()[0]
    assert row["quantity"] == expected
    assert row["low_stock"] is (None if expected is None else True)
    assert len(db["inventory"].rows) == 1


def test_reviewed_ai_unknown_stock_survives_handoff_to_active_inventory():
    import json
    from pathlib import Path
    from test_ai_draft_pipeline import FakeDb, app_for
    fixture = json.loads((Path(__file__).resolve().parents[2] / "frontend/src/testFixtures/aiUploadObservations.json").read_text())["photo"]
    class Extractor:
        async def extract(self, **_kwargs): return deepcopy(fixture["draft_result"])
    db = FakeDb()
    actor = {"id": "manager-1", "role": "barn_manager", "barn_id": "barn-1"}
    async def user(): return actor
    async def read(collection, query):
        return [deepcopy(row) for row in db[collection].rows if row.get("barn_id") == query["barn_id"]]
    app = app_for(db, actor, extractor=Extractor())
    app.include_router(build_router(db=db, get_current_user=user, require_setup_role=lambda _: None, roles=[], list_collection=read, clean=lambda doc: doc, new_id=lambda: "unused"), prefix="/api")
    with TestClient(app) as client:
        drafted = client.post("/api/ai/draft-jobs", json={"source_type": fixture["source_type"], "source_text": "Synthetic source observation; current quantity deliberately unconfirmed"})
        assert drafted.status_code == 201, drafted.text
        job = drafted.json()["job"]
        assert db["inventory"].rows == []
        candidate = job["draft_result"]["draft_inventory_candidates"][1]
        body = {"expected_output_version": job["output_version"], "idempotency_key": "reviewed-current-stock-handoff", "lane": "inventory_supply", "items": [{"name": candidate["item_name"], "quantity": None, "unit": candidate.get("unit"), "storage_location": None, "review_status": "corrected"}]}
        saved = client.post(f"/api/ai/draft-jobs/{job['id']}/official-save", json=body)
        assert saved.status_code == 200, saved.text
        # A threshold is independent configuration, not a recovered stock fact.
        db["inventory"].rows[0]["reorder_at"] = 3
        row = client.get("/api/inventory").json()[0]
        assert row["quantity"] is None
        assert row["low_stock"] is None
        assert row["ai_assisted"] is True
        assert client.get(f"/api/ai/draft-jobs/{job['id']}").json()["job"]["draft_result"] == job["draft_result"]
    assert len(db["inventory"].rows) == 1


def test_csv_blank_stock_and_zero_remain_distinct_after_review_and_commit():
    from test_csv_import_expansion import FakeDb, _app, _preview, _commit
    db = FakeDb(); client = _app(db)
    preview = _preview(client, "inventory", "category,name,quantity,unit,reorder_at\nhay,Unknown hay,,bales,3\nhay,Confirmed zero,0,bales,3\n")
    assert all(row["status"] == "ready" for row in preview["row_reviews"])
    assert db.inventory.rows == []
    result = _commit(client, "inventory", preview["rows"])
    assert result["created"] == 2
    rows = client.get("/inventory").json()
    assert [(row["quantity"], row["low_stock"]) for row in rows] == [(None, None), (0, True)]


@pytest.mark.parametrize("value", ["pending", "NaN", "Infinity", "0x10", "0b10", "0o10", "1_000", "١٢"])
def test_csv_invalid_quantity_is_review_error_not_silent_zero(value):
    from test_csv_import_expansion import FakeDb, _app, _preview
    db = FakeDb(); client = _app(db)
    preview = _preview(client, "inventory", f"name,quantity\nUnconfirmed stock,{value}\n")
    assert preview["row_reviews"][0]["status"] == "error"
    assert db.inventory.rows == []


@pytest.mark.parametrize("text,expected", [("0", 0), ("-1.5", -1.5), (".5", .5), ("1.", 1), ("1e3", 1000), ("1E-2", .01), (" +2.5e+1 ", 25)])
def test_schema_decimal_scientific_grammar_matches_current_read_and_csv(text, expected):
    from core.inventory_stock import confirmed_quantity
    from core.onboarding_import_kinds import _build_inventory, ImportContext
    assert confirmed_quantity(text) == expected
    assert InventoryIn(category="hay", name="Hay", quantity=text).quantity == expected
    ctx = ImportContext(user={}, barn_id="barn", settings={"new_id": lambda: "item-1"})
    assert _build_inventory({"name": "Hay", "quantity": text}, ctx).doc["quantity"] == expected


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_historical_nonfinite_stock_has_safe_unknown_readback_without_changing_source(bad):
    import math
    actor = {"id": "manager-1", "role": "barn_manager", "barn_id": "barn-1"}
    original = {"id": "legacy-1", "barn_id": "barn-1", "name": "Legacy stock", "quantity": bad, "reorder_at": 3, "cost_per_unit": bad}
    async def user(): return actor
    async def read(collection, query): return [original]
    app = FastAPI()
    app.include_router(build_router(db=None, get_current_user=user, require_setup_role=lambda _: None, roles=[], list_collection=read, clean=lambda doc: doc, new_id=lambda: "unused"), prefix="/api")
    with TestClient(app) as client:
        response = client.get("/api/inventory")
    assert response.status_code == 200, response.text
    row = response.json()[0]
    assert row["quantity"] is None and row["low_stock"] is None and row["cost_per_unit"] is None
    assert not math.isfinite(original["quantity"])
    assert not math.isfinite(original["cost_per_unit"])
    assert original["reorder_at"] == 3
