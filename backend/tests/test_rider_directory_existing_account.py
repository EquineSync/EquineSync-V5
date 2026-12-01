"""An adult payer's existing rider link survives a change to a barn work role."""

import pytest

from test_rider_directory_authority import directory, rows
from test_rider_profile import BARN, ROLES, db  # db supplies the directory fixture


@pytest.mark.parametrize("work_role", ["groom", "working_student"])
def test_existing_adult_account_link_survives_a_work_role_change(client, directory, monkeypatch, work_role):
    payer = "payer_rp"
    before = rows(client, payer)
    assert [row["id"] for row in before] == ["r_paid"]
    assert before[0]["account_user_id"] == payer

    # The request stays in the home barn. Change the stored user and the role
    # in their next token while leaving the original rider association in place.
    change = directory.users.update_one(
        {"id": payer, "barn_id": BARN, "role": "horse_owner"},
        {"$set": {"role": work_role}},
    )
    assert change.modified_count == 1
    monkeypatch.setitem(ROLES, payer, work_role)

    after = rows(client, payer)
    assert [row["id"] for row in after] == ["r_paid"]
    assert "created_by" not in after[0]
