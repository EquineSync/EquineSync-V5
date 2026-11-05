"""A number field can't be given infinity as a string.

Pydantic reads the string "inf" as infinity on a plain float, and JSON can't carry the result. A parser can only stop a bare
number; a string only stops at the field, so every float field in an app model is pydantic's FiniteFloat.
"""
from __future__ import annotations

import ast
import sys
import typing
from pathlib import Path
from typing import Annotated, Dict, List, NewType, Optional

from typing_extensions import TypeAliasType

import pytest
from fastapi import Body, FastAPI, Query
from fastapi.dependencies.utils import get_flat_dependant
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field, FiniteFloat, PositiveFloat, ValidationError

import server  # noqa: F401  (every route module, so every model is loaded)
from routes.billing import CatalogItemUpdate, InvoiceIn
from routes.onboarding import FeedTemplateIn
from test_c103_minor_owner_writes import BARN, _headers, _seed

MANAGER = _headers("manager", "barn_manager")
BACKEND = Path(__file__).resolve().parents[1]
ROUTE_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "api_route"}
FLOAT_NAMES = {"float", "PositiveFloat", "NegativeFloat", "NonNegativeFloat", "NonPositiveFloat", "confloat"}
# FastAPI drops the mark from a bare FiniteFloat with a Query or Body default, so that one form refuses nothing. allow_inf_nan=False
# on a list parameter fails every request, so the advice is one form that works for all of them.
PARAMETER_ADVICE = ("On a route parameter write Optional[FiniteFloat] = Query(None), Annotated[FiniteFloat, Query()] = 0 or "
                    "List[FiniteFloat] = Query([]). A bare FiniteFloat = Query(0) still reads \"inf\".")


def plain_float(tp) -> bool:
    if hasattr(tp, "__supertype__"):  # a NewType
        return plain_float(tp.__supertype__)
    if hasattr(tp, "__value__"):  # a type statement's alias
        return plain_float(tp.__value__)
    if typing.get_origin(tp) is Annotated:
        base, *marks = typing.get_args(tp)
        return not any(getattr(mark, "allow_inf_nan", None) is False for mark in marks) and plain_float(base)
    return tp is float or any(plain_float(arg) for arg in typing.get_args(tp))


def is_plain(field) -> bool:
    return plain_float(field.annotation) and not any(getattr(mark, "allow_inf_nan", None) is False for mark in field.metadata)


def plain_fields(model) -> List[str]:
    return [name for name, field in model.model_fields.items() if is_plain(field)]


def plain_params(app) -> List[str]:
    found = []
    for route in app.routes:
        if isinstance(route, APIRoute):
            flat = get_flat_dependant(route.dependant, skip_repeats=True)
            found += [f"{route.path}:{param.name}" for param in (*flat.path_params, *flat.query_params, *flat.header_params, *flat.cookie_params, *flat.body_params)
                      if is_plain(param.field_info)]
    return found


def names_a_float(annotation) -> bool:
    return any((isinstance(n, ast.Name) and n.id in FLOAT_NAMES) or (isinstance(n, ast.Constant) and n.value in FLOAT_NAMES)
               for n in ast.walk(annotation))


def loses_its_mark(annotation, default) -> bool:
    return isinstance(annotation, ast.Name) and annotation.id == "FiniteFloat" and isinstance(default, ast.Call)


