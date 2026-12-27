"""Positive commit-order checks for an assessment wait and official guardian reinstatement."""
import asyncio

import httpx
import pytest
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import PyMongoError

from core import rider_assessments as ra
from core.db import db as app_store
from core.student_contact_authority import SERIAL
from test_assessment_correction_completion import GUARDIAN, MANAGER, held, original, releases
from test_assessment_lapsed_delivery_recovery import signing_recipients, staff_read
from test_assessment_legacy_notice_bookkeeping import sign_version
from test_assessment_saved_receipt_bookkeeping import inbox
from test_reactivate_releases_held_notices import _operator, _reactivate
import test_rider_assessment_family as fixtures
from test_rider_assessments import BARN, ok
from test_safeguarding_decision_recovery import lift_link, restrict_link

db = fixtures.db
family = fixtures.family
_dates_now = fixtures._dates_now


@pytest.mark.parametrize("wait_first", [True, False], ids=["booked-wait-first", "reactivation-before-first-claim"])
def test_official_reinstatement_orders_with_assessment(client, family, monkeypatch, wait_first):
    row = original(client)
    restrict_link(client)
    signed, _ = sign_version(client, family, row)
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "suspended"}})
    user_key = family.users.find_one({"id": GUARDIAN}, {"_id": 1})["_id"]
    if wait_first:
        lift_link(client)
        waiting = held(family, signed)
        assert waiting["state"] == ra.WAITING_NO_GUARDIAN
    else:
        assert held(family, signed) is None
    operator = _operator(family)
    skip_action = "rider_assessment.guardian_notice_skipped"
    prior_skips = releases(family, signed["id"], skip_action)
    assert len(prior_skips) == int(wait_first)

    async def exercise_order():
        at_fence, resume_assessment = asyncio.Event(), asyncio.Event()
        dispatched, activated, resume_admin = asyncio.Event(), asyncio.Event(), asyncio.Event()
        conflicts = []
        update = AsyncIOMotorCollection.update_one

        async def ordered_update(collection, query, change, *args, **options):
            if collection.name == "users" and query.get("_id") == user_key and change.get("$inc", {}).get(SERIAL):
                if not at_fence.is_set():
                    assert options["session"].in_transaction
                    if wait_first:
                        result = await update(collection, query, change, *args, **options)
                        assert result.matched_count == 1
                        at_fence.set()  # The assessment already owns the actual user-row write lock.
                        await resume_assessment.wait()
                        return result
                    at_fence.set()  # The first claim has a snapshot; its user-row fence is next.
                    await resume_assessment.wait()
                    try:
                        return await update(collection, query, change, *args, **options)
                    except PyMongoError as error:
                        conflicts.append(error.has_error_label("TransientTransactionError"))
                        raise  # Motor's production transaction callback performs any retry.
            write = update(collection, query, change, *args, **options)
            if (collection.name == "users" and query.get("id") == GUARDIAN
                    and change.get("$set", {}).get("account_status") == "active"):
                assert options.get("session") is None
                dispatched.set()  # Motor has submitted the real standalone account update.
                result = await write
                assert result.matched_count == 1 and result.acknowledged
                activated.set()
                await resume_admin.wait()  # Observe the assessment commit before the normal postcommit hook.
                return result
            return await write

        transport = httpx.ASGITransport(app=client.app)
        # str(): starlette's TestClient builds on httpx2 when it is installed, and httpx takes only its own URL type.
        async with httpx.AsyncClient(transport=transport, base_url=str(client.base_url)) as api:
            with monkeypatch.context() as patch:
                patch.setattr(AsyncIOMotorCollection, "update_one", ordered_update)
                async with asyncio.timeout(30), asyncio.TaskGroup() as group:
                    if wait_first:
                        operation = api.patch("/api/student-profiles/s_minor/status", headers=fixtures.fh(MANAGER),
                                              json={"status": "guardian_pending"})
                    else:
                        operation = api.post("/api/student-profiles/s_minor/guardian-links/gl/restrict/lift",
                                             headers=fixtures.fh(MANAGER), json={"reason": "Synthetic review complete"})
                    assessment = group.create_task(operation)
                    try:
                        await at_fence.wait()
                        key = {"_id": signed["lineage_id"]}
                        booked = await app_store[ra.HELD_NOTICES].find_one(key)
                        if wait_first:
                            assert booked["state"] == ra.RECHECK_WAITING
                        else:
                            assert booked is None
                        admin = group.create_task(api.post(
                            f"/api/admin/portal/users/{GUARDIAN}/reactivate",
                            headers={**operator, "Idempotency-Key": "synthetic-order"}))
                        await dispatched.wait()
                        assert not assessment.done() and not admin.done()
                        if wait_first:
                            assert not activated.is_set()
                        else:
                            await activated.wait()
                            source = await app_store[ra.ASSESSMENTS].find_one({"id": signed["id"]}, {"notice_work": 1})
                            assert source["notice_work"] == "first_callback"
                        resume_assessment.set()
                        ok(await assessment)
                        await activated.wait()
                        active = await app_store.users.find_one({"_id": user_key}, {"account_status": 1})
                        assert active["account_status"] == "active" and not admin.done()
                        current = await app_store[ra.HELD_NOTICES].find_one(key)
                        notice_key = {"barn_id": BARN, "event_type": "rider_assessment.corrected", "event_id": signed["id"]}
                        recipients = await app_store.notifications.distinct("user_id", notice_key)
                        if wait_first:
                            assert current == waiting and recipients == [] and not conflicts
                        else:
                            assert conflicts == [True] and current is None and recipients == [GUARDIAN]
                    finally:
                        resume_assessment.set()
                        resume_admin.set()
                    reactivated = ok(await admin)
                    assert reactivated["account_status"] == "active" and not reactivated.get("_noop")

    client.portal.call(exercise_order)
    receipt, = inbox(family, signed)
    assert receipt["user_id"] == GUARDIAN and receipt["occurred_at"] == signed["signed_at"]
    source = family.rider_assessments.find_one({"id": signed["id"]})
    assert source["notice_callback_claimed"] and "notice_work" not in source
    assert signing_recipients(family, signed) == (set() if wait_first else {GUARDIAN})
    final = held(family, signed)
    release_rows = releases(family, signed["id"])
    if wait_first:
        assert prior_skips[0]["metadata"] == {"guardian_user_id": GUARDIAN, "reason": "account_unavailable"}
        assert prior_skips[0]["actor_user_id"] == MANAGER
        completed = {"assessment_id": signed["id"], "version": signed["version"]}
        assert final["released_at"] and final["completed_notice"] == completed
        release, = release_rows
        assert release["actor_user_id"] == family.users.find_one({"_id": user_key})["reactivated_by"]
        assert release["metadata"] == {"outcome": "sent", "guardians": [GUARDIAN], "rider_id": signed["rider_id"]}
    else:
        assert final is None and release_rows == []
    assert _reactivate(client, operator, GUARDIAN)["_noop"]
    for _ in range(2):
        staff_read(client)
        assert inbox(family, signed) == [receipt] and held(family, signed) == final
        assert releases(family, signed["id"]) == release_rows
        assert releases(family, signed["id"], skip_action) == prior_skips
        assert releases(family, signed["id"], "rider_assessment.guardian_notice_failed") == []
