import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../lib/api";
import { stockQuantityLabel, parseStockQuantityInput } from "../../lib/inventoryStock";
import { toast } from "sonner";
import { Card } from "../Primitives";
import { CheckCircle2, Eye, Package, Plus, Trash2, Wrench } from "lucide-react";
import { Field, Select } from "./FormPrimitives";
import useOperationalRecovery from "../../hooks/useOperationalRecovery";
import OperationalRecoveryStatus from "./OperationalRecoveryStatus";

const QUICK_MODULES = [
  {
    key: "stall-map",
    title: "Stall list",
    endpoint: "/feature-modules/stall-map",
    icon: CheckCircle2,
    fields: [
      { key: "stall_id", label: "Stall", required: true, placeholder: "Stall 12" },
      { key: "horse_name", label: "Horse", required: true, placeholder: "Horse name" },
      { key: "barn_area", label: "Barn area", placeholder: "Barn area" },
      { key: "status", label: "Status", kind: "select", opts: ["occupied", "open", "hold", "maintenance"] },
    ],
    display: (data) => `${data.stall_id || "Stall"} · ${data.horse_name || "Open"} · ${data.status || "occupied"}`,
  },
  {
    key: "pasture-schedule",
    title: "Pasture map",
    endpoint: "/feature-modules/pasture-schedule",
    icon: Eye,
    fields: [
      { key: "pasture", label: "Pasture", required: true, placeholder: "North Pasture" },
      { key: "group_name", label: "Group", placeholder: "Turnout group" },
      { key: "horse_names", label: "Horses", placeholder: "Horse names" },
      { key: "start_time", label: "Start", placeholder: "HH:MM" },
      { key: "end_time", label: "End", placeholder: "HH:MM" },
      { key: "status", label: "Status", kind: "select", opts: ["planned", "active", "weather_hold", "complete"] },
    ],
    display: (data) => `${data.pasture || "Pasture"} · ${data.group_name || "Group"} · ${data.status || "planned"}`,
  },
  {
    key: "supply-inventory",
    title: "Supplies",
    endpoint: "/feature-modules/supply-inventory",
    icon: Package,
    fields: [
      { key: "name", label: "Item", required: true, placeholder: "Timothy hay" },
      { key: "category", label: "Category", kind: "select", opts: ["feed", "hay", "bedding", "supplement", "medical", "other"] },
      { key: "quantity", label: "Quantity", type: "number" },
      { key: "unit", label: "Unit", placeholder: "bales / bags" },
      { key: "reorder_at", label: "Reorder at", type: "number" },
    ],
    display: (data) => `${data.name || "Supply"} · ${stockQuantityLabel(data.quantity, data.unit)}`,
  },
  {
    key: "equipment",
    title: "Equipment",
    endpoint: "/feature-modules/equipment",
    icon: Wrench,
    fields: [
      { key: "name", label: "Item", required: true, placeholder: "Lesson saddle" },
      { key: "category", label: "Category", kind: "select", opts: ["tack", "equipment", "blanket", "vehicle", "tool"] },
      { key: "assigned_to", label: "Assigned to", placeholder: "School tack room" },
      { key: "condition", label: "Condition", kind: "select", opts: ["excellent", "good", "repair", "retired"] },
      { key: "location", label: "Location", placeholder: "Tack room A" },
    ],
    display: (data) => `${data.name || "Equipment"} · ${data.condition || "condition not recorded"} · ${data.location || "Unassigned"}`,
  },
];

const defaultForm = (fields) =>
  fields.reduce((acc, field) => ({ ...acc, [field.key]: field.kind === "select" ? field.opts[0] : "" }), {});

