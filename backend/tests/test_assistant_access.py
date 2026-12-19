"""The in-app AI assistant, step 1b: who may ask (FD-2026-12-18-01; plan section 7, "Adults only at the start").

core/assistant/access is an allow-list: barn owners, managers and facility admins, trainers and service providers,
each on an account that is not a minor's, and horse owners only with a recorded adult date of birth. Every other role
is refused with the one notice the AI Assistant page shows. None of these tests needs a database.
"""
from __future__ import annotations

from datetime import date

import pytest
from fastapi import HTTPException

from core.assistant import access
from core.permissions import PLATFORM_ROLES

STAFF = ["admin", "barn_owner", "barn_manager", "trainer", "service_provider", "veterinarian", "farrier"]
REFUSED = ["rider", "working_student", "groom", "parent", "super_admin", "platform_admin", "support_admin",
           "billing_admin", "read_only_auditor", "owner", "Trainer", "", None, 7]


def _born(years_ago: int) -> str:
    """A birthdate the given number of years before today (computed in the test body, never in a parametrize id)."""
    today = date.today()
    return today.replace(year=today.year - years_ago, day=min(today.day, 28)).isoformat()


def test_the_allow_list_is_exactly_the_plans_roles():
    """A role joins only by an edit here: a provider role added elsewhere fails this test until it is reviewed."""
    assert access.ROLES == frozenset(STAFF) | {"horse_owner"}


@pytest.mark.parametrize("platform", sorted(PLATFORM_ROLES) + ["Super_Admin ", "a_platform_role_added_later"])
def test_platform_staff_are_refused_whatever_role_their_account_carries(platform):
    """A seeded staff account carries role "admin", a barn management role, with its platform_role beside it
    (scripts/seed_initial_admins.py). The platform role refuses it, a known one or not, beside any allowed role."""
    assert access.may_ask({"role": "admin", "minor_status": "adult"})
    assert access.may_ask({"role": "admin", "minor_status": "adult", "platform_role": "  "})   # blank is none
    for role in STAFF:
        assert not access.may_ask({"role": role, "minor_status": "adult", "platform_role": platform})
    with pytest.raises(HTTPException) as refused:
        access.require_may_ask({"role": "admin", "minor_status": "adult", "platform_role": platform})
    assert (refused.value.status_code, refused.value.detail) == (403, access.NOT_AVAILABLE)


@pytest.mark.parametrize("role", STAFF)
def test_staff_and_providers_may_ask_unless_the_account_is_a_minors(role):
    """Staff and providers: allowed with no age fields (is_minor_account's governed legacy access) or an adult
    birthdate; refused on any minor or unknown age evidence."""
    assert access.may_ask({"role": role})
    assert access.may_ask({"role": role, "birthdate": _born(30), "minor_status": "adult"})
    assert not access.may_ask({"role": role, "birthdate": _born(15)})
    assert not access.may_ask({"role": role, "birthdate": _born(10)})
    assert not access.may_ask({"role": role, "birthdate": "not a date"})
    for status in ("minor_13_to_17", "under_13", "unknown"):
        assert not access.may_ask({"role": role, "minor_status": status})


def test_a_horse_owner_needs_a_recorded_adult_birthdate():
    """The owner rule: no birthdate, a young one, a malformed one, or an adult one under a minor status, refuses."""
    assert access.may_ask({"role": "horse_owner", "birthdate": _born(40)})
    assert not access.may_ask({"role": "horse_owner"})
    assert not access.may_ask({"role": "horse_owner", "birthdate": ""})
    assert not access.may_ask({"role": "horse_owner", "minor_status": "adult"})
    assert not access.may_ask({"role": "horse_owner", "birthdate": _born(16)})
    assert not access.may_ask({"role": "horse_owner", "birthdate": "1990-13-40"})
    assert not access.may_ask({"role": "horse_owner", "birthdate": _born(40), "minor_status": "minor_13_to_17"})


@pytest.mark.parametrize("role", REFUSED, ids=[repr(r) for r in REFUSED])
def test_every_other_role_is_refused_even_as_an_adult(role):
    """Riders, working students, grooms, guardians, platform roles and anything unknown: refused, adult or not."""
    assert not access.may_ask({"role": role, "birthdate": _born(40), "minor_status": "adult"})
    with pytest.raises(HTTPException) as refused:
        access.require_may_ask({"role": role, "birthdate": _born(40)})
    assert (refused.value.status_code, refused.value.detail) == (403, access.NOT_AVAILABLE)


def test_no_user_is_refused():
    assert not access.may_ask(None) and not access.may_ask({})
    access.require_may_ask({"role": "trainer"})   # an allowed person passes without an exception
