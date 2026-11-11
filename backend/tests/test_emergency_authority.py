"""FF-10-R008, slice 1: the owner's emergency veterinary authorization says who set it and in what capacity (the owner, or
a minor owner's verified guardian), and that it was set before the horse's latest change of owner, when it was. Behind
CARE_EMERGENCY_AUTHORITY_ENABLED; off, the read is shaped as before. The real app over a real MongoDB."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import world  # noqa: E402,F401
from test_horse_documents_minor_owner import guardian, minor  # noqa: E402

from core import safeguarding as sg  # noqa: E402

BODY = {"authorized": True, "max_amount": 500, "call_owner_first": True}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(sg.EMERGENCY_AUTHORITY_ENV, "1")


def _url(world):
    return f"/api/horses/{world['hid']}/emergency-authorization"


def _read(client, world, headers=None):
    got = client.get(_url(world), headers=headers or world["owner"])
    assert got.status_code == 200, got.text
    return got.json()


def _set(client, world, headers=None):
    put = client.put(_url(world), json=BODY, headers=headers or world["owner"])
    assert put.status_code == 200, put.text
    return put.json()


def test_with_the_switch_off_the_read_is_shaped_as_before(client, world):
    _set(client, world)
    assert not {"state", "set_as", "owner_changed_at"} & set(_read(client, world))


def test_nothing_set_says_so(client, world, on):
    read = _read(client, world)
    assert (read["set"], read["state"], read["set_as"]) == (False, "not_set", None)


def test_the_owner_sets_it_as_the_owner(client, world, on):
    assert _set(client, world)["state"] == "set"
    read = _read(client, world)
    assert (read["state"], read["set_as"]) == ("set", "owner")


def test_a_minor_owners_guardian_sets_it_as_the_guardian(client, world, on):
    headers, _ = guardian(client, world)
    _set(client, world, headers)
    assert _read(client, world, headers)["set_as"] == "guardian"
    minor(world)
    assert _read(client, world)["set_as"] == "guardian"   # the minor owner reads who set it for them


def test_one_set_before_slice_1_does_not_claim_a_capacity(client, world, on):
    _set(client, world)
    world["db"].horses.update_one({"id": world["hid"]}, {"$unset": {"emergency_vet_authorization.set_as": ""}})
    read = _read(client, world)
    assert (read["state"], read["set_as"]) == ("set", None)


def _sold(world, at):
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"ownership_transfer_last_at": at}})


def test_one_set_before_the_latest_change_of_owner_says_so(client, world, on):
    _set(client, world)
    _sold(world, "2999-01-01T00:00:00+00:00")
    read = _read(client, world)
    assert (read["state"], read["owner_changed_at"]) == ("set_before_owner_change", "2999-01-01T00:00:00+00:00")
    assert read["authorized"] is True and read["max_amount"] == 500   # shown as it stands: whether it holds is C5


def test_setting_it_again_after_the_change_of_owner_is_current(client, world, on):
    _set(client, world)
    _sold(world, "2000-01-01T00:00:00Z")   # a change of owner before it was set
    assert _read(client, world)["state"] == "set"
    _sold(world, "2999-01-01T00:00:00Z")
    assert _set(client, world)["state"] == "set"   # the write's own answer reads the row it just wrote


def test_an_unreadable_time_counts_as_set_before_the_change(client, world, on):
    """A row whose time can't be read is never presented as current after a change of owner."""
    _set(client, world)
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"emergency_vet_authorization.updated_at": "not a time",
                                                                 "ownership_transfer_last_at": "2000-01-01T00:00:00Z"}})
    assert _read(client, world)["state"] == "set_before_owner_change"


def test_no_change_of_owner_on_record_is_current(client, world, on):
    _set(client, world)
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"emergency_vet_authorization.updated_at": "not a time"}})
    assert _read(client, world)["state"] == "set"


def test_withholding_who_owns_the_horse_also_withholds_in_what_capacity_it_was_set():
    """A guardian's capacity says the owner is a minor: the owner_identity redaction drops it with the name."""
    from core import horse_ledger_grants as hlg
    row = {"authorized": True, "max_amount": 500, "updated_by_name": "Gail", "updated_by_user_id": "u-g", "set_as": "guardian"}
    assert hlg.redact_horse({"emergency_vet_authorization": row}, ["owner_identity"]) == \
        {"emergency_vet_authorization": {"authorized": True, "max_amount": 500}}
    assert sg.authorization_view(hlg.redact_horse({"emergency_vet_authorization": row}, ["owner_identity"]))["set"] is True
