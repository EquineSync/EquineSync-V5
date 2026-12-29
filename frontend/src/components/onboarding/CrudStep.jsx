import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../lib/api";
import { stockQuantityLabel, hasLowStockEvidence, parseStockQuantityInput } from "../../lib/inventoryStock";
import { toast } from "sonner";
import { Plus, Trash2 } from "lucide-react";
import { Field, Select } from "./FormPrimitives";
import { CsvImportPanel } from "./RecordsStep";
import useOperationalRecovery from "../../hooks/useOperationalRecovery";
import OperationalRecoveryStatus from "./OperationalRecoveryStatus";
import { isSetFeedAmount } from "../../lib/feedTaskPresentation";

// FF-05-R002-A, words approved 27 Dec (card Q28 A1 and A2): each named feed reads "{amount} lb {type}" or
// "{type}, amount not set"; an amount with no type keeps the feed's own word.
const feedPart = (amount, name, kind) => isSetFeedAmount(amount) ? `${amount} lb ${name || kind}` : name ? `${name}, amount not set` : null;
const feedAmountNotSet = (r) => ["hay", "grain"].some(kind => r[`${kind}_type`] && !isSetFeedAmount(r[`${kind}_lbs`]));
const feedDisplay = (r) => {
  const feeds = [feedPart(r.hay_lbs, r.hay_type, "hay"), feedPart(r.grain_lbs, r.grain_type, "grain")].filter(Boolean);
  return [r.meal, ...(feeds.length ? feeds : ["no hay or grain listed"]), r.supplements].filter(Boolean).join(" · ");
};

/**
 * Generic CRUD step (Locations / Feed templates / Inventory / Schedules).
 * Configuration lives in CRUD_CONFIG below — adding a new step is a
 * matter of declaring fields + a display formatter.
 */
const CRUD_CONFIG = {
  locations: {
    endpoint: "/locations",
    desc: "Add stalls, paddocks, pastures, arenas, tack rooms — every named place that operations depend on.",
    fields: [
      { key: "type", label: "Type", kind: "select",
        opts: ["stall", "paddock", "pasture", "arena", "tack_room", "feed_room", "wash_rack"], required: true },
      { key: "name", label: "Name", placeholder: "Stall 12 / North Pasture", required: true },
      { key: "capacity", label: "Capacity", type: "number" },
      { key: "notes", label: "Notes" },
    ],
    display: (r) => `${r.type.replace("_", " ")} · ${r.name}${r.capacity ? ` · cap ${r.capacity}` : ""}`,
  },
  feed_templates: {
    endpoint: "/feed-templates",
    csvKind: "feed_templates",
    desc: "Standard rations applied across the barn. Per-horse customisations can be added later in each horse profile.",
    fields: [
      { key: "meal", label: "Meal", kind: "select", opts: ["morning", "midday", "evening"], required: true },
      { key: "hay_type", label: "Hay type", placeholder: "Timothy / Alfalfa mix" },
      { key: "hay_lbs", label: "Hay (lbs)", type: "number", positive: true },
      { key: "grain_type", label: "Grain type", placeholder: "Feed or supplement name" },
      { key: "grain_lbs", label: "Grain (lbs)", type: "number", positive: true },
      { key: "supplements", label: "Supplements" },
      { key: "med_timing", label: "Medication timing" },
      { key: "instructions", label: "Instructions" },
    ],
    display: feedDisplay,
    keepCase: true,   // the words show as approved, so "amount not set" is not capitalised
    note: (items) => items.some(feedAmountNotSet) ? "Feeders are told to ask a barn manager before feeding a meal whose amount is not set." : null,
  },
  inventory: {
    endpoint: "/inventory",
    csvKind: "inventory",
    desc: "Track grain, hay, bedding, supplements and medical supplies. Set reorder thresholds for automatic low-stock alerts.",
    fields: [
      { key: "category", label: "Category", kind: "select",
        opts: ["grain", "hay", "bedding", "supplements", "medical", "blankets", "tack", "other"], required: true },
      { key: "name", label: "Item", placeholder: "Feed or supplement name", required: true },
      { key: "quantity", label: "On hand", type: "number" },
      { key: "unit", label: "Unit", placeholder: "lbs / bales / count" },
      { key: "reorder_at", label: "Reorder at", type: "number" },
      { key: "vendor", label: "Vendor" },
      { key: "cost_per_unit", label: "Cost / unit", type: "number" },
    ],
    display: (r) => `${r.category} · ${r.name} · ${stockQuantityLabel(r.quantity, r.unit)}${hasLowStockEvidence(r) ? " · LOW" : ""}`,
  },
  schedules: {
    endpoint: "/recurring-schedules",
    csvKind: "recurring_schedules",
    desc: "Standing routines: turnout rotations, med rounds, blanketing, lesson blocks. These power Today's Tasks.",
    fields: [
      { key: "type", label: "Type", kind: "select",
        opts: ["turnout", "feed", "medication", "blanketing", "lesson_block", "training_ride"], required: true },
      { key: "name", label: "Name", placeholder: "Turnout schedule name", required: true },
      { key: "time", label: "Time", placeholder: "HH:MM" },
      { key: "days_of_week", label: "Days (comma-sep)", placeholder: "mon, tue, wed, thu, fri", kind: "csv" },
      { key: "notes", label: "Notes" },
    ],
    display: (r) => `${r.type.replace("_", " ")} · ${r.name} · ${r.time || ""} · ${(r.days_of_week || []).join("/")}`,
  },
};