function QuickModuleEditor({ mod, onAnyChange }) {
  const [rows, setRows] = useState([]);
  const [loaded, setLoaded] = useState(false);
  const [form, setForm] = useState(() => defaultForm(mod.fields));
  const loadRef = useRef(null);
  const deleteGate = useRef(false);
  const editor = useOperationalRecovery({ adapter: "onboarding_operations", subjectId: mod.key, action: mod.key,
    form, setForm, emptyForm: defaultForm(mod.fields), label: mod.title,
    onLock: () => { setRows([]); setLoaded(false); }, onSuccess: async () => { await loadRef.current?.(); toast.success("Added"); },
  });
  const { capture, requestConfig } = editor;
  const load = useCallback(async () => {
    const current = capture();
    try { const r = await api.get(mod.endpoint, requestConfig); if (current()) { setRows(r.data?.records || []); setLoaded(true); } }
    catch { if (current()) { setLoaded(false); editor.setError("The saved records could not be loaded."); } }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mod.endpoint, capture, requestConfig]);
  loadRef.current = load;
  useEffect(() => { load(); }, [load]);
  const createRecord = async () => {
    const data = {};
    for (const field of mod.fields) {
      const value = form[field.key];
      if (field.required && !value?.trim?.()) { editor.setError(`${field.label} required`); return; }
      if (value === undefined || value === "" || (mod.key === "supply-inventory" && field.key === "quantity" && String(value).trim() === "")) continue;
      if (mod.key === "supply-inventory" && field.key === "quantity") {
        try { data[field.key] = parseStockQuantityInput(value); }
        catch (error) { editor.setError(error.message); return; }
      } else if (field.type === "number") {
        if (!Number.isFinite(Number(value))) { editor.setError(`${field.label} must be a number`); return; }
        data[field.key] = Number(value);
      } else data[field.key] = value;
    }
    await editor.submit({ data });
  };
  const removeRecord = async (row) => {
    if (deleteGate.current || editor.disabled || !window.confirm("Delete this saved record?")) return;
    deleteGate.current = true; const current = capture();
    // FF-25-R010: name the version this list showed, where the server reports one.
    const config = row.record_version
      ? { ...requestConfig, headers: { ...(requestConfig?.headers || {}), "If-Match": row.record_version } }
      : requestConfig;
    // FF-18-R006: with versioned stall rows (locations on), an assignment ends with a reason.
    let query = "";
    if (mod.key === "stall-map" && row.record_version) {
      const reason = (window.prompt("Why is this assignment ending?") || "").trim();
      if (!reason) { deleteGate.current = false; return; }
      query = `?reason=${encodeURIComponent(reason)}`;
    }
    try { await api.delete(`${mod.endpoint}/records/${row.id}${query}`, config); if (current()) await load(); }
    catch { if (current()) editor.setError("Deletion could not be confirmed. Refresh the list before trying again."); }
    finally { if (current()) deleteGate.current = false; }
  };
  const Icon = mod.icon;
  return <Card hover={false} className="!bg-equine-card/80">
    <div className="flex items-center gap-3 mb-4"><Icon className="w-5 h-5 text-equine-lilac" /><div><div className="font-display text-xl">{mod.title}</div><div className="text-xs">{loaded ? `${rows.length} saved` : "Saved records unavailable"}</div></div></div>
    <OperationalRecoveryStatus editor={editor} />
    <fieldset disabled={editor.disabled}>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3 mb-4">
        {mod.fields.map(field => field.kind === "select" ? <Select key={field.key} label={field.label} value={form[field.key] ?? ""}
          onChange={value => { setForm(current => ({ ...current, [field.key]: value })); onAnyChange?.(); }}
          options={field.opts.map(opt => ({ v: opt, l: opt.replace(/_/g, " ") }))} testid={`${mod.key}-${field.key}`} />
          : <Field key={field.key} label={field.label} type={field.type === "number" ? "text" : field.type} inputMode={field.type === "number" ? "decimal" : undefined}
            value={form[field.key] ?? ""} onChange={value => { setForm(current => ({ ...current, [field.key]: value })); onAnyChange?.(); }} placeholder={field.placeholder} testid={`${mod.key}-${field.key}`} />)}
      </div>
      <button type="button" onClick={createRecord} disabled={editor.disabled} data-testid={`${mod.key}-quick-add`} className="btn-primary inline-flex items-center gap-2 mb-4"><Plus className="w-4 h-4" />{editor.busy ? "Adding…" : "Add"}</button>
    </fieldset>
    <div className="space-y-2">{loaded && !rows.length && <p className="text-sm">No records yet.</p>}{rows.slice(0, 4).map(row => <div key={row.id} className="flex items-center justify-between py-2.5 px-3 rounded-lg bg-equine-soft border border-equine-graphite/40">
      <div className="text-sm truncate">{mod.display(row.data || {})}</div>
      <button type="button" disabled={editor.disabled} onClick={() => removeRecord(row)} data-testid={`${mod.key}-remove-${row.id}`} className="p-1.5" aria-label="Delete saved record"><Trash2 className="w-4 h-4" /></button>
    </div>)}</div>
  </Card>;
}

