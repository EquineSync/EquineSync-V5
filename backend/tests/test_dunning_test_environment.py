"""Exercise the real startup gate/loop without sharing the session app's state.

The complete, unchanged lifecycle and audit modules load into private namespaces.
Only their external dependencies are synthetic; no loop is copied or extracted.
Normal pytest still starts the assembled app through the ordinary conftest.
"""
from __future__ import annotations

import asyncio
import builtins
from contextlib import asynccontextmanager
from contextvars import ContextVar
from copy import deepcopy
import importlib.util
import logging
import os
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

import conftest as suite_config
from core import finance_features, training_features


BACKEND = Path(__file__).resolve().parents[1]
_MISSING = object()
_REAL_IMPORT = builtins.__import__
ESTIMATE_INDEX_BLOCK = "estimate_review"
_ALLOWED_IMPORTS = frozenset({
    "__future__", "asyncio", "collections", "contextlib", "contextvars",
    "datetime", "fastapi", "logging", "re", "typing", "uuid",
    # Pure job declarations read for the startup witness line (FF-44-R002).
    "core.background_jobs",
})
_OTHER_LOOPS = (
    "DISABLE_TASK_MATERIALIZER", "DISABLE_NOTIFICATIONS", "DISABLE_OWNER_DIGEST",
    "DISABLE_OWNER_WEEKLY_RECAP", "DISABLE_AUTO_NUDGES", "DISABLE_CARE_REMINDERS",
    "DISABLE_PROVIDER_INVOICE_AUTOMATION", "DISABLE_BARN_RECURRING_AUTOMATION",
    "DISABLE_SUBSCRIPTION_EMAIL_DISPATCHER", "DISABLE_COMMUNITY_HELP_ESCALATION",
    "DISABLE_RETENTION_JOB", "DISABLE_BREAK_GLASS", "DISABLE_ADULTHOOD_TRANSITION",
    "DISABLE_PROVIDER_SUCCESSION_HANDOVER", "DISABLE_PROVIDER_SERVICE_PLAN_SWEEP",
    "DISABLE_PROVIDER_DORMANCY", "DISABLE_PACKAGE_CREDIT_EXPIRY", "DISABLE_PAYMENT_RECOVERY", "DISABLE_HORSE_MERGE_SWEEP",
    "DISABLE_C73_OWNER_NOTICE", "DISABLE_LESSON_NOTICE_RETRY", "DISABLE_GROUP_WAITLIST_RETRY", "DISABLE_SALE_ARRIVAL_SWEEP",
    "DISABLE_RIDER_HEALTH_PURGE_RETRY", "DISABLE_HANDOVER_NOTICE_RETRY", "DISABLE_DELETION_REMOVAL_RETRY",
    "DISABLE_PROVIDER_CREDENTIAL_QUEUE_NOTICES",
    "DISABLE_SAFEGUARDING_DECISION_RETRY", "DISABLE_ESTIMATE_EXPIRY",
)


def _private_module(name, path, imports, unexpected):
    """Override imports for this module only, never sys.modules or builtins."""
    def local_import(module, globals=None, locals=None, fromlist=(), level=0):
        if not level and module in imports:
            return imports[module]
        if not level and module in _ALLOWED_IMPORTS:
            return _REAL_IMPORT(module, globals, locals, fromlist, level)
        unexpected.append(("import", module, fromlist, level))
        raise AssertionError(f"Unplanned application import: {module}")

    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    module.__dict__["__builtins__"] = {**vars(builtins), "__import__": local_import}
    spec.loader.exec_module(module)
    return module


