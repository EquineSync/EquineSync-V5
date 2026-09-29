"""scripts/backfill_trainer_package_pricing.py derives from the current schedule (F-26-8)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "equinesync_test")

from scripts.backfill_trainer_package_pricing import plan_for  # noqa: E402


def test_plan_applies_the_two_dollar_minimum_to_consult():
    plan = plan_for({"id": "tpkg_consult", "name": "Consult", "price": 1.07, "trainer_proceeds_cents": 100,
                     "platform_service_fee_cents": 7, "package_price_cents": 107})
    assert plan["trainer_proceeds_cents"] == 100
    assert plan["platform_service_fee_cents"] == 200 and plan["package_price_cents"] == 300 and plan["price"] == 3.0


def test_plan_reads_a_legacy_price_as_proceeds():
    plan = plan_for({"id": "x", "price": 150.0})
    assert plan["trainer_proceeds_cents"] == 15000 and plan["package_price_cents"] == 16050


def test_sr04_guard_refuses_a_dirty_or_unpromoted_tree(monkeypatch):
    import subprocess
    from scripts import backfill_trainer_package_pricing as bf

    class R:
        def __init__(self, stdout="", returncode=0): self.stdout, self.returncode = stdout, returncode

    def fake_run(cmd, **kw):
        if cmd[:2] == ["git", "status"]: return R(stdout=" M backend/x.py")
        return R()
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert "uncommitted" in bf.promoted_tree_problem()

    def fake_run2(cmd, **kw):
        if cmd[:2] == ["git", "status"]: return R(stdout="")
        if cmd[:2] == ["git", "merge-base"]: return R(returncode=1)
        return R()
    monkeypatch.setattr(subprocess, "run", fake_run2)
    assert "not an ancestor" in bf.promoted_tree_problem()

    def fake_run3(cmd, **kw): return R(stdout="", returncode=0)
    monkeypatch.setattr(subprocess, "run", fake_run3)
    assert bf.promoted_tree_problem() is None
