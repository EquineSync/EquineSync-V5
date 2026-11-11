"""Immutable per-row import outcomes with exact-effect reconciliation.

Only a fresh, reviewed command may reserve an untouched or proven invalid row.
A read may confirm an existing domain record; it never inserts an import row.
No CSV text, contact fields or invitation token enters these receipts.

FF-05-R012: an author may cancel the rest of a finished batch. Its untouched rows become ``cancelled`` (never
started, never retried) and the batch takes no further retries; rows already decided keep their receipts, and an
uncertain row keeps being reconciled against the record it may have made.
"""
from datetime import datetime, timezone
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from core.onboarding_commands import version
from core.tenancy import resolve_barn_id
from core.onboarding_import_kinds import normalize_row, review_rows, STATUS_READY, STATUS_ERROR, STATUS_HOLD

BATCHES = "csv_import_batches"
ROWS = "csv_import_row_receipts"
TERMINAL = {"created", "skipped", "held", "error", "cancelled"}

def scope(user, kind):
    return {"actor_id": user["id"], "barn_id": resolve_barn_id(user), "kind": kind}

def selected_rows(rows, selected_indexes):
    """None preserves historical all-row requests; explicit selections are strict."""
    if selected_indexes is None:
        return None
    if (not selected_indexes or any(type(i) is not int or i < 0 or i >= len(rows) for i in selected_indexes)
            or len(set(selected_indexes)) != len(selected_indexes)):
        raise HTTPException(422, "Select each ready row once from the current preview.")
    return sorted(selected_indexes)


def require_ready_selection(spec, rows, context, selected_indexes):
    indexes = selected_rows(rows, selected_indexes)
    if indexes is not None:
        reviews = review_rows(spec, rows, context)["row_reviews"]
        if any(reviews[i]["status"] != STATUS_READY for i in indexes):
            raise HTTPException(409, "A selected row is no longer ready. Preview again and review the remaining rows.")


def batch_identity(user, kind, rows, retry_batch_id=None, retry_indexes=None, selected_indexes=None):
    values = {**scope(user, kind), "rows": [normalize_row(row) for row in rows]}
    if retry_batch_id: values.update(retry_batch_id=retry_batch_id, retry_indexes=retry_indexes)
    # A file remains the same effect batch across selection changes. Otherwise
    # a renamed imported horse could be created again under a different subset.
    selected_rows(rows, selected_indexes)
    return version(values)


def require_same_selection(batch, selected_indexes):
    if batch.get("selected_indexes") != selected_indexes:
        raise HTTPException(409, "This file already has different import selections. Check its existing row results and retry only unresolved rows.")


async def acknowledgement_ready(db, user, kind, batch_id):
    batch = await db[BATCHES].find_one({"_id": batch_id, **scope(user, kind)})
    # Legacy batches keep their existing reconciliation contract. New writers
    # explicitly finish before a concurrent reader can freeze a partial result.
    return bool(batch and batch.get("execution_state") in (None, "finished"))


async def completed_view(db, user, kind, batch_id, collection):
    if not await acknowledgement_ready(db, user, kind, batch_id):
        raise HTTPException(409, "The import is still being recorded. Keep this request held and check its receipt.")
    return await view(db, user, kind, batch_id, collection)