class _Collection:
    def __init__(self, owner, name):
        self.owner, self.name, self.rows = owner, name, []

    def _call(self, operation):
        self.owner.operations.append((self.name, operation))
        assert len(self.owner.operations) <= 512, "Unbounded synthetic DB work"

    async def create_index(self, *args, **kwargs):
        self._call("create_index")
        return "synthetic_index"

    async def drop_index(self, *args, **kwargs):
        self._call("drop_index")

    def list_indexes(self):
        self._call("list_indexes")
        return self

    async def to_list(self, length):
        return []

    async def update_many(self, *args, **kwargs):
        self._call("update_many")
        return SimpleNamespace(modified_count=0)

    async def find_one(self, *args, **kwargs):
        self._call("find_one")
        return None

    async def count_documents(self, *args, **kwargs):
        self._call("count_documents")
        return 0

    async def insert_one(self, row):
        self._call("insert_one")
        self.rows.append(deepcopy(row))
        return SimpleNamespace(acknowledged=True)


class _Database:
    def __init__(self):
        self.collections, self.operations = {}, []

    def __getitem__(self, name):
        assert isinstance(name, str) and not name.startswith("_")
        assert len(self.collections) < 100 or name in self.collections
        return self.collections.setdefault(name, _Collection(self, name))

    def __getattr__(self, name):
        return self[name]

    async def command(self, name):
        assert name == "ping"
        self.operations.append(("database", "ping"))
        return {"ok": 1}


class _Timer:
    def __init__(self):
        self.arrivals = asyncio.Queue()
        self.release_initial, self.park = asyncio.Event(), asyncio.Event()
        self.delays = []
        self.fail_initial = False

    async def sleep(self, delay):
        self.delays.append(delay)
        self.arrivals.put_nowait(delay)
        if len(self.delays) == 1:
            await self.release_initial.wait()
            if self.fail_initial:
                raise RuntimeError("synthetic timer failure")
        else:
            await self.park.wait()

    async def next_delay(self):
        return await asyncio.wait_for(self.arrivals.get(), timeout=2)


