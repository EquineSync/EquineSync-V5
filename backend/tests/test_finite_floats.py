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
from fastapi import Body, Cookie, FastAPI, Form, Header, Path as PathParam, Query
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
ROUTE_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "trace", "api_route"}
PARAMETER_MARKERS = {"Query", "Path", "Body", "Header", "Cookie", "Form"}
FLOAT_NAMES = {"float", "PositiveFloat", "NegativeFloat", "NonNegativeFloat", "NonPositiveFloat", "confloat"}
# FastAPI drops the mark from a bare FiniteFloat with a parameter default, so that one form refuses nothing, and allow_inf_nan=False on
# a list parameter fails every request. Inside Annotated the mark survives, for every kind of parameter, and a required one stays required.
PARAMETER_ADVICE = ("On a route parameter put the whole type inside Annotated with its marker: x: Annotated[FiniteFloat, Query()], with "
                    "Optional[FiniteFloat] or List[FiniteFloat] in place of FiniteFloat where that's what it is. Keep the marker (Query, Path, "
                    "Body, Header, Cookie, Form; a bare list is Body) and its other arguments, and move its default after the annotation: "
                    "= 0, = None, = []. A required parameter or a path parameter has no default: leave ... out. A limit in the type "
                    "(PositiveFloat, confloat) moves into the marker, Query(gt=0), or on a list onto the item: "
                    "List[Annotated[FiniteFloat, Field(gt=0)]]. A bare x: FiniteFloat = Query(0) still reads \"inf\".")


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
    return (isinstance(annotation, ast.Name) and annotation.id == "FiniteFloat" and isinstance(default, ast.Call)
            and getattr(default.func, "id", getattr(default.func, "attr", "")) in PARAMETER_MARKERS)


def float_attributes(source: str, name: str = "") -> List[str]:
    found = []
    tree = ast.parse(source)
    registered = set()
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "add_api_route":
            handler = call.args[1] if len(call.args) > 1 else next((k.value for k in call.keywords if k.arg == "endpoint"), None)
            registered |= {handler.id} if isinstance(handler, ast.Name) else set()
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


def query(client, value):
    return client.post("/a", params={"x": value})


def form(client, value):
    return client.post("/a", data={"x": value})


def embedded(client, value):
    return client.post("/a", json={"x": value})


def body_list(client, value):
    return client.post("/a", json=[value])


def header(client, value):
    return client.post("/a", headers={"x": value})


def cookie(client, value):
    return client.post("/a", headers={"Cookie": f"x={value}"})


# Absent is what a request with no value answers: a status, and for a 200 what the handler saw.
ADVICE_FORMS = {
    "required": ("x: Annotated[FiniteFloat, Query()]", query, 422),
    "default": ("x: Annotated[FiniteFloat, Query()] = 0", query, "0.0"),
    "optional": ("x: Annotated[Optional[FiniteFloat], Query()] = None", query, "None"),
    "limit": ("x: Annotated[FiniteFloat, Query(ge=0)] = 0", query, "0.0"),
    "embedded": ("x: Annotated[FiniteFloat, Body(embed=True)]", embedded, 422),
    "header": ("x: Annotated[FiniteFloat, Header()]", header, 422),
    "cookie": ("x: Annotated[FiniteFloat, Cookie()]", cookie, 422),
    "form": ("x: Annotated[FiniteFloat, Form()]", form, 422),
    "list": ("x: Annotated[List[FiniteFloat], Query()]", query, 422),
    "list-default": ("x: Annotated[List[FiniteFloat], Query()] = []", query, "[]"),
    "list-body": ("x: Annotated[List[FiniteFloat], Body()]", body_list, 422),
    "list-optional": ("x: Annotated[Optional[List[FiniteFloat]], Query()] = None", query, "None"),
}


def advice_app(path, signature):
    space = {"Annotated": Annotated, "Body": Body, "Cookie": Cookie, "Field": Field, "FiniteFloat": FiniteFloat, "Form": Form, "Header": Header,
             "List": List, "Optional": Optional, "Path": PathParam, "Query": Query}
    exec(f"from __future__ import annotations\ndef a({signature}):\n    return {{\"x\": str(x)}}\n", space)
    app = FastAPI()
    app.post(path)(space["a"])
    return app


@pytest.mark.parametrize("signature, send, absent", ADVICE_FORMS.values(), ids=ADVICE_FORMS.keys())
def test_the_advice_works_for_every_kind_of_parameter(signature, send, absent):
    app = advice_app("/a", signature)
    probe = TestClient(app, raise_server_exceptions=False)
    assert send(probe, "inf").status_code == 422
    answer = send(probe, "1.5")
    assert answer.status_code == 200 and "1.5" in answer.json()["x"]
    empty = probe.post("/a")
    assert (empty.status_code == absent) if isinstance(absent, int) else (empty.json() == {"x": absent})
    assert plain_params(app) == []
    assert float_attributes(f"@router.post('/a')\ndef a({signature}):\n    return {{}}\n") == []


def test_the_advice_works_for_a_path_parameter():
    app = advice_app("/a/{x}", "x: Annotated[FiniteFloat, Path()]")
    probe = TestClient(app, raise_server_exceptions=False)
    assert probe.post("/a/inf").status_code == 422 and probe.post("/a/1.5").status_code == 200
    assert plain_params(app) == []


@pytest.mark.parametrize("signature", ["x: Annotated[FiniteFloat, Query(gt=0)]", "x: Annotated[List[Annotated[FiniteFloat, Field(gt=0)]], Query()]"], ids=["single", "list"])
def test_a_limit_moved_as_the_message_says_still_holds(signature):
    probe = TestClient(advice_app("/a", signature), raise_server_exceptions=False)
    assert query(probe, "-1").status_code == 422 and query(probe, "inf").status_code == 422 and query(probe, "1.5").status_code == 200
    assert float_attributes(f"@router.post('/a')\ndef a({signature}):\n    return {{}}\n") == []


def test_the_message_names_what_those_forms_use():
    for part in ("Annotated[FiniteFloat, Query()]", "Optional[FiniteFloat]", "List[FiniteFloat]", "= None", "= []", "leave ... out", "Query(gt=0)", "List[Annotated[FiniteFloat, Field(gt=0)]]", "Query", "Path", "Body", "Header", "Cookie", "Form"):
        assert part in PARAMETER_ADVICE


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
    assert float_attributes("def a(rate: float):\n    return {}\nrouter.add_api_route('/a', endpoint=a)\n") == [":a.rate"]
    assert float_attributes("@router.trace('/a')\ndef a(rate: float):\n    return {}\n") == [":a.rate"]
    assert float_attributes("@router.get('/a')\ndef a(x: FiniteFloat = Depends(y), z: FiniteFloat = 0):\n    return {}\n") == []
    for marker in ("Query", "Path", "Body", "Header", "Cookie", "Form"):
        for call in (marker, f"fastapi.{marker}"):
            assert float_attributes(f"@router.get('/a')\ndef a(x: FiniteFloat = {call}(0)):\n    return {{}}\n") == [":a.x"]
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
