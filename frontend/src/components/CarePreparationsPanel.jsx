import React, { useCallback, useEffect, useState } from "react";
import { api, fmtDateTime } from "../lib/api";

// FF-09-R002: what barn staff made ready for one horse (core/care_preparations.py), in the horse's Feed tab. Mounted
// only where CARE_PREPARATION_ENABLED is on: the horse's list answers 404 otherwise, and then this panel shows nothing.
// A preparation is its own record: it never completes a feed task, never records that anything was given and never
// changes the care plan. Medication preparation is held on the server, so it is not offered here.
export const PREPARATION_ROLES = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"];
const KINDS = { hay: "Hay", feed: "Feed", supplement: "Supplement", water: "Water", other: "Other" };
const OUTCOMES = { prepared: "Prepared", partial: "Partly prepared", not_prepared: "Not prepared" };
const CHECKS = { pass: "Passed", fail: "Failed", not_applicable: "Not applicable" };

const button = "min-h-11 text-[11px] tracking-[0.18em] uppercase border border-equine-silver/20 text-equine-inkMuted hover:text-equine-ink hover:bg-equine-silver/10 px-4 py-2 rounded disabled:opacity-40";
const input = "w-full rounded bg-equine-black/40 border border-equine-silver/20 p-2 text-[13px] text-equine-inkMuted";
const card = "rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4";

