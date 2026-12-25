import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

// FF-24-R002/R003/R004/R005/R007 (FACILITY_FEATURES inventory_expiry,
// inventory_purchasing, inventory_usage), founder decisions 27 Oct, final:
// one expiry date per item as a warning; the owner or manager holds suspect
// stock; usage from a completed care record or a manual entry; a 14-day
// forecast shown after 7+ days, as an estimate; an owner, manager or
// designated purchaser approves orders from the barn's vendors; receiving
// records what arrived, only goods in order add stock, and short, extra,
// damaged or wrong items open discrepancies the purchaser resolves; an order
// never marks itself received. Each section shows only when its lane is on.
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const newId = (prefix) => `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const qty = (v) => (v === null || v === undefined ? "unknown" : Number(v).toLocaleString());
const PO_NEXT = { awaiting_approval: ["approve", "cancel"], approved: ["order", "cancel"], ordered: ["cancel"], receiving: ["mark_received"] };
const PO_LABEL = { approve: "Approve", order: "Mark ordered", cancel: "Cancel", mark_received: "Mark received" };
const EXPIRY_LABEL = { expired: "expired", expiring: "expiring soon" };
// FF-24-R003: a cancelled order keeps its reason in its history (core/inventory_operations.py, the cancel action).
const cancelReason = (po) => [...(po.history || [])].reverse().find((h) => h.action === "cancel")?.reason;

// One request id per payload, kept across a retry of the same thing.
function useAttempt(prefix) {
  const ref = useRef({ key: "", id: "" });
  return {
    id: (payload) => {
      const key = JSON.stringify(payload);
      if (ref.current.key !== key) ref.current = { key, id: newId(prefix) };
      return ref.current.id;
    },
    done: () => { ref.current = { key: "", id: "" }; },
  };
}

// FF-24-R003: the owner or a manager names who else approves orders. The server says whom they can choose.
function Purchasers() {
  const [list, setList] = useState(undefined);  // undefined: loading; null: couldn't be read
  const [chosen, setChosen] = useState([]);
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  const load = useCallback(async () => {
    try {
      const { data } = await api.get("/inventory-operations/purchasers");
      if (!live.current) return;
      setList(data);
      const offered = new Set((data.people || []).map((p) => p.id));
      setChosen((data.user_ids || []).filter((id) => offered.has(id)));  // a designation ends with the person's role here
    } catch { if (live.current) setList(null); }
  }, []);
  useEffect(() => { live.current = true; load(); return () => { live.current = false; }; }, [load]);
  if (list === undefined) return null;
  if (list === null) return <p role="alert" className="text-sm mb-4" data-testid="inventory-purchasers-failed">Purchasers couldn't be loaded. Reload the page to try again.</p>;
  const toggle = (id) => setChosen((was) => (was.includes(id) ? was.filter((x) => x !== id) : [...was, id]));
  const offered = new Set((list.people || []).map((p) => p.id));
  const kept = (list.user_ids || []).filter((id) => offered.has(id));
  const unchanged = [...chosen].sort().join() === [...kept].sort().join();
  const away = (list.user_ids || []).length - kept.length;  // not current staff here: the server won't take them back
  const save = async () => {
    if (busy) return;
    setBusy(true);
    try {
      await api.put("/inventory-operations/purchasers", { user_ids: chosen, version: list.version });
      toast.success("Purchasers saved.");
    } catch (err) {
      toast.error(refusal(err, "Purchasers could not be saved."));
    } finally {
      await load();  // after a refusal too: the list may have changed underneath
      if (live.current) setBusy(false);
    }
  };
  return (
    <div className="mb-4" data-testid="inventory-purchasers">
      <div className="label-eyebrow-muted mb-1">Purchasers</div>
      <p className="text-sm text-equine-inkMuted mb-2">The owner and managers can always approve orders. Anyone you tick here can too, on their Purchase Orders page.</p>
      {!(list.people || []).length ? <p className="text-sm text-equine-inkMuted" data-testid="inventory-purchasers-none">There are no trainers or grooms to choose yet.</p>
        : <>
          <ul className="space-y-1 mb-2">{list.people.map((p) => (
            <li key={p.id}><label className="inline-flex items-center gap-2 text-sm min-h-[44px]">
              <input type="checkbox" checked={chosen.includes(p.id)} disabled={busy} onChange={() => toggle(p.id)} data-testid={`inventory-purchaser-${p.id}`} />
              {p.name} ({String(p.role || "").replace(/_/g, " ")})
            </label></li>))}</ul>
          {away > 0 && <p className="text-sm text-equine-inkMuted mb-2" data-testid="inventory-purchasers-away">{away === 1 ? "One person on this list isn't" : `${away} people on this list aren't`} current staff here. Saving a change takes them off.</p>}
          <button type="button" className="btn-secondary text-sm" disabled={busy || unchanged} onClick={save} data-testid="inventory-purchasers-save">Save purchasers</button>
        </>}
    </div>
  );
}

