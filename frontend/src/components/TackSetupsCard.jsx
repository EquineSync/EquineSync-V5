import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card } from "./Primitives";
import useWidgetRead, { isRow, isText } from "../hooks/useWidgetRead";
import ReadProblem from "./ReadProblem";
import SignInAgain from "./SignInAgain";

// FF-25-R001/R003 (FACILITY_FEATURES=tack_setups), QR-084: saved setups for
// one horse, any number of items, each with where it is kept. Riders a setup
// is shared with see only names and locations (SharedTackSetupsCard).
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const blankItem = () => ({ label: "", storage: "", adjustment_notes: "" });

export function TackSetupsCard({ horseId }) {
  const [on, setOn] = useState(false);
  const [rows, setRows] = useState(null);
  const [riders, setRiders] = useState([]);
  const [form, setForm] = useState({ name: "", activity: "", items: [blankItem()], shared_with: [] });
  const attempt = useRef({ key: "", id: "" });
  const load = useCallback(async () => {
    try { setRows((await api.get("/tack-setups", { params: { horse_id: horseId } })).data || []); }
    catch { setRows(null); }
  }, [horseId]);
  useEffect(() => {
    api.get("/tack-setups/capabilities").then((r) => {
      if (!r.data?.enabled) return;
      setOn(true);
      load();
      api.get("/tack-setups/riders", { params: { horse_id: horseId } }).then((x) => setRiders(x.data || [])).catch(() => setRiders([]));
    }).catch(() => setOn(false));
  }, [load, horseId]);
  if (!on || rows === null) return null;

  const setItem = (i, key, value) => setForm((f) => ({ ...f, items: f.items.map((it, j) => (j === i ? { ...it, [key]: value } : it)) }));
  const save = async (event) => {
    event.preventDefault();
    const body = { horse_id: horseId, name: form.name, activity: form.activity || null, shared_with: form.shared_with,
      items: form.items.filter((it) => it.label.trim()).map((it) => ({ label: it.label, storage: it.storage || null, adjustment_notes: it.adjustment_notes || null })) };
    const key = JSON.stringify(body);
    if (attempt.current.key !== key) attempt.current = { key, id: `setup-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}` };
    try {
      await api.post("/tack-setups", { request_id: attempt.current.id, ...body });
      attempt.current = { key: "", id: "" };
      setForm({ name: "", activity: "", items: [blankItem()], shared_with: [] });
      load();
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) attempt.current = { key: "", id: "" };
      toast.error(refusal(err, "The setup could not be saved."));
    }
  };
  const archive = async (row) => {
    if (!window.confirm(`Remove the setup "${row.name}"?`)) return;
    try { await api.patch(`/tack-setups/${row.id}`, { version: row.version, archive: true }); }
    catch (err) { toast.error(refusal(err, "The setup could not be removed.")); }
    load();
  };

  return (
    <Card hover={false} className="mb-6" data-testid="tack-setups">
      <div className="label-eyebrow-muted mb-3">Tack Setups</div>
      {rows.length === 0 && <div className="text-sm text-equine-inkMuted mb-3">No saved setups for this horse yet.</div>}
      {rows.map((row) => (
        <div key={row.id} className="mb-3" data-testid={`tack-setup-${row.id}`}>
          <div className="text-equine-ink font-medium">{row.name}{row.activity ? ` · ${row.activity}` : ""}
            <button type="button" className="btn-secondary text-sm ml-2" onClick={() => archive(row)}>Remove</button>
          </div>
          <ul className="text-sm text-equine-inkMuted ml-4 list-disc">
            {row.items.map((it) => <li key={it.id}>{it.label}{it.quantity_text ? ` ×${it.quantity_text}` : ""} — {it.storage || "location not recorded"}{it.adjustment_notes ? ` (${it.adjustment_notes})` : ""}
              {it.equipment && <span className="text-equine-inkMuted"> · linked to {it.equipment.name}{it.equipment.archived ? " (archived)" : ""}, {it.equipment.owner_label}</span>}</li>)}
          </ul>
        </div>
      ))}
      <form onSubmit={save} className="space-y-2" data-testid="tack-setup-form">
        <div className="flex flex-wrap gap-2">
          <label className="text-sm text-equine-inkMuted">Setup name<input className="input block" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required maxLength={80} /></label>
          <label className="text-sm text-equine-inkMuted">Activity<input className="input block" value={form.activity} onChange={(e) => setForm({ ...form, activity: e.target.value })} maxLength={80} placeholder="Show jumping" /></label>
        </div>
        {form.items.map((it, i) => (
          <div key={i} className="flex flex-wrap gap-2">
            <input className="input" aria-label={`Item ${i + 1}`} value={it.label} onChange={(e) => setItem(i, "label", e.target.value)} placeholder="Item" maxLength={80} />
            <input className="input" aria-label={`Where item ${i + 1} is kept`} value={it.storage} onChange={(e) => setItem(i, "storage", e.target.value)} placeholder="Saddle rack 3" maxLength={120} />
            <input className="input flex-1" aria-label={`Adjustment for item ${i + 1}`} value={it.adjustment_notes} onChange={(e) => setItem(i, "adjustment_notes", e.target.value)} placeholder="Adjustment notes" />
          </div>
        ))}
        <button type="button" className="btn-secondary text-sm" onClick={() => setForm((f) => ({ ...f, items: [...f.items, blankItem()] }))}>Add Item</button>
        {riders.length > 0 && (
          <label className="text-sm text-equine-inkMuted block">Share with riders (they see items and where they are kept)
            <select multiple className="input block" value={form.shared_with}
              onChange={(e) => setForm({ ...form, shared_with: [...e.target.selectedOptions].map((o) => o.value) })}>
              {riders.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
            </select>
          </label>
        )}
        <button type="submit" className="btn-primary">Save Setup</button>
      </form>
    </Card>
  );
}

