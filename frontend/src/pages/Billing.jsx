import React, { useEffect, useState } from "react";
import { api, fmtDate, money } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { Logo } from "../components/Logo";
import { ChevronDown } from "lucide-react";
import { InvoiceLineItems } from "../components/InvoiceLineItems";
import { InvoiceBreakdown } from "../components/InvoiceBreakdown";
import { normalizeInvoiceForDisplay, isPastDue, statusTone } from "../lib/invoices";
import ConnectStatusPanel from "../components/ConnectStatusPanel";

function InvoiceRow({ inv, onPay }) {
  const [open, setOpen] = useState(false);
  const d = normalizeInvoiceForDisplay(inv);
  const pastDue = isPastDue(inv);
  const labels = d.lines.map((l) => l.label).join(", ");
  const who = inv.owner_name || inv.owner_id || "—";
  const horse = inv.horse_name || inv.horse_id;

  return (
    <div className="hairline" data-testid={`invoice-row-${inv.id}`}>
      <div className="py-4 flex items-center gap-4">
        <button
          onClick={() => setOpen((v) => !v)}
          data-testid={`invoice-expand-${inv.id}`}
          aria-expanded={open}
          className="flex-1 flex items-start gap-3 text-left min-w-0"
        >
          <ChevronDown
            strokeWidth={1.5}
            className={`w-4 h-4 mt-1 shrink-0 text-equine-inkSoft transition-transform duration-200 ${open ? "rotate-180" : ""}`}
          />
          <div className="flex-1 min-w-0">
            <div className="text-equine-ink">{who}{horse ? ` · ${horse}` : ""}</div>
            <div className="text-[12.5px] text-equine-inkMuted truncate">{labels || "—"}</div>
            <div className={`text-[11.5px] mt-0.5 ${pastDue ? "text-equine-clay font-medium" : "text-equine-inkSoft"}`}>
              Due {fmtDate(inv.due_date)}{pastDue ? " · Past due" : ""}
            </div>
          </div>
        </button>
        <div className="font-display text-2xl text-equine-ink w-24 text-right shrink-0">{money(d.total)}</div>
        <StatusPill tone={statusTone(inv.status)}>{inv.status}</StatusPill>
        {inv.status !== "paid" && (
          <button
            onClick={() => onPay(inv.id)}
            data-testid={`pay-${inv.id}`}
            className="btn-secondary !py-1.5 !px-4 text-[12.5px] shrink-0"
          >
            Mark Paid
          </button>
        )}
      </div>
      {open && (
        <div className="pb-4 pl-7 pr-2" data-testid={`invoice-detail-${inv.id}`}>
          <InvoiceLineItems invoiceId={inv.id} lines={d.lines} />
          <InvoiceBreakdown invoiceId={inv.id} {...d} />
        </div>
      )}
    </div>
  );
}

// B4 prep (29 Sep 2026): barn staff had no screen to create an invoice; the
// API existed and the owner's Pay flow reads it. One form: who, what, when.
const emptyLine = () => ({ description: "", amount: "" });