function Items({ items, caps, reload }) {
  const [form, setForm] = useState({ item_id: "", quantity: "", note: "" });
  const attempt = useAttempt("use");
  const submit = async (event) => {
    event.preventDefault();
    const body = { item_id: form.item_id, quantity: Number(form.quantity), note: form.note || null };
    try {
      await api.post("/inventory-operations/usage", { request_id: attempt.id(body), ...body });
      attempt.done();
      setForm({ item_id: "", quantity: "", note: "" });
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) attempt.done();
      toast.error(refusal(err, "The use could not be recorded."));
    }
    reload();
  };
  const setExpiry = async (item) => {
    const value = window.prompt(`Expiry date for ${item.name} (YYYY-MM-DD, blank to clear)`, item.expires_on || "");
    if (value === null) return;
    try { await api.put(`/inventory-operations/items/${item.id}/expiry`, { expires_on: value.trim() || null, previous: item.expires_on ?? null }); }
    catch (err) { toast.error(refusal(err, "The expiry date could not be saved.")); }
    reload();
  };
  const hold = async (item) => {
    let body;
    if (item.hold) {
      const note = (window.prompt(`Why is ${item.name} released?`) || "").trim();
      if (!note) return;
      body = { action: "release", note };
    } else {
      const kind = (window.prompt("Hold for: recall, damage or other?", "recall") || "").trim().toLowerCase();
      const reason = kind && (window.prompt("What is suspect?") || "").trim();
      if (!reason) return;
      body = { action: "hold", kind, reason };
    }
    try { await api.post(`/inventory-operations/items/${item.id}/hold`, body); }
    catch (err) { toast.error(refusal(err, "That could not be done.")); }
    reload();
  };
  return (
    <div className="mb-4" data-testid="inventory-items">
      <div className="text-equine-ink font-medium mb-2">Stock, expiry and use</div>
      {caps.usage && caps.can_record && (
        <form onSubmit={submit} className="flex flex-wrap gap-2 items-end mb-2">
          <label className="text-sm text-equine-inkMuted">Item
            <select className="input block" required value={form.item_id} onChange={(e) => setForm({ ...form, item_id: e.target.value })}>
              <option value="">Choose…</option>
              {items.map((i) => <option key={i.id} value={i.id}>{i.name}</option>)}
            </select>
          </label>
          <label className="text-sm text-equine-inkMuted">Amount used
            <input type="number" min="0" step="any" required className="input block w-24" value={form.quantity} onChange={(e) => setForm({ ...form, quantity: e.target.value })} />
          </label>
          <label className="text-sm text-equine-inkMuted">What it was used for
            <input className="input block" required maxLength={300} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} />
          </label>
          <button type="submit" className="btn-secondary">Record use</button>
        </form>
      )}
      <div className="space-y-1 text-sm">
        {items.map((i) => (
          <div key={i.id} className="flex gap-2 flex-wrap items-center" data-testid={`stock-item-${i.id}`}>
            <span className="text-equine-ink">{i.name}</span>
            <span className="text-equine-inkMuted">in stock {qty(i.quantity)} {i.unit || ""}</span>
            {i.hold && <StatusPill tone="warning">held: {i.hold.kind} · {i.hold.reason}</StatusPill>}
            {EXPIRY_LABEL[i.expiry] && <StatusPill tone="warning">{EXPIRY_LABEL[i.expiry]} {i.expires_on}</StatusPill>}
            {caps.usage && <span className="text-equine-inkMuted">· {i.forecast.shown
              ? `about ${i.forecast.average_daily_use} a day${i.forecast.days_of_supply !== null ? `, roughly ${i.forecast.days_of_supply} days left (estimate)` : ""}`
              : i.forecast.note}</span>}
            {caps.expiry && caps.can_record && <button type="button" className="btn-secondary text-sm" onClick={() => setExpiry(i)}>Expiry</button>}
            {caps.can_hold && <button type="button" className="btn-secondary text-sm" onClick={() => hold(i)}>{i.hold ? "Release" : "Hold"}</button>}
          </div>
        ))}
      </div>
    </div>
  );
}

