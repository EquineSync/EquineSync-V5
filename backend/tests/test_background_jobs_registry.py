"""FF-44-R002 / FF-44-R004: every background job lifespan.py starts is
declared once with its switch, and the restore preflight refuses while any
job or effect switch would be on. Source and pure-function tests; no MongoDB.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import background_jobs as bj  # noqa: E402

LIFESPAN = (BACKEND / "core" / "lifespan.py").read_text()
PREFLIGHT = BACKEND / "scripts" / "restore_preflight.py"


def test_every_started_job_is_declared_and_every_declared_job_is_started():
    started = set(re.findall(r"asyncio\.create_task\(\s*([A-Za-z_][A-Za-z0-9_]*)\(", LIFESPAN))
    declared = {job.loop for job in bj.JOBS}
    assert started == declared, f"undeclared: {started - declared}; not started: {declared - started}"


def test_each_job_switch_guards_its_own_create_task_in_lifespan():
    for job in bj.JOBS:
        start = LIFESPAN.index(f"asyncio.create_task({job.loop}(")
        window = LIFESPAN[max(0, start - 2500):start]
        if job.loop == "consume_workflow_cleanup":
            assert "workflow_cleanup_enabled()" in window
            assert job.switch in (BACKEND / "core" / "ai_workflow_cleanup.py").read_text()
            continue
        guard = window.rfind(f'os.environ.get("{job.switch}"')
        assert guard >= 0, f"{job.name}: {job.switch} does not guard its loop"
        # No other job's switch sits between this job's guard and its start.
        between = window[guard + len(job.switch):]
        assert not any(f'"{other.switch}"' in between for other in bj.JOBS if other is not job), job.name


def test_switch_reading_never_reports_off_what_lifespan_would_start():
    # lifespan.py: DISABLE_* uses .lower() without strip, opt-ins use `in TRUE`.
    assert bj.effective_states({})["task_materializer"] is True
    assert bj.effective_states({"DISABLE_TASK_MATERIALIZER": "true"})["task_materializer"] is False
    assert bj.effective_states({"DISABLE_TASK_MATERIALIZER": " true"})["task_materializer"] is True
    assert bj.effective_states({})["trainer_invoice_automation"] is False
    assert bj.effective_states({"ENABLE_TRAINER_INVOICE_AUTOMATION": " yes"})["trainer_invoice_automation"] is True
    assert bj.effective_states({"RETENTION_JOB_APPLY": "TRUE"})["RETENTION_JOB_APPLY"] is True


def test_the_disabled_environment_turns_everything_off():
    states = bj.effective_states(bj.disabled_environment())
    assert set(states) == {job.name for job in bj.JOBS} | {name for name, _ in bj.EFFECT_SWITCHES}
    assert not any(states.values())


def test_every_job_declares_purpose_owner_effects_and_cadence():
    assert len({job.name for job in bj.JOBS}) == len(bj.JOBS)
    assert len({job.switch for job in bj.JOBS}) == len(bj.JOBS)
    for job in bj.JOBS:
        assert job.purpose and job.accountable and job.cadence and job.effects, job.name


def _preflight(*args, **kwargs):
    return subprocess.run([sys.executable, str(PREFLIGHT), *args], capture_output=True, text=True, **kwargs)


def test_preflight_refuses_an_environment_that_would_start_a_job(tmp_path):
    env_file = tmp_path / "restored.env"
    lines = [f"{k}={v}" for k, v in bj.disabled_environment().items() if k != "DISABLE_DUNNING_TICK"]
    env_file.write_text("\n".join(lines + ["MONGO_URL=mongodb://user:hunter2-secret@host/db", "STRIPE_API_KEY=sk_live_secret"]))
    result = _preflight("--env-file", str(env_file))
    assert result.returncode == 1
    assert "dunning_tick" in result.stdout and "refusing" in result.stdout
    for secret in ("hunter2-secret", "sk_live_secret", "mongodb://"):
        assert secret not in result.stdout + result.stderr


def test_preflight_passes_the_all_off_environment_it_prints(tmp_path):
    printed = _preflight("--print-disabled-env")
    assert printed.returncode == 0
    env_file = tmp_path / "restored.env"
    env_file.write_text(printed.stdout)
    result = _preflight("--env-file", str(env_file))
    assert result.returncode == 0, result.stdout
    assert "all background jobs and effect switches would start off" in result.stdout


def test_startup_logs_every_declared_job_after_the_pinned_startup_line():
    first = LIFESPAN.index('"startup complete: env=%s db_ok=%s indexes_ensured=%s index_blocks_failed=%s "')
    second = LIFESPAN.index('logger.info("background jobs: %s"')
    assert first < second
    assert "effective_states(os.environ)" in LIFESPAN[second - 400:second + 200]
