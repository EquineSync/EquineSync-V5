"""The subscription and dunning emails name a plan as the screens do: by its name in the plan catalog, never by its
stored code ("starter_barn" once read "Starter_barn").

No database: `_build_variables` is given a stand-in holding only the one read it makes for a trial reminder (the
account holder's name), which answers that there is no such user, so the greeting falls back to "there".
"""
from __future__ import annotations

import asyncio

import pytest

from core.billing_provisioning import PLAN_CATALOG
from services import subscription_email_dispatcher as dispatcher


class _NoUsers:
    async def find_one(self, *_args, **_kwargs):
        return None


class _Db:
    users = _NoUsers()


def _plan_name(code):
    sub = {"id": "sub_plan_names", "owner_user_id": "no-such-user", "plan_tier_code": code, "billing_cycle": "monthly"}
    variables = asyncio.run(dispatcher._build_variables(_Db(), sub, "trial_will_end", "https://example.test"))
    assert variables["full_name"] == "there"   # the one read was made, and answered no user
    return variables["plan_name"]


@pytest.mark.parametrize("plan", PLAN_CATALOG, ids=lambda plan: plan["tier_code"])
def test_each_plan_code_is_named_by_its_catalog_name(plan, monkeypatch):
    # With FINANCE_FEATURES=plan_names the three trainer plans take new names (test_plan_names.py); this test is of the
    # catalog's own names, so the switch is off here whatever the shell says.
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    assert plan["name"], plan["tier_code"]
    assert _plan_name(plan["tier_code"]) == plan["name"]


@pytest.mark.parametrize("legacy, name", [("starter", "Starter Barn"), ("professional", "Advanced Barn")])
def test_a_legacy_code_is_named_as_the_plan_it_maps_to(legacy, name):
    assert _plan_name(legacy) == name


@pytest.mark.parametrize("code", [None, "", "   ", "not_a_plan"], ids=["none", "empty", "blank", "unknown"])
def test_no_code_or_an_unknown_code_names_no_plan(code):
    # The templates read "EquineSync {plan_name} plan" (or "trial"), so no name leaves "EquineSync plan".
    assert _plan_name(code) == ""
