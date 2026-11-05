"""A refusal says what's wrong and where, and never copies back what it refused.

Through the real app, before sign-in, where it matters. A small app holds the shapes no real route has.
"""
from __future__ import annotations

import json
from typing import List

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, field_validator

from core import quick_add_commands, refusal_detail, request_numbers

JSON_HEADERS = {"Content-Type": "application/json"}
LOGIN = "/api/auth/login"
SECRET = "correct-horse-battery"


def post(client, path, body):
    return client.post(path, content=body, headers=JSON_HEADERS)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = ""


class Rows(BaseModel):
    rows: List[int] = []


class Noisy(BaseModel):
    name: str = ""

    @field_validator("name")
    @classmethod
    def _quoted(cls, value):
        raise ValueError(f"{value} isn't allowed")


@pytest.fixture
def small():
    app = FastAPI()
    refusal_detail.install(app)

    @app.post("/strict")
    def strict(body: Strict):
        return {}

    @app.post("/rows")
    def rows(body: Rows):
        return {}

    @app.post("/noisy")
    def noisy(body: Noisy):
        return {}

    return TestClient(app, raise_server_exceptions=False)


def test_a_sign_in_never_gets_its_password_back(client):
    response = client.post(LOGIN, json={"email": "rider@fixtures.equinesync.invalid", "password": {"held": SECRET}})
    assert response.status_code == 422 and SECRET not in response.text
    assert response.json()["detail"][0]["loc"] == ["body", "password"]


def test_a_refusal_keeps_what_a_screen_reads(client):
    entry = client.post(LOGIN, json={"email": "rider@fixtures.equinesync.invalid"}).json()["detail"][0]
    assert set(entry) == {"type", "loc", "msg"} and entry["type"] == "missing" and entry["msg"] == "Field required"


@pytest.mark.parametrize("body", ['{"email": {"\\ud800": 1}, "password": "x"}', '{"email": "a@fixtures.equinesync.invalid", "password": "\\ud800"}',
                                  '{"email": "\\ud800@fixtures.equinesync.invalid", "password": "x"}'], ids=["key", "password", "email"])
def test_a_sign_in_with_a_lone_surrogate_isn_t_a_500(client, body):
    answer = TestClient(client.app, raise_server_exceptions=False).post(LOGIN, content=body, headers=JSON_HEADERS)
    assert answer.status_code == 422 and answer.json()["detail"][0]["type"] == "json_invalid"


def test_a_field_it_refuses_can_be_large_and_the_answer_stays_small(client):
    response = client.post(LOGIN, json={"email": ["x" * 200000], "password": "x"})
    assert response.status_code == 422 and len(response.content) < 1000


def test_a_deep_field_isn_t_walked(client):
    deep = "[" * 900 + "1" + "]" * 900
    response = post(client, LOGIN, '{"email": %s, "password": "x"}' % deep)
    assert response.status_code == 422 and len(response.content) < 1000


def test_many_mistakes_don_t_buy_a_large_answer(small):
    response = small.post("/rows", json={"rows": ["x"] * 5000})
    assert response.status_code == 422 and len(response.json()["detail"]) == request_numbers.NAMED


def test_a_refused_key_is_named_plainly(small):
    response = post(small, "/strict", '{"caf\\u00e9": 1, "%s": 2}' % ("k" * 500))
    assert response.status_code == 422
    assert [e["loc"] for e in response.json()["detail"]] == [["body", "caf?"], ["body", "k" * request_numbers.LONGEST_KEY]]


def test_a_deep_place_is_cut_short():
    errors = [{"type": "missing", "loc": ("body", *range(100)), "msg": "Field required"}]
    assert len(refusal_detail.detail(errors)[0]["loc"]) == request_numbers.DEEPEST + 1


def test_a_validator_s_message_can_t_buy_a_large_answer(small):
    response = small.post("/noisy", json={"name": "x" * 200000})
    assert response.status_code == 422 and len(response.json()["detail"][0]["msg"]) == refusal_detail.LONGEST_MESSAGE


def test_a_quick_add_refusal_is_held_to_it_too():
    error = RequestValidationError([{"type": "string_type", "loc": ("body", "name"), "msg": "Input should be a valid string", "input": {"held": SECRET}}])
    answer = quick_add_commands.rejected(error)
    body = json.loads(answer.body)
    assert answer.status_code == 422 and body["code"] == quick_add_commands.REJECTED
    assert body["detail"] == [{"type": "string_type", "loc": ["body", "name"], "msg": "Input should be a valid string"}]


def test_a_route_that_answers_its_own_way_still_does(client):
    response = client.post("/api/auth/login", json={"email": "not-an-address", "password": "x"})
    assert response.status_code in (401, 422) and "not-an-address" not in response.text


def test_an_ordinary_sign_in_is_untouched(client):
    response = client.post(LOGIN, json={"email": "nobody@fixtures.equinesync.invalid", "password": "x"})
    assert response.status_code != 422, response.text


def test_the_app_has_the_handler():
    import server

    assert server.app.exception_handlers[RequestValidationError] is refusal_detail._refused

