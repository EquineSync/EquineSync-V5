"""Turning 18 (#1672): before accepting, a rider is told that accepting can end a guardian's access.

The words approved on 27 December 2026 (#2367, 8113098092): the billing-responsibility and trainer-agreement
acceptance screens show "If you accept, you affirm financial independence from your parent/guardian, and you will be
responsible for paying this yourself as of {date}. A parent/guardian who pays nothing for you here will no longer
oversee your account at this barn." Accepting ends a guardian's link only at the barn where the rider accepts
(billing_takeover.after_acceptance), so the line shows while IDENTITY_FEATURES names billing_takeover_ends_link, for an
adult rider's login with an active guardian link at this barn.

The read names the item being accepted (the Care and Safety lead on #2367, 8143254977): a responsibility's id, or an
agreement and version. It answers true only for this login's own pending item whose acceptance counts as the rider's own
takeover, as core/rider_billing.accepted_payers counts it; any other item, or one that doesn't exist, answers false. A
read that names no item answers by login and barn, as before. Real app and MongoDB, synthetic people only."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from core import billing_takeover as bt
from core.auth import create_token

BARN, OTHER_BARN = "barn_gan", "barn_gan_other"
RIDER, MUM = "rider_gan", "mum_gan"
PROFILE = "sp_gan"
URL = "/api/billing/guardian-access-notice"


@pytest.fixture
def world(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_many([{"id": BARN, "name": "North barn"}, {"id": OTHER_BARN, "name": "South barn"}])
    for uid, role, name in ((RIDER, "rider", "Robin Vale"), (MUM, "parent", "Morgan Vale")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})
    db.student_profiles.insert_one({"id": PROFILE, "barn_id": BARN, "minor_status": "adult", "linked_user_id": RIDER,
                                    "display_name": "Robin"})
    db.guardian_links.insert_one({"id": "gl_gan", "barn_id": BARN, "student_profile_id": PROFILE,
                                  "guardian_user_id": MUM, "status": "active", "version": 1})
    return db


def _on(monkeypatch):
    monkeypatch.setenv(bt.ENV_VAR, bt.FEATURE)


def _shown(client, uid=RIDER, role="rider", **item):
    resp = client.get(URL, params=item, headers={"Authorization": f"Bearer {create_token(uid, role, BARN)}"})
    assert resp.status_code == 200, resp.text
    assert resp.headers.get("cache-control") == "no-store"
    return resp.json()


def test_an_adult_rider_with_an_active_guardian_link_is_shown_the_line(client, world, monkeypatch):
    _on(monkeypatch)
    assert _shown(client) == {"show": True}


def test_with_the_switch_off_the_line_is_not_shown(client, world):
    assert _shown(client) == {"show": False}


def test_a_parent_accepting_is_not_shown_the_line(client, world, monkeypatch):
    _on(monkeypatch)
    assert _shown(client, MUM, "parent") == {"show": False}


def test_a_link_at_another_barn_does_not_show_the_line(client, world, monkeypatch):
    """Accepting here ends no link at another barn, so the oversight sentence would not be true."""
    _on(monkeypatch)
    world.guardian_links.update_one({"id": "gl_gan"}, {"$set": {"barn_id": OTHER_BARN}})
    assert _shown(client) == {"show": False}


def test_an_ended_link_does_not_show_the_line(client, world, monkeypatch):
    _on(monkeypatch)
    world.guardian_links.update_one({"id": "gl_gan"}, {"$set": {"status": "revoked"}})
    assert _shown(client) == {"show": False}


@pytest.mark.parametrize("status", ["minor_13_to_17", "unknown"])
def test_only_an_adult_rider_is_shown_the_line(client, world, monkeypatch, status):
    _on(monkeypatch)
    world.student_profiles.update_one({"id": PROFILE}, {"$set": {"minor_status": status}})
    assert _shown(client) == {"show": False}


# The items a read can name: a billing responsibility, or a trainer agreement's version.
OWN_BILL = {"id": "br_gan", "barn_id": BARN, "payer_user_id": RIDER, "status": "pending", "version": 1}
RIDER_ROW = "rr_gan"


def _bill(world, **fields):
    world.billing_responsibilities.insert_one({**OWN_BILL, **fields})


def _agreement(world, *versions):
    world.trainer_billing_agreements.insert_one({"id": "ag_gan", "barn_id": BARN, "status": "active", "versions": [
        {"version": n, "payer_user_id": RIDER, "status": "pending", "beneficiary": {"kind": "student", "id": PROFILE},
         **fields} for n, fields in enumerate(versions, start=1)]})


@pytest.fixture
def rider_row(world):
    world.riders.insert_one({"id": RIDER_ROW, "barn_id": BARN, "student_profile_id": PROFILE, "status": "active"})


@pytest.mark.parametrize("names", [{}, {"student_profile_id": PROFILE}, {"rider_id": RIDER_ROW}],
                         ids=["no_subject", "this_profile", "this_riders_row"])
def test_the_rider_s_own_pending_bill_shows_the_line(client, world, monkeypatch, rider_row, names):
    _on(monkeypatch)
    _bill(world, **names)
    assert _shown(client, responsibility_id="br_gan") == {"show": True}


@pytest.mark.parametrize("names", [{"horse_id": "h_gan"}, {"rider_id": "rr_other"}, {"student_profile_id": "sp_other"}],
                         ids=["a_horse", "another_riders_row", "another_profile"])
def test_a_bill_for_a_horse_or_another_rider_does_not_show_the_line(client, world, monkeypatch, rider_row, names):
    """Accepting it isn't the rider's own takeover, so no guardian link ends and the second sentence wouldn't hold."""
    _on(monkeypatch)
    _bill(world, **names)
    assert _shown(client, responsibility_id="br_gan") == {"show": False}


