"""Inventory lots, purchase orders and receiving, usage and forecast
(FF-24-R002/R003/R004/R005/R007). See core/inventory_operations.py.

Each lane answers 404 unless ``FACILITY_FEATURES`` names its token:
``inventory_lots``, ``inventory_purchasing`` or ``inventory_usage``.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import inventory_operations as ops


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["inventory-operations"])
    root = "/inventory-operations"

    def _on(token: str) -> None:
        if not ops.enabled(token):
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, resource_type: str, resource_id: str, **metadata: Any) -> None:
        await audit.record(action=action, user=user, request=request, resource_type=resource_type, resource_id=resource_id,
                           outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        return ops.capabilities(user)

    # -- usage and forecast (R005, R007) --
    @router.get(f"{root}/items")
    async def items(user=Depends(get_current_user)):
        _on(ops.USAGE)
        return await ops.items_with_forecast(db, user)

    @router.post(f"{root}/usage")
    async def usage(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.USAGE)
        event = await ops.record_usage(db, user, body)
        if not event["replayed"]:
            await _audit("inventory.usage_recorded", user, request, "inventory_item", body.get("item_id"),
                         delta=event["delta"], task_id=(event.get("ref") or {}).get("task_id"))
        return event

    # -- lots (R002) --
    @router.get(f"{root}/lots")
    async def lots(item_id: Optional[str] = None, user=Depends(get_current_user)):
        _on(ops.LOTS)
        return await ops.list_lots(db, user, item_id)

    @router.post(f"{root}/lots")
    async def create_lot(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.LOTS)
        lot = await ops.create_lot(db, user, body)
        await _audit("inventory.lot_recorded", user, request, "inventory_lot", lot["id"], item_id=lot["item_id"])
        return lot

    @router.post(f"{root}/lots/{{lot_id}}/actions")
    async def lot_action(lot_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.LOTS)
        lot = await ops.act_on_lot(db, user, lot_id, body)
        await _audit(f"inventory.lot_{body.get('action')}", user, request, "inventory_lot", lot_id,
                     outcome=(lot.get("review") or {}).get("outcome") if body.get("action") == "review" else None)
        return lot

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

    @router.post(f"{root}/purchase-orders/{{po_id}}/receive")
    async def receive(po_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on(ops.PURCHASING)
        po = await ops.receive(db, user, po_id, body)
        await _audit("inventory.purchase_order_received", user, request, "purchase_order", po_id, status=po["status"],
                     discrepancies=len(po.get("discrepancies") or []), stock_problems=len(po.get("stock_problems") or []))
        return po

    return router
