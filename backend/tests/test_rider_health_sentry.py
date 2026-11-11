"""Rider-health readings never reach Sentry (lead, 9 Nov 2026; consent draft section 7.1).

sentry-sdk attaches JSON request bodies to unhandled errors whatever send_default_pii says, and attaches frame
variables by default. For a rider-health request, or the account export that carries a person's readings, neither
is sent: every frame loses its variables (FastAPI's own frames hold the parsed body too) and the body is filtered.
Rider-health module frames lose their variables wherever they run. Synthetic values only.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import sentry_sdk
from sentry_sdk.transport import Transport

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_rider_health import ON, Harness, hr, run  # noqa: E402

from core import monitoring  # noqa: E402
from core import rider_health as rh  # noqa: E402

HEART, ENERGY = 187.25, 13.875  # distinctive, so a leak anywhere in an envelope is found by text


class Capture(Transport):
    """Keeps every envelope item Sentry would have sent, as text."""

    def __init__(self, options=None):
        super().__init__(options)
        self.items = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            self.items.append((item.headers.get("type"), item.payload.json, item.get_bytes().decode("utf-8", "replace")))


@pytest.mark.skipif(not os.environ.get("INPUT_RECOVERY_TEST_MONGO_URL"),
                    reason="Set INPUT_RECOVERY_TEST_MONGO_URL to an isolated local Mongo instance")
def test_a_failed_samples_request_sends_sentry_no_reading(monkeypatch):
    capture = Capture()
    real_init = sentry_sdk.init
    monkeypatch.setattr(sentry_sdk, "init", lambda *a, **kw: real_init(*a, **kw, transport=capture))
    monkeypatch.setenv("SENTRY_DSN", "https://public@o0.ingest.invalid/1")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "1.0")
    assert monitoring.init_sentry()  # the production configuration, before the app's routes are built

    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                for t in ("workout", "heart_rate", "active_energy"):
                    assert (await h.grant(t)).status_code == 200
                sid = (await h.session()).json()["session"]["id"]
                await h.segment(sid, "segment_0001", "2026-10-26T14:00:00+00:00")
                rows = [hr("hk_leak_000001", value=HEART),
                        hr("hk_leak_000002", value=ENERGY, data_type="active_energy", unit="kcal")]
                # A database failure once the batch is in memory: the readings sit in request.data and in locals.
                with patch.object(rh, "now", side_effect=RuntimeError("database down")):
                    with pytest.raises(RuntimeError):
                        await h.samples(sid, "segment_0001", rows)
    try:
        run(go())
        sentry_sdk.flush()
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.get_global_scope().set_client(None)

    errors = [payload for kind, payload, _ in capture.items if kind == "event"]
    assert errors, "the failure must reach Sentry, or this test proves nothing"
    event = next(e for e in errors if "database down" in repr(e.get("exception")))
    frames = [f for v in event["exception"]["values"] for f in (v.get("stacktrace") or {}).get("frames") or []]
    assert any(f.get("module") == "core.rider_health" for f in frames), "the stack reaches add_samples"
    assert not [f.get("module") for f in frames if "vars" in f], "no frame of a rider-health request keeps variables"
    assert "/api/rider-health/sessions/" in event["request"]["url"]
    assert event["request"]["data"] == "[Filtered]", "the body was attached, and filtered"
    assert any(kind == "transaction" for kind, _, _ in capture.items), "the trace was sent too, and checked below"
    sent = "\n".join(text for _, _, text in capture.items)
    for value in (str(HEART), str(ENERGY)):
        assert value not in sent, f"reading {value} reached Sentry"


def _frames(*modules):
    return {"values": [{"stacktrace": {"frames": [{"module": m, "vars": {"samples": [{"value": HEART}]}}
                                                  for m in modules]}}]}


def test_every_frame_of_a_rider_health_or_export_request_loses_its_variables_and_body():
    for url in ("https://api.example/api/rider-health/sessions/rhs_1/samples", "https://api.example/api/account/export"):
        event = {"request": {"url": url, "data": {"samples": [{"value": HEART}]}},
                 "exception": _frames("fastapi.routing", "core.account_lifecycle", "routes.account"),
                 "threads": _frames("starlette.middleware.errors")}
        out = monitoring._before_send(event, {})
        assert out["request"]["data"] == "[Filtered]"
        assert str(HEART) not in repr(out), url


def test_a_rider_health_transaction_carries_no_body():
    event = {"type": "transaction", "transaction": "/api/rider-health/sessions/{session_id}/samples",
             "request": {"url": "https://api.example/api/rider-health/sessions/rhs_1/samples",
                         "data": {"samples": [{"value": HEART}]}}}
    assert monitoring._before_send_transaction(event, {})["request"]["data"] == "[Filtered]"


def test_rider_health_frames_lose_variables_anywhere_and_other_requests_are_unchanged():
    # Account deletion runs the purge outside any rider-health request.
    event = {"request": {"url": "https://api.example/api/account/delete", "data": {"reason": "moving"}},
             "exception": _frames("core.rider_health", "routes.rider_health", "core.other")}
    out = monitoring._before_send(event, {})
    kept = [f["module"] for f in out["exception"]["values"][0]["stacktrace"]["frames"] if "vars" in f]
    assert kept == ["core.other"] and out["request"]["data"] == {"reason": "moving"}
    # A path that only starts with the same letters is not a rider-health request.
    near = {"request": {"url": "https://api.example/api/rider-healthy", "data": {"x": 1}}, "exception": _frames("core.other")}
    out = monitoring._before_send(near, {})
    assert out["request"]["data"] == {"x": 1} and "vars" in out["exception"]["values"][0]["stacktrace"]["frames"][0]
    assert {"core.rider_health", "routes.rider_health"} <= set(monitoring._NO_LOCALS_MODULES)