class _Probe:
    def __init__(self, flag, tick_raises, decision_sweep=None, *, core_modules=None):
        self.unexpected, self.errors, self.tasks, self.tick_calls = [], [], [], []
        self.index_results, self.skipped, self.dependency_calls = [], [], []
        self.estimate_index_calls = []
        self.estimate_index_error = None
        self.index_steps = []
        self.job_failures = []
        self.timer, self.db, self.original_store = _Timer(), _Database(), _Database()
        self.client_closed = False
        self.env = {name: "true" for name in _OTHER_LOOPS}
        self.expected_loop = "_dunning_loop"
        if decision_sweep is not None:
            self.env["DISABLE_SAFEGUARDING_DECISION_RETRY"] = "false"
            self.expected_loop = "_safeguarding_decision_retry_loop"
        if flag is not _MISSING:
            self.env["DISABLE_DUNNING_TICK"] = flag
        # The real helper runs before the real startup handler sees this mapping.
        suite_config.apply_test_env_defaults(self.env)

        def log_error(message, *args, **kwargs):
            self.errors.append(message)

        logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None,
                                 debug=lambda *a, **k: None, error=log_error, exception=log_error)
        logging = SimpleNamespace(getLogger=lambda name: logger)
        self.audit = _private_module("_dunning_test_audit", BACKEND / "core/audit.py", {
            "logging": logging,
            # FF-43-R004: the switch (IDENTITY_FEATURES=audit_context) and the request's server-made correlation id.
            "os": SimpleNamespace(environ=self.env),
            # No request here passes a platform gate, so no row is filed with the platform.
            "core.logging_config": SimpleNamespace(
                audit_correlation_var=ContextVar("_dunning_test_audit_correlation", default=None),
                platform_gated=lambda: False),
            "core.db": SimpleNamespace(db=self.original_store),
            "core.tenancy": SimpleNamespace(PRIMARY_BARN_ID="synthetic-primary",
                                             resolve_barn_id=lambda user: user.get("barn_id")),
        }, self.unexpected)
        self.original_state, self.original_record = self.audit._state, self.audit.record

        def forbidden(*args, **kwargs):
            self.unexpected.append("Unplanned sender/provider/background operation")
            raise AssertionError(self.unexpected[-1])

        def ensure(name, result=None):
            async def call(database, *args, **kwargs):
                assert database is self.db
                self.dependency_calls.append(name)
                return result
            return call

        probe = self

        class Engine:
            def __init__(self, database, track):
                assert database is probe.db

            async def ensure_indexes(self):
                probe.dependency_calls.append("task_engine.ensure_indexes")

            async def materialize_all(self):
                probe.dependency_calls.append("task_engine.materialize_all")
                return 0

        def close_client():
            self.client_closed = True

        self.runtime = _private_module("_dunning_test_runtime", BACKEND / "core/runtime_state.py",
                                       {"time": time}, self.unexpected)

        def mark_started():
            self.runtime.mark_started()
            self.dependency_calls.append("runtime.started")

        def mark_index_block(name, ok):
            self.runtime.mark_index_block(name, ok)
            self.index_results.append((name, ok))
            self.index_steps.append((name, ok))

        def mark_index_block_skipped(name):
            self.runtime.mark_index_block_skipped(name)
            self.skipped.append(name)
            self.index_steps.append((name, "skipped"))

        def mark_job_failure(name):
            self.runtime.mark_job_failure(name)
            self.job_failures.append(name)

        runtime = SimpleNamespace(
            mark_started=mark_started, mark_index_block=mark_index_block,
            mark_index_block_skipped=mark_index_block_skipped, mark_job_failure=mark_job_failure,
            snapshot=self.runtime.snapshot, failed_index_blocks=self.runtime.failed_index_blocks,
        )

        async def tick(database):
            assert database is self.db
            self.tick_calls.append(database)
            if tick_raises:
                raise ValueError("synthetic dunning failure")
            return {"stats": {"scanned": 0, "advanced": 0}}

        def estimate_review_enabled():
            return (training_features.enabled(training_features.EVENTS, env=self.env)
                    and finance_features.enabled(finance_features.ESTIMATE_REVIEW, env=self.env))

        async def estimate_review_indexes(database):
            assert database is self.db
            self.estimate_index_calls.append(database)
            self.index_steps.append((ESTIMATE_INDEX_BLOCK, "attempt"))
            if self.estimate_index_error is not None:
                raise self.estimate_index_error

        core = SimpleNamespace(audit=self.audit, runtime_state=runtime,
                               event_estimate_reviews=SimpleNamespace(
                                   enabled=estimate_review_enabled, indexes=estimate_review_indexes),
                               fcm_push=SimpleNamespace(fcm_configured=lambda: False),
                               horse_ledger_grants=SimpleNamespace(
                                   ensure_horse_ledger_grant_indexes=ensure("horse_ledger_grants")),
                               identity_duplicates=SimpleNamespace(
                                   ensure_indexes=ensure("identity_duplicates")),
                               agreement_texts=SimpleNamespace(
                                   ensure_indexes=ensure("agreement_texts")),
                               # #1597: the emergency care clause's indexes (core/emergency_care_clause_records).
                               emergency_care_clause_records=SimpleNamespace(
                                   ensure_indexes=ensure("emergency_care_clause")),
                               # #1587 PR 4: one agreement per guardian, child and pair of versions.
                               guardian_terms=SimpleNamespace(
                                   ensure_indexes=ensure("guardian_terms")),
                               # Founder, 24 Dec 2026: one open wait per invitation (core/guardian_first_joins).
                               guardian_first_joins=SimpleNamespace(
                                   ensure_indexes=ensure("guardian_first_joins")),
                               # FF-43-R004 PR 2: a retried correction writes one record (core/corrections).
                               corrections=SimpleNamespace(
                                   ensure_indexes=ensure("corrections")),
                               # FF-14-R002: the allowance-use indexes' own startup step (core/lesson_allowance).
                               lesson_allowance=SimpleNamespace(
                                   at_startup=ensure("lesson_allowance")),
                               # PR D: the collections a comp's transaction writes (core/comped_plans).
                               comped_plans=SimpleNamespace(
                                   ensure_collections=ensure("comped_plans")),
                               # barns.id is unique: its own startup block, "barn_ids" (core/tenancy).
                               tenancy=SimpleNamespace(ensure_barn_id_index=ensure("barn_ids")))
        if core_modules:
            vars(core).update(core_modules)
        imports = {
            "asyncio": SimpleNamespace(sleep=self.timer.sleep, create_task=self.create_task, gather=asyncio.gather),
            "os": SimpleNamespace(environ=self.env), "logging": logging, "core": core,
            "core.audit": self.audit,
            "core.db": SimpleNamespace(db=self.db, client=SimpleNamespace(close=close_client)),
            "core.config": SimpleNamespace(auto_seed_enabled=lambda: False),
            "core.analytics": SimpleNamespace(_track=forbidden),
            "seed_data": SimpleNamespace(run_seed=forbidden),
            "task_engine": SimpleNamespace(TaskEngine=Engine,
                                             seed_starter_templates=ensure("templates", {"skipped": True})),
            "notifications": SimpleNamespace(start_dispatcher=forbidden,
                                              ensure_indexes=ensure("notifications"),
                                              ensure_notification_id_index=ensure("notification_ids")),
            "core.account_memberships": SimpleNamespace(
                ensure_account_membership_indexes=ensure("memberships.indexes"),
                backfill_account_memberships_from_users=ensure("memberships.backfill", {})),
            "core.minor_safety": SimpleNamespace(
                ensure_minor_safety_indexes=ensure("minor_safety"),
                ensure_guardian_minor_safeguarding_indexes=ensure("guardian_safeguards")),
            "routes.backlog": SimpleNamespace(BACKLOG_RESET_COLLECTIONS=[],
                                              ensure_backlog_indexes=ensure("backlog")),
            "mailer": SimpleNamespace(send=forbidden, render=forbidden),
            "owner_digest": SimpleNamespace(run_daily_digest_pass=forbidden,
                                             run_weekly_recap_pass=forbidden,
                                             ensure_digest_indexes=ensure("digest")),
            "core.billing_provisioning": SimpleNamespace(ensure_stripe_catalog=ensure("catalog")),
            "core.ai_workflow_cleanup": SimpleNamespace(enabled=lambda: False, consume=forbidden),
            "core.dunning": SimpleNamespace(run_dunning_tick=tick),
            # Startup creates this collection's index and reads nothing else of the module (G2).
            "core.admin_action_claims": SimpleNamespace(COLLECTION="admin_action_claims"),
        }
        if decision_sweep is not None:
            imports["core.safeguarding"] = SimpleNamespace(sweep_decision_effects=decision_sweep)
        for module, attribute in (
            ("auth_security", "ensure_refresh_indexes"),
            ("core.lost_device", "ensure_lost_device_indexes"),   # FF-39-R009: the lost-device requests' indexes
            ("core.auth_tokens", "ensure_auth_token_indexes"),
            ("core.privileged_session", "ensure_indexes"),
            ("core.provider_documents", "ensure_provider_document_indexes"),
            ("core.horse_documents", "ensure_horse_document_indexes"),
            ("core.media_attachments", "ensure_indexes"),   # FU-HLC-01: the stored photos' indexes
            ("routes.billing", "ensure_billing_indexes"),
        ):
            imports[module] = SimpleNamespace(**{attribute: ensure(module)})
        self.lifecycle = _private_module("_dunning_test_lifecycle", BACKEND / "core/lifespan.py",
                                         imports, self.unexpected)
        self.app = FastAPI()
        self.lifecycle.register_lifecycle(self.app, send_nudges=forbidden)

    def create_task(self, coroutine):
        if coroutine.cr_code.co_name != self.expected_loop or self.tasks:
            coroutine.close()
            self.unexpected.append("Unexpected or duplicate background task")
            raise AssertionError(self.unexpected[-1])
        task = asyncio.create_task(coroutine)
        self.tasks.append(task)
        return task

    async def start_handlers(self):
        assert len(self.app.router.on_startup) == 1
        for handler in self.app.router.on_startup:
            await handler()
        assert not self.unexpected

    async def startup(self):
        await self.start_handlers()
        assert not self.errors, "Startup swallowed a synthetic-dependency failure"
        assert self.index_results and all(ok for _, ok in self.index_results)
        assert "runtime.started" in self.dependency_calls
        assert "lesson_allowance" in self.dependency_calls  # FF-14-R002: startup runs the allowance step (stubbed here)
        assert "emergency_care_clause" in self.dependency_calls  # #1597: startup makes the clause's indexes (stubbed here)
        assert "comped_plans" in self.dependency_calls  # PR D: startup makes the comp transactions' collections
        assert "barn_ids" in self.dependency_calls  # startup builds the barns.id unique index
        assert "corrections" in self.dependency_calls  # FF-43-R004 PR 2: the correction records' indexes
        assert "core.lost_device" in self.dependency_calls  # FF-39-R009: startup makes the lost-device indexes
        assert "guardian_first_joins" in self.dependency_calls  # one open wait per invitation
        assert ("database", "ping") in self.db.operations

    def install_memory_store(self):
        self.memory = _Database()
        self.audit.db = self.memory
        self.audit._state = deepcopy(self.original_state)
        return self.memory

    async def cleanup(self):
        failures = []
        try:
            for task in self.tasks:
                if not task.done():
                    task.cancel()
            if self.tasks:
                await asyncio.wait_for(asyncio.gather(*self.tasks, return_exceptions=True), timeout=1)
            assert all(task.done() and task.cancelled() for task in self.tasks), \
                "Owned dunning task terminated unexpectedly"
        except BaseException as exc:
            failures.append(exc)
        finally:
            try:
                for handler in (() if self.client_closed else self.app.router.on_shutdown):
                    try:
                        await handler()
                    except BaseException as exc:
                        failures.append(exc)
            finally:
                self.audit.db, self.audit._state = self.original_store, self.original_state
        if failures:
            for later in failures[1:]:
                failures[0].add_note(f"Additional cleanup failure: {later!r}")
            raise failures[0]
        assert self.client_closed
        assert self.audit.record is self.original_record