const errorText = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return fallback;   // a field the server refused: the form says what it needs
  return detail?.message || fallback;
};
const newOperation = () => `prep-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const localNow = () => {
  const d = new Date();
  d.setMinutes(d.getMinutes() - d.getTimezoneOffset());
  return d.toISOString().slice(0, 16);
};
const blankItem = () => ({ kind: "hay", item: "", quantity: "", unit: "" });
const blankForm = () => ({ outcome: "prepared", reason: "", items: [blankItem()], checklist: [], prepared_at: localNow() });

function itemWords(i) {
  return `${KINDS[i.kind] || i.kind}: ${i.item}, ${i.quantity} ${i.unit}`;
}

function PreparationForm({ horseId, onSaved, onCancel }) {
  const [form, setFormState] = useState(blankForm);
  const [operation, setOperation] = useState(newOperation);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  // A change to the details is a new record; the same details sent again after a lost answer are the same one.
  const setForm = (next) => { setFormState(next); setOperation(newOperation()); };
  const setItem = (i, k, v) => setForm({ ...form, items: form.items.map((row, j) => (j === i ? { ...row, [k]: v } : row)) });
  const setCheck = (i, k, v) => setForm({ ...form, checklist: form.checklist.map((row, j) => (j === i ? { ...row, [k]: v } : row)) });
  const needsItems = form.outcome !== "not_prepared";
  const needsReason = form.outcome !== "prepared";
  const items = needsItems ? form.items : [];
  const itemsOk = !needsItems || (items.length > 0
    && items.every((i) => i.item.trim() && i.unit.trim() && Number(i.quantity) > 0 && Number(i.quantity) <= 100000));
  const ready = itemsOk && (!needsReason || form.reason.trim()) && form.prepared_at
    && form.checklist.every((c) => c.item.trim());
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setError(null);
    try {
      await api.post("/care-preparations", {
        operation_id: operation, horse_id: horseId, outcome: form.outcome,
        reason: needsReason ? form.reason.trim() || null : null,   // a reason typed, then hidden, is not sent
        items: items.map((i) => ({ kind: i.kind, item: i.item.trim(), quantity: Number(i.quantity), unit: i.unit.trim() })),
        checklist: form.checklist.map((c) => ({ item: c.item.trim(), result: c.result })),
        prepared_at: new Date(form.prepared_at).toISOString(),
      });
      setFormState(blankForm()); setOperation(newOperation());
      onSaved();
    } catch (err) {
      setError(errorText(err, "The preparation could not be saved. Check each line and try again."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className={`${card} grid gap-3 text-[13px] text-equine-inkMuted`} data-testid="care-prep-form"
      aria-label="Record a preparation">
      <label className="grid gap-1">How it went
        <select className={input} value={form.outcome} onChange={(e) => setForm({ ...form, outcome: e.target.value })}
          data-testid="care-prep-outcome">
          {Object.entries(OUTCOMES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </label>
      {needsItems ? (
        <fieldset className="grid gap-2">
          <legend>What was made ready</legend>
          {form.items.map((row, i) => (
            <div key={i} className="grid grid-cols-2 sm:grid-cols-5 gap-2" data-testid={`care-prep-item-${i}`}>
              <select className={input} value={row.kind} onChange={(e) => setItem(i, "kind", e.target.value)} aria-label="Kind">
                {Object.entries(KINDS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
              <input className={`${input} sm:col-span-2`} value={row.item} onChange={(e) => setItem(i, "item", e.target.value)}
                maxLength={120} aria-label="Item" placeholder="Item" />
              <input className={input} type="number" min="0" max="100000" step="any" value={row.quantity}
                onChange={(e) => setItem(i, "quantity", e.target.value)} aria-label="Amount" placeholder="Amount" />
              <input className={input} value={row.unit} onChange={(e) => setItem(i, "unit", e.target.value)} maxLength={32}
                aria-label="Unit" placeholder="Unit" />
            </div>
          ))}
          <div className="flex flex-wrap gap-2">
            {form.items.length < 20 ? (
              <button type="button" className={button} onClick={() => setForm({ ...form, items: [...form.items, blankItem()] })}>Add an item</button>
            ) : null}
            {form.items.length > 1 ? (
              <button type="button" className={button} onClick={() => setForm({ ...form, items: form.items.slice(0, -1) })}>Remove the last item</button>
            ) : null}
          </div>
        </fieldset>
      ) : null}
      <fieldset className="grid gap-2">
        <legend>Checks (optional)</legend>
        {form.checklist.map((row, i) => (
          <div key={i} className="grid grid-cols-3 gap-2" data-testid={`care-prep-check-${i}`}>
            <input className={`${input} col-span-2`} value={row.item} onChange={(e) => setCheck(i, "item", e.target.value)}
              maxLength={120} aria-label="Check" placeholder="What was checked" />
            <select className={input} value={row.result} onChange={(e) => setCheck(i, "result", e.target.value)} aria-label="Result">
              {Object.entries(CHECKS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <button type="button" className={`${button} col-span-3 sm:col-span-1`} aria-label={`Remove check ${i + 1}`}
              onClick={() => setForm({ ...form, checklist: form.checklist.filter((_, j) => j !== i) })}>Remove</button>
          </div>
        ))}
        {form.checklist.length < 30 ? (
          <div><button type="button" className={button}
            onClick={() => setForm({ ...form, checklist: [...form.checklist, { item: "", result: "pass" }] })}>Add a check</button></div>
        ) : null}
      </fieldset>
      {needsReason ? (
        <label className="grid gap-1">Why
          <textarea className={input} value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })}
            maxLength={500} required data-testid="care-prep-reason" />
        </label>
      ) : null}
      <label className="grid gap-1">When
        <input type="datetime-local" className={input} value={form.prepared_at}
          onChange={(e) => setForm({ ...form, prepared_at: e.target.value })} required data-testid="care-prep-when" />
      </label>
      {error ? <p role="alert">{error}</p> : null}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className={button} disabled={busy || !ready} data-testid="care-prep-save">Save the preparation</button>
        <button type="button" className={button} onClick={onCancel} disabled={busy} data-testid="care-prep-cancel">Cancel</button>
      </div>
    </form>
  );
}

// merged: the profile was merged into another. The merge moved its preparations to the profile it was merged into
// (core/horse_merge_registry.py), so nothing new is recorded here; anything still listed is shown as it is.
export default function CarePreparationsPanel({ horseId, role, merged = false }) {
  const staff = PREPARATION_ROLES.includes(role);
  // Shown only once the list has been read: a failure before that (a 404 where the switch is off, a refusal, or a
  // server that did not answer) shows nothing, so nothing new appears where preparations are off.
  const [state, setState] = useState({ seen: false, rows: [], error: null });
  const [adding, setAdding] = useState(false);
  const load = useCallback(() => {
    if (!staff) return;
    api.get(`/horses/${horseId}/care-preparations`)
      .then((r) => setState((s) => (Array.isArray(r?.data) ? { seen: true, rows: r.data, error: null } : s)))
      .catch(() => setState((s) => (s.seen ? { ...s, error: "Preparations could not be read again. Reload the page." } : s)));
  }, [horseId, staff]);
  useEffect(() => { load(); }, [load]);
  if (!staff || !state.seen) return null;
  return (
    <section className="mt-6 space-y-3" data-testid="care-prep-panel">
      <h3 className="font-display text-2xl">Preparations</h3>
      <p className="text-[13px] text-equine-inkMuted">
        What was made ready for this horse. A preparation is not feeding: it does not complete a feed task or record that anything was given.
      </p>
      {state.error ? <p role="alert" className="text-equine-inkMuted">{state.error}</p> : null}
      {adding ? <PreparationForm horseId={horseId} onSaved={() => { setAdding(false); load(); }} onCancel={() => setAdding(false)} />
        : merged ? (
          <p className="text-[13px] text-equine-inkMuted" data-testid="care-prep-merged">
            {state.rows.length ? "This profile was merged into another; record new preparations there."
              : "This profile was merged into another. Any preparations it had were moved there, and new ones are recorded there."}
          </p>
        )
          : <div><button type="button" className={button} onClick={() => setAdding(true)} data-testid="care-prep-add">Record a preparation</button></div>}
      {!state.rows.length ? (merged ? null : <p className="text-[13px] text-equine-inkMuted" data-testid="care-prep-empty">No preparations recorded yet.</p>) : (
            <ul className="grid gap-2">
              {state.rows.map((p) => (
                <li key={p.id} className={`${card} grid gap-1 text-[13px] text-equine-inkMuted`} data-testid={`care-prep-${p.id}`}>
                  <div className="text-equine-silver">{OUTCOMES[p.outcome] || p.outcome} · {fmtDateTime(p.prepared_at)} · {p.prepared_by_name || "A team member"}</div>
                  {(p.items || []).map((i, j) => <div key={j}>{itemWords(i)}</div>)}
                  {(p.checklist || []).map((c, j) => <div key={`c${j}`}>Check: {c.item}, {CHECKS[c.result] || c.result}</div>)}
                  {p.reason ? <div>Why: {p.reason}</div> : null}
                </li>
              ))}
            </ul>
      )}
    </section>
  );
}
