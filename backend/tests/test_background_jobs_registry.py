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
    # Any other way of starting a task (ensure_future, loop.create_task, a
    # bare or module-qualified create_task) is a job this test cannot see.
    starters = re.findall(r"\b(?:create_task|ensure_future|run_in_executor|Thread)\(", LIFESPAN)
    assert len(starters) == len(bj.JOBS), starters


def test_each_job_switch_guards_its_own_create_task_in_lifespan():
    for job in bj.JOBS:
        start = LIFESPAN.index(f"asyncio.create_task({job.loop}(")
        window = LIFESPAN[max(0, start - 2500):start]
        if job.loop == "consume_workflow_cleanup":
            assert "if workflow_cleanup_enabled():" in window
            assert (f'os.environ.get("{job.switch}", "").strip().lower() not in'
                    in (BACKEND / "core" / "ai_workflow_cleanup.py").read_text().replace("\n", " ").replace("  ", " ").replace("( ", "("))
            continue
        # The exact guard, polarity and default the registry assumes.
        expected = (f'os.environ.get("{job.switch}", "").lower() not in ("1", "true", "yes")' if job.on_when_unset
                    else f'os.environ.get("{job.switch}", "false").lower() in ("1", "true", "yes")')
        guard = window.rfind(f"if {expected}:")
        assert guard >= 0, f"{job.name}: the guard is not `{expected}`"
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


def _preflight(*args, extra_env=None):
    import os
    clean = {k: v for k, v in os.environ.items()
             if k not in {j.switch for j in bj.JOBS} | {n for n, _ in bj.EFFECT_SWITCHES} | {n for n, _ in bj.PROVIDER_CREDENTIALS}}
    return subprocess.run([sys.executable, str(PREFLIGHT), *args], capture_output=True, text=True,
                          env={**clean, **(extra_env or {})})


def _all_off(tmp_path, extra_lines=()):
    env_file = tmp_path / "restored.env"
    env_file.write_text("\n".join([f"{k}={v}" for k, v in bj.disabled_environment().items()] + list(extra_lines)))
    return env_file


def test_preflight_refuses_an_environment_that_would_start_a_job(tmp_path):
    env_file = tmp_path / "restored.env"
    lines = [f"{k}={v}" for k, v in bj.disabled_environment().items() if k != "DISABLE_DUNNING_TICK"]
    env_file.write_text("\n".join(lines + ["MONGO_URL=mongodb://user:hunter2-secret@host/db", "STRIPE_API_KEY=sk_live_secret"]))
    result = _preflight("--env-file", str(env_file))
    assert result.returncode == 1
    assert "dunning_tick" in result.stdout and "refusing" in result.stdout and "STRIPE_API_KEY" in result.stdout
    for secret in ("hunter2-secret", "sk_live_secret", "mongodb://"):
        assert secret not in result.stdout + result.stderr


def test_preflight_reads_the_file_the_way_the_application_loads_it(tmp_path):
    # Each of these is "true" to python-dotenv, which server.py uses.
    cases = {
        "ENABLE_TRAINER_INVOICE_AUTOMATION": "ENABLE_TRAINER_INVOICE_AUTOMATION=true # on for pilot",
        "RETENTION_JOB_APPLY": 'RETENTION_JOB_APPLY="true" # reviewed',
        "TWILIO_SMS_ENABLED": "TWILIO_SMS_ENABLED=true\t#x",
        "PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED": "export\tPROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED=true",
    }
    for name, line in cases.items():
        env_file = tmp_path / f"{name}.env"
        env_file.write_text("\n".join([f"{k}={v}" for k, v in bj.disabled_environment().items() if k != name] + [line]))
        result = _preflight("--env-file", str(env_file))
        shown = next((job.name for job in bj.JOBS if job.switch == name), name)
        assert result.returncode == 1 and shown in result.stdout.split("refusing:")[1], (name, result.stdout)


def test_preflight_fails_closed_on_an_unusual_opt_in_value(tmp_path):
    result = _preflight("--env-file", str(_all_off(tmp_path, ["RETENTION_JOB_APPLY=sure"])))
    assert result.returncode == 1 and "RETENTION_JOB_APPLY" in result.stdout.split("refusing:")[1]


def test_the_process_environment_wins_over_the_file_as_with_load_dotenv(tmp_path):
    result = _preflight("--env-file", str(_all_off(tmp_path)), extra_env={"DISABLE_NOTIFICATIONS": "false"})
    assert result.returncode == 1 and "notifications" in result.stdout.split("refusing:")[1]


def test_a_present_provider_credential_refuses_unless_admitted(tmp_path):
    env_file = _all_off(tmp_path, ["STRIPE_API_KEY=sk_test_value_not_printed"])
    refused = _preflight("--env-file", str(env_file))
    assert refused.returncode == 1 and "STRIPE_API_KEY" in refused.stdout.split("refusing:")[1]
    admitted = _preflight("--env-file", str(env_file), "--allow-credential", "STRIPE_API_KEY")
    assert admitted.returncode == 0, admitted.stdout
    assert "sk_test_value_not_printed" not in refused.stdout + admitted.stdout


# FF-44-R004: the storage, DocuSign and Calendar-sync keys, each with the file that reads it.
NEW_CREDENTIALS = {
    "STORAGE_SECRET_ACCESS_KEY": "storage.py",
    "AI_STORAGE_SECRET_ACCESS_KEY": "services/ai_draft_extractor.py",
    "DOCUSIGN_PRIVATE_KEY": "core/document_signing.py",
    "DOCUSIGN_PRIVATE_KEY_PATH": "core/document_signing.py",
    "GOOGLE_CALENDAR_SYNC_CLIENT_SECRET": "core/google_calendar_sync.py",
}


def test_the_storage_docusign_and_calendar_keys_are_credentials_the_code_reads():
    declared = dict(bj.PROVIDER_CREDENTIALS)
    for name, reader in NEW_CREDENTIALS.items():
        assert name in declared, name
        assert f'"{name}"' in (BACKEND / reader).read_text(), (name, reader)
    # Removing a stored file is a deletion; DocuSign's envelopes email their signers.
    assert declared["STORAGE_SECRET_ACCESS_KEY"] == declared["AI_STORAGE_SECRET_ACCESS_KEY"] == bj.DATA_DELETE
    assert declared["DOCUSIGN_PRIVATE_KEY"] == declared["DOCUSIGN_PRIVATE_KEY_PATH"] == bj.OUTBOUND_MESSAGE
    assert declared["GOOGLE_CALENDAR_SYNC_CLIENT_SECRET"] == bj.PROVIDER_CALL


def test_each_storage_docusign_or_calendar_key_refuses_unless_admitted(tmp_path):
    for name in NEW_CREDENTIALS:
        env_file = _all_off(tmp_path, [f"{name}=value-not-printed-{name.lower()}"])
        refused = _preflight("--env-file", str(env_file))
        assert refused.returncode == 1, name
        assert name in refused.stdout.split("refusing:")[1], name
        assert f"value-not-printed-{name.lower()}" not in refused.stdout + refused.stderr
        admitted = _preflight("--env-file", str(env_file), "--allow-credential", name)
        assert admitted.returncode == 0, (name, admitted.stdout)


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