@asynccontextmanager
async def _isolated_probe(flag=_MISSING, *, tick_raises=False, decision_sweep=None):
    # Only these existing module identities are relevant; no global import patch.
    names = ("core.audit", "core.lifespan", "core.db", "core.dunning", "core.event_estimate_reviews",
             "core.runtime_state")
    modules_before = {name: sys.modules.get(name) for name in names}
    env_before, path_before, sleep_before = dict(os.environ), list(sys.path), asyncio.sleep
    probe = _Probe(flag, tick_raises, decision_sweep)
    try:
        yield probe
    finally:
        try:
            await probe.cleanup()
        finally:
            assert {name: sys.modules.get(name) for name in names} == modules_before
            assert dict(os.environ) == env_before
            assert sys.path == path_before
            assert asyncio.sleep is sleep_before


@asynccontextmanager
async def _running(flag=_MISSING, *, tick_raises=False, decision_sweep=None,
                   training_features=None, finance_features=None):
    async with _isolated_probe(flag, tick_raises=tick_raises, decision_sweep=decision_sweep) as probe:
        if training_features is not None:
            probe.env["TRAINING_FEATURES"] = training_features
        if finance_features is not None:
            probe.env["FINANCE_FEATURES"] = finance_features
        await probe.startup()
        yield probe