def test_another_login_s_bill_an_answered_one_and_a_missing_one_answer_alike(client, world, monkeypatch):
    """The parent's own pending bill for the rider is for the rider, but accepting it is the parent's, not the rider's
    takeover: it answers false, as an answered bill and a missing one do."""
    _on(monkeypatch)
    _bill(world, payer_user_id=MUM, student_profile_id=PROFILE)
    _bill(world, id="br_answered", status="active")
    answers = [_shown(client, responsibility_id=rid) for rid in ("br_gan", "br_answered", "br_none")]
    assert answers == [{"show": False}] * 3


@pytest.mark.parametrize("beneficiary", [{"kind": "student", "id": PROFILE}, {"kind": "rider", "id": RIDER_ROW}],
                         ids=["this_profile", "this_riders_row"])
def test_the_rider_s_own_pending_trainer_version_shows_the_line(client, world, monkeypatch, rider_row, beneficiary):
    _on(monkeypatch)
    _agreement(world, {"beneficiary": beneficiary})
    assert _shown(client, agreement_id="ag_gan", version=1) == {"show": True}


@pytest.mark.parametrize("beneficiary", [{"kind": "student", "id": "sp_other"}, {"kind": "rider", "id": "rr_other"}],
                         ids=["another_profile", "another_riders_row"])
def test_a_trainer_version_for_another_rider_does_not_show_the_line(client, world, monkeypatch, rider_row, beneficiary):
    _on(monkeypatch)
    _agreement(world, {"beneficiary": beneficiary})
    assert _shown(client, agreement_id="ag_gan", version=1) == {"show": False}


def test_another_payer_s_an_answered_and_a_missing_version_answer_alike(client, world, monkeypatch):
    """Version 1 is the parent's to answer, for the rider; version 2 is already answered."""
    _on(monkeypatch)
    _agreement(world, {"payer_user_id": MUM}, {"status": "accepted"})
    answers = [_shown(client, agreement_id="ag_gan", version=n) for n in (1, 2, 3)]
    answers.append(_shown(client, agreement_id="ag_none", version=1))
    assert answers == [{"show": False}] * 4


def test_a_read_naming_no_item_answers_by_login_and_barn_as_before(client, world, monkeypatch):
    """An app from before the item was named still shows the line where it did, whatever the rider has pending."""
    _on(monkeypatch)
    _bill(world, horse_id="h_gan")
    assert _shown(client) == {"show": True}


def test_a_named_item_still_needs_the_switch_and_the_link_here(client, world, monkeypatch):
    _bill(world)
    assert _shown(client, responsibility_id="br_gan") == {"show": False}   # the switch is off
    _on(monkeypatch)
    world.guardian_links.update_one({"id": "gl_gan"}, {"$set": {"barn_id": OTHER_BARN}})
    assert _shown(client, responsibility_id="br_gan") == {"show": False}


def test_the_barn_is_the_one_accepted_at_not_the_profile_s_own(client, world, monkeypatch):
    """The profile's own barn_id names another barn; the link and the bill are at the barn the rider accepts at."""
    _on(monkeypatch)
    world.student_profiles.update_one({"id": PROFILE}, {"$set": {"barn_id": OTHER_BARN}})
    _bill(world)
    assert _shown(client) == {"show": True}
    assert _shown(client, responsibility_id="br_gan") == {"show": True}


def _day(offset):
    return (date.today() + timedelta(days=offset)).isoformat()


