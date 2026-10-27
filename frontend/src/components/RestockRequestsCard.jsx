import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

// FF-24-R008 (FACILITY_FEATURES=restock_requests), QR-059: a shared list of
// restock needs. Staff raise them; the purchaser approves, combines, assigns
// and tracks Requested -> Approved -> Ordered -> Received. Nothing here
// places an order or changes stock.
const NEXT = { requested: ["approve", "decline"], approved: ["order"], ordered: ["receive"] };
const LABEL = { approve: "Approve", decline: "Decline", order: "Mark ordered", receive: "Mark received" };
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};

export default function RestockRequestsCard() {
  const [caps, setCaps] = useState(null);
  const [rows, setRows] = useState([]);
  const [form, setForm] = useState({ item_label: "", kind: "supply", quantity_text: "", note: "" });
  const attempt = useRef({ key: "", id: "" });
  const load = useCallback(async () => {
    try { setRows((await api.get("/restock-requests")).data || []); } catch { setRows([]); }
  }, []);
  useEffect(() => {
    api.get("/restock-requests/capabilities").then((r) => {
      setCaps(r.data);
      if (r.data?.enabled && r.data?.can_raise) load();
    }).catch(() => setCaps(null));
  }, [load]);
  if (!caps?.enabled || !caps?.can_raise) return null;

  const raise = async (event) => {
    event.preventDefault();
    const body = { kind: form.kind, item_label: form.item_label, quantity_text: form.quantity_text || null, note: form.note || null };
    const key = JSON.stringify(body);
    if (attempt.current.key !== key) attempt.current = { key, id: `rst-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}` };
    try {
      await api.post("/restock-requests", { request_id: attempt.current.id, ...body });
      attempt.current = { key: "", id: "" };
      setForm({ item_label: "", kind: "supply", quantity_text: "", note: "" });
      load();
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) attempt.current = { key: "", id: "" };
      toast.error(refusal(err, "The request could not be raised."));
    }
  };
  const act = async (row, action) => {
    const extra = {};
    if (action === "decline") {
      const reason = (window.prompt("Why is this request declined?") || "").trim();
      if (!reason) return;
      extra.reason = reason;
    }
    try { await api.post(`/restock-requests/${row.id}/actions`, { action, version: row.version, ...extra }); }
    catch (err) { toast.error(refusal(err, "That could not be done.")); }
    load();
  };
  const fromThresholds = async () => {
    try {
      const { data } = await api.post("/restock-requests/from-thresholds");
      toast.success(`${data.raised.length} raised from reorder levels${data.skipped_unknown_quantity ? `; ${data.skipped_unknown_quantity} skipped (count unknown)` : ""}.`);
      load();
    } catch (err) { toast.error(refusal(err, "Thresholds could not be checked.")); }
  };

  return (
    <Card hover={false} className="mb-6" data-testid="restock-requests">
      <div className="flex items-center justify-between gap-3 flex-wrap mb-3">
        <div className="label-eyebrow-muted">Restock requests</div>
        <button type="button" className="btn-secondary text-[12px]" onClick={fromThresholds}>Check reorder levels</button>
      </div>
      <form onSubmit={raise} className="flex flex-wrap items-end gap-2 mb-3" data-testid="restock-raise">
        <label className="text-[12px] text-equine-inkMuted">What is needed
          <input className="input block" value={form.item_label} onChange={(e) => setForm({ ...form, item_label: e.target.value })} required maxLength={120} />
        </label>
        <label className="text-[12px] text-equine-inkMuted">Kind
          <select className="input block" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}>
            <option value="supply">Supply</option><option value="equipment">Replacement equipment</option>
          </select>
        </label>
        <label className="text-[12px] text-equine-inkMuted">How much
          <input className="input block w-28" value={form.quantity_text} onChange={(e) => setForm({ ...form, quantity_text: e.target.value })} maxLength={60} />
        </label>
        <button type="submit" className="btn-primary">Raise request</button>
      </form>
      {rows.length === 0 ? <div className="text-[13px] text-equine-inkMuted">No open requests.</div> : (
        <div className="space-y-2">
          {rows.map((row) => (
            <div key={row.id} className="flex items-center gap-2 flex-wrap text-[13px]" data-testid={`restock-${row.id}`}>
              <span className="text-equine-ink font-medium">{row.item_label}</span>
              {row.quantity_text && <span className="text-equine-inkMuted">{row.quantity_text}</span>}
              <StatusPill tone={row.status === "ordered" ? "info" : "neutral"}>{row.status}</StatusPill>
              {row.source === "threshold" && <span className="text-equine-inkMuted">from reorder level</span>}
              {row.assignee && <span className="text-equine-inkMuted">· {row.assignee.name}</span>}
              {caps.can_purchase && (NEXT[row.status] || []).map((action) => (
                <button key={action} type="button" className="btn-secondary text-[12px]" onClick={() => act(row, action)}>{LABEL[action]}</button>
              ))}
            </div>
          ))}
        </div>
      )}
      <div className="text-[12px] text-equine-inkMuted mt-3">{Object.values(caps.unavailable || {}).join(" ")}</div>
    </Card>
  );
}