const CrudStep = ({ kind, onAnyChange }) => {
  const cfg = CRUD_CONFIG[kind];
  const [items, setItems] = useState([]);
  const [loaded, setLoaded] = useState(false);
  const [form, setForm] = useState({});
  const loadRef = useRef(null);
  const deleteGate = useRef(false);
  const editor = useOperationalRecovery({ adapter: "onboarding_crud", subjectId: kind, action: kind,
    form, setForm, emptyForm: {}, label: cfg.desc, enabled: kind !== "schedules",
    onLock: () => { setItems([]); setLoaded(false); }, onSuccess: async () => { await loadRef.current?.(); toast.success("Added"); },
  });
  const { capture, requestConfig } = editor;
  const load = useCallback(async () => {
    const current = capture();
    try { const r = await api.get(cfg.endpoint, requestConfig); if (current()) { setItems(r.data); setLoaded(true); } }
    catch { if (current()) { setLoaded(false); editor.setError("The current list could not be loaded."); } }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cfg.endpoint, capture, requestConfig]);
  loadRef.current = load;
  useEffect(() => { load(); }, [load]);
  const updateForm = (k, v) => { setForm(current => ({ ...current, [k]: v })); onAnyChange?.(); };
  const submit = async (e) => {
    e.preventDefault();
    const payload = {};
    for (const f of cfg.fields) {
      const value = form[f.key];
      if (f.required && !value?.trim?.()) { editor.setError(`${f.label} is required`); return; }
      if (value === undefined || value === "" || (kind === "inventory" && f.key === "quantity" && String(value).trim() === "")) continue;
      if (kind === "inventory" && f.key === "quantity") {
        try { payload[f.key] = parseStockQuantityInput(value); }
        catch (error) { editor.setError(error.message); return; }
      } else if (f.type === "number") {
        if (!Number.isFinite(Number(value))) { editor.setError(`${f.label} must be a number`); return; }
        // Words approved 27 Dec (card Q28 A3); the server refuses the same, so an older app shows them too.
        if (f.positive && Number(value) <= 0) { editor.setError(`${f.label} must be more than 0. Leave it blank if you don't know the amount yet.`); return; }
        payload[f.key] = Number(value);
      } else payload[f.key] = f.kind === "csv" ? value.split(",").map(s => s.trim()).filter(Boolean) : value;
    }
    await editor.submit(payload);
  };
  const remove = async (id) => {
    if (deleteGate.current || editor.disabled || !window.confirm("Delete this saved record? This does not delete your unfinished form.")) return;
    deleteGate.current = true; const current = capture();
    try { await api.delete(`${cfg.endpoint}/${id}`, requestConfig); if (current()) await load(); }
    catch { if (current()) editor.setError("Deletion could not be confirmed. Refresh the list before trying again."); }
    finally { if (current()) deleteGate.current = false; }
  };
  if (kind === "schedules") return <p>Recurring schedule setup is not available in this release.</p>;

  return (
    <div data-testid={`step-${kind}`}>
      <p className="text-equine-inkMuted text-[15px] mb-5">{cfg.desc}</p>
      {cfg.csvKind && <CsvImportPanel kind={cfg.csvKind} onImported={load} onAnyChange={onAnyChange} />}
      <OperationalRecoveryStatus editor={editor} />
      <form onSubmit={submit} className="mb-6">
        <fieldset disabled={editor.disabled} className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {cfg.fields.map((f) => f.kind === "select" ? (
          <Select
            key={f.key}
            label={f.label}
            value={form[f.key] ?? ""}
            onChange={(v) => updateForm(f.key, v)}
            options={f.opts.map((o) => ({ v: o, l: o.replace("_", " ") }))}
            testid={`${kind}-${f.key}`}
          />
        ) : (
          <Field
            key={f.key}
            label={f.label}
            type={f.type === "number" ? "text" : f.type}
            inputMode={f.type === "number" ? "decimal" : undefined}
            value={form[f.key] ?? ""}
            onChange={(v) => updateForm(f.key, v)}
            placeholder={f.placeholder}
            testid={`${kind}-${f.key}`}
          />
        ))}
        <div className="md:col-span-2">
          <button disabled={editor.disabled} className="btn-primary inline-flex items-center gap-2" data-testid={`${kind}-add`}>
            <Plus className="w-4 h-4" /> {editor.busy ? "Adding…" : "Add"}
          </button>
        </div>
        </fieldset>
      </form>

      <div className="label-eyebrow mb-2">Existing · {loaded ? items.length : "unavailable"}</div>
      <div className="space-y-2">
        {loaded && items.length === 0 && (
          <div className="text-equine-inkMuted text-sm py-4">None yet — add your first above.</div>
        )}
        {items.map((it) => (
          <div key={it.id} className="flex items-center justify-between py-3 px-4 rounded-lg bg-equine-soft border border-equine-graphite/40">
            <div className={`text-[15px] text-equine-inkMuted${cfg.keepCase ? "" : " capitalize"}`}>{cfg.display(it)}</div>
            <button
              disabled={editor.disabled}
              onClick={() => remove(it.id)}
              data-testid={`${kind}-remove-${it.id}`}
              className="text-equine-inkMuted hover:text-equine-clay p-1.5 rounded"
            >
              <Trash2 className="w-4 h-4" />
            </button>
          </div>
        ))}
      </div>
      {loaded && cfg.note?.(items) && <p className="mt-2 text-sm text-equine-inkMuted" data-testid={`${kind}-note`}>{cfg.note(items)}</p>}
    </div>
  );
};

export default CrudStep;
