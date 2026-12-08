"""Credential-bearing frames and bodies are filtered before telemetry leaves the process."""
import json

import pytest

from core import monitoring


MARKER = "synthetic-private-credential"


def _stack(*frames):
    return {"values": [{"stacktrace": {"frames": [
        {"module": module, "function": function, "vars": {"value": MARKER}}
        for module, function in frames
    ]}}]}


@pytest.mark.parametrize("path", [
    "/api/auth/register", "/api/auth/signup", "/api/auth/login", "/api/auth/verify-email",
    "/api/auth/resend-verification", "/api/auth/forgot-password", "/api/auth/reset-password",
    "/api/auth/refresh", "/api/student-profiles/synthetic-id/issue-login",
])
@pytest.mark.parametrize("hook", [monitoring._before_send, monitoring._before_send_transaction])
def test_auth_request_telemetry_keeps_status_without_credentials(path, hook):
    event = {
        "transaction": "POST " + path,
        "request": {"url": "https://example.invalid" + path, "data": {"input": MARKER}},
        "contexts": {"response": {"status_code": 500, "data": MARKER}},
    }
    if hook is monitoring._before_send:
        event["exception"] = _stack(("fastapi.routing", "serialize_response"))
        event["threads"] = _stack(("starlette.routing", "app"))
    result = hook(event, {})
    assert result["contexts"]["response"]["status_code"] == 500
    assert MARKER not in json.dumps(result)


@pytest.mark.parametrize(("module", "function"), [
    ("routes.auth", "_issue_and_send"), ("routes.auth", "_send_and_settle"),
    ("routes.auth", "_send_reset_email"), ("routes.auth", "_send_verification_email"),
    ("mailer", "send"), ("mailer", "render"), ("resend.emails._emails", "send"),
    ("auth_security", "rotate_refresh_token"),
    ("routes.student_guardians", "build_router.<locals>.issue_student_login"),
])
def test_credential_stack_without_request_scrubs_surrounding_frames(module, function):
    event = {
        "level": "error", "logger": "synthetic.delivery",
        "exception": _stack(("starlette.background", "__call__"), (module, function)),
        "threads": _stack(("concurrent.futures.thread", "run")),
    }
    result = monitoring._before_send(event, {})
    assert result["level"] == "error" and result["logger"] == "synthetic.delivery"
    assert MARKER not in json.dumps(result)


def test_unrelated_request_keeps_ordinary_diagnostic_data():
    event = {"request": {"url": "https://example.invalid/api/student-profiles/synthetic-id",
                         "data": {"action": "check"}},
             "exception": _stack(("auth_security", "__call__"), ("fastapi.routing", "app"))}
    result = monitoring._before_send(event, {})
    assert result["request"]["data"] == {"action": "check"}
    assert result["exception"]["values"][0]["stacktrace"]["frames"][0]["vars"]