const pickSharedSetups = data => Array.isArray(data) && data.every(row =>
  isRow(row) && typeof row.name === "string" && isText(row.horse_name) && isText(row.activity)
  && Array.isArray(row.items) && row.items.every(item => item && typeof item.label === "string"
    && isText(item.storage) && isText(item.adjustment_notes))) ? data : null;
const pickCapability = data => typeof data?.enabled === "boolean" ? data : null;

export function SharedTackSetupsCard() {
  const [capability] = useWidgetRead("/tack-setups/capabilities", pickCapability);
  return capability.rows?.enabled === true ? <SharedTackSetupList /> : null;
}

function SharedTackSetupList() {
  const [read, retry] = useWidgetRead("/tack-setups/shared", pickSharedSetups);
  if (read.status === "signedOut") return <SignInAgain testid="shared-tack-setups" />;
  if (read.status === "failed") return (
    <ReadProblem kind="failed" what="Shared tack setups" testid="shared-tack-setups"
      onRetry={retry} retrying={read.retrying} />
  );
  const rows = read.rows;
  if (!rows || rows.length === 0) return null;
  return (
    <Card hover={false} className="mb-6" data-testid="shared-tack-setups">
      <div className="label-eyebrow-muted mb-3">Shared Tack Setups</div>
      {rows.map((row) => (
        <div key={row.id} className="mb-3">
          <div className="text-equine-ink font-medium">{row.horse_name ? `${row.horse_name}: ` : ""}{row.name}{row.activity ? ` · ${row.activity}` : ""}</div>
          <ul className="text-sm text-equine-inkMuted ml-4 list-disc">
            {row.items.map((it, i) => <li key={i}>{it.label} — {it.storage || "ask where it is kept"}{it.adjustment_notes ? ` (${it.adjustment_notes})` : ""}</li>)}
          </ul>
        </div>
      ))}
    </Card>
  );
}
