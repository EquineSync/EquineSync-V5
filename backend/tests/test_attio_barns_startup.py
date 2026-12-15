"""When startup starts the Attio barn job (core/lifespan.py), through the real startup handler with a stepped clock."""
import asyncio
from types import SimpleNamespace

import pytest

from .test_background_jobs_registry import _all_off, _preflight
from .test_dunning_test_environment import _Probe

LOOP = "_attio_barn_loop"


async def _start(env, *, row=None, read_fails=False, run_pass=None):
    """The probe after startup. It refuses any task but this job's, and any second one."""
    probe = _Probe("true", False, core_modules={"attio_barns": SimpleNamespace(run_pass=run_pass)})
    probe.env.update(env)
    probe.expected_loop, probe.asked = LOOP, []

    async def find_one(query, *args):
        probe.asked.append(query)
        if read_fails:
            raise RuntimeError("synthetic read failure")
        return row
    probe.db.attio_barns.find_one = find_one
    probe.said = []
    probe.lifecycle.logger = SimpleNamespace(**{
        level: lambda text, *args, **kw: probe.said.append(text % args if args else text)
        for level in ("debug", "info", "warning", "error", "exception")})
    await probe.start_handlers()
    return probe


@pytest.mark.parametrize("env, row, read_fails, starts, asks", [
    ({}, None, False, 0, 0),                                                          # never set up: not even a read
    ({"ATTIO_API_KEY": "synthetic"}, None, False, 0, 1),                              # off, nothing ever sent
    ({"ATTIO_API_KEY": "synthetic"}, {"_id": "barn-1"}, False, 1, 1),                 # off, but removals can be owed
    ({"ATTIO_API_KEY": "synthetic"}, None, True, 1, 1),                               # not knowing is not "nothing"
    ({"ENABLE_ATTIO_BARN_SYNC": "true", "ATTIO_API_KEY": "synthetic"}, None, False, 1, 0)])
def test_the_job_starts_only_when_it_is_on_or_may_owe_a_removal(env, row, read_fails, starts, asks):
    async def go():
        probe = await _start(env, row=row, read_fails=read_fails)
        try:
            assert len(probe.tasks) == starts
            assert probe.asked == [{"reached": True}] * asks
            # With the switch off the job line says "off", so a job that runs anyway has a line of its own.
            [jobs] = [line for line in probe.said if line.startswith("background jobs: ")]
            on = env.get("ENABLE_ATTIO_BARN_SYNC") == "true"
            assert f"attio_barn_sync={'on' if on else 'off'}" in jobs.split()
            assert probe.said.count("attio_barn_sync is off and its job is running, only to take back what was sent "
                                    "before") == (starts and not on)
        finally:
            for task in probe.tasks:
                await probe.timer.next_delay()
            await probe.cleanup()
    asyncio.run(go())


@pytest.mark.parametrize("stats, raises, reported", [
    ({"failed": 0, "include_problems": 0}, False, 0), ({"failed": 2, "include_problems": 0}, False, 1),
    ({"failed": 0, "include_problems": 1}, False, 1), (None, True, 1)])
def test_a_pass_leaves_its_row_and_a_failure_shows_on_readiness(stats, raises, reported):
    async def go():
        asked = []

        async def run_pass(db, *, started_by):
            asked.append(started_by)
            if raises:
                raise ValueError("synthetic")
            return stats
        probe = await _start({"ENABLE_ATTIO_BARN_SYNC": "true"}, run_pass=run_pass)
        memory = probe.install_memory_store()
        try:
            assert await probe.timer.next_delay() == 17 * 60 and asked == []
            probe.timer.release_initial.set()
            assert await probe.timer.next_delay() == 3600
            assert asked == ["schedule"] and probe.job_failures == ["attio_barn_sync"] * reported
            [row] = memory.audit_log.rows
            assert (row["action"], row["outcome"]) == ("job.attio_barn_sync", "failed" if raises else "success")
        finally:
            await probe.cleanup()
    asyncio.run(go())


def test_a_restored_copy_is_refused_while_the_key_is_present(tmp_path):
    """The job can run with its switch off, so the key itself has to be part of the restore check."""
    refused = _preflight("--env-file", str(_all_off(tmp_path, ["ATTIO_API_KEY=not-a-real-key"])))
    assert refused.returncode == 1 and "ATTIO_API_KEY" in refused.stdout.split("refusing:")[1]
    assert "not-a-real-key" not in refused.stdout
