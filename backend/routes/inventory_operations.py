"""Inventory expiry and holds, purchase orders and receiving, usage and forecast
(FF-24-R002/R003/R004/R005/R007). See core/inventory_operations.py.

Each lane answers 404 unless ``FACILITY_FEATURES`` names its token:
``inventory_expiry``, ``inventory_purchasing`` or ``inventory_usage``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import inventory_operations as ops


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["inventory-operations"])
    root = "/inventory-operations"

    def _on(*tokens: str) -> None:
        if not any(ops.enabled(t) for t in tokens):
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, resource_type: str, resource_id: str, **metadata: Any) -> None:
        await audit.record(action=action, user=user, request=request, resource_type=resource_type, resource_id=resource_id,
                           outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        return await ops.capabilities(db, user)

    @router.get(f"{root}/items")
    async def items(user=Depends(get_current_user)):
        _on(ops.USAGE, ops.EXPIRY)
        return await ops.items_overview(db, user)

    # -- usage (R005) --
    @router.post(f"{root}/usage")
    async def usage(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.USAGE)
        event = await ops.record_usage(db, user, body)
        if not event["replayed"]:
            await _audit("inventory.usage_recorded", user, request, "inventory_item", body.get("item_id"),
                         delta=event["delta"], task_id=(event.get("ref") or {}).get("task_id"),
                         while_held=bool((event.get("ref") or {}).get("while_held")))
        return event

    # -- expiry and holds (R002) --
    @router.put(f"{root}/items/{{item_id}}/expiry")
    async def expiry(item_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.EXPIRY)
        row = await ops.set_expiry(db, user, item_id, body)
        await _audit("inventory.expiry_set", user, request, "inventory_item", item_id, expires_on=row["expires_on"])
        return row

    @router.post(f"{root}/items/{{item_id}}/hold")
    async def hold(item_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.EXPIRY)
        row = await ops.hold(db, user, item_id, body)
        await _audit(f"inventory.{'held' if row['hold'] else 'released'}", user, request, "inventory_item", item_id,
                     kind=(row["hold"] or {}).get("kind"))
        return row

    # -- purchasers and vendors (R003) --
    @router.get(f"{root}/purchasers")
    async def purchasers(user=Depends(get_current_user)):
        _on(ops.PURCHASING)
        from core.permissions import require_permission
        from core.tenancy import resolve_barn_id
        require_permission(user, ops.STAFF_CAP)
        barn_id = resolve_barn_id(user)
        doc = await db[ops.PURCHASERS].find_one({"barn_id": barn_id}, {"_id": 0}) or {"user_ids": [], "version": 0}
        ids = doc.get("user_ids") or []
        return {"user_ids": ids, "version": doc.get("version", 0), "people": await ops.purchaser_people(db, user, barn_id, ids)}

    @router.put(f"{root}/purchasers")
    async def set_purchasers(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.PURCHASING)
        doc = await ops.set_purchasers(db, user, body)
        await _audit("inventory.purchasers_set", user, request, "inventory_purchasers", doc["barn_id"], count=len(doc["user_ids"]))
        return doc

    @router.get(f"{root}/vendors")
    async def vendors(user=Depends(get_current_user)):
        _on(ops.PURCHASING)
        return await ops.list_vendors(db, user)

    @router.post(f"{root}/vendors")
    async def create_vendor(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.PURCHASING)
        vendor = await ops.save_vendor(db, user, body)
        await _audit("inventory.vendor_created", user, request, "inventory_vendor", vendor["id"])
        return vendor

    @router.patch(f"{root}/vendors/{{vendor_id}}")
    async def update_vendor(vendor_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.PURCHASING)
        vendor = await ops.save_vendor(db, user, body, vendor_id)
        await _audit("inventory.vendor_updated", user, request, "inventory_vendor", vendor_id,
                     archived=bool(vendor.get("archived_at")))
        return vendor

    # -- purchase orders and receiving (R003, R004) --
    @router.get(f"{root}/purchase-orders")
    async def purchase_orders(user=Depends(get_current_user)):
        _on(ops.PURCHASING)
        return await ops.list_pos(db, user)

    @router.post(f"{root}/purchase-orders")
    async def create_po(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.PURCHASING)
        po = await ops.create_po(db, user, body)
        if not po.pop("replayed"):
            await _audit("inventory.purchase_order_created", user, request, "purchase_order", po["id"], lines=len(po["lines"]))
        return po

    @router.post(f"{root}/purchase-orders/{{po_id}}/actions")
    async def po_action(po_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.PURCHASING)
        po = await ops.act_on_po(db, user, po_id, body)
        await _audit(f"inventory.purchase_order_{body.get('action')}", user, request, "purchase_order", po_id, status=po["status"])
        return po

    @router.post(f"{root}/purchase-orders/{{po_id}}/discrepancies")
    async def resolve(po_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.PURCHASING)
        po = await ops.resolve_discrepancy(db, user, po_id, body)
        await _audit("inventory.discrepancy_resolved", user, request, "purchase_order", po_id,
                     discrepancy_id=body.get("discrepancy_id"))
        return po

    @router.post(f"{root}/purchase-orders/{{po_id}}/receive")
    async def receive(po_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.PURCHASING)
        po = await ops.receive(db, user, po_id, body)
        await _audit("inventory.purchase_order_received", user, request, "purchase_order", po_id, status=po["status"],
                     discrepancies=len(po.get("discrepancies") or []), stock_problems=len(po.get("stock_problems") or []))
        return po

    return router
