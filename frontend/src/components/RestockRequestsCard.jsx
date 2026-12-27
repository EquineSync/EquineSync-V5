import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

// FF-24-R008 (FACILITY_FEATURES=restock_requests), QR-059: a shared list of
// restock needs. Staff raise them; the purchaser approves, combines, assigns
// and tracks Requested -> Approved -> Ordered -> Received. Nothing here
// places an order or changes stock.
const NEXT = { requested: ["approve", "decline"], approved: ["order", "cancel"], ordered: ["receive", "cancel"] };
const LABEL = { approve: "Approve", decline: "Decline", order: "Mark Ordered", receive: "Mark Received", cancel: "Cancel" };
// FF-24-R003: a decline or a cancel asks its reason on the page, under the request, and keeps it if refused.
const REASON = { decline: "Why is this request declined?", cancel: "Why is this request cancelled?" };
const SEND = { decline: "Decline Request", cancel: "Cancel Request" };
// A declined or cancelled request leaves the open list; the closed list keeps its reason in view (core/restock_requests
// _view sends both reasons to everyone who can read the list).
const CLOSED = { declined: { word: "Declined", reason: "Reason for declining", field: "decline_reason" },
  cancelled: { word: "Cancelled", reason: "Reason for cancelling", field: "cancel_reason" } };
const CLOSED_SHOWN = 10;
const closedAt = (row) => row.updated_at || row.created_at || "";
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};

