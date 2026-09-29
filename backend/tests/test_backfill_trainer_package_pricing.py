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
