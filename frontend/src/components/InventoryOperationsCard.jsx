import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

// FF-24-R002/R003/R004/R005/R007 (FACILITY_FEATURES inventory_lots,
// inventory_purchasing, inventory_usage), founder decision 27 Oct: the owner
// or manager reviews expired or suspect stock; the purchaser approves orders;
// receiving records each line and flags differences, never adjusting; usage
// reduces stock only from a completed task or a manual entry; the forecast is
// 30-day average use, as an estimate. Each section shows only when its lane is on.
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const newId = (prefix) => `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const qty = (v) => (v === null || v === undefined ? "unknown" : Number(v).toLocaleString());
const PO_NEXT = { awaiting_approval: ["approve", "cancel"], approved: ["order", "cancel"], ordered: ["cancel"] };
const PO_LABEL = { approve: "Approve", order: "Mark ordered", cancel: "Cancel" };

function Usage({ items, reload }) {
  const [form, setForm] = useState({ item_id: "", quantity: "", note: "" });
  const attempt = useRef({ key: "", id: "" });
  const submit = async (event) => {
    event.preventDefault();
    const body = { item_id: form.item_id, quantity: Number(form.quantity), note: form.note || null };
    const key = JSON.stringify(body);
    if (attempt.current.key !== key) attempt.current = { key, id: newId("use") };
    try {
      await api.post("/inventory-operations/usage", { request_id: attempt.current.id, ...body });
      attempt.current = { key: "", id: "" };
      setForm({ item_id: "", quantity: "", note: "" });
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) attempt.current = { key: "", id: "" };
      toast.error(refusal(err, "The use could not be recorded."));
    }
    reload();
  };
  return (
    <div className="mb-4" data-testid="inventory-usage">
      <div className="text-equine-ink font-medium mb-2">Use and forecast</div>
      <form onSubmit={submit} className="flex flex-wrap gap-2 items-end mb-2">
        <label className="text-[12px] text-equine-inkMuted">Item
          <select className="input block" required value={form.item_id} onChange={(e) => setForm({ ...form, item_id: e.target.value })}>
            <option value="">Choose…</option>
            {items.map((i) => <option key={i.id} value={i.id}>{i.name}</option>)}
          </select>
        </label>
        <label className="text-[12px] text-equine-inkMuted">Amount used
          <input type="number" min="0" step="any" required className="input block w-24" value={form.quantity} onChange={(e) => setForm({ ...form, quantity: e.target.value })} />
        </label>
        <label className="text-[12px] text-equine-inkMuted">What it was used for
          <input className="input block" required maxLength={300} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} />
        </label>
        <button type="submit" className="btn-secondary">Record use</button>
      </form>
      <div className="space-y-1 text-[13px]">
        {items.map((i) => (
          <div key={i.id} className="flex gap-2 flex-wrap" data-testid={`usage-item-${i.id}`}>
            <span className="text-equine-ink">{i.name}</span>
            <span className="text-equine-inkMuted">in stock {qty(i.quantity)} {i.unit || ""}</span>
            <span className="text-equine-inkMuted">· {i.forecast.usage_entries
              ? `about ${i.forecast.average_daily_use} a day${i.forecast.days_of_supply !== null ? `, roughly ${i.forecast.days_of_supply} days left (estimate)` : ""}`
              : i.forecast.note}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function PurchaseOrders({ items, caps, reload, orders }) {
  const [form, setForm] = useState({ vendor: "", item_id: "", label: "", quantity: "" });
  const [receiving, setReceiving] = useState(null);
  const [got, setGot] = useState({});
  const [complete, setComplete] = useState(false);
  const attempt = useRef({ key: "", id: "" });
  const delivery = useRef({ key: "", id: "" });
  const create = async (event) => {
    event.preventDefault();
    const body = { vendor: form.vendor, lines: [{ item_id: form.item_id || null, label: form.item_id ? null : form.label, quantity: Number(form.quantity) }] };
    const key = JSON.stringify(body);
    if (attempt.current.key !== key) attempt.current = { key, id: newId("po") };
    try {
      await api.post("/inventory-operations/purchase-orders", { request_id: attempt.current.id, ...body });
      attempt.current = { key: "", id: "" };
      setForm({ vendor: "", item_id: "", label: "", quantity: "" });
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) attempt.current = { key: "", id: "" };
      toast.error(refusal(err, "The order could not be created."));
    }
    reload();
  };
  const act = async (po, action) => {
    const extra = {};
    if (action === "cancel") {
      const reason = (window.prompt("Why is this order cancelled?") || "").trim();
      if (!reason) return;
      extra.reason = reason;
    }
    try { await api.post(`/inventory-operations/purchase-orders/${po.id}/actions`, { action, version: po.version, ...extra }); }
    catch (err) { toast.error(refusal(err, "That could not be done.")); }
    reload();
  };
  const receive = async (event) => {
    event.preventDefault();
    const lines = receiving.lines.filter((l) => got[l.id]?.quantity !== undefined && got[l.id]?.quantity !== "")
      .map((l) => ({ line_id: l.id, quantity: Number(got[l.id].quantity), lot_label: got[l.id].lot_label || null, expires_on: got[l.id].expires_on || null }));
    // One id per delivery: a retry of the same delivery (a lost response, say) is recorded once.
    const key = JSON.stringify([receiving.id, receiving.version, complete, lines]);
    if (delivery.current.key !== key) delivery.current = { key, id: newId("rcv") };
    try {
      const { data } = await api.post(`/inventory-operations/purchase-orders/${receiving.id}/receive`,
        { request_id: delivery.current.id, version: receiving.version, complete, lines });
      if (data.stock_problems?.length) toast.error("Some lines were not added to stock yet. Use Finish adding to stock on the order.");
      delivery.current = { key: "", id: "" };
      setReceiving(null); setGot({}); setComplete(false);
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) delivery.current = { key: "", id: "" };
      toast.error(refusal(err, "The delivery could not be recorded."));
    }
    reload();
  };
  const finish = async (po, receipt) => {
    // The same request again with no lines adds whatever that delivery did not add to stock yet.
    try {
      const { data } = await api.post(`/inventory-operations/purchase-orders/${po.id}/receive`, { request_id: receipt.request_id, lines: [] });
      if (data.stock_problems?.length) toast.error("Still not added. The item may have been counted meanwhile; try again.");
    } catch (err) { toast.error(refusal(err, "The delivery could not be finished.")); }
    reload();
  };
  return (
    <div className="mb-4" data-testid="inventory-purchase-orders">
      <div className="text-equine-ink font-medium mb-2">Purchase orders</div>
      {caps.can_record && <form onSubmit={create} className="flex flex-wrap gap-2 items-end mb-2">
        <label className="text-[12px] text-equine-inkMuted">Vendor
          <input className="input block" required maxLength={120} value={form.vendor} onChange={(e) => setForm({ ...form, vendor: e.target.value })} />
        </label>
        <label className="text-[12px] text-equine-inkMuted">Item
          <select className="input block" value={form.item_id} onChange={(e) => setForm({ ...form, item_id: e.target.value })}>
            <option value="">Not in inventory</option>
            {items.map((i) => <option key={i.id} value={i.id}>{i.name}</option>)}
          </select>
        </label>
        {!form.item_id && (
          <label className="text-[12px] text-equine-inkMuted">What
            <input className="input block" required maxLength={120} value={form.label} onChange={(e) => setForm({ ...form, label: e.target.value })} />
          </label>
        )}
        <label className="text-[12px] text-equine-inkMuted">Quantity
          <input type="number" min="0" step="any" required className="input block w-24" value={form.quantity} onChange={(e) => setForm({ ...form, quantity: e.target.value })} />
        </label>
        <button type="submit" className="btn-secondary">Ask for approval</button>
      </form>}
      <div className="space-y-2">
        {orders.map((po) => (
          <div key={po.id} className="text-[13px]" data-testid={`po-${po.id}`}>
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-equine-ink font-medium">{po.vendor}</span>
              <StatusPill tone={po.status === "ordered" ? "info" : "neutral"}>{po.status.replace(/_/g, " ")}</StatusPill>
              <span className="text-equine-inkMuted">{po.lines.map((l) => `${l.label} ${qty(l.received)}/${qty(l.quantity)}`).join(", ")}</span>
              {caps.can_purchase && (PO_NEXT[po.status] || []).map((a) => (
                <button key={a} type="button" className="btn-secondary text-[12px]" onClick={() => act(po, a)}>{PO_LABEL[a]}</button>
              ))}
              {caps.can_record && ["ordered", "partially_received"].includes(po.status) && (
                <button type="button" className="btn-secondary text-[12px]" onClick={() => setReceiving(po)}>Record delivery</button>
              )}
              {caps.can_record && (po.receipts || []).filter((r) => (r.lines || []).some((l) => !l.stock_posted)).map((r) => (
                <button key={r.request_id} type="button" className="btn-secondary text-[12px]" onClick={() => finish(po, r)}>Finish adding to stock</button>
              ))}
            </div>
            {po.discrepancies?.length > 0 && (
              <div className="text-equine-clay text-[12px]" data-testid={`po-discrepancy-${po.id}`}>
                Different from the order: {po.discrepancies.map((d) => `${d.label} ordered ${qty(d.ordered)}, received ${qty(d.received)}`).join("; ")}. Nothing was adjusted.
              </div>
            )}
          </div>
        ))}
      </div>
      {receiving && (
        <form onSubmit={receive} className="mt-3 space-y-2" data-testid="po-receive">
          <div className="text-[13px] text-equine-ink">Delivery from {receiving.vendor}</div>
          {receiving.lines.map((l) => (
            <div key={l.id} className="flex flex-wrap gap-2 items-end">
              <span className="text-[13px] w-40">{l.label} (ordered {qty(l.quantity)})</span>
              <label className="text-[12px] text-equine-inkMuted">Arrived
                <input type="number" min="0" step="any" className="input block w-24" aria-label={`Arrived ${l.label}`}
                  value={got[l.id]?.quantity ?? ""} onChange={(e) => setGot({ ...got, [l.id]: { ...got[l.id], quantity: e.target.value } })} />
              </label>
              {caps.lots && l.item_id && <>
                <label className="text-[12px] text-equine-inkMuted">Lot
                  <input className="input block w-24" maxLength={80} value={got[l.id]?.lot_label ?? ""}
                    onChange={(e) => setGot({ ...got, [l.id]: { ...got[l.id], lot_label: e.target.value } })} />
                </label>
                <label className="text-[12px] text-equine-inkMuted">Expires
                  <input type="date" className="input block" value={got[l.id]?.expires_on ?? ""}
                    onChange={(e) => setGot({ ...got, [l.id]: { ...got[l.id], expires_on: e.target.value } })} />
                </label>
              </>}
            </div>
          ))}
          <label className="text-[12px] text-equine-inkMuted flex items-center gap-2">
            <input type="checkbox" checked={complete} onChange={(e) => setComplete(e.target.checked)} /> Nothing more is coming for this order
          </label>
          <div className="flex gap-2">
            <button type="submit" className="btn-primary">Record delivery</button>
            <button type="button" className="btn-secondary" onClick={() => setReceiving(null)}>Cancel</button>
          </div>
        </form>
      )}
    </div>
  );
}

function Lots({ items, caps, reload, lots }) {
  const [form, setForm] = useState({ item_id: "", label: "", expires_on: "" });
  const attempt = useRef({ key: "", id: "" });
  const create = async (event) => {
    event.preventDefault();
    const body = { item_id: form.item_id, label: form.label || null, expires_on: form.expires_on || null };
    const key = JSON.stringify(body);
    if (attempt.current.key !== key) attempt.current = { key, id: newId("lot") };
    try {
      await api.post("/inventory-operations/lots", { request_id: attempt.current.id, ...body });
      attempt.current = { key: "", id: "" };
      setForm({ item_id: "", label: "", expires_on: "" });
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) attempt.current = { key: "", id: "" };
      toast.error(refusal(err, "The lot could not be recorded."));
    }
    reload();
  };
  const act = async (lot, body) => {
    try { await api.post(`/inventory-operations/lots/${lot.id}/actions`, { version: lot.version, ...body }); }
    catch (err) { toast.error(refusal(err, "That could not be done.")); }
    reload();
  };
  return (
    <div className="mb-4" data-testid="inventory-lots">
      <div className="text-equine-ink font-medium mb-2">Lots and expiry</div>
      {caps.can_record && <form onSubmit={create} className="flex flex-wrap gap-2 items-end mb-2">
        <label className="text-[12px] text-equine-inkMuted">Item
          <select className="input block" required value={form.item_id} onChange={(e) => setForm({ ...form, item_id: e.target.value })}>
            <option value="">Choose…</option>
            {items.map((i) => <option key={i.id} value={i.id}>{i.name}</option>)}
          </select>
        </label>
        <label className="text-[12px] text-equine-inkMuted">Lot
          <input className="input block w-28" maxLength={80} value={form.label} onChange={(e) => setForm({ ...form, label: e.target.value })} />
        </label>
        <label className="text-[12px] text-equine-inkMuted">Expires
          <input type="date" className="input block" value={form.expires_on} onChange={(e) => setForm({ ...form, expires_on: e.target.value })} />
        </label>
        <button type="submit" className="btn-secondary">Add lot</button>
      </form>}
      <div className="space-y-1 text-[13px]">
        {lots.map((lot) => (
          <div key={lot.id} className="flex items-center gap-2 flex-wrap" data-testid={`lot-${lot.id}`}>
            <span className="text-equine-ink">{lot.item_name} {lot.label || ""}</span>
            {lot.expires_on && <span className="text-equine-inkMuted">expires {lot.expires_on}</span>}
            {lot.needs_review ? <StatusPill tone="warning">{lot.expired ? "expired: review" : "flagged: review"}</StatusPill>
              : lot.usable === false ? <StatusPill tone="neutral">not usable</StatusPill> : null}
            {caps.can_record && !lot.needs_review && (
              <button type="button" className="btn-secondary text-[12px]" onClick={() => {
                const reason = (window.prompt("What looks wrong with this lot?") || "").trim();
                if (reason) act(lot, { action: "flag", reason });
              }}>Flag</button>
            )}
            {caps.can_review && lot.needs_review && <>
              <button type="button" className="btn-secondary text-[12px]" onClick={() => act(lot, { action: "review", outcome: "usable" })}>Usable</button>
              <button type="button" className="btn-secondary text-[12px]" onClick={() => {
                const note = (window.prompt("Why is it not usable?") || "").trim();
                if (note) act(lot, { action: "review", outcome: "not_usable", note });
              }}>Not usable</button>
            </>}
          </div>
        ))}
      </div>
    </div>
  );
}

export default function InventoryOperationsCard({ items: pageItems = [], onStockChanged }) {
  const [caps, setCaps] = useState(null);
  const [usageItems, setUsageItems] = useState([]);
  const [orders, setOrders] = useState([]);
  const [lots, setLots] = useState([]);
  const live = useRef(true);
  const capsRef = useRef(null);
  const changed = useRef(false); // the first read changes nothing
  const onChangedRef = useRef(onStockChanged);
  onChangedRef.current = onStockChanged;
  useEffect(() => () => { live.current = false; }, []);
  // Reads the lanes switched on; caps live in a ref so reloading never re-asks for them.
  const reload = useCallback(async () => {
    const c = capsRef.current;
    if (!c) return;
    try {
      const [u, p, l] = await Promise.all([
        c.usage ? api.get("/inventory-operations/items") : Promise.resolve({ data: [] }),
        c.purchasing ? api.get("/inventory-operations/purchase-orders") : Promise.resolve({ data: [] }),
        c.lots ? api.get("/inventory-operations/lots") : Promise.resolve({ data: [] }),
      ]);
      if (!live.current) return;
      setUsageItems(u.data || []); setOrders(p.data || []); setLots(l.data || []);
      if (onChangedRef.current && changed.current) onChangedRef.current(); // the page's list shows the new quantity
      changed.current = true;
    } catch (err) { toast.error(refusal(err, "Inventory records could not be loaded.")); }
  }, []);
  useEffect(() => {
    api.get("/inventory-operations/capabilities").then((r) => {
      if (!live.current) return;
      capsRef.current = r.data;
      setCaps(r.data);
      if (r.data?.enabled) reload();
    }).catch(() => { if (live.current) setCaps(null); });
  }, [reload]);
  if (!caps?.enabled) return null;
  const items = pageItems.length ? pageItems.map((i) => ({ id: i.id, name: i.name, unit: i.unit })) : usageItems;
  return (
    <Card hover={false} className="mb-6" data-testid="inventory-operations">
      <div className="label-eyebrow-muted mb-3">Stock records</div>
      {caps.usage && caps.can_record && <Usage items={usageItems.length ? usageItems : items.map((i) => ({ ...i, quantity: null, forecast: { usage_entries: 0, note: "" } }))} reload={reload} />}
      {caps.purchasing && <PurchaseOrders items={items} caps={caps} orders={orders} reload={reload} />}
      {caps.lots && <Lots items={items} caps={caps} lots={lots} reload={reload} />}
      <div className="text-[12px] text-equine-inkMuted">{Object.values(caps.unavailable || {}).join(" ")}</div>
    </Card>
  );
}
