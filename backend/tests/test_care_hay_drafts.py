"""The private draft of a new hay instruction (FF-08-R010): what it may hold, and who may keep one."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import care_w1_activation as activation  # noqa: E402
from core import input_recovery, recovery_care_hay  # noqa: E402
from core.horse_ledger_grants import REMOVED_FIELD  # noqa: E402
from tests.test_care_hay_view import BARN, GROOM, LEAD, OWNER, TRAINER, _fake, _user  # noqa: E402

FORM = {"start": "2026-12-22", "end": "2026-12-24", "time": "07:00", "before": "30", "after": "120"}
HELD = {"request_id": "assign-001", "action": "assign", "state": "unknown",
        "original_scope": {"actor_id": LEAD["id"], "barn_id": BARN}}
CONTEXT = {"adapter": recovery_care_hay.ADAPTER, "subject_id": "horse-1", "record_id": "meal-am",
           "source_version": activation.SOURCE_VERSION}


def _payload(**changes):
    return {"form": dict(FORM), "baseVersion": "new", "pendingCreate": None, **changes}


@pytest.mark.parametrize("payload", [
    _payload(), _payload(form={}), _payload(form={**FORM, "time": "half typed"}), _payload(pendingCreate=HELD),
])
def test_what_was_typed_and_the_save_it_waits_on_are_kept(payload):
    input_recovery.validate_payload(recovery_care_hay.ADAPTER, payload, CONTEXT)


@pytest.mark.parametrize("payload", [
    _payload(form={**FORM, "note": "x"}), _payload(form={**FORM, "start": 5}), _payload(form={**FORM, "start": "x" * 33}),
    _payload(baseVersion="v2"), _payload(extra=1),
    _payload(pendingCreate={**HELD, "action": "end"}), _payload(pendingCreate={**HELD, "state": "completed"}),
    _payload(pendingCreate={**HELD, "request_id": "no"}),
    _payload(pendingCreate={k: v for k, v in HELD.items() if k != "original_scope"}),
])
def test_anything_else_is_refused(payload):
    with pytest.raises(HTTPException) as refused:
        input_recovery.validate_payload(recovery_care_hay.ADAPTER, payload, CONTEXT)
    assert refused.value.status_code == 422


def _authorize(monkeypatch, user, db=None, switch="1", **changes):
    monkeypatch.setenv(activation.ENV, switch)
    db = db or _fake()
    asyncio.run(input_recovery.authorize(db, user, {**CONTEXT, **changes}))


@pytest.mark.parametrize("user", [LEAD, TRAINER, _user("owner-9", "barn_owner")])
def test_the_people_who_set_instructions_keep_a_draft(monkeypatch, user):
    _authorize(monkeypatch, user)


@pytest.mark.parametrize("user,changes,status", [
    (GROOM, {}, 403), (OWNER, {}, 403), (_user("rider-9", "rider"), {}, 403),
    (LEAD, {"subject_id": "horse-x"}, 404), (LEAD, {"record_id": "meal-none"}, 404), (LEAD, {"record_id": None}, 422),
    (LEAD, {"source_version": "everyday-editor:v1"}, 422), (LEAD, {"switch": ""}, 404),
])
def test_nobody_else_and_no_other_horse_or_meal(monkeypatch, user, changes, status):
    with pytest.raises(HTTPException) as refused:
        _authorize(monkeypatch, user, **changes)
    assert refused.value.status_code == status


def test_a_lead_removed_from_the_horse_keeps_no_draft_of_it(monkeypatch):
    db = _fake()
    db.horses.rows[0][REMOVED_FIELD] = [LEAD["id"]]
    with pytest.raises(HTTPException) as refused:
        _authorize(monkeypatch, LEAD, db)
    assert refused.value.status_code == 404
