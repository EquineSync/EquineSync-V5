"""Check the real startup handler and anonymous readiness against a disposable loopback database."""
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

import pytest


@pytest.mark.parametrize("case", ["healthy", "failed"])
def test_recurring_index_startup(case, mongo_url, mongo_db):
    if urlsplit(mongo_url).hostname not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("This startup fixture requires an isolated loopback MongoDB.")
    if case == "failed":
        # Model an incompatible existing index with the same name on an empty collection.
        mongo_db.invoices.create_index("fixture_legacy_key", name="uniq_recurring_invoice_period")

    # Startup owns process-global Mongo handles and may call providers if credentials are
    # present. Each run gets a fresh interpreter and only the synthetic environment below.
    from core.background_jobs import disabled_environment
    env = {
        "PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        "APP_ENV": "test", "JWT_SECRET": "synthetic-local-fixture",
        "MONGO_URL": mongo_url, "DB_NAME": mongo_db.name, **disabled_environment(),
    }
    subprocess.run([sys.executable, __file__, case], env=env, check=True, timeout=90)


def check_startup(case):
    import logging
    import re
    from unittest.mock import patch

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from core import lifespan
    from routes.system import build_router

    from sentry_sdk import flush, init
    from sentry_sdk.integrations.logging import LoggingIntegration
    from sentry_sdk.transport import Transport

    telemetry = []

    class LocalTransport(Transport):
        def capture_envelope(self, envelope):
            telemetry.extend((item.type, item.get_bytes()) for item in envelope.items)

    init(
        dsn="http://synthetic@127.0.0.1/1", transport=LocalTransport,
        default_integrations=False, integrations=[LoggingIntegration(capture_sentry_logs=True)],
        enable_logs=True, send_client_reports=False,
    )
    private_messages = []

    class Incidents(logging.Handler):
        def emit(self, record):
            private_messages.append(record.getMessage())

    logging.getLogger("core.runtime_state").addHandler(Incidents())
    app = FastAPI()
    app.include_router(build_router(lifespan.db), prefix="/api")
    lifespan.register_lifecycle(app, send_nudges=None)
    failed = case == "failed"
    with TestClient(app) as client:
        with patch.dict(os.environ, {"STRIPE_API_KEY": "sk_test_fixture"}), patch("stripe.StripeClient") as provider:
            responses = [client.get("/api/health/ready") for _ in range(2)]
            provider.assert_not_called()
        live = client.get("/api/health/live")
        assert live.status_code == 200 and live.json()["status"] == "alive"

    # The later control event also exercises breadcrumbs from earlier records.
    logging.getLogger("fixture_control").error("ordinary_monitoring_control")
    flush()
    for category in ("event", "log"):
        assert any(kind == category and b"ordinary_monitoring_control" in data for kind, data in telemetry)
    assert not any(b"incident_ref=" in data or b"render_service_log_operator" in data for _, data in telemetry)

    assert len(private_messages) == int(failed)
    for response in responses:
        body = response.json()
        assert response.status_code == (503 if failed else 200)
        assert body["status"] == ("degraded" if failed else "ok")
        assert body["database"] == "connected"
        assert body["index_blocks_failed"] == (["billing_dedup"] if failed else [])
        assert body["indexes_ensured"] is (not failed)
        assert body["index_blocks_pending"] == []
        assert body["stripe_account"] == {"configured": True, "mode": "test"}
        if failed:
            message, = private_messages
            assert "block=billing_dedup" in message
            assert "operator_role=render_service_log_operator" in message
            assert "release_action=hold_promotion" in message
            assert f"process_started_at={body['started_at']}" in message
            match = re.search(r"\bincident_ref=([a-f0-9]{32})\b", message)
            assert match and match.group(1) not in response.text
            assert "operator_role" not in response.text


if __name__ == "__main__":
    check_startup(sys.argv[1])
