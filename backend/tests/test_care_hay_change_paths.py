"""Who may change a horse's hay instruction, and how (FF-08-R003): decided in one place.

A trainer's feed change saves, and the owner side is told. Barn management with the owner's standing care authority
changes care directly with a notice; without it the change is the owner side's to approve. The authority is read from
core/turnout_approvals, never copied.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import care_hay_change_paths as paths  # noqa: E402
from core import turnout_approvals  # noqa: E402
from tests.test_care_hay_view import BARN, _fake, _user  # noqa: E402

HORSE = {"id": "horse-1", "barn_id": BARN}


def _path(user, granted=None):
    db = _fake()
    if granted is not None:
        db.seed(turnout_approvals.AUTHORITY, [{"barn_id": BARN, "horse_id": "horse-1", "granted": granted}])
    return asyncio.run(paths.path_for(db, user, BARN, HORSE))


@pytest.mark.parametrize("granted", [None, True, False])
def test_a_trainer_saves_directly_whatever_the_standing_authority(granted):
    assert _path(_user("t1", "trainer"), granted) == paths.DIRECT


@pytest.mark.parametrize("role", ["admin", "barn_owner", "barn_manager"])
@pytest.mark.parametrize("granted,expected", [(True, "direct"), (None, "direct"), (False, "request")])
def test_barn_management_saves_directly_only_with_the_owners_standing_authority(role, granted, expected):
    # No authority row at all is the turnout rule's default (EXISTING_HORSES_START_GRANTED): granted.
    assert _path(_user("m1", role), granted) == expected


def test_a_trainer_saves_where_a_manager_without_standing_authority_cannot():
    """Intended, not a mistake: the two rules are about different people."""
    assert (_path(_user("t1", "trainer"), False), _path(_user("m1", "barn_manager"), False)) == (
        paths.DIRECT, paths.REQUEST)


@pytest.mark.parametrize("role", ["groom", "working_student", "horse_owner", "rider", "service_provider"])
def test_nobody_else_changes_a_hay_instruction(role):
    with pytest.raises(HTTPException) as refused:
        _path(_user("x1", role))
    assert refused.value.status_code == 403


def test_the_request_path_says_why_until_requests_exist():
    assert paths.REQUEST_REFUSAL == ("This horse's owners haven't given the barn standing permission to change its "
                                     "care, so this change needs their approval first.")