def _run(coroutine):
    async def bounded():
        return await asyncio.wait_for(coroutine, timeout=8)
    return asyncio.run(bounded())


def test_missing_flag_disables_dunning_before_real_startup():
    async def scenario():
        async with _running() as probe:
            assert probe.env["DISABLE_DUNNING_TICK"] == "true"
            assert probe.tasks == []
            assert probe.timer.delays == []
            assert probe.tick_calls == []
        assert probe.client_closed
    _run(scenario())


@pytest.mark.parametrize("training,finance,expected_calls", [
    pytest.param(None, None, 0, id="default-off"),
    pytest.param("events", None, 0, id="training-only"),
    pytest.param(None, "estimate_review", 0, id="finance-only"),
    pytest.param("events", "estimate_review", 1, id="both-enabled"),
])
def test_private_startup_gates_estimate_review_indexes(training, finance, expected_calls):
    async def scenario():
        async with _running(training_features=training, finance_features=finance) as probe:
            assert probe.estimate_index_calls == [probe.db] * expected_calls
            assert ("horse_provider_assignments", "create_index") in probe.db.operations
            assert probe.index_results.count(("horse_ledger", True)) == 1
            assert probe.tasks == []
            assert ESTIMATE_INDEX_BLOCK in probe.runtime.INDEX_BLOCKS
            status = probe.runtime.snapshot()
            assert status["indexes_ensured"] is True
            assert status["index_blocks_pending"] == status["index_blocks_failed"] == []
            assert (ESTIMATE_INDEX_BLOCK in status["index_blocks_skipped"]) == (expected_calls == 0)
            horse_done = probe.index_steps.index(("horse_ledger", True))
            estimate_steps = [step for step in probe.index_steps if step[0] == ESTIMATE_INDEX_BLOCK]
            assert estimate_steps == ([(ESTIMATE_INDEX_BLOCK, "attempt"), (ESTIMATE_INDEX_BLOCK, True)]
                                      if expected_calls else [(ESTIMATE_INDEX_BLOCK, "skipped")])
            assert probe.index_steps.index(estimate_steps[0]) > horse_done
        assert probe.client_closed and not probe.original_store.operations
    _run(scenario())


