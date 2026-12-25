"""A refusal says what's wrong and where, and never copies back what it refused.

Through the real app, before sign-in, where it matters. A small app holds the shapes no real route has.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import List

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from core import mfa, quick_add_commands, refusal_detail, request_numbers
from task_engine import TaskTemplateIn
from test_privileged_session_p01d import SECRET_PWD, _enrol, _signup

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


class PreparedAt(BaseModel):
    prepared_at: str

    @field_validator("prepared_at")
    @classmethod
    def _read(cls, value):
        datetime.fromisoformat(value.replace("Z", "+00:00"))  # as core/care_preparations.py reads it
        return value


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
def test_a_sign_in_with_an_escaped_surrogate_isn_t_a_500(client, body):
    answer = TestClient(client.app, raise_server_exceptions=False).post(LOGIN, content=body, headers=JSON_HEADERS)
    assert answer.status_code == 422 and answer.json()["detail"][0]["type"] == "json_invalid"


@pytest.mark.parametrize("path", ["/api/auth/login", "/api/auth/refresh", "/api/auth/reset-password", "/api/auth/verify-email", "/api/invites/accept",
                                  "/api/auth/device-clear", "/api/auth/device-clear/done"])
@pytest.mark.parametrize("encoding", ["raw", "utf-16"])
def test_no_public_route_fails_on_a_surrogate_however_it_s_sent(client, path, encoding):
    body = {"raw": b'{"email": "\xed\xa0\x80@a.invalid", "password": "x", "token": "\xed\xa0\x80", "refresh_token": "\xed\xa0\x80", "new_password": "x"}',
            "utf-16": '{"email": "\\ud800@a.invalid", "password": "x", "token": "\\ud800", "refresh_token": "\\ud800", "new_password": "x"}'.encode("utf-16-be")}[encoding]
    answer = TestClient(client.app, raise_server_exceptions=False).post(path, content=body, headers=JSON_HEADERS)
    assert answer.status_code in (400, 422), (answer.status_code, answer.text[:200])


@pytest.mark.parametrize("path", ["/api/notifications/sms/inbound", "/api/notifications/sms/status"])
@pytest.mark.parametrize("charset", ["unicode_escape", "utf-7"])
def test_a_twilio_route_refuses_a_form_that_names_its_own_charset(client, path, charset):
    body = (b'--x\r\nContent-Disposition: form-data; name="From"\r\n\r\n+15550100\r\n--x\r\nContent-Disposition: form-data; name="Body"\r\n\r\n\\ud800+2AA-\r\n'
            b'--x\r\nContent-Disposition: form-data; name="MessageSid"\r\n\r\n\\ud800\r\n--x--\r\n')
    answer = TestClient(client.app, raise_server_exceptions=False).post(path, content=body, headers={"Content-Type": f"multipart/form-data; boundary=x; charset={charset}"})
    assert answer.status_code == 415


@pytest.mark.parametrize("kind", ["application/x-www-form-urlencoded", "application/x-www-form-urlencoded; charset=UTF-8"])
def test_a_twilio_route_still_takes_its_urlencoded_form(client, kind):
    answer = client.post("/api/notifications/sms/status", content=b"MessageSid=SM1&MessageStatus=delivered", headers={"Content-Type": kind})
    assert answer.status_code == 200, answer.text


def test_a_signature_header_that_isn_t_ascii_is_a_refusal(client, monkeypatch):
    monkeypatch.setenv("TWILIO_VALIDATE_WEBHOOK_SIGNATURES", "true")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "probe-token")
    answer = TestClient(client.app, raise_server_exceptions=False).post(
        "/api/notifications/sms/status", content=b"MessageSid=SM1", headers={"Content-Type": "application/x-www-form-urlencoded", "X-Twilio-Signature": "caf\xe9".encode("latin-1")})
    assert answer.status_code == 403


def test_a_nul_in_a_signup_key_isn_t_a_500(client):
    body = '{"email": "new@fixtures.equinesync.invalid", "password": "12345678", "full_name": "x", "role": "rider", "birthdate": "1990-01-01", "profile": {"a\\u0000b": 1}}'
    answer = TestClient(client.app, raise_server_exceptions=False).post("/api/auth/signup", content=body, headers=JSON_HEADERS)
    assert answer.status_code == 422 and answer.json()["detail"][0]["type"] == "json_invalid"


@pytest.mark.parametrize("code", ["\u0661\u0662\u0663\u0664\u0665\u0666", "\uff11\uff12\uff13\uff14\uff15\uff16", "\u00b9\u00b2\u00b3\u2074\u2075\u2076"], ids=["arabic", "fullwidth", "superscript"])
def test_a_sign_in_code_in_other_digits_is_a_refusal(client, code):
    email, account = _signup(client)
    secret, _, _ = _enrol(client, account["token"])
    challenge = client.post(LOGIN, json={"email": email, "password": SECRET_PWD}).json()["challenge"]
    refused = client.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": code})
    assert refused.status_code == 401, refused.text
    assert client.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": mfa.totp_now(secret)}).status_code == 200


def test_a_stranger_s_signup_can_t_store_a_ref(client):
    body = ('{"email": "new@fixtures.equinesync.invalid", "password": "12345678", "full_name": "x", "role": "trainer", '
            '"birthdate": "1990-01-01", "profile": {"notes": {"$ref": "x", "$id": 1}}}')
    answer = post(client, "/api/auth/signup", body)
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


def test_a_message_that_quotes_the_value_gives_way(small):
    response = small.post("/noisy", json={"name": SECRET})
    assert response.status_code == 422 and response.json()["detail"][0]["msg"] == refusal_detail.PLAIN_MESSAGE


def test_a_short_quote_still_gives_way():
    errors = [{"type": "value_error", "loc": ("body", "name"), "msg": "Value error, have is wrong", "input": "have"}]
    assert refusal_detail.detail(errors)[0]["msg"] == refusal_detail.PLAIN_MESSAGE


@pytest.mark.parametrize("value", [f"{SECRET}Z", f"{SECRET}\nmore"], ids=["altered", "escaped"])
def test_a_date_error_never_quotes_what_it_read(value):
    with pytest.raises(ValidationError) as caught:
        PreparedAt.model_validate({"prepared_at": value})
    answer = refusal_detail.detail(caught.value.errors())
    assert answer[0]["msg"] == refusal_detail.PLAIN_DATE and SECRET not in str(answer)


def test_a_date_error_read_from_another_field_is_held_to_it_too():
    errors = [{"type": "value_error", "loc": ("body",), "msg": f"Value error, Invalid isoformat string: '{SECRET}'", "input": {"service_from": SECRET}}]
    assert refusal_detail.detail(errors)[0]["msg"] == refusal_detail.PLAIN_DATE


def test_a_repeat_rule_never_quotes_what_it_read():
    with pytest.raises(ValidationError) as caught:
        TaskTemplateIn.model_validate({"rrule": "FREQ=hunter2"})
    assert "HUNTER2" not in str([e["msg"] for e in caught.value.errors()]).upper()


def test_a_short_value_doesn_t_empty_an_ordinary_message():
    errors = [{"type": "missing", "loc": ("body", "name"), "msg": "Field required", "input": "Fie"}]
    assert refusal_detail.detail(errors)[0]["msg"] == "Field required"


def test_a_long_message_is_cut_short():
    errors = [{"type": "value_error", "loc": ("body", "name"), "msg": "x" * 2000, "input": 1}]
    assert len(refusal_detail.detail(errors)[0]["msg"]) == refusal_detail.LONGEST_MESSAGE


def test_nothing_hands_pydantic_s_errors_straight_back():
    backend = Path(__file__).resolve().parents[1]
    files = [f for folder in ("routes", "core", "services") for f in (backend / folder).rglob("*.py")] + list(backend.glob("*.py"))
    assert backend / "routes" / "operations.py" in files  # the scan reads the real source
    lines = [f"{f.name}:{n}" for f in files for n, line in enumerate(f.read_text().split("\n"), 1) if ".errors(" in line and "detail(error.errors())" not in line]
    assert lines == [], f"{lines} would send a refused value back to the caller. Use core.refusal_detail.detail(error.errors())."


def test_a_quick_add_refusal_is_held_to_it_too():
    error = RequestValidationError([{"type": "string_type", "loc": ("body", "name"), "msg": "Input should be a valid string", "input": {"held": SECRET}}])
    answer = quick_add_commands.rejected(error)
    body = json.loads(answer.body)
    assert answer.status_code == 422 and body["code"] == quick_add_commands.REJECTED
    assert body["detail"] == [{"type": "string_type", "loc": ["body", "name"], "msg": "Input should be a valid string"}]


def test_a_message_that_can_t_be_encoded_can_t_fail_the_answer():
    errors = [{"type": "value_error", "loc": ("body", "name"), "msg": "Value error, \ud800"}]
    assert refusal_detail.detail(errors)[0]["msg"] == "Value error, ?"


def test_the_app_s_own_validators_don_t_quote_what_they_refuse():
    from routes.horses import HorseCorrectionIn
    from core.schedule_change_proposals import Selection

    for model, data in ((HorseCorrectionIn, {"updates": {SECRET: 1}, "reason": "x"}), (Selection, {"proposed_date": SECRET}), (Selection, {"proposed_time": SECRET})):
        with pytest.raises(ValidationError) as caught:
            model.model_validate(data)
        assert SECRET not in str([e["msg"] for e in caught.value.errors()])


def test_a_refusal_from_the_parser_has_the_same_shape(client):
    response = post(client, LOGIN, '{"email": NaN, "password": "x"}')
    assert response.status_code == 422 and set(response.json()["detail"][0]) == {"type", "loc", "msg"}


def test_an_ordinary_sign_in_is_untouched(client):
    response = client.post(LOGIN, json={"email": "nobody@fixtures.equinesync.invalid", "password": "x"})
    assert response.status_code != 422, response.text


def test_the_app_has_the_handler():
    import server

    assert server.app.exception_handlers[RequestValidationError] is refusal_detail._refused