function LocationShareEditor({ onAnyChange }) {
  const [form, setForm] = useState({ title: "", note: "" });
  const [share, setShare] = useState(null);
  const [baseVersion, setBaseVersion] = useState(null);
  const [currentSource, setCurrentSource] = useState(null);
  const baseline = useRef({ title: "", note: "" });
  const loadRef = useRef(null);
  const editor = useOperationalRecovery({ adapter: "onboarding_operations", subjectId: "location-share", action: "location-share",
    form, setForm, emptyForm: baseline.current, baseVersion, setBaseVersion, enabled: Boolean(baseVersion), label: "Location board sharing details",
    onRestore: () => setCurrentSource(null),
    onLock: () => { baseline.current = { title: "", note: "" }; setForm(baseline.current); setShare(null); setBaseVersion(null); setCurrentSource(null); },
    onSuccess: async () => { await loadRef.current?.(); toast.success("Sharing preference saved"); },
  });
  const { capture, requestConfig } = editor;
  const load = useCallback(async () => {
    const current = capture();
    try { const { data } = await api.get("/onboarding/sources/location-share", requestConfig);
      if (current()) { setShare(data.data); baseline.current = { title: data.data?.title || "Barn Location Board", note: data.data?.note || "" }; setForm(baseline.current); setBaseVersion(data.source_version); }
    } catch { if (current()) editor.setError("Location board settings could not be loaded."); }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [capture, requestConfig]);
  loadRef.current = load;
  useEffect(() => { load(); }, [load]);
  const saveShare = (enabled) => editor.submit({ ...form, enabled });
  const reviewSource = async () => {
    const current = capture();
    try { const { data } = await api.get("/onboarding/sources/location-share", requestConfig); if (current()) setCurrentSource(data); }
    catch { if (current()) editor.setError("Current sharing values could not be loaded."); }
  };
  return <Card hover={false} className="!bg-equine-soft mb-5 border-equine-steel/40">
    <OperationalRecoveryStatus editor={editor} />
    <fieldset disabled={editor.disabled || !baseVersion} className="space-y-3">
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <Field label="Share title" value={form.title} onChange={value => { setForm(current => ({ ...current, title: value })); onAnyChange?.(); }} testid="location-share-title" />
        <Field label="Share note" value={form.note} onChange={value => { setForm(current => ({ ...current, note: value })); onAnyChange?.(); }} testid="location-share-note" />
      </div>
      <p className="text-sm">Restoring these details does not share the board. Choose its visibility when you are ready.</p>
      <div className="flex gap-2"><button type="button" onClick={() => saveShare(false)} data-testid="location-share-disable" className="btn-secondary">Private</button><button type="button" onClick={() => saveShare(true)} data-testid="location-share-enable" className="btn-primary">Share board</button></div>
      <button type="button" className="btn-secondary" onClick={reviewSource}>Review current sharing values</button>
    </fieldset>
    {share && <p className="text-xs mt-3">Current saved status: {share.enabled ? "shared" : "private"} · {share.share_path || "/barn-locations"}</p>}
    {currentSource && <div className="border rounded p-3 space-y-2"><p>Current saved board: {currentSource.data?.title} · {currentSource.data?.enabled ? "shared" : "private"}</p><p className="whitespace-pre-wrap break-words">{currentSource.data?.note}</p>
      <button type="button" disabled={editor.disabled} className="btn-secondary" onClick={async () => {
        const current = capture();
        try { await editor.recovery.preserve({ form, baseVersion: currentSource.source_version, pendingCreate: null }); if (current()) { setBaseVersion(currentSource.source_version); setCurrentSource(null); } }
        catch (error) { if (current()) editor.setError(error.message); }
      }}>Keep my edits against this version</button>
      <p className="text-xs">Then choose Private or Share board to save. This review does not change visibility.</p>
    </div>}
  </Card>;
}

export default function OperationsSetupStep({ onAnyChange }) {
  return <div data-testid="step-operations_setup">
    <p className="text-sm mb-5">Set up the operational boards used by staff, trainers and horse owners.</p>
    <LocationShareEditor onAnyChange={onAnyChange} />
    <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">{QUICK_MODULES.map(mod => <QuickModuleEditor key={mod.key} mod={mod} onAnyChange={onAnyChange} />)}</div>
  </div>;
}