async def view(db, user, kind, batch_id, collection):
    batch = await db[BATCHES].find_one({"_id": batch_id, **scope(user, kind)})
    if not batch: raise HTTPException(404, "Import result not found in this author context.")
    for index, row_hash in enumerate(batch.get("row_hashes", [])):
        try:
            await db[ROWS].insert_one({"_id": version([batch_id, index]), "batch_id": batch_id, "index": index, "row_hash": row_hash, "state": "not_started"})
        except DuplicateKeyError:
            pass
    records = await db[ROWS].find({"batch_id": batch_id}).sort("index", 1).to_list(5000)
    for row in records:
        if row["state"] == "pending":
            actual = await db[collection].find_one({"_import_receipt_id": row["_id"], "barn_id": resolve_barn_id(user)}, {"id": 1})
            if actual:
                await db[ROWS].update_one({"_id": row["_id"], "state": "pending"}, {"$set": {"state": "created", "record_id": actual.get("id"), "reconciled": True}})
                row.update(state="created", record_id=actual.get("id"))
    result = {"kind": kind, "batch_id": batch_id, "created": 0, "skipped": 0, "held": 0, "errors": 0, "pending": 0, "not_started": 0, "cancelled": 0, "rows": [], "source_count": batch.get("source_count", batch["count"]), "source_indexes": batch.get("source_indexes", list(range(batch["count"])))}
    if batch.get("cancelled_at"): result["cancelled_at"] = batch["cancelled_at"]
    selection = batch.get("selected_indexes")
    if selection is not None: result["selected_indexes"] = selection
    for row in records:
        key = "errors" if row["state"] == "error" else row["state"]
        if key in result: result[key] += 1
        result["rows"].append({"index": row["index"], "state": row["state"],
                              **({"selected": row["index"] in selection} if selection is not None else {}),
                              **({"record_id": row["record_id"]} if row.get("record_id") else {})})
    result["complete"] = len(records) == batch["count"] and all(row["state"] in TERMINAL for row in records)
    return result

async def cancel(db, user, kind, batch_id, collection):
    """Cancel the rest of this author's finished batch. Safe to repeat; a running batch is still being recorded."""
    batch = await db[BATCHES].find_one({"_id": batch_id, **scope(user, kind)})
    if not batch: raise HTTPException(404, "Import result not found in this author context.")
    if batch.get("execution_state") == "running":
        raise HTTPException(409, "The import is still being recorded. Check its row results, then cancel the rest.")
    if not batch.get("cancelled_at"):
        await db[BATCHES].update_one({"_id": batch_id, "cancelled_at": {"$exists": False}},
                                     {"$set": {"cancelled_at": datetime.now(timezone.utc).isoformat(),
                                               "cancelled_by": user["id"]}})
    result = await view(db, user, kind, batch_id, collection)   # every row has its receipt row from here
    # Untouched rows only, and never one a retry already claimed: decided and uncertain rows are left as they are.
    await db[ROWS].update_many({"batch_id": batch_id, "state": "not_started", "retry_claim": {"$exists": False}},
                               {"$set": {"state": "cancelled", "retry_claim": "batch_cancelled"}})
    # Invalid rows keep their state and receipt, but no retry may claim them from now on (one already past the
    # cancelled check cannot reserve them either).
    await db[ROWS].update_many({"batch_id": batch_id, "state": "error", "retry_claim": {"$exists": False}},
                               {"$set": {"retry_claim": "batch_cancelled"}})
    return await view(db, user, kind, batch_id, collection) if result["not_started"] else result

async def is_cancelled(db, user, kind, batch_id):
    batch = await db[BATCHES].find_one({"_id": batch_id, **scope(user, kind)}, {"cancelled_at": 1})
    return bool(batch and batch.get("cancelled_at"))