def float_attributes(source: str, name: str = "") -> List[str]:
    found = []
    tree = ast.parse(source)
    registered = {call.args[1].id for call in ast.walk(tree) if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "add_api_route"
                  and len(call.args) > 1 and isinstance(call.args[1], ast.Name)}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            found += [f"{name}:{node.name}.{item.target.id}" for item in node.body if isinstance(item, ast.AnnAssign)
                      and isinstance(item.target, ast.Name) and names_a_float(item.annotation)]
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (node.name in registered or any(
                isinstance(d, ast.Call) and getattr(d.func, "attr", "") in ROUTE_VERBS for d in node.decorator_list)):
            args = node.args
            positional = [*args.posonlyargs, *args.args]
            defaults = {**dict(zip(reversed(positional), reversed(args.defaults))), **dict(zip(args.kwonlyargs, args.kw_defaults))}
            found += [f"{name}:{node.name}.{arg.arg}" for arg in (*positional, *args.kwonlyargs) if arg.annotation
                      and (names_a_float(arg.annotation) or loses_its_mark(arg.annotation, defaults.get(arg)))]
    return found


def app_models(base=BaseModel):
    for model in base.__subclasses__():
        file = str(getattr(sys.modules.get(model.__module__), "__file__", ""))
        if file.startswith(str(BACKEND)) and f"{BACKEND}/tests/" not in file:
            yield model
        yield from app_models(model)


Money = NewType("Money", float)
Aliased = TypeAliasType("Aliased", float)


class Plain(BaseModel):
    bare: float = 0
    positive: PositiveFloat = 1
    money: Money = Money(0)
    aliased: Aliased = 0
    optional: Optional[float] = None
    union: float | None = None
    listed: List[float] = []
    mapped: Dict[str, Optional[float]] = {}
    fine: FiniteFloat = 0
    fine_optional: Optional[FiniteFloat] = None
    fine_listed: List[FiniteFloat] = []
    fine_with_limit: float = Field(0, gt=-1, allow_inf_nan=False)
    words: str = ""
    count: int = 0


def test_the_check_tells_a_plain_float_from_a_finite_one():
    assert plain_fields(Plain) == ["bare", "positive", "money", "aliased", "optional", "union", "listed", "mapped"]


def test_the_check_reads_route_parameters():
    app = FastAPI()

    @app.post("/a/{part}")
    def a(part: float, rate: float = Query(0), amount: float = Body(..., embed=True), dropped: FiniteFloat = Query(0),
          fine: Optional[FiniteFloat] = Query(None), noted: Annotated[FiniteFloat, Query()] = 0, words: str = Query("")):
        return {}

    assert sorted(plain_params(app)) == ["/a/{part}:amount", "/a/{part}:dropped", "/a/{part}:part", "/a/{part}:rate"]


@pytest.mark.parametrize("spelling", ["Optional[FiniteFloat] = Query(None)", "Annotated[FiniteFloat, Query()] = 0", "List[FiniteFloat] = Query([])"])
def test_the_advice_given_works(spelling):
    assert spelling in PARAMETER_ADVICE
    source = f"from __future__ import annotations\ndef a(x: {spelling}):\n    return {{\"x\": str(x)}}\n"
    space = {"Annotated": Annotated, "FiniteFloat": FiniteFloat, "List": List, "Optional": Optional, "Query": Query}
    exec(source, space)
    app = FastAPI()
    app.get("/a")(space["a"])
    probe = TestClient(app, raise_server_exceptions=False)
    assert probe.get("/a", params={"x": "inf"}).status_code == 422
    assert probe.get("/a", params={"x": "1.5"}).status_code == 200
    assert float_attributes(f"@router.get('/a')\ndef a(x: {spelling}):\n    return {{}}\n") == []


def test_no_route_takes_a_plain_float():
    assert len(server.app.routes) > 1000  # the check reads the real routes
    found = plain_params(server.app)
    assert found == [], f"{found} would read the string \"inf\" as infinity. {PARAMETER_ADVICE}"


def test_no_app_model_has_a_plain_float():
    models = set(app_models())
    assert InvoiceIn in models and FeedTemplateIn in models and len(models) > 100  # the scan reads the real app
    assert any(m.__module__ in ("notifications", "task_engine") for m in models)  # top-level modules count too
    found = sorted(f"{m.__module__}.{m.__name__}.{name}" for m in models for name in plain_fields(m))
    assert found == [], (f"{found} would read the string \"inf\" as infinity, which JSON can't carry. Use FiniteFloat from pydantic "
                         "in place of float: it reads every real number the same.")


