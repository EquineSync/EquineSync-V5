"""FF-44-R006: a failed background-job iteration is visible by job name on
/api/health/ready (count and time), without changing readiness status.
Every loop failure handler in lifespan.py reports it. No MongoDB needed."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import runtime_state  # noqa: E402

LIFESPAN = (BACKEND / "core" / "lifespan.py").read_text()


@pytest.fixture(autouse=True)
def _clean():
    runtime_state.reset_for_tests()
    yield
    runtime_state.reset_for_tests()


def test_a_failure_is_counted_and_timestamped_by_job_name():
    runtime_state.mark_job_failure("dunning_tick")
    runtime_state.mark_job_failure("dunning_tick")
    failures = runtime_state.snapshot()["job_failures"]
    assert set(failures) == {"dunning_tick"}
    assert failures["dunning_tick"]["count"] == 2 and failures["dunning_tick"]["last_failed_at"]
    assert runtime_state.failed_index_blocks() == []           # readiness status is untouched


def test_an_unknown_job_name_fails_loudly():
    with pytest.raises(KeyError):
        runtime_state.mark_job_failure("not_a_job")


def test_every_loop_failure_handler_in_lifespan_reports_its_job():
    loop_handlers = re.findall(
        r'logger\.(?:exception|error)\("((?:[^"]*) (?:loop failed|loop iteration failed|sweep failed|crashed; restarting|exited unexpectedly; restarting\.))"\)\n(\s*)(\S.*)',
        LIFESPAN)
    assert len(loop_handlers) == 16, [h[0] for h in loop_handlers]
    for message, _indent, following in loop_handlers:
        assert re.fullmatch(r'runtime_state\.mark_job_failure\("([a-z_]+)"\)', following), message
    reported = set(re.findall(r'runtime_state\.mark_job_failure\("([a-z_]+)"\)', LIFESPAN))
    assert reported == set(runtime_state.JOB_NAMES)


def test_readiness_shows_job_failures_and_stays_200(client):
    runtime_state.mark_job_failure("care_reminders")
    response = client.get("/api/health/ready")
    body = response.json()
    assert body["job_failures"]["care_reminders"]["count"] >= 1
    assert response.status_code == 200 or body.get("index_blocks_failed")
