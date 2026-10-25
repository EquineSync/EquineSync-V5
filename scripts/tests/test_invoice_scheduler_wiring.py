"""Test the actual lifecycle scheduler fragments without booting the application.

Only the two loop definitions and adjacent registration guards are compiled.
Domain imports, clocks and task creation are replaced with finite in-memory
fixtures. This verifies wiring, not financial effects or assembled app startup.
Run with Python 3.11; no backend conftest or third-party dependencies required.
"""
import ast
import asyncio
from pathlib import Path
import types
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
LOOPS = {
    "barn": "_barn_recurring_automation_loop",
    "trainer": "_trainer_invoice_automation_loop",
}


class EndPass(BaseException):
    """Stop after the requested number of passes without waiting in real time."""


def scheduler_fragment():
    tree = ast.parse((ROOT / "backend/core/lifespan.py").read_text())
    container = next(n for n in ast.walk(tree)
                     if isinstance(n, ast.AsyncFunctionDef)
                     and any(isinstance(c, ast.AsyncFunctionDef)
                             and c.name == LOOPS["barn"] for c in n.body))
    nodes = []
    for loop in LOOPS.values():
        i = next(i for i, node in enumerate(container.body)
                 if isinstance(node, ast.AsyncFunctionDef) and node.name == loop)
        definition, guard = container.body[i:i + 2]
        if not isinstance(guard, ast.If):
            raise AssertionError("Scheduler registration guard must follow " + loop)
        nodes.extend((definition, guard))
    return compile(ast.Module(body=nodes, type_ignores=[]),
                   "actual-invoice-scheduler-fragments", "exec")


class Wiring:
    def __init__(self, flags, errors=None, passes=1, cancel_warmup=False):
        self.flags = dict(flags)
        self.errors = errors or {}
        self.passes = passes
        self.cancel_warmup = cancel_warmup
        self.db = object()
        self.tasks = {}
        self.calls = []
        self.sleeps = {name: [] for name in LOOPS}
        self.logs = []
        self.active = None

        async def barn(db):
            return await self.invoke("barn", db)

        async def trainer(db):
            return await self.invoke("trainer", db)

        self.barn_module = types.ModuleType("routes.recurring_charges")
        self.barn_module.run_daily_recurring_automation = barn
        self.trainer_module = types.ModuleType("core.trainer_invoice_operations")
        self.trainer_module.run_scheduled = trainer
        namespace = {
            "asyncio": types.SimpleNamespace(sleep=self.sleep, create_task=self.schedule),
            "os": types.SimpleNamespace(environ=self.flags),
            "db": self.db,
            "logger": types.SimpleNamespace(
                info=lambda *args: self.logs.append(("info", args)),
                exception=lambda *args: self.logs.append(("exception", args)),
            ),
        }
        exec(scheduler_fragment(), namespace)

    async def invoke(self, name, db):
        if db is not self.db:
            raise AssertionError("Scheduler changed the domain database argument")
        self.calls.append(name)
        if name in self.errors:
            raise self.errors[name]
        return {"producer": name, "created": 1}

    def schedule(self, coroutine):
        name = next(k for k, v in LOOPS.items() if coroutine.cr_code.co_name == v)
        if name in self.tasks:
            coroutine.close()
            raise AssertionError("Duplicate scheduler registration")
        self.tasks[name] = coroutine

    async def sleep(self, seconds):
        sleeps = self.sleeps[self.active]
        sleeps.append(seconds)
        if self.cancel_warmup and len(sleeps) == 1:
            raise asyncio.CancelledError()
        if len(sleeps) > self.passes:
            raise EndPass()

    async def run(self, name):
        self.active = name
        with patch.dict("sys.modules", {
            "routes": types.ModuleType("routes"),
            "routes.recurring_charges": self.barn_module,
            "core": types.ModuleType("core"),
            "core.trainer_invoice_operations": self.trainer_module,
        }):
            try:
                await self.tasks.pop(name)
            except EndPass:
                pass

    def close(self):
        for coroutine in self.tasks.values():
            coroutine.close()
        self.tasks.clear()