function NewInvoiceForm({ onCreated }) {
  const [open, setOpen] = useState(false);
  const [payers, setPayers] = useState([]);
  const [horses, setHorses] = useState([]);
  const [form, setForm] = useState({ owner_id: "", horse_id: "", due_date: "", notes: "" });
  const [lines, setLines] = useState([emptyLine()]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!open) return;
    api.get("/invoices/payers").then((r) => setPayers(Array.isArray(r.data) ? r.data : [])).catch(() => setPayers([]));
    api.get("/horses").then((r) => setHorses(Array.isArray(r.data) ? r.data : [])).catch(() => setHorses([]));
  }, [open]);

  const ownerHorses = horses.filter((h) => !form.owner_id || h.owner_id === form.owner_id || h.primary_owner_id === form.owner_id || (h.owner_user_ids || []).includes(form.owner_id));
  const subtotal = lines.reduce((sum, l) => sum + (Number(l.amount) || 0), 0);

  const submit = async (e) => {
    e.preventDefault();
    const items = lines.filter((l) => l.description.trim() && Number(l.amount) > 0).map((l) => ({ description: l.description.trim(), quantity: 1, unit_amount: Number(l.amount), amount: Number(l.amount) }));
    if (!form.owner_id || !form.due_date || items.length === 0) { setError("Choose who to bill, a due date, and at least one line with an amount."); return; }
    setSaving(true);
    setError(null);
    try {
      await api.post("/invoices", { owner_id: form.owner_id, horse_id: form.horse_id || null, items, due_date: form.due_date, notes: form.notes.trim() || null });
      setForm({ owner_id: "", horse_id: "", due_date: "", notes: "" });
      setLines([emptyLine()]);
      setOpen(false);
      onCreated();
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not create the invoice.");
    } finally { setSaving(false); }
  };

  const input = "w-full bg-equine-soft border border-equine-hairline rounded-lg px-3 py-2.5 text-equine-ink outline-none text-[14px] min-h-[44px]";
  return (
    <div className="mb-8" data-testid="new-invoice">
      <button type="button" onClick={() => setOpen((v) => !v)} className="btn-secondary text-[12.5px]" data-testid="new-invoice-toggle">{open ? "Close" : "New invoice"}</button>
      {open && (
        <form onSubmit={submit} className="mt-4 grid grid-cols-1 md:grid-cols-3 gap-3 rounded-xl border border-equine-hairline p-4" data-testid="new-invoice-form">
          <select value={form.owner_id} onChange={(e) => setForm({ ...form, owner_id: e.target.value, horse_id: "" })} className={input} data-testid="new-invoice-owner">
            <option value="">Bill to…</option>
            {payers.map((p) => <option key={p.id} value={p.id}>{p.full_name}{p.email ? ` · ${p.email}` : ""}</option>)}
          </select>
          <select value={form.horse_id} onChange={(e) => setForm({ ...form, horse_id: e.target.value })} className={input} data-testid="new-invoice-horse">
            <option value="">Horse (optional)</option>
            {ownerHorses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
          </select>
          <input type="date" value={form.due_date} onChange={(e) => setForm({ ...form, due_date: e.target.value })} className={input} aria-label="Due date" data-testid="new-invoice-due" />
          {lines.map((l, i) => (
            <React.Fragment key={i}>
              <input value={l.description} onChange={(e) => setLines(lines.map((x, j) => (j === i ? { ...x, description: e.target.value } : x)))} placeholder="Line item (e.g. Board, October)" className={`${input} md:col-span-2`} data-testid={`new-invoice-line-desc-${i}`} />
              <input type="number" min="0.01" step="0.01" value={l.amount} onChange={(e) => setLines(lines.map((x, j) => (j === i ? { ...x, amount: e.target.value } : x)))} placeholder="Amount (USD)" className={input} data-testid={`new-invoice-line-amount-${i}`} />
            </React.Fragment>
          ))}
          <div className="md:col-span-3 flex items-center justify-between gap-3 flex-wrap">
            <button type="button" onClick={() => setLines([...lines, emptyLine()])} className="text-[12.5px] text-equine-inkMuted underline" data-testid="new-invoice-add-line">Add a line</button>
            <div className="text-[13px] text-equine-inkMuted">Subtotal {money(subtotal)} · the owner pays this plus the platform service fee</div>
          </div>
          <textarea value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} placeholder="Notes to the owner (optional)" rows={2} className={`${input} md:col-span-3`} data-testid="new-invoice-notes" />
          {error && <div className="md:col-span-3 text-[12.5px] text-equine-clay" role="alert" data-testid="new-invoice-error">{error}</div>}
          <div className="md:col-span-3"><button type="submit" disabled={saving} className="btn-primary text-[12.5px] disabled:opacity-50" data-testid="new-invoice-submit">{saving ? "Creating…" : "Create invoice"}</button></div>
        </form>
      )}
    </div>
  );
}

export default function Billing() {
  const [invoices, setInvoices] = useState([]);
  const load = () => api.get("/invoices").then((r) => setInvoices(Array.isArray(r.data) ? r.data : []));
  useEffect(() => { load(); }, []);

  const pay = async (id) => { await api.post(`/invoices/${id}/pay`); load(); };

  const sum = (s) => invoices.filter((i) => i.status === s).reduce((a, i) => a + (Number(i.total) || 0), 0);
  const totals = { open: sum("open"), overdue: sum("overdue"), paid: sum("paid") };

  return (
    <div data-testid="billing-page">
      <div className="mb-4"><Logo size={68} /></div>
      <PageHeader eyebrow="Finance" title="Billing & Revenue" subtitle="Invoice status, overdue alerts and revenue per owner and horse." />

      {/* Barn Connect status (routes/billing.py): hidden for roles the backend refuses. */}
      <ConnectStatusPanel surface="barn" testid="barn-connect-status" className="!mb-8" />

      <NewInvoiceForm onCreated={load} />

      <div className="grid grid-cols-1 md:grid-cols-3 gap-5 mb-8">
        <Card><div className="label-eyebrow">Open</div><div className="font-display text-4xl mt-2 text-equine-lilac">{money(totals.open)}</div></Card>
        <Card><div className="label-eyebrow">Overdue</div><div className="font-display text-4xl mt-2 text-equine-clay">{money(totals.overdue)}</div></Card>
        <Card><div className="label-eyebrow">Paid (lifetime)</div><div className="font-display text-4xl mt-2 text-equine-sage">{money(totals.paid)}</div></Card>
      </div>

      <Card>
        <h2 className="font-display text-2xl mb-4">All Invoices</h2>
        {invoices.length === 0 && (
          <div className="py-8 text-center text-equine-inkSoft text-[13px]">No invoices yet.</div>
        )}
        {invoices.map((inv) => <InvoiceRow key={inv.id} inv={inv} onPay={pay} />)}
      </Card>
    </div>
  );
}