@pytest.mark.parametrize("environment", ["development", "production"])
def test_private_startup_attributes_estimate_index_failure(environment):
    async def scenario():
        async with _isolated_probe() as probe:
            probe.env.update(APP_ENV=environment, TRAINING_FEATURES="events", FINANCE_FEATURES="estimate_review")
            error = RuntimeError("synthetic estimate index interruption")
            probe.estimate_index_error = error
            if environment == "production":
                with pytest.raises(RuntimeError) as refused:
                    await probe.start_handlers()
                assert refused.value is error
            else:
                await probe.start_handlers()
                assert ("database", "ping") in probe.db.operations

            assert not probe.unexpected and probe.tasks == []
            assert probe.estimate_index_calls == [probe.db]
            assert ("horse_provider_assignments", "create_index") in probe.db.operations
            assert ("horse_ledger", True) in probe.index_results
            assert probe.index_steps.index(("horse_ledger", True)) < probe.index_steps.index(
                (ESTIMATE_INDEX_BLOCK, "attempt")) < probe.index_steps.index((ESTIMATE_INDEX_BLOCK, False))
            status = probe.runtime.snapshot()
            assert status["indexes_ensured"] is False
            assert status["index_blocks_failed"] == [ESTIMATE_INDEX_BLOCK]
            assert len(probe.errors) == 1 and re.search(r"estimate[ _-]+review", probe.errors[0], re.IGNORECASE)
            if environment == "development":
                assert status["index_blocks_pending"] == []
            else:
                assert "owner_digest" in status["index_blocks_pending"]
                assert ("database", "ping") not in probe.db.operations
        assert probe.client_closed and not probe.original_store.operations
    _run(scenario())


@pytest.mark.parametrize("outcome", ["complete", "pending_failure", "exception"])
def test_safeguarding_loop_reports_only_the_job_failure(outcome, caplog):
    private = "Synthetic protected report text"
    calls = []

    async def sweep(database):
        calls.append(database)
        if outcome == "exception":
            raise ValueError(private)
        return {"checked": 1, "failed": int(outcome == "pending_failure")}

    async def scenario():
        async with _running(decision_sweep=sweep) as probe:
            probe.lifecycle.logger = logging.getLogger("test.safeguarding.recovery")
            with caplog.at_level(logging.DEBUG, logger=probe.lifecycle.logger.name):
                assert len(probe.tasks) == 1
                assert await probe.timer.next_delay() > 0
                assert calls == []
                probe.timer.release_initial.set()
                assert await probe.timer.next_delay() > 0
                assert calls == [probe.db] and probe.tick_calls == []
                assert probe.job_failures == ([] if outcome == "complete" else ["safeguarding_decision_retry"])
                records = [record for record in caplog.records if record.name == probe.lifecycle.logger.name]
                if outcome == "exception":
                    assert any(record.levelno >= logging.ERROR for record in records)
                assert all(record.exc_info is None for record in records)
                assert private not in caplog.text
            task, = probe.tasks
            assert not task.done()
            shutdown, = probe.app.router.on_shutdown
            await shutdown()
            assert task.cancelled() and probe.client_closed

    _run(scenario())