export default function RestockRequestsCard({ items = [] }) {
  const [caps, setCaps] = useState(null);
  const [rows, setRows] = useState(null);
  const [loadError, setLoadError] = useState(false);
  const [closed, setClosed] = useState(null);
  const [closedError, setClosedError] = useState(false);
  const [people, setPeople] = useState([]);
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(null);   // { id, action, reason }: the request whose reason is being typed
  const [form, setForm] = useState({ item_label: "", inventory_item_id: "", kind: "supply", quantity_text: "", note: "" });
  const attempt = useRef({ key: "", id: "" });
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);
  const loadClosed = useCallback(async () => {
    try {
      const data = (await api.get("/restock-requests", { params: { scope: "all" } })).data;
      const done = (Array.isArray(data) ? data : []).filter((row) => CLOSED[row.status])
        .sort((a, b) => closedAt(b).localeCompare(closedAt(a))).slice(0, CLOSED_SHOWN);
      if (live.current) { setClosed(done); setClosedError(false); }
    } catch {
      if (live.current) setClosedError(true);
    }
  }, []);
  const load = useCallback(async () => {
    loadClosed();
    try {
      const data = (await api.get("/restock-requests")).data;
      if (live.current) { setRows(Array.isArray(data) ? data : []); setLoadError(false); }
    } catch {
      // A failed read says so; it never claims there are no requests.
      if (live.current) setLoadError(true);
    }
  }, [loadClosed]);
  useEffect(() => {
    api.get("/restock-requests/capabilities").then((r) => {
      if (!live.current) return;
      setCaps(r.data);
      if (r.data?.enabled && r.data?.can_raise) load();
      if (r.data?.enabled && r.data?.can_purchase) {
        api.get("/restock-requests/people").then((p) => { if (live.current) setPeople(p.data || []); }).catch(() => {});
      }
    }).catch(() => { if (live.current) setCaps(null); });
  }, [load]);
  if (!caps?.enabled || !caps?.can_raise) return null;

  const raise = async (event) => {
    event.preventDefault();
    const body = { kind: form.kind, item_label: form.item_label || null, inventory_item_id: form.inventory_item_id || null,
      quantity_text: form.quantity_text || null, note: form.note || null };
    const key = JSON.stringify(body);
    if (attempt.current.key !== key) attempt.current = { key, id: `rst-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}` };
    try {
      await api.post("/restock-requests", { request_id: attempt.current.id, ...body });
      attempt.current = { key: "", id: "" };
      setForm({ item_label: "", inventory_item_id: "", kind: "supply", quantity_text: "", note: "" });
      load();
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) attempt.current = { key: "", id: "" };
      toast.error(refusal(err, "The request could not be raised."));
    }
  };
  const act = async (row, action, extra = {}) => {
    if (busy) return false;
    setBusy(true);
    let done = false;
    try { await api.post(`/restock-requests/${row.id}/actions`, { action, version: row.version, ...extra }); done = true; }
    catch (err) { toast.error(refusal(err, "That could not be done.")); }
    finally { if (live.current) setBusy(false); }
    load();
    return done;
  };
  const sendReason = async (event, row) => {
    event.preventDefault();
    const reason = (asking?.reason || "").trim();
    if (!reason) return;
    if (await act(row, asking.action, { reason }) && live.current) setAsking(null);
  };
  const open = rows || [];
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
        <div className="label-eyebrow-muted">Restock Requests</div>
        <button type="button" className="btn-secondary text-sm" onClick={fromThresholds}>Check Reorder Levels</button>
      </div>
      <form onSubmit={raise} className="flex flex-wrap items-end gap-2 mb-3" data-testid="restock-raise">
        <label className="text-sm text-equine-inkMuted">What is needed
          <input className="input block" value={form.item_label} onChange={(e) => setForm({ ...form, item_label: e.target.value })}
            required={!form.inventory_item_id} maxLength={120} />
        </label>
        {items.length > 0 && (
          <label className="text-sm text-equine-inkMuted">Inventory item
            <select className="input block" value={form.inventory_item_id} onChange={(e) => setForm({ ...form, inventory_item_id: e.target.value })}>
              <option value="">None</option>
              {items.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </label>
        )}
        <label className="text-sm text-equine-inkMuted">Kind
          <select className="input block" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}>
            <option value="supply">Supply</option><option value="equipment">Replacement equipment</option>
          </select>
        </label>
        <label className="text-sm text-equine-inkMuted">How much
          <input className="input block w-28" value={form.quantity_text} onChange={(e) => setForm({ ...form, quantity_text: e.target.value })} maxLength={60} />
        </label>
        <button type="submit" className="btn-primary">Raise Request</button>
      </form>
      {loadError ? <div className="text-sm text-equine-clay" role="alert">Restock requests could not be loaded. Refresh before acting.</div>
        : rows === null ? <div className="text-sm text-equine-inkMuted">Loading…</div>
        : open.length === 0 ? <div className="text-sm text-equine-inkMuted">No open requests.</div> : (
        <div className="space-y-2">
          {open.map((row) => (
            <div key={row.id} className="flex items-center gap-2 flex-wrap text-sm" data-testid={`restock-${row.id}`}>
              <span className="text-equine-ink font-medium">{row.item_label}</span>
              {row.quantity_text && <span className="text-equine-inkMuted">{row.quantity_text}</span>}
              <StatusPill tone={row.status === "ordered" ? "info" : "neutral"}>{row.status}</StatusPill>
              {row.source === "threshold" && <span className="text-equine-inkMuted">from reorder level</span>}
              {row.assignee && <span className="text-equine-inkMuted">· {row.assignee.name}</span>}
              {caps.can_purchase && (NEXT[row.status] || []).map((action) => (
                <button key={action} type="button" className="btn-secondary text-sm" disabled={busy}
                  onClick={() => (REASON[action] ? setAsking({ id: row.id, action, reason: "" }) : act(row, action))}>{LABEL[action]}</button>
              ))}
              {caps.can_purchase && people.length > 0 && (
                <select className="input text-sm" value="" disabled={busy} aria-label={`Assign ${row.item_label}`}
                  onChange={(e) => e.target.value && act(row, "assign", { assignee_id: e.target.value })}>
                  <option value="">Assign…</option>
                  {people.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                </select>
              )}
              {caps.can_purchase && ["requested", "approved"].includes(row.status) && open.length > 1 && (
                <select className="input text-sm" value="" disabled={busy} aria-label={`Combine ${row.item_label}`}
                  onChange={(e) => e.target.value && act(row, "combine", { into_id: e.target.value })}>
                  <option value="">Same as…</option>
                  {open.filter((other) => other.id !== row.id).map((other) => <option key={other.id} value={other.id}>{other.item_label}</option>)}
                </select>
              )}
              {caps.can_purchase && asking?.id === row.id && (NEXT[row.status] || []).includes(asking.action) && (
                <form onSubmit={(event) => sendReason(event, row)} className="w-full mt-1 space-y-2" data-testid={`restock-reason-${row.id}`}>
                  <label className="block text-sm text-equine-ink">{REASON[asking.action]}
                    <textarea className="input block w-full mt-1" rows={2} required maxLength={500} value={asking.reason}
                      onChange={(e) => setAsking({ ...asking, reason: e.target.value })} />
                  </label>
                  <div className="flex gap-2">
                    <button type="submit" className="btn-secondary text-sm min-h-[44px]" disabled={busy || !asking.reason.trim()}>{SEND[asking.action]}</button>
                    <button type="button" className="btn-secondary text-sm min-h-[44px]" onClick={() => setAsking(null)}>Keep Request</button>
                  </div>
                </form>
              )}
            </div>
          ))}
        </div>
      )}
      {closedError ? (
        <div className="text-sm text-equine-clay mt-4" role="status" data-testid="restock-closed-error">Closed requests could not be loaded.</div>
      ) : closed?.length > 0 && (
        <div className="mt-4" data-testid="restock-closed">
          <h4 className="label-eyebrow-muted mb-2">Closed Requests</h4>
          <div className="space-y-2">
            {closed.map((row) => (
              <div key={row.id} className="text-sm" data-testid={`restock-closed-${row.id}`}>
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-equine-ink font-medium">{row.item_label}</span>
                  {row.quantity_text && <span className="text-equine-inkMuted">{row.quantity_text}</span>}
                  <StatusPill tone="neutral">{CLOSED[row.status].word}</StatusPill>
                </div>
                {row[CLOSED[row.status].field] && (
                  <div className="text-equine-inkMuted mt-1 break-words" data-testid={`restock-closed-reason-${row.id}`}>
                    {CLOSED[row.status].reason}: {row[CLOSED[row.status].field]}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
      <div className="text-sm text-equine-inkMuted mt-3">{Object.values(caps.unavailable || {}).join(" ")}</div>
    </Card>
  );
}
