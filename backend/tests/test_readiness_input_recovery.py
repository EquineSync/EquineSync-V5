"""GET /api/health/ready says whether protected input recovery is configured.

Completing or skipping one task first asks this service for a key, because the
outcome waits on the device only under that key. The key request answers 503
unless ``core.input_recovery.configuration()`` succeeds, and there is no
unprotected path. A key ring that stops parsing would therefore stop every
Complete and Skip, so the state has to be readable when a build is deployed:
one boolean, ``dependencies.input_recovery_configured``, beside
``recovery_mail_paired``. No key ID, policy ID, key or other value.

True says this process can read its recovery settings, not that a key will be
issued: that also needs the person to be allowed and the database to answer.
False does not change the readiness status; a service that never switched
recovery on stays deployable.

The router is driven directly with a dummy database (no server, no MongoDB).
Every state is an environment a deployed service can be started with.
"""
import asyncio
import base64
import json

import pytest
from fastapi import HTTPException

from core import input_recovery, runtime_state
from core.config import recovery_mail_paired
from core.recovery_disposition import POLICY_ID, TEST_POLICY_ID
from routes.system import build_router, dependencies_snapshot

SETTINGS = ("INPUT_RECOVERY_ENABLED", "INPUT_RECOVERY_RETENTION_POLICY_ID",
            "INPUT_RECOVERY_ACTIVE_KEY_ID", "INPUT_RECOVERY_KEYRING_JSON")
KEY_ID = "readiness-synthetic-key"
OLD_KEY_ID = "readiness-synthetic-old-key"
KEY = base64.b64encode(bytes(range(100, 132))).decode()      # 32 synthetic bytes, used nowhere else
OLD_KEY = base64.b64encode(bytes(range(150, 182))).decode()
SHORT_KEY = base64.b64encode(bytes(range(16))).decode()
VALID = {
    "INPUT_RECOVERY_ENABLED": "true",
    "INPUT_RECOVERY_RETENTION_POLICY_ID": POLICY_ID,
    "INPUT_RECOVERY_ACTIVE_KEY_ID": KEY_ID,
    "INPUT_RECOVERY_KEYRING_JSON": json.dumps({KEY_ID: KEY}),
}


class _ReachableDB:
    async def command(self, *args, **kwargs):
        return {"ok": 1}


@pytest.fixture(autouse=True)
def a_process_with_no_recorded_startup_failure():
    """Readiness also answers 503 when a startup index block recorded a failure, and that record is process-wide:
    the session's real app boot writes it (every block fails when no MongoDB is reachable), and so can another
    test. These tests are about the recovery settings, so each starts from a process that recorded nothing, and
    what was there is put back afterwards."""
    saved = dict(runtime_state._index_blocks)
    saved_started = (runtime_state._started_at_iso, runtime_state._started_monotonic)
    saved_failures = dict(runtime_state._job_failures)
    runtime_state.reset_for_tests()
    try:
        yield
    finally:
        runtime_state._index_blocks.update(saved)
        runtime_state._started_at_iso, runtime_state._started_monotonic = saved_started
        runtime_state._job_failures.clear()
        runtime_state._job_failures.update(saved_failures)


def _answer(path="/health/ready"):
    router = build_router(_ReachableDB())
    endpoint = next(route.endpoint for route in router.routes if route.path == path)
    response = asyncio.run(endpoint())
    return response.status_code, json.loads(response.body)


def _start(monkeypatch, settings, app_env="development"):
    """A service started with exactly these recovery settings (the test run's own defaults are removed first)."""
    monkeypatch.setenv("APP_ENV", app_env)
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)


def _key_request_is_refused():
    """What POST /api/recovery-drafts/open does before anything else (RecoveryStore.open calls configuration())."""
    try:
        input_recovery.configuration()
    except HTTPException as refusal:
        assert refusal.status_code == 503 and refusal.detail["code"] == "recovery_unavailable"
        return True
    return False


def test_readiness_says_input_recovery_is_not_configured_when_nothing_is_set(monkeypatch):
    _start(monkeypatch, {})
    status, body = _answer()
    assert body["dependencies"]["input_recovery_configured"] is False
    # The field reports; it does not gate. A service that never switched recovery on still answers ready.
    assert (status, body["status"]) == (200, "ok")
    assert _key_request_is_refused()


