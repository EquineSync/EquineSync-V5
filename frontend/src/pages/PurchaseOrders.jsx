import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, PageHeader } from "../components/Primitives";
import { PurchaseOrders as Orders } from "../components/InventoryOperationsCard";

// FF-24-R003: a trainer or groom named as a purchaser approves orders here. /inventory stays management's: it shows costs and
// the whole stock list. Each order shows its total only, and the server decides who holds this.
export default function PurchaseOrders() {
  const [caps, setCaps] = useState(undefined);
  const [orders, setOrders] = useState(undefined);  // undefined: loading; null: couldn't be read
  const live = useRef(true);
  const reload = useCallback(async () => {
    try {
      const { data } = await api.get("/inventory-operations/purchase-orders");
      if (live.current) setOrders(Array.isArray(data) ? data : []);
    } catch {
      if (live.current) setOrders((was) => (was === undefined ? null : was));  // a failed reread keeps what's on screen
      toast.error("Orders could not be loaded.");
    }
  }, []);
  useEffect(() => {
    live.current = true;
    api.get("/inventory-operations/capabilities").then(({ data }) => {
      if (!live.current) return;
      setCaps(data);
      if (data?.can_purchase) reload();
    }).catch(() => { if (live.current) setCaps(null); });
    return () => { live.current = false; };
  }, [reload]);
  return (
    <div data-testid="purchase-orders-page">
      <PageHeader eyebrow="Operations" title="Purchase orders" subtitle="Approve the barn's orders and settle what arrived wrong. The barn's management records deliveries." />
      {caps === undefined ? <p role="status" className="text-sm">Loading orders…</p>
        : caps === null ? <p role="alert" className="text-sm" data-testid="purchase-orders-failed">Orders couldn't be loaded. Reload the page to try again.</p>
        : !caps.can_purchase ? <p className="text-sm" data-testid="purchase-orders-not-yours">You aren't a purchaser at this barn.</p>
        : orders === null ? <p role="alert" className="text-sm" data-testid="purchase-orders-failed">Orders couldn't be loaded. Reload the page to try again.</p>
        : <Card hover={false}>
          {orders === undefined ? <p role="status" className="text-sm">Loading orders…</p>
            : orders.length ? <Orders items={[]} vendors={[]} orders={orders} reload={reload} caps={{ can_purchase: true, can_record: false }} approvalsOnly />
            : <p className="text-sm" data-testid="purchase-orders-none">There are no orders yet.</p>}
        </Card>}
    </div>
  );
}
