"""Synthetic bookkeeping for a parked version being replaced after a profile change."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from core import rider_assessments as assessments, safeguarding


@pytest.mark.parametrize("bound", [True, False], ids=["signed-student", "unattributed-legacy"])
def test_parked_receipt_uses_only_its_original_household(monkeypatch, bound):
    store = MagicMock()
    store.audit_log.insert_one = AsyncMock()
    store[assessments.HELD_NOTICES].update_one = AsyncMock()
    private_count = store.rider_assessment_unattributed_receipt_counts.update_one = AsyncMock()
    current = {"id": "synthetic-rider", "barn_id": "synthetic-barn", "student_profile_id": "new-student"}
    held = {"_id": "synthetic-lineage", "assessment_id": "correction", "version": 2, "student_profile_id": "old-student"}
    signed = {"id": "correction", **({"notice_student_profile_id": "old-student"} if bound else {})}
    monkeypatch.setattr(assessments, "_notice_version", AsyncMock(return_value=signed))
    monkeypatch.setattr(assessments, "_confirmed_recipients", AsyncMock(return_value=["synthetic-parent"]))
    cases = AsyncMock(return_value=(set(), {"synthetic-parent": "original-case"}))
    monkeypatch.setattr(safeguarding, "notice_cases", cases)
    monkeypatch.setattr(safeguarding, "advance_admission_fence", AsyncMock())

    async def reconcile():
        for _ in range(2):
            await assessments._account_parked_sources(store, held, current, cases={"other-parent": "other-case"})

    asyncio.run(reconcile())
    if bound:
        cases.assert_awaited_once_with(store, "old-student")
        store.audit_log.insert_one.assert_awaited_once()
        entry, = store.audit_log.insert_one.await_args.args
        assert (entry["action"], entry["resource_id"]) == ("safeguarding.guardian_notice_released", "original-case")
        assert entry["metadata"] == {"outcome": "sent", "guardians": 1}
        private_count.assert_not_awaited()
    else:
        cases.assert_not_awaited()
        store.audit_log.insert_one.assert_not_awaited()
        private_count.assert_awaited_once_with({"_id": {
            "barn_id": "synthetic-barn", "rider_id": "synthetic-rider", "lineage_id": "synthetic-lineage",
            "assessment_id": "correction", "version": 2}}, {"$inc": {"guardians": 1}}, upsert=True)