def _invalid_states():
    """(name, settings, APP_ENV): each one is a state in which the key request answers 503."""
    yield "switched-off", {**VALID, "INPUT_RECOVERY_ENABLED": "false"}, "development"
    yield "switch-missing", {k: v for k, v in VALID.items() if k != "INPUT_RECOVERY_ENABLED"}, "development"
    yield "switch-alone", {"INPUT_RECOVERY_ENABLED": "true"}, "development"
    yield "no-policy", {**VALID, "INPUT_RECOVERY_RETENTION_POLICY_ID": ""}, "development"
    yield "unknown-policy", {**VALID, "INPUT_RECOVERY_RETENTION_POLICY_ID": "some-other-policy"}, "development"
    yield "test-policy-outside-a-test-environment", {**VALID, "INPUT_RECOVERY_RETENTION_POLICY_ID": TEST_POLICY_ID}, "development"
    yield "no-active-key", {**VALID, "INPUT_RECOVERY_ACTIVE_KEY_ID": ""}, "development"
    yield "active-key-not-in-the-ring", {**VALID, "INPUT_RECOVERY_ACTIVE_KEY_ID": OLD_KEY_ID}, "development"
    yield "ring-missing", {k: v for k, v in VALID.items() if k != "INPUT_RECOVERY_KEYRING_JSON"}, "development"
    yield "ring-empty", {**VALID, "INPUT_RECOVERY_KEYRING_JSON": "{}"}, "development"
    yield "ring-not-json", {**VALID, "INPUT_RECOVERY_KEYRING_JSON": '{"' + KEY_ID + '": "' + KEY}, "development"
    yield "ring-a-list", {**VALID, "INPUT_RECOVERY_KEYRING_JSON": json.dumps([KEY])}, "development"
    yield "key-not-base64", {**VALID, "INPUT_RECOVERY_KEYRING_JSON": json.dumps({KEY_ID: KEY[:-3]})}, "development"
    yield "key-not-text", {**VALID, "INPUT_RECOVERY_KEYRING_JSON": json.dumps({KEY_ID: 7})}, "development"
    yield "key-too-short", {**VALID, "INPUT_RECOVERY_KEYRING_JSON": json.dumps({KEY_ID: SHORT_KEY})}, "development"
    yield "an-older-key-too-short", {**VALID, "INPUT_RECOVERY_KEYRING_JSON":
                                     json.dumps({KEY_ID: KEY, OLD_KEY_ID: SHORT_KEY})}, "development"


@pytest.mark.parametrize(("settings", "app_env"), [state[1:] for state in _invalid_states()],
                         ids=[state[0] for state in _invalid_states()])
def test_readiness_says_input_recovery_is_not_configured_when_a_setting_is_invalid(monkeypatch, settings, app_env):
    _start(monkeypatch, settings, app_env)
    status, body = _answer()
    assert body["dependencies"]["input_recovery_configured"] is False
    assert (status, body["status"]) == (200, "ok")
    assert _key_request_is_refused()


def _valid_states():
    yield "reviewed-policy", VALID, "development"
    yield "reviewed-policy-in-production", VALID, "production"
    yield "test-policy-in-a-test-environment", {**VALID, "INPUT_RECOVERY_RETENTION_POLICY_ID": TEST_POLICY_ID}, "test"
    yield "ring-with-an-older-key", {**VALID, "INPUT_RECOVERY_KEYRING_JSON":
                                     json.dumps({KEY_ID: KEY, OLD_KEY_ID: OLD_KEY})}, "development"
    yield "switch-in-capitals", {**VALID, "INPUT_RECOVERY_ENABLED": "TRUE"}, "development"


@pytest.mark.parametrize(("settings", "app_env"), [state[1:] for state in _valid_states()],
                         ids=[state[0] for state in _valid_states()])
def test_readiness_says_input_recovery_is_configured_and_exposes_no_value(monkeypatch, settings, app_env):
    _start(monkeypatch, settings, app_env)
    status, body = _answer()
    assert body["dependencies"]["input_recovery_configured"] is True
    assert status == 200
    assert not _key_request_is_refused()
    text = json.dumps(body)
    for value in (KEY_ID, OLD_KEY_ID, KEY, OLD_KEY, POLICY_ID, TEST_POLICY_ID):
        assert value not in text


def test_the_field_is_only_in_the_readiness_answer(monkeypatch):
    _start(monkeypatch, VALID)
    health, ready = _answer("/health")[1]["dependencies"], _answer()[1]["dependencies"]
    # /health keeps the block it has always had; readiness is that block plus its two booleans.
    assert health == dependencies_snapshot()
    assert "input_recovery_configured" not in health
    assert ready == {**health, "recovery_mail_paired": recovery_mail_paired(), "input_recovery_configured": True}
    assert all(isinstance(value, bool) for value in ready.values())