async def run(db, user, kind, rows, spec, context, *, retry_batch_id=None, retry_indexes=None, selected_indexes=None):
    rows = [normalize_row(row) for row in rows]
    if not rows or len(rows) > 5000: raise HTTPException(422, "Import between 1 and 5000 rows at a time.")
    selection = selected_rows(rows, selected_indexes)
    parent = None
    if retry_batch_id:
        parent = await completed_view(db, user, kind, retry_batch_id, spec.collection)
        if parent.get("cancelled_at"):
            raise HTTPException(409, "That import was cancelled. Start a new import for the rows you still need.")
        indexes = retry_indexes or []
        if len(indexes) != len(rows) or len(set(indexes)) != len(indexes): raise HTTPException(422, "Retry rows must identify each original row once.")
        eligible = {r["index"] for r in parent["rows"] if r["state"] in {"error", "not_started"}}
        if not set(indexes) <= eligible: raise HTTPException(409, "Only proven invalid or untouched rows can be retried. Uncertain and successful rows stay held.")
    batch_id = batch_identity(user, kind, rows, retry_batch_id, retry_indexes, selection)
    existing = await db[BATCHES].find_one({"_id": batch_id})
    if existing:
        require_same_selection(existing, selection)
        return await completed_view(db, user, kind, batch_id, spec.collection)
    require_ready_selection(spec, rows, context, selection)
    try:
        await db[BATCHES].insert_one({"_id": batch_id, **scope(user, kind), "execution_state": "running", "count": len(rows), "row_hashes": [version(row) for row in rows], "created_at": datetime.now(timezone.utc).isoformat(), "retry_batch_id": retry_batch_id, "source_count": parent["source_count"] if parent else len(rows), "source_indexes": [parent["source_indexes"][index] for index in retry_indexes] if parent else list(range(len(rows))), **({"selected_indexes": selection} if selection is not None else {})})
    except DuplicateKeyError:
        existing = await db[BATCHES].find_one({"_id": batch_id, **scope(user, kind)})
        if not existing: raise HTTPException(409, "The import receipt is not yet confirmed. Keep this request held.")
        require_same_selection(existing, selection)
        return await completed_view(db, user, kind, batch_id, spec.collection)
    for index, raw in enumerate(rows):
        try:
            await db[ROWS].insert_one({"_id": version([batch_id, index]), "batch_id": batch_id, "index": index, "row_hash": version(raw), "state": "not_started"})
        except DuplicateKeyError:
            pass
    try:
        for index, raw in enumerate(rows):
            row_id = version([batch_id, index])
            if parent:
                original_id = version([retry_batch_id, retry_indexes[index]])
                # Atomic ownership of the retry prevents two corrected copies from
                # consuming the same original failed/untouched row.
                reserved = await db[ROWS].update_one({"_id": original_id, "state": {"$in": ["error", "not_started"]}, "retry_claim": {"$exists": False}}, {"$set": {"retry_claim": row_id}})
                if reserved.matched_count != 1:
                    await db[ROWS].update_one({"_id": row_id}, {"$set": {"state": "held", "reason": "retry_already_claimed"}})
                    continue
            result = spec.build_row(raw, context)
            state = "error" if result.status == STATUS_ERROR else "held" if result.status == STATUS_HOLD else "skipped" if result.is_duplicate or result.doc is None else "pending"
            if selection is not None and index not in selection and state == "pending":
                state = "not_started"
            claimed = await db[ROWS].update_one({"_id": row_id, "state": "not_started", "retry_claim": {"$exists": False}}, {"$set": {"state": state}})
            if claimed.matched_count != 1: continue
            if state != "pending": continue
            doc = {**result.doc, "_import_receipt_id": row_id}
            if spec.collection == "horses" and doc.get("id"):   # founder answer 18: who made the profile, kept off the horse
                from core import horse_profile_creators
                await horse_profile_creators.record(db, horse_id=doc.get("id"), barn_id=doc.get("barn_id"), user=user,
                                                    now=doc.get("created_at") or datetime.now(timezone.utc).isoformat())
            await db[spec.collection].insert_one(doc)
            await db[ROWS].update_one({"_id": row_id, "state": "pending"}, {"$set": {"state": "created", "record_id": doc.get("id")}})
            context.remember(result.key)
    except Exception:
        # Preserve the exact uncertain row. A database timeout may have committed
        # its insert; only finding that marker can prove it completed.
        await db[BATCHES].update_one({"_id": batch_id}, {"$set": {"interrupted": True}})
    await db[BATCHES].update_one({"_id": batch_id, "execution_state": "running"}, {"$set": {"execution_state": "finished"}})
    return await view(db, user, kind, batch_id, spec.collection)
