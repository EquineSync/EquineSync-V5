import React, { useCallback, useEffect, useMemo, useState } from "react";
import BarnZoneMissing from "./BarnZoneMissing";
import { toast } from "sonner";
import { api, money } from "../lib/api";
import { withMergedHorses } from "../lib/ownerNeeded";
import useFinanceEditor from "../hooks/useFinanceEditor";
import FinanceRecovery from "./FinanceRecovery";
import { Card, StatusPill } from "./Primitives";

// Monthly charges from the barn's catalogue (approved 27 Sep 2026). A charge
// stores the catalogue reference, so the monthly run bills the item's current
// price; the generated invoice is numbered, marked sent and the owner is told.
const todayIso = () => new Date().toISOString().slice(0, 10);

export default function BarnRecurringChargesCard({ catalogVersion = 0, onGenerated }) {
  const [charges, setCharges] = useState(null);
  const [payers, setPayers] = useState([]);
  const [horses, setHorses] = useState([]);
  const [catalog, setCatalog] = useState([]);
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState({ owner_id: "", horse_id: "", day_of_month: "1", start_date: todayIso(), due_days: "7" });
  const [picked, setPicked] = useState([]);
  const [busy, setBusy] = useState(false);
  const [settings, setSettings] = useState(null);
  const [moveOpen, setMoveOpen] = useState(false);
  const [move, setMove] = useState({ horse_id: "", to_catalog_item_id: "", effective_date: todayIso() });
  const [movePreview, setMovePreview] = useState(null);

  const privateForm = useMemo(() => ({ form, picked, move, open, moveOpen }), [form, picked, move, open, moveOpen]);
  const editor = useFinanceEditor({ adapter: "finance_recurring", form: privateForm,
    emptyForm: { form: { owner_id: "", horse_id: "", day_of_month: "1", start_date: todayIso(), due_days: "7" }, picked: [], move: { horse_id: "", to_catalog_item_id: "", effective_date: todayIso() }, open: false, moveOpen: false },
    setForm: (value) => { setForm(value.form); setPicked(value.picked); setMove(value.move); setOpen(value.open); setMoveOpen(value.moveOpen); },
    label: "Monthly charges and board moves", retainOnSuccess: () => true, onRestore: () => setMovePreview(null),
    onLock: () => { setCharges(null); setPayers([]); setHorses([]); setCatalog([]); setSettings(null); setMovePreview(null); },
    onSuccess: () => { setMovePreview(null); return load(); } });
  const { capture, requestConfig, setError: setRecoveryError } = editor;
  const load = useCallback(async () => {
    const current = capture();
    try {
      const results = await Promise.all(["/recurring-charges", "/invoices/payers", "/horses", "/billing/settings", "/billing/catalog"].map(path => api.get(path, path === "/horses" ? withMergedHorses(requestConfig) : requestConfig)));
      if (!current()) return;
      setCharges(Array.isArray(results[0].data) ? results[0].data : []);
      setPayers(Array.isArray(results[1].data) ? results[1].data : []);
      setHorses(Array.isArray(results[2].data) ? results[2].data : []);
      setSettings(results[3].data);
      setCatalog(Array.isArray(results[4].data) ? results[4].data : []);
    } catch { if (current()) setRecoveryError("Monthly billing sources are unavailable. Existing inputs are retained."); }
  }, [capture, requestConfig, setRecoveryError]);
  useEffect(() => { load(); }, [load, catalogVersion]);

  const fail = (err, fallback) => toast.error(err?.response?.data?.detail || fallback);
  const owners = payers;
  const payerKey = (p) => p.payer_assignment_id || p.id;
  const selectedPayer = payers.find((p) => payerKey(p) === (form.payer_key || form.owner_id));
  const monthly = catalog.filter((c) => c.billing_kind === "recurring");
  const liveHorses = horses.filter((h) => h.lifecycle_state !== "merged");   // a merged horse is named on its charges, never offered
  const ownerHorses = liveHorses.filter((h) => selectedPayer?.payer_assignment_id ? h.id === selectedPayer.horse_id : form.owner_id && h.owner_id === form.owner_id);
  const names = useMemo(() => ({
    owner: Object.fromEntries(payers.map((p) => [p.id, p.full_name])),
    horse: Object.fromEntries(horses.map((h) => [h.id, h.name])),
    price: Object.fromEntries(catalog.map((c) => [c.id, c])),
  }), [payers, horses, catalog]);

  const lineNow = (li) => {
    const item = names.price[li.catalog_item_id];
    return item && item.active ? { description: item.description, amount: Number(item.unit_amount) * Number(li.quantity || 1) } : { description: li.description || li.label, amount: Number(li.amount) || 0 };
  };

  const create = async (e) => {
    e.preventDefault();
    const items = monthly.filter((c) => picked.includes(c.id)).map((c) => ({ description: c.description, quantity: 1, unit_amount: Number(c.unit_amount), catalog_item_id: c.id }));
    if (!form.owner_id || items.length === 0) { toast.error("Choose a payer and at least one monthly item."); return; }
    if (!/^\d+$/.test(form.day_of_month) || Number(form.day_of_month)<1 || Number(form.day_of_month)>28 || !/^\d+$/.test(form.due_days) || !Number.isSafeInteger(Number(form.due_days))) { toast.error("Enter a bill day from 1 to 28 and whole due days. Your inputs are retained."); return; }
    setBusy(true);
    try {
      if (!await editor.execute("create", { payload: {
        owner_id: form.owner_id, horse_id: form.horse_id || null,
        ...(selectedPayer?.payer_assignment_id ? { payer_assignment_id: selectedPayer.payer_assignment_id,
          payer_assignment_version: selectedPayer.payer_assignment_version, horse_id: selectedPayer.horse_id || null,
          rider_id: selectedPayer.rider_id || null, student_profile_id: selectedPayer.student_profile_id || null,
          billing_agreement_id: selectedPayer.billing_agreement_id } : {}),
        description: items.map((i) => i.description).join(", "), items,
        day_of_month: Number(form.day_of_month), start_date: form.start_date || todayIso(), due_days: Number(form.due_days),
      } })) return;
      toast.success(`Monthly charge set up for ${names.owner[form.owner_id] || "the owner"}`);
      setForm({ owner_id: "", horse_id: "", day_of_month: "1", start_date: todayIso(), due_days: "7" });
      setPicked([]); setOpen(false);
      await load();
    } catch (err) { fail(err, "Could not set up the monthly charge."); } finally { setBusy(false); }
  };

  const stop = async (rc) => {
    try { if (!await editor.execute("stop", { target_id: rc.id, payload: {} })) return; toast.success("Monthly charge stopped. Invoices already issued are unchanged."); await load(); }
    catch (err) { fail(err, "Could not stop the charge."); }
  };

  // Board level moves (approved 27 Sep 2026): preview the single proration
  // line first, then record. The server refuses a future date.
  const boardLevels = catalog.filter((c) => c.category === "board");
  const billableHorses = liveHorses.filter((h) => h.owner_id);
  const moveBody = () => ({ horse_id: move.horse_id, to_catalog_item_id: move.to_catalog_item_id, effective_date: move.effective_date || todayIso() });
  const previewMove = async () => {
    if (!move.horse_id || !move.to_catalog_item_id) { toast.error("Choose a horse and the board level it moved to."); return; }
    try { const current = editor.capture(); const { data } = await api.post("/billing/board-moves/preview", moveBody(), editor.requestConfig); if (current()) setMovePreview(data); }
    catch (err) { setMovePreview(null); fail(err, "Could not preview the move."); }
  };
  const recordMove = async () => {
    setBusy(true);
    try {
      if (!await editor.execute("board_move", { payload: moveBody() })) return;
      toast.success("Board move recorded. Review the invoice and notification records for their current status.");
      setMove({ horse_id: "", to_catalog_item_id: "", effective_date: todayIso() }); setMovePreview(null); setMoveOpen(false);
      await load();
    } catch (err) { fail(err, "Could not record the move."); } finally { setBusy(false); }
  };

  // FD-2026-10-02-41: an option the barn turns on. Off by default; the button
  // keeps working either way.
  const setAuto = async (on) => {
    try {
      if (!await editor.execute("settings", { payload: { auto_generate_monthly: on } })) return;
      toast.success(on ? "Monthly invoices will now generate and send on each charge's bill day." : "Automatic generation is off. Use the button to generate this month's invoices.");
    } catch (err) { fail(err, "Could not change the setting."); }
  };

  const generate = async () => {
    setBusy(true);
    try {
      const result = await editor.execute("generate", { payload: {} });
      if (!result) return;
      const { data } = result;
      const n = data.generated_count || 0;
      toast.success(data.held_count ? `${n} invoices generated; ${data.held_count} charges held for billing responsibility review.` : n === 0 ? "No new invoices generated. Check charge dates and eligibility." : `${n} invoice${n === 1 ? "" : "s"} generated. Review delivery status on each invoice.`);
      onGenerated?.();
    } catch (err) { fail(err, "Could not generate this month's invoices."); } finally { setBusy(false); }
  };

  const input = "w-full bg-equine-soft border border-equine-hairline rounded-lg px-3 py-2.5 text-equine-ink outline-none text-[14px] min-h-[44px]";
  const label = "text-[10.5px] uppercase tracking-[0.22em] text-equine-inkSoft mb-1 block";
  if (editor.locked) return <p>Protected monthly billing inputs are locked. Reopen after signing in.</p>;
  return (
    <Card className="mb-8" data-testid="barn-recurring">
      <FinanceRecovery editor={editor} />
      <fieldset disabled={editor.disabled}>
      <div className="flex items-center justify-between gap-3 flex-wrap mb-1">
        <h2 className="font-display text-2xl">Monthly charges</h2>
        <div className="flex items-center gap-2">
          <button type="button" className="btn-secondary text-[12.5px]" onClick={() => open ? editor.guardLeave(() => setOpen(false)) : setOpen(true)} data-testid="recurring-toggle">{open ? "Close" : "New monthly charge"}</button>
          <button type="button" className="btn-secondary text-[12.5px]" onClick={() => moveOpen ? editor.guardLeave(() => { setMoveOpen(false); setMovePreview(null); }) : setMoveOpen(true)} data-testid="board-move-toggle">{moveOpen ? "Close" : "Move board level"}</button>
          <button type="button" disabled={busy} className="btn-primary text-[12.5px] disabled:opacity-50" onClick={generate} data-testid="recurring-generate">Generate this month&apos;s invoices</button>
        </div>
      </div>
      <div className="text-[12.5px] text-equine-inkMuted mb-4">Each charge bills its catalogue items at their current price. Generating twice in a month creates nothing new.</div>
      {settings?.zone_missing && <BarnZoneMissing canSet />}
      {settings && (
        <label className="flex items-start gap-2 text-[13px] text-equine-ink mb-4 cursor-pointer" data-testid="recurring-auto">
          <input type="checkbox" className="mt-1" checked={!!settings.auto_generate_monthly} onChange={(e) => setAuto(e.target.checked)} data-testid="recurring-auto-toggle" />
          <span>Generate and send automatically on each charge&apos;s bill day
            <span className="block text-[12px] text-equine-inkSoft">{settings.last_auto_run ? `Last automatic run ${String(settings.last_auto_run.at).slice(0, 10)}: ${settings.last_auto_run.generated_count} generated for ${settings.last_auto_run.period}` : "Off unless ticked. Owners are notified as each invoice is generated."}</span>
          </span>
        </label>
      )}

      {moveOpen && (
        <div className="grid grid-cols-1 md:grid-cols-4 gap-3 rounded-xl border border-equine-hairline p-4 mb-4" data-testid="board-move-form">
          <div><span className={label}>Horse</span>
            <select value={move.horse_id} onChange={(e) => { setMove({ ...move, horse_id: e.target.value }); setMovePreview(null); }} className={input} data-testid="board-move-horse">
              <option value="">Horse…</option>
              {billableHorses.map((h) => <option key={h.id} value={h.id}>{h.name}{h.board_level ? ` · ${h.board_level}` : ""}</option>)}
            </select></div>
          <div><span className={label}>Moves to</span>
            <select value={move.to_catalog_item_id} onChange={(e) => { setMove({ ...move, to_catalog_item_id: e.target.value }); setMovePreview(null); }} className={input} data-testid="board-move-level">
              <option value="">Board level…</option>
              {boardLevels.map((c) => <option key={c.id} value={c.id}>{c.description} · {money(c.unit_amount)}</option>)}
            </select>
            {boardLevels.length === 0 && <div className="text-[12px] text-equine-inkSoft mt-1">Mark a Monthly item as a board level under Services &amp; prices first.</div>}</div>
          <div><span className={label}>Moved on</span>
            <input type="date" max={todayIso()} value={move.effective_date} onChange={(e) => { setMove({ ...move, effective_date: e.target.value }); setMovePreview(null); }} className={input} aria-label="Move date" data-testid="board-move-date" /></div>
          <div className="flex items-end gap-2">
            <button type="button" className="btn-secondary text-[12.5px]" onClick={previewMove} data-testid="board-move-preview">Preview</button>
          </div>
          {movePreview && (
            <div className="md:col-span-4 rounded-lg bg-equine-soft/60 border border-equine-hairline px-4 py-3 flex items-center gap-3 flex-wrap" data-testid="board-move-preview-result">
              <div className="flex-1 min-w-[220px] text-[13.5px] text-equine-ink">{movePreview.message}</div>
              <button type="button" disabled={busy} className="btn-primary text-[12.5px] disabled:opacity-50" onClick={recordMove} data-testid="board-move-confirm">Record the move</button>
            </div>
          )}
        </div>
      )}

      {open && (
        <form onSubmit={create} className="grid grid-cols-1 md:grid-cols-4 gap-3 rounded-xl border border-equine-hairline p-4 mb-4" data-testid="recurring-form">
          <div className="md:col-span-2"><span className={label}>Payer</span>
            <select value={form.payer_key || form.owner_id} onChange={(e) => { const payer = payers.find((p) => payerKey(p) === e.target.value); setForm({ ...form, payer_key: e.target.value, owner_id: payer?.id || "", horse_id: payer?.horse_id || "" }); }} className={input} data-testid="recurring-owner">
              <option value="">Payer…</option>
              {owners.map((p) => <option key={payerKey(p)} value={payerKey(p)}>{p.full_name}{p.role === "parent" ? " (parent)" : ""}{p.payer_assignment_id ? ` · ${p.reviewed_terms}` : ""}</option>)}
            </select></div>
          <div className="md:col-span-2"><span className={label}>Horse (optional)</span>
            <select disabled={Boolean(selectedPayer?.payer_assignment_id)} value={form.horse_id} onChange={(e) => setForm({ ...form, horse_id: e.target.value })} className={input} data-testid="recurring-horse">
              <option value="">Horse (optional)</option>
              {ownerHorses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
            </select></div>
          <div className="md:col-span-4"><span className={label}>Monthly items</span>
            {monthly.length === 0 && <div className="text-[12.5px] text-equine-inkSoft">Add a Monthly item under Services &amp; prices first.</div>}
            <div className="flex flex-wrap gap-x-5 gap-y-2">
              {monthly.map((c) => (
                <label key={c.id} className="flex items-center gap-2 text-[13.5px] text-equine-ink cursor-pointer">
                  <input type="checkbox" checked={picked.includes(c.id)} onChange={() => setPicked((p) => (p.includes(c.id) ? p.filter((x) => x !== c.id) : [...p, c.id]))} data-testid={`recurring-item-${c.id}`} />
                  {c.description} <span className="text-equine-inkMuted">{money(c.unit_amount)}</span>
                </label>
              ))}
            </div></div>
          <div><span className={label}>Bill on day</span><input type="text" inputMode="decimal" min="1" max="28" value={form.day_of_month} onChange={(e) => setForm({ ...form, day_of_month: e.target.value })} className={input} aria-label="Day of month" data-testid="recurring-day" /></div>
          <div><span className={label}>Starts</span><input type="date" value={form.start_date} onChange={(e) => setForm({ ...form, start_date: e.target.value })} className={input} aria-label="Start date" data-testid="recurring-start" /></div>
          <div><span className={label}>Due after (days)</span><input type="text" inputMode="decimal" min="0" value={form.due_days} onChange={(e) => setForm({ ...form, due_days: e.target.value })} className={input} aria-label="Due days" data-testid="recurring-due" /></div>
          <div className="flex items-end"><button type="submit" disabled={busy} className="btn-primary text-[12.5px] disabled:opacity-50" data-testid="recurring-submit">Set up monthly charge</button></div>
        </form>
      )}

      {charges === null && <div className="text-[13px] text-equine-inkSoft py-4">Loading…</div>}
      {charges !== null && charges.length === 0 && <div className="text-[13px] text-equine-inkSoft py-4" data-testid="recurring-empty">No monthly charges yet.</div>}
      {(charges || []).map((rc) => {
        const lines = (rc.items || []).map(lineNow);
        const total = lines.reduce((a, l) => a + l.amount, 0);
        return (
          <div key={rc.id} className="hairline py-3 flex items-center gap-3 flex-wrap" data-testid={`recurring-row-${rc.id}`}>
            <div className="flex-1 min-w-[200px]">
              <div className="text-equine-ink">{names.owner[rc.owner_id] || rc.owner_id}{rc.horse_id ? ` (${names.horse[rc.horse_id] || rc.horse_id})` : ""}</div>
              <div className="text-[12.5px] text-equine-inkMuted">{lines.map((l) => l.description).join(", ")} · billed on day {rc.day_of_month}{rc.last_run_period ? ` · last generated ${rc.last_run_period}` : ""}</div>
            </div>
            <div className="font-display text-xl w-24 text-right">{money(total)}</div>
            <StatusPill tone={rc.active ? "success" : "info"}>{rc.active ? "Active" : "Stopped"}</StatusPill>
            {rc.active && <button type="button" className="text-[12.5px] text-equine-inkMuted underline" onClick={() => stop(rc)} data-testid={`recurring-stop-${rc.id}`}>Stop</button>}
          </div>
        );
      })}
      </fieldset>
    </Card>
  );
}
