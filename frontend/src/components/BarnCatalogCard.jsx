import React, { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { api, money } from "../lib/api";
import useFinanceEditor from "../hooks/useFinanceEditor";
import FinanceRecovery from "./FinanceRecovery";
import { Card, StatusPill } from "./Primitives";

// Barn service catalogue (approved 27 Sep 2026): what the barn sells, by name,
// with a price and a billing kind. Monthly items attach to an owner or horse
// as a recurring charge; per-occurrence items are picked onto an invoice.
// A price change applies to invoices generated from now on.
export const KIND_LABEL = { recurring: "Monthly", per_occurrence: "Per occurrence" };

export default function BarnCatalogCard({ onChange }) {
  const [items, setItems] = useState(null);
  const [draft, setDraft] = useState({ description: "", unit_amount: "", billing_kind: "recurring", board: false });
  const [editing, setEditing] = useState({});
  const [busy, setBusy] = useState(false);
  const privateForm = useMemo(() => ({ draft, editing }), [draft, editing]);
  const editor = useFinanceEditor({ adapter: "finance_catalog", form: privateForm,
    emptyForm: { draft: { description: "", unit_amount: "", billing_kind: "recurring", board: false }, editing: {} },
    setForm: (value) => { setDraft(value.draft); setEditing(value.editing); }, label: "Services and prices", retainOnSuccess: () => true,
    onLock: () => setItems(null), onSuccess: () => after() });

  const { capture, requestConfig, setError: setRecoveryError } = editor;
  const load = useCallback(() => { const current = capture(); return api.get("/billing/catalog?include_inactive=true", requestConfig)
    .then((r) => { if (current()) setItems(Array.isArray(r.data) ? r.data : []); })
    .catch(() => { if (current()) setRecoveryError("The catalogue could not be loaded."); }); }, [capture, requestConfig, setRecoveryError]);
  useEffect(() => { load(); }, [load]);

  const after = async () => { await load(); onChange?.(); };
  const fail = (err, fallback) => toast.error(err?.response?.data?.detail || fallback);

  const add = async (e) => {
    e.preventDefault();
    if (!draft.description.trim() || !/^\d+(?:\.\d{1,2})?$/.test(draft.unit_amount) || !(Number(draft.unit_amount) > 0)) { toast.error("Give the item a name and a price."); return; }
    setBusy(true);
    try {
      const isBoard = draft.board && draft.billing_kind === "recurring";
      const result = await editor.execute("create", { payload: { description: draft.description.trim(), unit_amount: Number(draft.unit_amount), billing_kind: draft.billing_kind, ...(isBoard ? { category: "board" } : {}) } });
      if (!result) return;
      toast.success(`${draft.description.trim()} added to the catalogue`);
      setDraft({ description: "", unit_amount: "", billing_kind: draft.billing_kind, board: draft.board });
      await after();
    } catch (err) { fail(err, "Could not add the item."); } finally { setBusy(false); }
  };

  const savePrice = async (item) => {
    const value = Number(editing[item.id]);
    if (!/^\d+(?:\.\d{1,2})?$/.test(editing[item.id]) || !(value > 0)) { toast.error("Enter a price above zero."); return; }
    try {
      if (!await editor.execute("update", { target_id: item.id, payload: { unit_amount: value } })) return;
      toast.success(`${item.description} is now ${money(value)}. Invoices generated from now on use the new price.`);
      setEditing((e) => { const n = { ...e }; delete n[item.id]; return n; });
      await after();
    } catch (err) { fail(err, "Could not change the price."); }
  };

  const setActive = async (item, active) => {
    try {
      if (!await editor.execute("update", { target_id: item.id, payload: { active } })) return;
      toast.success(active ? `${item.description} restored` : `${item.description} retired. Existing charges keep their stored price.`);
      await after();
    } catch (err) { fail(err, "Could not update the item."); }
  };

  const input = "bg-equine-soft border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink placeholder:text-equine-inkMuted outline-none text-[13.5px] min-h-[40px]";
  if (editor.locked) return <p>Protected price inputs are locked. Reopen after signing in.</p>;
  return (
    <Card className="mb-8" data-testid="barn-catalog">
      <h2 className="font-display text-2xl mb-1">Services &amp; prices</h2>
      <FinanceRecovery editor={editor} />
      <fieldset disabled={editor.disabled}>
      <div className="text-[12.5px] text-equine-inkMuted mb-4">What this barn bills for. Owners see these names on their invoices.</div>

      {items === null && <div className="text-[13px] text-equine-inkMuted py-4">Loading…</div>}
      {items !== null && items.length === 0 && <div className="text-[13px] text-equine-inkMuted py-4" data-testid="barn-catalog-empty">Nothing in the catalogue yet. Add board, blanketing, turnout and the things you bill per occurrence.</div>}
      {(items || []).map((item) => (
        <div key={item.id} className="hairline py-3 flex items-center gap-3 flex-wrap" data-testid={`catalog-row-${item.id}`}>
          <div className={`flex-1 min-w-[160px] ${item.active ? "text-equine-ink" : "text-equine-inkMuted line-through"}`}>{item.description}</div>
          <StatusPill tone={item.billing_kind === "recurring" ? "info" : "brass"}>{KIND_LABEL[item.billing_kind] || item.billing_kind}</StatusPill>
          {item.category === "board" && <StatusPill tone="success" data-testid={`catalog-board-${item.id}`}>Board level</StatusPill>}
          {editing[item.id] !== undefined ? (
            <>
              <input type="text" inputMode="decimal" value={editing[item.id]} onChange={(e) => setEditing({ ...editing, [item.id]: e.target.value })} className={`${input} w-28`} aria-label={`New price for ${item.description}`} data-testid={`catalog-price-input-${item.id}`} />
              <button type="button" className="btn-primary !py-1.5 !px-3 text-[12.5px]" onClick={() => savePrice(item)} data-testid={`catalog-price-save-${item.id}`}>Save</button>
              <button type="button" className="text-[12.5px] text-equine-inkMuted underline" onClick={() => setEditing((e) => { const n = { ...e }; delete n[item.id]; return n; })}>Cancel</button>
            </>
          ) : (
            <>
              <div className="font-display text-xl w-24 text-right">{money(item.unit_amount)}</div>
              {item.active && <button type="button" className="btn-secondary !py-1.5 !px-3 text-[12.5px]" onClick={() => setEditing({ ...editing, [item.id]: String(item.unit_amount) })} data-testid={`catalog-price-edit-${item.id}`}>Change price</button>}
            </>
          )}
          <button type="button" className="text-[12.5px] text-equine-inkMuted underline" onClick={() => setActive(item, !item.active)} data-testid={`catalog-toggle-${item.id}`}>{item.active ? "Retire" : "Restore"}</button>
        </div>
      ))}

      <form onSubmit={add} className="mt-4 flex items-center gap-2 flex-wrap" data-testid="catalog-add-form">
        <input value={draft.description} onChange={(e) => setDraft({ ...draft, description: e.target.value })} placeholder="Name (e.g. Stall board, Blanketing)" className={`${input} flex-1 min-w-[200px]`} data-testid="catalog-add-name" />
        <input type="text" inputMode="decimal" value={draft.unit_amount} onChange={(e) => setDraft({ ...draft, unit_amount: e.target.value })} placeholder="Price (USD)" className={`${input} w-32`} data-testid="catalog-add-price" />
        <select value={draft.billing_kind} onChange={(e) => setDraft({ ...draft, billing_kind: e.target.value })} className={input} aria-label="Billing kind" data-testid="catalog-add-kind">
          <option value="recurring">Monthly</option>
          <option value="per_occurrence">Per occurrence</option>
        </select>
        {draft.billing_kind === "recurring" && (
          <label className="flex items-center gap-2 text-[12.5px] text-equine-inkMuted cursor-pointer">
            <input type="checkbox" checked={draft.board} onChange={(e) => setDraft({ ...draft, board: e.target.checked })} data-testid="catalog-add-board" />
            Board level (stall, pasture, dry lot)
          </label>
        )}
        <button type="submit" disabled={busy} className="btn-primary text-[12.5px] disabled:opacity-50" data-testid="catalog-add-submit">Add to catalogue</button>
      </form>
      </fieldset>
    </Card>
  );
}
