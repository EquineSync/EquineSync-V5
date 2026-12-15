"""Private, database-only work recorded in the same transaction as a lead's decision."""
import logging
from datetime import datetime, timezone

from pymongo import ReturnDocument
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import audit
from core.student_contact_authority import Store

QUEUE = "safeguarding_decision_effects"
PAGE = 20
log = logging.getLogger(__name__)


async def record(store, decision_id, audit_id, action, report, fields, user):
    from core.safeguarding import WITHHOLDING_CLOSE_OUTCOMES

    closing = action == "close"
    stamp = fields["closed_at" if closing else "guardian_restored_at"]
    common = {"barn_id": report["barn_id"], "actor_id": user["id"], "actor_role": user["role"], "attempt_at": stamp}
    rows = [{
        **common, "_id": decision_id, "audit_id": audit_id, "kind": "audit", "at": stamp, "report_id": report["id"],
        "action": "safeguarding.report_closed" if closing else "safeguarding.guardian_restored",
    }]
    if closing:
        recheck = fields["outcome"] not in WITHHOLDING_CLOSE_OUTCOMES
    else:
        recheck = report.get("guardian_notice_exception") is True
    if recheck and report.get("student_profile_id"):
        rows.append({**common, "_id": decision_id + ":assessments", "kind": "assessments",
                     "student_id": report["student_profile_id"]})
    await store[QUEUE].insert_many(rows)


async def _audit(db, work):
    actor = {"id": work["actor_id"], "role": work["actor_role"]}
    entry = audit.build_entry(action=work["action"], user=actor, barn_id=work["barn_id"],
                              resource_type="safeguarding_report", resource_id=work["report_id"], status_code=200)
    entry.update(id=work["_id"], ts=work["at"])
    # A failed acknowledgement may follow a real insert. A replay can only acknowledge this same immutable row.
    collection = db.audit_log.with_options(write_concern=WriteConcern("majority"))
    result = await collection.update_one({"_id": work["audit_id"], **entry}, {"$setOnInsert": entry}, upsert=True)
    if not result.acknowledged or not (result.matched_count == 1 or result.upserted_id == work["audit_id"]):
        raise RuntimeError("Decision audit write unconfirmed")
    await db[QUEUE].delete_one({"_id": work["_id"]})


async def _assessments(store, work):
    """Atomically advance the scan and hand off each lineage. A single failed delivery cannot block later pages."""
    from core import rider_assessments

    held = await rider_assessments.decision_recheck_page(store, work["barn_id"], work["student_id"], work.get("after"), PAGE)
    scope = {field: work[field] for field in ("barn_id", "actor_id", "actor_role", "student_id", "attempt_at")}
    children = [{**scope, "_id": work["_id"] + ":" + str(row["_id"]), "kind": "lineage", "held_id": row["_id"]}
                for row in held[:PAGE]]
    if children:
        await store[QUEUE].insert_many(children)
    if len(held) > PAGE:
        await store[QUEUE].update_one({"_id": work["_id"]}, {"$set": {"after": children[-1]["held_id"]}})
    else:
        await store[QUEUE].delete_one({"_id": work["_id"]})
    return [child["_id"] for child in children]


async def _training(db, key):
    from core import rider_assessments

    async def apply(session):
        store = Store(db, session)
        work = await store[QUEUE].find_one({"_id": key})
        if not work:
            return True, []
        if work["kind"] == "assessments":
            return True, await _assessments(store, work)
        if work["kind"] != "lineage":
            raise ValueError("Unknown safeguarding effect")
        complete = await rider_assessments.recheck_decision_lineage(store, work)
        if complete:
            await store[QUEUE].delete_one({"_id": key})
        return complete, []

    async with await db.client.start_session() as session:
        return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                              write_concern=WriteConcern("majority"), max_commit_time_ms=10000)


async def _deliver(db, key, *, immediate=False, last_attempt=None):
    try:
        query = {"_id": key}
        if last_attempt is not None:
            query["attempt_at"] = last_attempt
        work = await db[QUEUE].find_one_and_update(
            query, {"$set": {"attempt_at": datetime.now(timezone.utc).isoformat()}},
            return_document=ReturnDocument.AFTER)
        if not work:
            return True
        if work["kind"] == "audit":
            await _audit(db, work)
            return True
        complete, children = await _training(db, key)
        if immediate:
            for child in children:
                if not await _deliver(db, child):
                    complete = False
        return complete
    except Exception:
        # Database exception details may include report content. The durable row survives even process termination.
        log.warning("A safeguarding decision effect remains unconfirmed")
        return False


async def deliver_decision(db, decision_id):
    await _deliver(db, decision_id)
    await _deliver(db, decision_id + ":assessments", immediate=True)


async def sweep(db, limit):
    limit = max(1, min(limit, 100))
    try:
        rows = await db[QUEUE].find({}, {"attempt_at": 1}).sort([("attempt_at", 1), ("_id", 1)]).limit(limit).to_list(limit)
    except Exception:
        log.warning("Safeguarding decision recovery could not read pending work")
        return {"checked": 0, "failed": 1}
    failed = 0
    for row in rows:
        # Process the first bounded page now as on the direct route. Interrupted children remain independently owed.
        if not await _deliver(db, row["_id"], immediate=True, last_attempt=row["attempt_at"]):
            failed += 1
    return {"checked": len(rows), "failed": failed}
