from __future__ import annotations

import os
import pathlib
from contextlib import asynccontextmanager, contextmanager

import pytest

import conftest
from core.config import ConfigError, validate_config

from ._billing_helpers import auth_headers
from ._test_creds import ADMIN


ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_test_defaults_do_not_overwrite_explicit_values():
    env = {
        "REACT_APP_BACKEND_URL": "https://staging.example.test",
        "MONGO_URL": "mongodb://explicit.example.test:27017",
    }

    conftest.apply_test_env_defaults(env)

    assert env["REACT_APP_BACKEND_URL"] == "https://staging.example.test"
    assert env["MONGO_URL"] == "mongodb://explicit.example.test:27017"
    assert env["APP_ENV"] == "test"


def test_shared_client_starts_without_a_stripe_key_and_restores_the_test_setting(monkeypatch):
    from fastapi import FastAPI

    key = "sk_test_mock_only"
    monkeypatch.setenv("STRIPE_API_KEY", key)
    seen = []

    @asynccontextmanager
    async def lifespan(app):
        seen.append(("startup", os.environ.get("STRIPE_API_KEY")))
        yield
        seen.append(("shutdown", os.environ.get("STRIPE_API_KEY")))

    with contextmanager(conftest.app_client.__wrapped__)(FastAPI(lifespan=lifespan)):
        assert seen == [("startup", "")]
        assert os.environ["STRIPE_API_KEY"] == key
    assert seen[-1] == ("shutdown", key)


def test_production_config_fail_fast_remains_testable_with_isolated_env():
    env = {
        "APP_ENV": "production",
        "MONGO_URL": "mongodb://localhost:27017",
        "DB_NAME": "equinesync_prod",
        "CORS_ORIGINS": "https://app.equinesync.com",
    }

    with pytest.raises(ConfigError, match="JWT_SECRET"):
        validate_config(env)


def test_configuration_validation_can_override_test_defaults():
    env = dict(conftest.TEST_ENV_DEFAULTS)
    env.update(
        {
            "APP_ENV": "production",
            "RATE_LIMIT_ENABLED": "true",
            "JWT_SECRET": "strong-production-secret-for-validation",
            "CORS_ORIGINS": "https://app.equinesync.com",
        }
    )

    validate_config(env)


def test_placeholder_live_credentials_do_not_call_network_until_used(monkeypatch):
    calls: list[object] = []

    def fake_post(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("network should be deferred")

    monkeypatch.setattr("requests.post", fake_post)

    headers = auth_headers(ADMIN)

    assert repr(headers) == "LazyHeaders(unresolved)"
    assert calls == []


def test_rate_limit_and_security_defaults_are_documented():
    readme = (ROOT / "backend/tests/README.md").read_text(encoding="utf-8")

    assert "APP_ENV=test" in readme
    assert "RATE_LIMIT_ENABLED=false" in readme
    assert "placeholder Stripe/Resend keys" in readme
    assert conftest.TEST_ENV_DEFAULTS["RATE_LIMIT_ENABLED"] == "false"


def test_ci_configuration_is_labeled_test_not_production():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert "APP_ENV: test" in workflow
    assert "RATE_LIMIT_ENABLED: 'false'" in workflow
    assert "--publish 127.0.0.1:27017:27017 mongo:7" in workflow
    assert "--replSet equinesyncCI --bind_ip_all" in workflow
    assert "python backend/scripts/ci_mongo_replica.py" in workflow


# Loops whose pass writes an audit row through a callee, which the AST scan
# below cannot follow (review of #803, 31 Oct).
AUDIT_WRITING_LOOPS_VIA_CALLEE = {
    "_safeguarding_decision_retry_loop": "core/safeguarding.py sweep_decision_effects records outstanding decision audits",
    "_retention_loop": "core/retention.py run_retention_job: retention.dry_run_completed on every pass",
    "_community_help_escalation_loop": "core/community_help.py run_community_help_escalation_tick: "
                                       "community_help.alert.escalated for an old open alert",
}
# Loops that also write audit rows but do nothing until a feature switch names
# them; tests leave those switches unset.
FEATURE_GATED_AUDIT_LOOPS = {
    "_adulthood_loop": ("IDENTITY_FEATURES", "adulthood_transition"),
    "_provider_dormancy_loop": ("PROVIDER_FEATURES", "dormancy"),
}


def test_every_loop_that_writes_an_audit_row_is_off_in_tests():
    """A background loop that writes an audit row writes into whatever
    ``core.audit.db`` a test has patched in, which breaks exact audit-row
    assertions at random (AD26 on #777's run 41204029365)."""
    import ast

    from core import background_jobs

    def calls_job_pass(function):
        # Its own body only: on_startup encloses the loops but is not one.
        pending = list(function.body)
        while pending:
            node = pending.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(node, ast.Call) and "job_pass" in (
                    getattr(node.func, "attr", None), getattr(node.func, "id", None)):
                return True
            pending.extend(ast.iter_child_nodes(node))
        return False

    tree = ast.parse((ROOT / "backend/core/lifespan.py").read_text(encoding="utf-8"))
    defined = {node.name for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef)}
    job_pass_loops = {node.name for node in ast.walk(tree)
                      if isinstance(node, ast.AsyncFunctionDef) and calls_job_pass(node)}
    assert job_pass_loops >= {"_subscription_email_loop", "_dunning_loop"}, job_pass_loops
    assert set(AUDIT_WRITING_LOOPS_VIA_CALLEE) | set(FEATURE_GATED_AUDIT_LOOPS) <= defined

    switches = {job.loop: job for job in background_jobs.JOBS}
    for loop in job_pass_loops | set(AUDIT_WRITING_LOOPS_VIA_CALLEE):
        job = switches[loop]
        value = conftest.TEST_ENV_DEFAULTS.get(job.switch)
        if job.on_when_unset:
            assert value == "true", job.switch
        else:
            assert value in (None, "false"), job.switch
    for loop, (switch, feature) in FEATURE_GATED_AUDIT_LOOPS.items():
        assert feature not in conftest.TEST_ENV_DEFAULTS.get(switch, ""), (loop, switch)


def test_the_horse_merge_sweep_is_off_in_tests():
    """Merge-run tests drive a run themselves through /continue. The app's background sweep, booted once per session,
    would claim the same run every minute while a test has merge_moves_records on, and the test's own calls would
    read it unworked: a gate failure on run 43517246616 (13 Nov 2026). Tests that need a sweep call it directly."""
    from core import background_jobs

    switch = {job.loop: job.switch for job in background_jobs.JOBS}["_horse_merge_sweep_loop"]
    assert switch == "DISABLE_HORSE_MERGE_SWEEP"
    assert conftest.TEST_ENV_DEFAULTS[switch] == "true"


@pytest.mark.parametrize("loop", ["_handover_notice_retry_loop", "_lesson_notice_retry_loop"])
def test_the_notice_retries_are_off_in_tests(loop):
    """A retry pass, first 8 minutes after the session's app boots, landed between a hand-over test's failed delivery
    and the trainer agreeing, and sent the asking notice the test expected the agreement to replace: a gate failure on
    #1482's run 43669124863 (15 Nov 2026). Tests that need a pass run the sweep directly."""
    from core import background_jobs

    job = {job.loop: job for job in background_jobs.JOBS}[loop]
    assert job.on_when_unset and conftest.TEST_ENV_DEFAULTS[job.switch] == "true"
