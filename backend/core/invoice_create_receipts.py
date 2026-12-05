"""Private command receipts for invoice creation, with no automatic replay of effects.

A unique claim precedes creation. The invoice uses the same deterministic Mongo
id, so an inserted invoice remains discoverable after a lost response or process
exit. A claim without an invoice stays pending: repeating it never guesses that
the original worker failed, and cannot create a duplicate.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

COLLECTION = "invoice_create_receipts"


def _identity(user, request_id):
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,128}", request_id):
        raise HTTPException(422, "A valid invoice creation request id is required")
    author = user.get("id")
    barn = user.get("barn_id") or "primary"
    if not author:
        raise HTTPException(403, "An authenticated invoice author is required")
    key = hashlib.sha256(json.dumps([barn, author, request_id], separators=(",", ":")).encode()).hexdigest()
    return key, {"author_id": author, "barn_id": barn, "request_id": request_id}


def _hash(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()


async def _reconcile(db, key, identity):
    receipt = await db[COLLECTION].find_one({"_id": key, **identity})
    if not receipt:
        raise HTTPException(404, "Invoice creation request not found")
    invoice = await db.invoices.find_one({
        "_id": key, "barn_id": identity["barn_id"],
        "created_by_user_id": identity["author_id"],
        "create_request_hash": receipt["payload_hash"],
    }, {"_id": 0})
    if invoice and receipt.get("issued_response"):
        return {"state": "complete", "invoice": receipt["issued_response"]}
    if invoice:
        await db[COLLECTION].update_one({"_id": key}, {"$set": {"state": "complete", "invoice_id": invoice["id"]}})
        if invoice.get("tax_details"):
            from core.financial_evidence import public_invoice
            invoice = public_invoice(invoice)
        return {"state": "complete", "invoice": invoice}
    # A deleted/changed invoice cannot be recreated from a historical receipt.
    return {"state": "pending", "request_id": identity["request_id"]}


async def lookup_receipt(db, user, request_id):
    key, identity = _identity(user, request_id)
    return await _reconcile(db, key, identity)


async def create_or_replay(db, user, request_id, canonical_body, create_callback, *, governed_issue=False):
    if request_id is None:
        return await create_callback(invoice_id=None, receipt_key=None, payload_hash=None)
    key, identity = _identity(user, request_id)
    payload_hash = _hash(canonical_body)
    receipt = {"_id": key, **identity, "payload_hash": payload_hash, "state": "pending",
               "created_at": datetime.now(timezone.utc).isoformat()}
    # A duplicate insert aborts a Mongo transaction. For governed first issue,
    # inspect the immutable claim in the transaction before attempting a write.
    existing = await db[COLLECTION].find_one({"_id": key, **identity}) if governed_issue else None
    if existing is None:
        try:
            await db[COLLECTION].insert_one(receipt)
        except DuplicateKeyError:
            if governed_issue:
                raise
            existing = await db[COLLECTION].find_one({"_id": key, **identity})
            if existing is None:
                raise HTTPException(409, "This invoice request id belongs to different input") from None
    if existing:
        if existing["payload_hash"] != payload_hash:
            raise HTTPException(409, "This invoice request id belongs to different input")
        result = await _reconcile(db, key, identity)
        if result["state"] == "complete":
            return result["invoice"]
        raise HTTPException(409, {"code": "invoice_creation_pending", "message": "The invoice creation outcome is not confirmed. Check the same request before creating another invoice."})
    # Never delete a claim after an exception: the write may already exist.
    result = await create_callback(invoice_id=f"inv_{key[:32]}", receipt_key=key, payload_hash=payload_hash)
    if governed_issue:
        await db[COLLECTION].update_one({"_id": key}, {"$set": {"state": "complete",
            "invoice_id": result["id"], "issued_response": result}})
        return result
    reconciled = await _reconcile(db, key, identity)
    if reconciled["state"] != "complete":
        raise HTTPException(503, "Invoice creation needs reconciliation")
    return result