ITEMS = {"bill": ({"responsibility_id": "br_gan"}, lambda world, **dates: _bill(world, **dates)),
         "version": ({"agreement_id": "ag_gan", "version": 1}, lambda world, **dates: _agreement(world, dates))}


@pytest.mark.parametrize("kind", ["bill", "version"])
def test_an_item_whose_end_date_has_passed_does_not_show_the_line(client, world, monkeypatch, kind):
    """Accepted, it would never be current (br._active, tba.version_at), so it would end no guardian link."""
    _on(monkeypatch)
    names, make = ITEMS[kind]
    make(world, effective_from=_day(-60), effective_through=_day(-1))
    assert _shown(client, **names) == {"show": False}


@pytest.mark.parametrize("offsets", [{"effective_from": -1, "effective_through": 0}, {"effective_from": 30},
                                     {"effective_from": -1}], ids=["ends_today", "starts_later", "open_ended"])
@pytest.mark.parametrize("kind", ["bill", "version"])
def test_an_item_current_now_or_from_its_start_shows_the_line(client, world, monkeypatch, kind, offsets):
    """Accepted, it is counted today, or from its start date, when the sweep ends the link (#2367). The dates are
    worked out here, not at collection, so a run that crosses midnight still asks about today."""
    _on(monkeypatch)
    names, make = ITEMS[kind]
    make(world, **{field: _day(offset) for field, offset in offsets.items()})
    assert _shown(client, **names) == {"show": True}


@pytest.mark.parametrize("kind", ["bill", "version"])
def test_an_item_at_another_barn_does_not_show_the_line(client, world, monkeypatch, kind):
    _on(monkeypatch)
    names, make = ITEMS[kind]
    make(world)
    collection = world.billing_responsibilities if kind == "bill" else world.trainer_billing_agreements
    collection.update_one({}, {"$set": {"barn_id": OTHER_BARN}})
    assert _shown(client, **names) == {"show": False}


def test_a_version_of_an_agreement_no_longer_active_does_not_show_the_line(client, world, monkeypatch):
    _on(monkeypatch)
    _agreement(world, {})
    world.trainer_billing_agreements.update_one({"id": "ag_gan"}, {"$set": {"status": "ended"}})
    assert _shown(client, agreement_id="ag_gan", version=1) == {"show": False}


@pytest.mark.parametrize("names", [{"version": 1}, {"responsibility_id": ""}, {"agreement_id": "ag_gan"},
                                   {"responsibility_id": "br_gan", "agreement_id": "ag_gan", "version": 1},
                                   {"responsibility_id": "br_gan", "version": 1}],
                         ids=["version_alone", "empty_id", "agreement_without_version", "both_items",
                              "bill_with_version"])
def test_a_read_naming_part_of_an_item_answers_false(client, world, monkeypatch, names):
    """Only a read naming no item at all answers by login and barn; a partial or mixed one names no item of the
    rider's, so it answers as a missing one does."""
    _on(monkeypatch)
    _bill(world)
    _agreement(world, {})
    assert _shown(client, **names) == {"show": False}


def test_a_bill_for_a_rider_row_no_longer_live_does_not_show_the_line(client, world, monkeypatch, rider_row):
    _on(monkeypatch)
    world.riders.update_one({"id": RIDER_ROW}, {"$set": {"archived_at": _day(-1)}})
    _bill(world, rider_id=RIDER_ROW)
    assert _shown(client, responsibility_id="br_gan") == {"show": False}


@pytest.mark.parametrize("kind", ["bill", "version"])
def test_the_rider_s_row_is_read_at_the_barn_accepted_at(client, world, monkeypatch, rider_row, kind):
    """The profile's own barn_id names another barn; the rider row, the item and the link are at this one."""
    _on(monkeypatch)
    world.student_profiles.update_one({"id": PROFILE}, {"$set": {"barn_id": OTHER_BARN}})
    if kind == "bill":
        _bill(world, rider_id=RIDER_ROW)
    else:
        _agreement(world, {"beneficiary": {"kind": "rider", "id": RIDER_ROW}})
    assert _shown(client, **ITEMS[kind][0]) == {"show": True}


@pytest.mark.parametrize("version", ["0", "abc"])
def test_a_version_that_is_no_version_number_is_refused(client, world, monkeypatch, version):
    """Refused before anything is read; the screens take a refused read as a failed one, so no line."""
    _on(monkeypatch)
    resp = client.get(URL, params={"agreement_id": "ag_gan", "version": version},
                      headers={"Authorization": f"Bearer {create_token(RIDER, 'rider', BARN)}"})
    assert resp.status_code == 422, resp.text
