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
import { refusal } from "../../lib/providerVisits";

// FF-05-R002-A, words approved 27 Dec (card Q28 A1 and A2): each named feed reads "{amount} lb {type}" or
// "{type}, amount not set"; an amount with no type keeps the feed's own word.
const feedPart = (amount, name, kind) => isSetFeedAmount(amount) ? `${amount} lb ${name || kind}` : name ? `${name}, amount not set` : null;
const feedAmountNotSet = (r) => ["hay", "grain"].some(kind => r[`${kind}_type`] && !isSetFeedAmount(r[`${kind}_lbs`]));
// FF-05-R002-A2, words approved 27 Dec (card Q29 A8 to A10): Add Amount fills in only a named feed's missing amount.
const AMOUNT_FIELDS = [["hay_lbs", "Hay (lbs)"], ["grain_lbs", "Grain (lbs)"]];
const missingAmounts = (r) => AMOUNT_FIELDS.filter(([key]) => r[key.replace("_lbs", "_type")] && !isSetFeedAmount(r[key]));
const AMOUNT_SAVED = "Amount saved. It shows on this meal's feed tasks from the next feeding.";
// A save that stopped part way leaves the meal "amount not set" with the amounts it was carrying; the form opens with
// them, and saving any amount finishes it (G-174, card Q56 decision 4 and E6).
const AMOUNT_FILL = "amount_fill_pending";
const AMOUNT_STOPPED = "A save of this amount stopped part way. Save the amount you want to finish it.";
// G-174, words approved 28 Dec (card Q56 E1 to E5): Change Amount changes a set amount, only on a meal fully saved
// (decision 5). A change that stopped part way leaves the meal's amount as it was, marked, and saving finishes it.
const AMOUNT_CHANGE = "amount_change_pending";
const setAmounts = (r) => r[AMOUNT_FILL] ? [] : AMOUNT_FIELDS.filter(([key]) => r[key.replace("_lbs", "_type")] && isSetFeedAmount(r[key]));
const CHANGE_NOTE = "Horses on this meal change to the new amount, except a horse with its own amount. Feed tasks change from the next feeding.";
const AMOUNT_CHANGED = "Amount changed. It shows on this meal's feed tasks from the next feeding.";
// The amount typed is the one the form showed; a blank is never the same.
const same = (typed, shown) => {
  const value = String(typed ?? "").trim();
  return value !== "" && Number(value) === shown;
};
// A field that differs from the amount the form showed, a blank one included; or one a change that stopped part way is
// carrying.
const changes = (r, key, typed, shown) => Boolean(r[AMOUNT_CHANGE]?.[key]) || !same(typed, shown);
// The server's words, or the client's own for a request it never sent or refused on its return; never a transport message.
const amountFailure = (failure) => refusal(failure, null)
  || ((failure?.notSent || failure?.refusedOnReturn) && typeof failure.message === "string" && failure.message)
  || "That could not be saved. Try again.";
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
    amounts: missingAmounts,
    changeAmounts: setAmounts,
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
  const [amountFor, setAmountFor] = useState(null);
  const [amountMode, setAmountMode] = useState("add");   // "change" for Change Amount (G-174)
  const [amountForm, setAmountForm] = useState({});
  const [amountShown, setAmountShown] = useState({});   // each amount as Change Amount's form showed it (G-174)
  const [amountError, setAmountError] = useState("");
  const [amountBusy, setAmountBusy] = useState(false);
  const amountGate = useRef(false);
  const amountFormRef = useRef(null);
  const amountRefocus = useRef(false);   // set by a refusal from the server, while the form was disabled
  const amountReturn = useRef(null);
  const editor = useOperationalRecovery({ adapter: "onboarding_crud", subjectId: kind, action: kind,
    form, setForm, emptyForm: {}, label: cfg.desc, enabled: kind !== "schedules",
    onLock: () => { setItems([]); setLoaded(false); setAmountFor(null); }, onSuccess: async () => { await loadRef.current?.(); toast.success("Added"); },
  });
  const { capture, requestConfig } = editor;
  const load = useCallback(async () => {
    const current = capture();
    try { const r = await api.get(cfg.endpoint, requestConfig); if (current()) { setItems(r.data); setLoaded(true); } return r.data; }
    catch { if (current()) { setLoaded(false); editor.setError("The current list could not be loaded."); } return null; }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cfg.endpoint, capture, requestConfig]);
  loadRef.current = load;
  useEffect(() => { load(); }, [load]);
  // Opening the amount form moves focus to its first field; closing it gives focus back to the row's Add Amount, or to
  // the row's next control once its amount is saved and Add Amount has gone.
  useEffect(() => {
    if (amountFor) { amountFormRef.current?.querySelector("input")?.focus(); return; }
    const back = amountReturn.current; amountReturn.current = null;
    const to = back?.map(id => document.querySelector(`[data-testid="${id}"]`)).find(Boolean);
    to?.focus();
  }, [amountFor]);
  // After the server refuses a save, the form, disabled while it saved, gives focus back to its first field. A check on
  // this screen leaves focus where the person is typing.
  useEffect(() => {
    if (!amountFor || !amountError || amountBusy || !amountRefocus.current) return;
    amountRefocus.current = false;
    amountFormRef.current?.querySelector("input")?.focus();
  }, [amountFor, amountError, amountBusy]);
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
  // The amounts a save that stopped part way is carrying to this meal: the only ones it may take until that save finishes.
  const carriedAmounts = (it) => {
    const carried = it[AMOUNT_FILL] || {};
    return Object.fromEntries(cfg.amounts(it).filter(([key]) => carried[key] != null).map(([key]) => [key, String(carried[key])]));
  };
  const openAmount = (it) => {
    setAmountFor(it.id); setAmountMode("add"); setAmountError(""); amountRefocus.current = false;
    setAmountForm(carriedAmounts(it));
  };
  // Change Amount's form opens filled in with each set amount (card Q56 E2), which it keeps as the amounts it showed.
  const openChange = (it) => {
    setAmountFor(it.id); setAmountMode("change"); setAmountError(""); amountRefocus.current = false;
    const shown = Object.fromEntries(cfg.changeAmounts(it).map(([key]) => [key, it[key]]));
    setAmountShown(shown);
    setAmountForm(Object.fromEntries(Object.entries(shown).map(([key, amount]) => [key, String(amount)])));
  };
  const formFields = (it) => (amountMode === "change" ? cfg.changeAmounts?.(it) : cfg.amounts?.(it)) || [];
  const closeAmount = (it) => {
    const buttons = [`${kind}-add-amount-${it.id}`, `${kind}-change-amount-${it.id}`];
    amountReturn.current = [...(amountMode === "change" ? buttons.reverse() : buttons), `${kind}-remove-${it.id}`];
    setAmountFor(null);
  };
  // Save Amount stays off until a field differs from the amount shown (Change Amount), or one is filled in (Add Amount).
  const amountReady = (it) => amountMode === "change"
    ? cfg.changeAmounts(it).some(([key]) => changes(it, key, amountForm[key], amountShown[key]))
    : cfg.amounts(it).some(([key]) => String(amountForm[key] ?? "").trim());
  const saveAmount = async (e, it) => {
    e.preventDefault();
    if (amountGate.current || editor.disabled) return;
    const changing = amountMode === "change";
    const payload = {};
    for (const [key, label] of formFields(it)) {
      const value = String(amountForm[key] ?? "").trim();
      if (changing && !value) { setAmountError(`${label} must be more than 0.`); return; }   // card Q56 E5
      if (!value) continue;   // a field left blank is not sent, so that amount stays not set
      if (!Number.isFinite(Number(value))) { setAmountError(`${label} must be a number`); return; }
      // Card Q28 A3's words, or Q56 E5's for a set amount, which cannot be cleared; the server refuses the same.
      if (Number(value) <= 0) { setAmountError(changing ? `${label} must be more than 0.` : `${label} must be more than 0. Leave it blank if you don't know the amount yet.`); return; }
      if (changing && !changes(it, key, value, amountShown[key])) continue;   // the amount as shown is not sent
      payload[key] = Number(value);
    }
    if (!Object.keys(payload).length) return;
    // Change Amount sends each amount as its form showed it, so a meal changed since then is refused.
    const shown = amountShown;
    const body = changing ? { ...payload, shown: Object.fromEntries(Object.keys(payload).map(key => [key, shown[key]])) } : payload;
    amountGate.current = true; setAmountBusy(true); setAmountError(""); const current = capture();
    try {
      await api.put(`${cfg.endpoint}/${it.id}/${changing ? "amount-change" : "amounts"}`, body, requestConfig);
      if (!current()) return;
      toast.success(changing ? AMOUNT_CHANGED : AMOUNT_SAVED);
      await load();
      if (current()) { setAmountForm({}); closeAmount(it); }
    } catch (failure) {   // saving again is safe: it finishes a save that stopped part way
      if (!current()) return;
      const message = amountFailure(failure);
      amountRefocus.current = true; setAmountError(message);
      if (failure?.response?.status === 409) {   // the meal changed: the list shows it as it is now
        const list = await load();               // a list that could not be read keeps the form and what was typed
        const now = list?.find?.(row => row.id === it.id);
        // The form stays, with what was typed, while its meal still has an amount it can save.
        if (current() && list && !(now && formFields(now).length)) { closeAmount(it); toast.error(message); }
        else if (current() && changing && now) {
          // Change Amount's form then shows the meal as it is: an amount nobody changed takes the meal's, what was
          // typed stays, and saving again changes the meal from the amounts it has now.
          setAmountForm(typed => Object.fromEntries(cfg.changeAmounts(now).map(([key]) => [key,
            typed[key] == null || same(typed[key], shown[key]) ? String(now[key]) : typed[key]])));
          setAmountShown(Object.fromEntries(cfg.changeAmounts(now).map(([key]) => [key, now[key]])));
        }
      }
    } finally { if (current()) { amountGate.current = false; setAmountBusy(false); } }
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
          <React.Fragment key={it.id}>
          <div className="flex items-center justify-between gap-3 py-3 px-4 rounded-lg bg-equine-soft border border-equine-graphite/40">
            <div id={`${kind}-row-${it.id}`} className={`text-[15px] text-equine-inkMuted${cfg.keepCase ? "" : " capitalize"}`}>{cfg.display(it)}</div>
            <div className="flex items-center gap-2 shrink-0">
              {cfg.amounts?.(it).length > 0 && amountFor !== it.id && (
                <button type="button" disabled={editor.disabled || amountBusy} onClick={() => openAmount(it)}
                  aria-describedby={`${kind}-row-${it.id}`}
                  className="btn-secondary min-h-[44px]" data-testid={`${kind}-add-amount-${it.id}`}>Add Amount</button>
              )}
              {cfg.changeAmounts?.(it).length > 0 && amountFor !== it.id && (
                <button type="button" disabled={editor.disabled || amountBusy} onClick={() => openChange(it)}
                  aria-describedby={`${kind}-row-${it.id}`}
                  className="btn-secondary min-h-[44px]" data-testid={`${kind}-change-amount-${it.id}`}>Change Amount</button>
              )}
              <button
                disabled={editor.disabled}
                onClick={() => remove(it.id)}
                data-testid={`${kind}-remove-${it.id}`}
                className="text-equine-inkMuted hover:text-equine-clay p-1.5 rounded"
              >
                <Trash2 className="w-4 h-4" />
              </button>
            </div>
          </div>
          {amountFor === it.id && formFields(it).length > 0 && (
            <form ref={amountFormRef} onSubmit={(e) => saveAmount(e, it)}
              className="p-4 rounded-lg border border-equine-graphite/40" data-testid={`${kind}-amount-form-${it.id}`}>
              <fieldset disabled={editor.disabled || amountBusy} aria-labelledby={`${kind}-row-${it.id}`}
                className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {formFields(it).map(([key, label]) => (
                  <Field key={key} label={label} type="text" inputMode="decimal" value={amountForm[key] ?? ""}
                    onChange={(v) => setAmountForm(current => ({ ...current, [key]: v }))} testid={`${kind}-amount-${key}`} />
                ))}
                {amountMode === "change"
                  ? <p className="md:col-span-2 text-sm text-equine-inkMuted" data-testid={`${kind}-amount-note`}>{CHANGE_NOTE}</p>
                  : it[AMOUNT_FILL] && <p className="md:col-span-2 text-sm text-equine-inkMuted" data-testid={`${kind}-amount-note`}>{AMOUNT_STOPPED}</p>}
                <div className="md:col-span-2 flex flex-wrap gap-2">
                  <button type="submit" disabled={!amountReady(it)} className="btn-primary min-h-[44px]" data-testid={`${kind}-save-amount`}>Save Amount</button>
                  <button type="button" onClick={() => closeAmount(it)} className="btn-secondary min-h-[44px]" data-testid={`${kind}-cancel-amount`}>Cancel</button>
                </div>
              </fieldset>
              {amountError && <p role="alert" className="mt-2 text-sm text-equine-clay">{amountError}</p>}
            </form>
          )}
          </React.Fragment>
        ))}
      </div>
      {loaded && cfg.note?.(items) && <p className="mt-2 text-sm text-equine-inkMuted" data-testid={`${kind}-note`}>{cfg.note(items)}</p>}
    </div>
  );
};

export default CrudStep;
