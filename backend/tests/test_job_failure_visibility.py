"""FF-44-R006: a failed background-job iteration is visible by job name on
/api/health/ready (count and time), without changing readiness status.
Every loop failure handler in lifespan.py reports it. The readiness case
uses the session app (and its MongoDB); the rest are pure."""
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
    """Isolate job failures; restore the session app's real readiness state."""
    saved = dict(runtime_state._index_blocks)
    saved_started = (runtime_state._started_at_iso, runtime_state._started_monotonic)
    saved_jobs = {name: dict(row) for name, row in runtime_state._job_failures.items()}
    runtime_state._job_failures.clear()
    try:
        yield
    finally:
        runtime_state._index_blocks.update(saved)
        runtime_state._started_at_iso, runtime_state._started_monotonic = saved_started
        runtime_state._job_failures.clear()
        runtime_state._job_failures.update(saved_jobs)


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
    assert len(loop_handlers) == 35, [h[0] for h in loop_handlers]  # + calendar_link_expiry (CAL-10), deletion_removal_retry (FF-43-R002), payment_recovery (FF-34-R006), facility_authority_notice (C73), lesson_notice_retry (FF-15-R010), horse_merge_sweep (C81), sale_arrival_sweep, rider_health_purge_retry (FF-48-R005), handover_notice_retry (11c)
    for message, _indent, following in loop_handlers:
        assert re.fullmatch(r'runtime_state\.mark_job_failure\("([a-z_]+)"\)', following), message
    reported = set(re.findall(r'runtime_state\.mark_job_failure\("([a-z_]+)"\)', LIFESPAN))
    assert reported == set(runtime_state.JOB_NAMES)


def test_readiness_shows_job_failures_and_stays_200(client):
    runtime_state.mark_job_failure("care_reminders")
    response = client.get("/api/health/ready")
    body = response.json()
    assert body["job_failures"]["care_reminders"]["count"] >= 1
    assert body["index_blocks_failed"] == [] and response.status_code == 200


def test_readiness_job_names_are_the_registry_jobs_that_report_failures():
    # core/background_jobs.py declares every loop. The AI workflow cleanup
    # consumer records per-task outcomes on its cleanup journal rows and logs
    # a warning on a failed pass; it never calls mark_job_failure.
    from core import background_jobs
    names = {job.name for job in background_jobs.JOBS}
    assert "ai_workflow_cleanup" in names                    # the exclusion below is not a no-op
    declared = names - {"ai_workflow_cleanup"}
    assert set(runtime_state.JOB_NAMES) == declared