class InvoiceSchedulerWiringTests(unittest.TestCase):
    def fixture(self, flags=None, **kwargs):
        wiring = Wiring(flags or {}, **kwargs)
        self.addCleanup(wiring.close)
        return wiring

    def test_independent_switch_matrix(self):
        for barn_on in (False, True):
            for trainer_on in (False, True):
                with self.subTest(barn=barn_on, trainer=trainer_on):
                    f = self.fixture({"DISABLE_BARN_RECURRING_AUTOMATION": str(not barn_on),
                                      "ENABLE_TRAINER_INVOICE_AUTOMATION": str(trainer_on)})
                    expected = ({"barn"} if barn_on else set()) | ({"trainer"} if trainer_on else set())
                    self.assertEqual(set(f.tasks), expected)
        self.assertEqual(set(self.fixture().tasks), {"barn"})
        for truthy in ("1", "true", "yes", "TRUE", "YES"):
            with self.subTest(truthy=truthy):
                f = self.fixture({"DISABLE_BARN_RECURRING_AUTOMATION": truthy,
                                  "ENABLE_TRAINER_INVOICE_AUTOMATION": truthy})
                self.assertEqual(set(f.tasks), {"trainer"})

    def test_barn_failure_does_not_skip_trainer(self):
        f = self.fixture({"ENABLE_TRAINER_INVOICE_AUTOMATION": "true"},
                         errors={"barn": RuntimeError("synthetic barn failure")})
        asyncio.run(f.run("barn"))
        asyncio.run(f.run("trainer"))
        self.assertEqual(f.calls, ["barn", "trainer"])
        self.assertIn(("exception", ("Barn monthly invoice automation loop failed",)), f.logs)
        self.assertEqual(f.sleeps, {"barn": [2100, 86400], "trainer": [2100, 86400]})

    def test_trainer_failure_does_not_skip_barn(self):
        f = self.fixture({"ENABLE_TRAINER_INVOICE_AUTOMATION": "true"},
                         errors={"trainer": RuntimeError("synthetic trainer failure")})
        asyncio.run(f.run("trainer"))
        asyncio.run(f.run("barn"))
        self.assertEqual(f.calls, ["trainer", "barn"])
        self.assertIn(("exception", ("Trainer invoice automation loop failed",)), f.logs)
        self.assertEqual(f.sleeps, {"barn": [2100, 86400], "trainer": [2100, 86400]})

    def test_existing_warmup_and_cadence_preserved(self):
        f = self.fixture({"ENABLE_TRAINER_INVOICE_AUTOMATION": "true"}, passes=2)
        asyncio.run(f.run("barn"))
        asyncio.run(f.run("trainer"))
        self.assertEqual(f.calls, ["barn", "barn", "trainer", "trainer"])
        self.assertEqual(f.sleeps, {"barn": [2100, 86400, 86400],
                                  "trainer": [2100, 86400, 86400]})

    def test_trainer_disabled_before_pass_has_no_database_effect(self):
        f = self.fixture({"DISABLE_BARN_RECURRING_AUTOMATION": "true",
                          "ENABLE_TRAINER_INVOICE_AUTOMATION": "true"})
        tree = ast.parse((ROOT / "backend/core/trainer_invoice_operations.py").read_text())
        entry = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
                     and n.name == "run_scheduled")
        namespace = {"os": types.SimpleNamespace(environ=f.flags)}
        exec(compile(ast.Module(body=[entry], type_ignores=[]),
                     "actual-trainer-opt-in-entry", "exec"), namespace)
        f.trainer_module.run_scheduled = namespace["run_scheduled"]
        f.flags["ENABLE_TRAINER_INVOICE_AUTOMATION"] = "false"
        asyncio.run(f.run("trainer"))
        self.assertEqual(f.calls, [])
        self.assertEqual(f.logs, [("info", ("Trainer invoice automation pass: %s",
            {"created": 0, "skipped": 0, "held": 0, "disabled": True}))])

    def test_cancelled_loop_stops_without_retry(self):
        for job in LOOPS:
            for at_warmup in (False, True):
                with self.subTest(job=job, warmup=at_warmup):
                    f = self.fixture({"ENABLE_TRAINER_INVOICE_AUTOMATION": "true"},
                        cancel_warmup=at_warmup,
                        errors={} if at_warmup else {job: asyncio.CancelledError()})
                    with self.assertRaises(asyncio.CancelledError):
                        asyncio.run(f.run(job))
                    self.assertEqual(f.calls, [] if at_warmup else [job])
                    self.assertEqual(f.logs, [])
                    self.assertEqual(f.sleeps[job], [2100])

    def test_db_and_existing_entry_contract_preserved(self):
        f = self.fixture({"ENABLE_TRAINER_INVOICE_AUTOMATION": "true"})
        asyncio.run(f.run("trainer"))
        asyncio.run(f.run("barn"))
        self.assertEqual(f.calls, ["trainer", "barn"])
        self.assertEqual(f.logs, [
            ("info", ("Trainer invoice automation pass: %s", {"producer": "trainer", "created": 1})),
            ("info", ("Barn monthly invoice automation pass: %s", {"producer": "barn", "created": 1})),
        ])


if __name__ == "__main__":
    unittest.main(verbosity=2)
