"""Founder C54 (3 Nov 2026): orders are quick to enter, nothing filled in for the person. The horse profile asks
GET /api/care/order-entry whether to offer the form; the answer is the write's own decision (C55 where its switch is on)
and never says whether a horse it can't show exists. Behind CARE_ORDER_QUICK_ENTRY_ENABLED (404 off). Real app and
MongoDB."""
from __future__ import annotations

import re

import pytest

from core import medication_orders as orders
from test_c103_minor_owner_writes import BARN, _headers
from test_medication_order_authors import ORDER, _order, barn  # noqa: F401  (barn is a fixture)


@pytest.fixture
def entry(barn, monkeypatch):
    monkeypatch.setenv(orders.QUICK_ENTRY_ENV, "1")
    return barn


def _ask(client, uid, role, horse="h_adult"):
    return client.get("/api/care/order-entry", params={"horse_id": horse}, headers=_headers(uid, role))


def test_with_the_switch_off_the_probe_is_not_there(client, barn):
    assert _ask(client, "manager", "barn_manager").status_code == 404


@pytest.mark.parametrize("uid,role,horse,can", [
    ("manager", "barn_manager", "h_adult", True),
    ("coach", "trainer", "h_adult", True),
    ("vet", "veterinarian", "h_adult", True),
    ("adult", "horse_owner", "h_adult", True),
    ("guardian", "parent", "h_minor", True),
    ("groom", "groom", "h_adult", False),          # barn staff C55 doesn't name
    ("other_coach", "trainer", "h_adult", False),  # not this horse's trainer
    ("old_vet", "veterinarian", "h_adult", False),  # a revoked grant
    ("minor", "horse_owner", "h_minor", False),     # their guardian orders (C103)
    ("stranger", "parent", "h_adult", False),
    ("elsewhere_manager", "barn_manager", "h_adult", False),
])
def test_the_form_is_offered_exactly_where_the_write_succeeds(client, entry, uid, role, horse, can):
    asked = _ask(client, uid, role, horse)
    assert asked.status_code == 200, asked.text
    assert asked.json()["can_order"] is can
    written = _order(client, uid, role, horse)
    assert (written.status_code == 200) is can, written.text


def test_a_refusal_says_nothing_more(client, entry):
    """403 (staff who see the horse) and 404 (anyone else, or no such horse) read the same: can_order false, no detail."""
    answers = [_ask(client, "groom", "groom").json(), _ask(client, "stranger", "parent").json(),
               _ask(client, "manager", "barn_manager", horse="no-such-horse").json()]
    assert answers == [{"can_order": False}] * 3


def test_the_form_reads_the_servers_own_dose_rule(client, entry):
    answer = _ask(client, "manager", "barn_manager").json()
    assert answer["required"] == ["name", "dosage", "frequency"]
    rule = re.compile(answer["dosage_pattern"], re.IGNORECASE)
    assert rule.match("1 g") and rule.match("2.5 ML") and not rule.match("a scoop")


def test_with_c55_off_barn_staff_are_offered_the_form_as_they_order_today(client, entry, monkeypatch):
    monkeypatch.delenv(orders.AUTHORS_ENV)
    assert _ask(client, "groom", "groom").json()["can_order"] is True
    assert _ask(client, "adult", "horse_owner").json() == {"can_order": False}


def test_a_closed_barn_is_not_offered_the_form(client, entry):
    entry.barns.update_one({"id": BARN}, {"$set": {"status": "disabled"}})
    assert _ask(client, "vet", "veterinarian").json() == {"can_order": False}


def test_an_order_entered_with_only_what_is_required_stores_nothing_else(client, entry):
    """C54: no silent values. Route and times left empty stay empty."""
    made = _order(client, "manager", "barn_manager")
    assert made.status_code == 200, made.text
    stored = entry.medications.find_one({"id": made.json()["id"]}, {"_id": 0})
    assert (stored["name"], stored["dosage"], stored["frequency"]) == (ORDER["name"], ORDER["dosage"], ORDER["frequency"])
    assert stored["route"] is None and stored["times"] == []