@pytest.mark.parametrize("flag", ["false", ""])
def test_explicit_opt_in_schedules_exactly_one_real_loop(flag):
    async def scenario():
        async with _running(flag) as probe:
            assert probe.env["DISABLE_DUNNING_TICK"] == flag
            assert len(probe.tasks) == 1
            assert await probe.timer.next_delay() == 180
            assert probe.tick_calls == []
        assert probe.tasks[0].cancelled()
        assert probe.original_store.audit_log.rows == []
    _run(scenario())


@pytest.mark.parametrize("tick_raises", [False, True], ids=["success", "error"])
def test_real_loop_audits_into_rebound_memory_store(tick_raises):
    async def scenario():
        async with _running("false", tick_raises=tick_raises) as probe:
            assert await probe.timer.next_delay() == 180
            memory = probe.install_memory_store()
            probe.timer.release_initial.set()
            assert await probe.timer.next_delay() == 3600
            assert len(probe.tick_calls) == 1
            assert probe.timer.delays == [180, 3600]
            assert probe.original_store.audit_log.rows == []
            assert [row["action"] for row in memory.audit_log.rows] == ["job.dunning_tick"]
            row = memory.audit_log.rows[0]
            assert row["outcome"] == ("failed" if tick_raises else "success")
            assert row["actor_role"] == "system"
            assert row["resource_type"] == "job" and row["resource_id"] == "dunning_tick"
            assert row["metadata"] == ({"error_type": "ValueError"} if tick_raises else
                                        {"stats": {"scanned": 0, "advanced": 0}})
            assert probe.errors == (["Dunning tick loop iteration failed"] if tick_raises else [])
            assert probe.unexpected == []
        assert probe.audit.db is probe.original_store
        assert probe.audit._state is probe.original_state
        assert probe.tasks[0].cancelled()
        assert len(memory.audit_log.rows) == 1  # cancellation adds no second job row
    _run(scenario())


@pytest.mark.parametrize("after_tick", [False, True], ids=["warmup", "interval"])
def test_assertion_failure_still_reaps_task_and_restores_private_state(after_tick):
    async def scenario():
        probe = None
        with pytest.raises(AssertionError, match="synthetic assertion failure"):
            async with _running("false") as probe:
                assert await probe.timer.next_delay() == 180
                memory = probe.install_memory_store()
                if after_tick:
                    probe.timer.release_initial.set()
                    assert await probe.timer.next_delay() == 3600
                raise AssertionError("synthetic assertion failure")
        assert probe is not None and probe.client_closed
        assert probe.tasks[0].done() and probe.tasks[0].cancelled()
        assert probe.audit.db is probe.original_store
        assert probe.audit._state is probe.original_state
        assert probe.audit.record is probe.original_record
        assert len(memory.audit_log.rows) == int(after_tick)
    _run(scenario())


def test_unexpected_task_failure_still_closes_client_and_restores_state():
    async def scenario():
        probe = None
        with pytest.raises(AssertionError, match="Owned dunning task terminated unexpectedly"):
            async with _running("false") as probe:
                assert await probe.timer.next_delay() == 180
                memory = probe.install_memory_store()
                probe.timer.fail_initial = True
                probe.timer.release_initial.set()
                with pytest.raises(RuntimeError, match="synthetic timer failure"):
                    await probe.tasks[0]
        assert probe is not None and probe.client_closed
        assert probe.tasks[0].done() and not probe.tasks[0].cancelled()
        assert probe.audit.db is probe.original_store
        assert probe.audit._state is probe.original_state
        assert probe.audit.record is probe.original_record
        assert probe.tick_calls == []
        assert memory.audit_log.rows == []
        assert probe.original_store.audit_log.rows == []
    _run(scenario())