export function PurchaseOrders({ items, caps, reload, orders, vendors, approvalsOnly = false }) {
  const [form, setForm] = useState({ vendor_id: "", item_id: "", label: "", quantity: "", unit_price: "" });
  const [vendorName, setVendorName] = useState("");
  const [receiving, setReceiving] = useState(null);
  const [cancelling, setCancelling] = useState(null);   // { id, reason }: the order whose cancel reason is being typed
  const [got, setGot] = useState({});
  const [final, setFinal] = useState(false);
  const attempt = useAttempt("po");
  const delivery = useAttempt("rcv");
  const create = async (event) => {
    event.preventDefault();
    const body = { vendor_id: form.vendor_id, lines: [{ item_id: form.item_id || null, label: form.item_id ? null : form.label,
      quantity: Number(form.quantity), ...(form.unit_price !== "" ? { unit_price: Number(form.unit_price) } : {}) }] };
    try {
      await api.post("/inventory-operations/purchase-orders", { request_id: attempt.id(body), ...body });
      attempt.done();
      setForm({ vendor_id: form.vendor_id, item_id: "", label: "", quantity: "", unit_price: "" });
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) attempt.done();
      toast.error(refusal(err, "The order could not be created."));
    }
    reload();
  };
  const addVendor = async (event) => {
    event.preventDefault();
    try { await api.post("/inventory-operations/vendors", { name: vendorName }); setVendorName(""); }
    catch (err) { toast.error(refusal(err, "The vendor could not be added.")); }
    reload();
  };
  const act = async (po, action, extra = {}) => {
    let done = false;
    try { await api.post(`/inventory-operations/purchase-orders/${po.id}/actions`, { action, version: po.version, ...extra }); done = true; }
    catch (err) { toast.error(refusal(err, "That could not be done.")); }
    reload();
    return done;
  };
  // The reason is asked on the page, under the order, and kept there if the cancel is refused.
  const cancelOrder = async (event, po) => {
    event.preventDefault();
    const reason = (cancelling?.reason || "").trim();
    if (!reason) return;
    if (await act(po, "cancel", { reason })) setCancelling(null);
  };
  const resolveOne = async (po, d) => {
    const resolution = (window.prompt(`How is "${d.kind} ${d.label}" resolved?`) || "").trim();
    if (!resolution) return;
    try { await api.post(`/inventory-operations/purchase-orders/${po.id}/discrepancies`, { version: po.version, discrepancy_id: d.id, resolution }); }
    catch (err) { toast.error(refusal(err, "That could not be resolved.")); }
    reload();
  };
  const receive = async (event) => {
    event.preventDefault();
    const num = (v) => (v === undefined || v === "" ? 0 : Number(v));
    const lines = receiving.lines.filter((l) => got[l.id]).map((l) => ({ line_id: l.id, quantity: num(got[l.id].quantity),
      damaged: num(got[l.id].damaged), wrong: num(got[l.id].wrong) }));
    const payload = { order: receiving.id, version: receiving.version, final, lines };
    try {
      const { data } = await api.post(`/inventory-operations/purchase-orders/${receiving.id}/receive`,
        { request_id: delivery.id(payload), version: receiving.version, final, lines });
      if (data.stock_problems?.length) toast.error("Some lines were not added to stock yet. Use Finish adding to stock on the order.");
      delivery.done();
      setReceiving(null); setGot({}); setFinal(false);
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) delivery.done();
      toast.error(refusal(err, "The delivery could not be recorded."));
    }
    reload();
  };
  const finish = async (po, receipt) => {
    try {
      const { data } = await api.post(`/inventory-operations/purchase-orders/${po.id}/receive`, { request_id: receipt.request_id, lines: [] });
      if (data.stock_problems?.length) toast.error("Still not added. The item may have been counted meanwhile; try again.");
    } catch (err) { toast.error(refusal(err, "The delivery could not be finished.")); }
    reload();
  };
  const field = (lineId, key) => (
    <input type="number" min="0" step="any" className="input block w-20" aria-label={`${key} ${lineId}`}
      value={got[lineId]?.[key] ?? ""} onChange={(e) => setGot({ ...got, [lineId]: { ...got[lineId], [key]: e.target.value } })} />
  );
  return (
    <div className="mb-4" data-testid="inventory-purchase-orders">
      <div className="text-equine-ink font-medium mb-2">Purchase orders</div>
      {caps.can_purchase && !approvalsOnly && (
        <form onSubmit={addVendor} className="flex flex-wrap gap-2 items-end mb-2">
          <label className="text-sm text-equine-inkMuted">New vendor
            <input className="input block" required maxLength={120} value={vendorName} onChange={(e) => setVendorName(e.target.value)} />
          </label>
          <button type="submit" className="btn-secondary">Add vendor</button>
        </form>
      )}
      {caps.can_record && vendors.length > 0 && (
        <form onSubmit={create} className="flex flex-wrap gap-2 items-end mb-2">
          <label className="text-sm text-equine-inkMuted">Vendor
            <select className="input block" required value={form.vendor_id} onChange={(e) => setForm({ ...form, vendor_id: e.target.value })}>
              <option value="">Choose…</option>
              {vendors.filter((v) => !v.archived_at).map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}
            </select>
          </label>
          <label className="text-sm text-equine-inkMuted">Item
            <select className="input block" value={form.item_id} onChange={(e) => setForm({ ...form, item_id: e.target.value })}>
              <option value="">Not in inventory</option>
              {items.map((i) => <option key={i.id} value={i.id}>{i.name}</option>)}
            </select>
          </label>
          {!form.item_id && (
            <label className="text-sm text-equine-inkMuted">What
              <input className="input block" required maxLength={120} value={form.label} onChange={(e) => setForm({ ...form, label: e.target.value })} />
            </label>
          )}
          <label className="text-sm text-equine-inkMuted">Quantity
            <input type="number" min="0" step="any" required className="input block w-24" value={form.quantity} onChange={(e) => setForm({ ...form, quantity: e.target.value })} />
          </label>
          <label className="text-sm text-equine-inkMuted">Unit price (optional)
            <input type="number" min="0" step="any" className="input block w-24" value={form.unit_price} onChange={(e) => setForm({ ...form, unit_price: e.target.value })} />
          </label>
          <button type="submit" className="btn-secondary">Ask for approval</button>
        </form>
      )}
      <div className="space-y-2">
        {orders.map((po) => (
          <div key={po.id} className="text-sm" data-testid={`po-${po.id}`}>
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-equine-ink font-medium">{po.vendor?.name}</span>
              <StatusPill tone={po.status === "receiving" ? "info" : "neutral"}>{po.status.replace(/_/g, " ")}</StatusPill>
              <span className="text-equine-inkMuted">{po.lines.map((l) => `${l.label} ${qty(l.received)}/${qty(l.quantity)}`).join(", ")}</span>
              {po.total !== null && po.total !== undefined && <span className="text-equine-inkMuted">· {po.total} {String(po.currency || "").toUpperCase()}</span>}
              {caps.can_purchase && (PO_NEXT[po.status] || []).map((a) => (
                <button key={a} type="button" className="btn-secondary text-sm"
                  onClick={() => (a === "cancel" ? setCancelling({ id: po.id, reason: "" }) : act(po, a))}>{PO_LABEL[a]}</button>
              ))}
              {caps.can_record && ["ordered", "receiving"].includes(po.status) && (
                <button type="button" className="btn-secondary text-sm" onClick={() => setReceiving(po)}>Record delivery</button>
              )}
              {caps.can_record && (po.receipts || []).filter((r) => (r.lines || []).some((l) => !l.stock_posted)).map((r) => (
                <button key={r.request_id} type="button" className="btn-secondary text-sm" onClick={() => finish(po, r)}>Finish adding to stock</button>
              ))}
            </div>
            {po.status === "cancelled" && cancelReason(po) && (
              <div className="text-sm text-equine-inkMuted" data-testid={`po-cancel-reason-${po.id}`}>Reason for cancelling: {cancelReason(po)}</div>
            )}
            {cancelling?.id === po.id && (PO_NEXT[po.status] || []).includes("cancel") && (
              <form onSubmit={(event) => cancelOrder(event, po)} className="mt-2 space-y-2" data-testid={`po-cancel-${po.id}`}>
                <label className="block text-sm text-equine-ink">Why is this order cancelled?
                  <textarea className="input block w-full mt-1" rows={2} required maxLength={300} value={cancelling.reason}
                    onChange={(e) => setCancelling({ id: po.id, reason: e.target.value })} />
                </label>
                <div className="flex gap-2">
                  <button type="submit" className="btn-secondary text-sm min-h-[44px]" disabled={!cancelling.reason.trim()}>Cancel Order</button>
                  <button type="button" className="btn-secondary text-sm min-h-[44px]" onClick={() => setCancelling(null)}>Keep Order</button>
                </div>
              </form>
            )}
            {(po.discrepancies || []).map((d) => (
              <div key={d.id} className={`text-sm ${d.state === "open" ? "text-equine-clay" : "text-equine-inkMuted"}`} data-testid={`po-discrepancy-${d.id}`}>
                {d.label}: {d.kind} {qty(d.quantity)} {d.state === "open" ? "· waiting for the purchaser" : `· resolved: ${d.resolution}`}
                {caps.can_purchase && d.state === "open" && (
                  <button type="button" className="ml-2 underline" onClick={() => resolveOne(po, d)}>Resolve</button>
                )}
              </div>
            ))}
          </div>
        ))}
      </div>
      {receiving && (
        <form onSubmit={receive} className="mt-3 space-y-2" data-testid="po-receive">
          <div className="text-sm text-equine-ink">Delivery from {receiving.vendor?.name}: what arrived on each line</div>
          {receiving.lines.map((l) => (
            <div key={l.id} className="flex flex-wrap gap-2 items-end text-sm text-equine-inkMuted">
              <span className="text-sm text-equine-ink w-40">{l.label} (ordered {qty(l.quantity)})</span>
              <label>In good order{field(l.id, "quantity")}</label>
              <label>Damaged{field(l.id, "damaged")}</label>
              <label>Wrong item{field(l.id, "wrong")}</label>
            </div>
          ))}
          <label className="text-sm text-equine-inkMuted flex items-center gap-2">
            <input type="checkbox" checked={final} onChange={(e) => setFinal(e.target.checked)} /> Nothing more is coming for this order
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

export default function InventoryOperationsCard({ items: pageItems = [], onStockChanged }) {
  const [caps, setCaps] = useState(null);
  const [stock, setStock] = useState([]);
  const [orders, setOrders] = useState([]);
  const [vendors, setVendors] = useState([]);
  const live = useRef(true);
  const capsRef = useRef(null);
  const changed = useRef(false); // the first read changes nothing
  const onChangedRef = useRef(onStockChanged);
  onChangedRef.current = onStockChanged;
  useEffect(() => () => { live.current = false; }, []);
  // Reads the lanes switched on; caps live in a ref so reloading never re-asks for them.
  const reload = useCallback(async () => {
    const c = capsRef.current;
    if (!c || !c.can_record) return;
    try {
      const [s, p, v] = await Promise.all([
        c.usage || c.expiry ? api.get("/inventory-operations/items") : Promise.resolve({ data: [] }),
        c.purchasing ? api.get("/inventory-operations/purchase-orders") : Promise.resolve({ data: [] }),
        c.purchasing ? api.get("/inventory-operations/vendors") : Promise.resolve({ data: [] }),
      ]);
      if (!live.current) return;
      setStock(s.data || []); setOrders(p.data || []); setVendors(v.data || []);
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
  if (!caps?.enabled || !caps.can_record) return null;
  const items = stock.length ? stock : pageItems.map((i) => ({ id: i.id, name: i.name, unit: i.unit }));
  return (
    <Card hover={false} className="mb-6" data-testid="inventory-operations">
      <div className="label-eyebrow-muted mb-3">Stock Records</div>
      {(caps.usage || caps.expiry) && <Items items={stock} caps={caps} reload={reload} />}
      {caps.purchasing && caps.can_designate && <Purchasers />}
      {caps.purchasing && <PurchaseOrders items={items} caps={caps} orders={orders} vendors={vendors} reload={reload} />}
      <div className="text-sm text-equine-inkMuted">{Object.values(caps.unavailable || {}).join(" ")}</div>
    </Card>
  );
}