def test_a_module_the_app_didn_t_import_is_held_to_it_too():
    assert float_attributes("class A(Base):\n    x: Optional[float] = None\n    y: FiniteFloat = 0\n    z: str = ''\n    w: PositiveFloat = 1\n    v: 'float' = 0\n") == [":A.x", ":A.w", ":A.v"]
    route = "@router.get('/a')\ndef a(early: float, /, rate: float = Query(0), dropped: FiniteFloat = Query(0), fine: Optional[FiniteFloat] = Query(None), *, late: float = Query(0)):\n    return {}\n"
    assert float_attributes(route) == [":a.early", ":a.rate", ":a.dropped", ":a.late"]
    assert float_attributes("@router.head('/a')\ndef a(rate: float):\n    return {}\n") == [":a.rate"]
    assert float_attributes("def a(rate: float):\n    return {}\nrouter.add_api_route('/a', a)\n") == [":a.rate"]
    assert float_attributes("def a(rate: float = 0):\n    return rate\n") == []  # a helper isn't a route
    files = [f for folder in ("routes", "core", "services") for f in (BACKEND / folder).rglob("*.py")] + list(BACKEND.glob("*.py"))
    assert BACKEND / "routes" / "billing.py" in files  # the scan reads the real source
    found = [hit for f in files for hit in float_attributes(f.read_text(), f.name)]
    assert found == [], f"{found} would read the string \"inf\" as infinity. Use FiniteFloat from pydantic in place of float. {PARAMETER_ADVICE}"


@pytest.mark.parametrize("value", ["inf", "Infinity", "-inf", "nan", "NaN", float("inf"), float("nan")], ids=repr)
def test_a_model_refuses_it(value):
    with pytest.raises(ValidationError) as caught:
        FeedTemplateIn(meal="morning", hay_lbs=value)
    assert caught.value.errors()[0]["type"] == "finite_number"


@pytest.mark.parametrize("value", [1e308, 19.99, 0.1, 0.30000000000000004, 5e-324, 3, "19.99", "1e308"], ids=repr)
def test_a_real_number_reads_as_it_did(value):
    assert CatalogItemUpdate(unit_amount=value).unit_amount == float(value)


@pytest.mark.parametrize("value", ["inf", "Infinity", "-Infinity", "NaN"])
def test_a_feed_template_refuses_it_and_stores_nothing(client, isolated_app_database, value):
    _seed(isolated_app_database, client)
    response = client.post("/api/feed-templates", json={"meal": "morning", "hay_lbs": value}, headers=MANAGER)
    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["loc"] == ["body", "hay_lbs"] and response.json()["detail"][0]["type"] == "finite_number"
    assert isolated_app_database.feed_templates.count_documents({"barn_id": BARN}) == 0


def test_inventory_refuses_it_and_stores_nothing(client, isolated_app_database):
    _seed(isolated_app_database, client)
    body = {"name": "Probe", "category": "feed", "reorder_at": "inf", "cost_per_unit": "NaN"}
    response = client.post("/api/inventory", json=body, headers=MANAGER)
    assert response.status_code == 422, response.text
    assert [error["loc"] for error in response.json()["detail"]] == [["body", "reorder_at"], ["body", "cost_per_unit"]]
    assert isolated_app_database.inventory.count_documents({"name": "Probe"}) == 0


def test_a_real_number_as_a_string_still_saves(client, isolated_app_database):
    _seed(isolated_app_database, client)
    response = client.post("/api/feed-templates", json={"meal": "morning", "hay_lbs": "12.5"}, headers=MANAGER)
    assert response.status_code in (200, 201), response.text
    assert isolated_app_database.feed_templates.find_one({"barn_id": BARN})["hay_lbs"] == 12.5
