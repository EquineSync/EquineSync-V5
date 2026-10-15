import React, { useEffect, useMemo, useRef, useState } from "react";
import { api, fmtDate, money } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { Logo } from "../components/Logo";
import { ChevronDown } from "lucide-react";
import { toast } from "sonner";
import { InvoiceLineItems } from "../components/InvoiceLineItems";
import { InvoiceBreakdown } from "../components/InvoiceBreakdown";
import { normalizeInvoiceForDisplay, isPastDue, statusTone } from "../lib/invoices";
import ConnectStatusPanel from "../components/ConnectStatusPanel";
import BarnCatalogCard from "../components/BarnCatalogCard";
import BarnRecurringChargesCard from "../components/BarnRecurringChargesCard";
import { invoiceDraftSubtotal, validateInvoiceDraftLine } from "../lib/invoiceDraftLines";

const todayIso = () => new Date().toISOString().slice(0, 10);
const isInvoiceDate = (value) => /^\d{4}-\d{2}-\d{2}$/.test(value || "") && !Number.isNaN(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;
const sendRequestId = () => globalThis.crypto?.randomUUID?.() || `send-${Date.now()}-${Math.random().toString(36).slice(2)}`;

export const invoiceNoticeSummary = (delivery) => {
  if (!delivery) return "Notification status unavailable. Check before sending again.";
  const inbox = delivery.inbox ? "In-app notice created." : "In-app notice failed.";
  const email = delivery.email || {};
  if (email.status === "provider_accepted") return `${inbox} Email accepted by the provider; delivery is not confirmed.`;
  if (email.status === "disabled") return `${inbox} Email not sent: email sending is disabled.`;
  if (email.status === "sandbox") return `${inbox} Email not sent: restricted by the email sandbox.`;
  if (email.status === "failed") return `${inbox} Email failed.`;
  if (email.status === "held") return `${inbox} Email held by recipient delivery rules.`;
  if (email.status === "partial") return `${inbox} Email: ${email.provider_accepted || 0} accepted by the provider; ${email.failed || 0} failed, ${email.held || 0} held, ${email.disabled || 0} disabled, ${email.sandbox || 0} sandbox restricted, ${email.unknown || 0} unknown. Delivery is not confirmed.`;
  if (email.status === "not_attempted") return `${inbox} Email was not attempted.`;
  return `${inbox} Email outcome unknown. Check before sending again.`;
};

const showInvoiceSendOutcome = (invoice, ownerName) => {
  const delivery = invoice.delivery;
  const message = `Invoice ${invoice.invoice_number || ""} issued to ${ownerName || "the owner"}. ${invoiceNoticeSummary(delivery)}`.replace(/\s+/g, " ");
  if (delivery?.inbox && delivery?.email?.status === "provider_accepted") toast.success(message);
  else toast.warning(message);
};

// Founder notes, 30 Sep 2026: the list reads "Sent, not viewed" / "Sent and
// viewed" / "Paid" rather than the raw status word.
export const deliveryLabel = (inv) => {
  const state = inv.delivery_state || inv.status;
  if (state === "draft") return "Draft";
  if (state === "sent") return "Sent, not viewed";
  if (state === "viewed") return "Sent and viewed";
  if (state === "paid") return "Paid";
  if (state === "overdue") return "Overdue";
  if (state === "open") return "Open, not sent";
  if (state === "notification_failed") return "Issued; notices failed";
  if (state === "notification_unknown") return "Issued; notice status unknown";
  return state || "—";
};
const deliveryTone = (inv) => {
  const state = inv.delivery_state || inv.status;
  if (state === "draft") return "brass";
  if (state === "viewed") return "info";
  return statusTone(inv.status);
};

function InvoiceRow({ inv, onPay, onSend, sending }) {
  const [open, setOpen] = useState(false);
  const d = normalizeInvoiceForDisplay(inv);
  const pastDue = isPastDue(inv);
  const labels = d.lines.map((l) => l.label).join(", ");
  const who = inv.owner_name || inv.owner_id || "—";
  const horse = inv.horse_name || inv.horse_id;
  const sendable = ["draft", "open", "overdue"].includes(inv.status);

  return (
    <div className="hairline" data-testid={`invoice-row-${inv.id}`}>
      <div className="py-4 flex items-center gap-4">
        <button onClick={() => setOpen((v) => !v)} data-testid={`invoice-expand-${inv.id}`} aria-expanded={open} className="flex-1 flex items-start gap-3 text-left min-w-0">
          <ChevronDown strokeWidth={1.5} className={`w-4 h-4 mt-1 shrink-0 text-equine-inkSoft transition-transform duration-200 ${open ? "rotate-180" : ""}`} />
          <div className="flex-1 min-w-0">
            <div className="text-equine-ink truncate">
              <span className="text-equine-inkSoft text-[12.5px] mr-2" data-testid={`invoice-number-${inv.id}`}>{inv.invoice_number || "—"}</span>
              {labels || "Invoice"} to {who}{horse ? ` (${horse})` : ""}
            </div>
            <div className={`text-[11.5px] mt-0.5 ${pastDue ? "text-equine-clay font-medium" : "text-equine-inkSoft"}`}>
              {inv.sent_at ? `Sent ${fmtDate(inv.sent_at)}` : `Dated ${fmtDate(inv.issue_date || inv.created_at)}`} · Due {fmtDate(inv.due_date)}{pastDue ? " · Past due" : ""}
            </div>
          </div>
        </button>
        <div className="font-display text-2xl text-equine-ink w-24 text-right shrink-0">{money(d.total)}</div>
        <StatusPill tone={deliveryTone(inv)}>{deliveryLabel(inv)}</StatusPill>
        {sendable && (
          <button disabled={sending} onClick={() => onSend(inv)} data-testid={`send-${inv.id}`} className="btn-primary !py-1.5 !px-4 text-[12.5px] shrink-0 disabled:opacity-50">
            {sending ? "Working…" : inv.sent_at ? "Send again" : "Send"}
          </button>
        )}
        {inv.status !== "paid" && inv.status !== "draft" && (
          <button onClick={() => onPay(inv.id)} data-testid={`pay-${inv.id}`} className="btn-secondary !py-1.5 !px-4 text-[12.5px] shrink-0">Mark Paid</button>
        )}
      </div>
      {open && (
        <div className="pb-4 pl-7 pr-2" data-testid={`invoice-detail-${inv.id}`}>
          {inv.last_delivery && <p className="text-[12.5px] mb-2" data-testid={`invoice-notice-${inv.id}`}>{invoiceNoticeSummary(inv.last_delivery)}</p>}
          {inv.notes && <div className="text-[12.5px] text-equine-inkMuted mb-2">{inv.notes}</div>}
          <InvoiceLineItems invoiceId={inv.id} lines={d.lines} />
          <InvoiceBreakdown invoiceId={inv.id} {...d} />
        </div>
      )}
    </div>
  );
}

// Sending a draft dated earlier than today asks whether the invoice date
// should move to the send date (founder notes, 30 Sep 2026). Inline choice,
// not window.confirm, so it reads the same in tests and in the app.
function SendDatePrompt({ inv, onChoose, onCancel }) {
  const [dueDate, setDueDate] = useState("");
  const needsDueDate = !isInvoiceDate(inv.due_date);
  const oldDraft = inv.status === "draft" && inv.issue_date && inv.issue_date < todayIso();
  return (
    <div className="rounded-xl border border-equine-hairline p-4 mb-4 flex flex-wrap items-center gap-3" role="dialog" data-testid={`send-date-prompt-${inv.id}`}>
      <div className="text-[13px] text-equine-ink flex-1 min-w-[200px]">
        {oldDraft ? `${inv.invoice_number} is dated ${fmtDate(inv.issue_date)}. Change the invoice date to today, the send date?` : `${inv.invoice_number} needs a due date before sending.`}
      </div>
      {needsDueDate && <label>Due date<input type="date" aria-label="Required invoice due date" value={dueDate} onChange={(e) => setDueDate(e.target.value)} /></label>}
      {oldDraft && <button disabled={needsDueDate && !isInvoiceDate(dueDate)} type="button" className="btn-primary text-[12.5px]" onClick={() => onChoose(todayIso(), dueDate || null)} data-testid={`send-date-today-${inv.id}`}>Date it today</button>}
      <button disabled={needsDueDate && !isInvoiceDate(dueDate)} type="button" className="btn-secondary text-[12.5px]" onClick={() => onChoose(null, dueDate || null)} data-testid={`send-date-keep-${inv.id}`}>{oldDraft ? `Keep ${fmtDate(inv.issue_date)}` : "Send invoice"}</button>
      <button type="button" className="text-[12.5px] text-equine-inkMuted underline" onClick={onCancel}>Cancel</button>
    </div>
  );
}

// Quick-add: a multi-select of the barn's reusable lines. Several picks land
// as lines in one go; typed lines stay as they are.
function QuickAdd({ items, onAdd, onCreate, onDelete }) {
  const [open, setOpen] = useState(false);
  const [picked, setPicked] = useState([]);
  const [draft, setDraft] = useState({ description: "", unit_amount: "" });
  const toggle = (id) => setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id]));
  const add = () => { onAdd(items.filter((i) => picked.includes(i.id))); setPicked([]); setOpen(false); };
  const create = async () => {
    if (!draft.description.trim() || !(Number(draft.unit_amount) > 0)) return;
    await onCreate({ description: draft.description.trim(), unit_amount: Number(draft.unit_amount) });
    setDraft({ description: "", unit_amount: "" });
  };
  const input = "bg-equine-soft border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink outline-none text-[13px]";
  return (
    <div className="relative" data-testid="quick-add">
      <button type="button" onClick={() => setOpen((v) => !v)} className="btn-secondary text-[12.5px]" aria-expanded={open} data-testid="quick-add-toggle">Quick add{picked.length ? ` (${picked.length})` : ""}</button>
      {open && (
        <div className="absolute z-20 mt-2 w-[min(92vw,420px)] rounded-xl border border-equine-hairline bg-equine-canvas shadow-lg p-3" data-testid="quick-add-menu">
          {items.length === 0 && <div className="text-[12.5px] text-equine-inkSoft px-1 pb-2">No quick items yet. Add one below.</div>}
          <ul className="max-h-56 overflow-auto" role="listbox" aria-multiselectable="true">
            {items.map((i) => (
              <li key={i.id} className="flex items-center gap-2 px-1 py-1.5">
                <label className="flex-1 flex items-center gap-2 text-[13px] text-equine-ink cursor-pointer">
                  <input type="checkbox" checked={picked.includes(i.id)} onChange={() => toggle(i.id)} data-testid={`quick-item-${i.id}`} />
                  <span className="flex-1">{i.description}</span>
                  <span className="text-equine-inkMuted">{money(i.unit_amount)}</span>
                </label>
                <button type="button" onClick={() => onDelete(i.id)} className="text-[11.5px] text-equine-inkSoft underline" aria-label={`Remove ${i.description}`}>remove</button>
              </li>
            ))}
          </ul>
          <div className="flex items-center gap-2 pt-2 border-t border-equine-hairline mt-2">
            <input value={draft.description} onChange={(e) => setDraft({ ...draft, description: e.target.value })} placeholder="New quick item" className={`${input} flex-1 min-w-0`} data-testid="quick-item-new-desc" />
            <input type="number" min="0.01" step="0.01" value={draft.unit_amount} onChange={(e) => setDraft({ ...draft, unit_amount: e.target.value })} placeholder="USD" className={`${input} w-24`} data-testid="quick-item-new-amount" />
            <button type="button" onClick={create} className="text-[12.5px] text-equine-inkMuted underline" data-testid="quick-item-create">Save</button>
          </div>
          <div className="pt-3 flex justify-end">
            <button type="button" onClick={add} disabled={picked.length === 0} className="btn-primary text-[12.5px] disabled:opacity-50" data-testid="quick-add-selected">Add {picked.length || ""} selected</button>
          </div>
        </div>
      )}
    </div>
  );
}

// B4 prep (29 Sep 2026) rewritten to the founder's 30 Sep notes: issue date
// and due date, quick-add lines, Save draft and Send as separate acts.
const emptyLine = (placeholder = false) => ({ id: sendRequestId(), description: "", quantity: "1", unit_amount: "", placeholder });

function NewInvoiceForm({ onCreated, onSendInvoice, catalogVersion = 0 }) {
  const [open, setOpen] = useState(false);
  const [payers, setPayers] = useState([]);
  const [horses, setHorses] = useState([]);
  const [quickItems, setQuickItems] = useState([]);
  const [form, setForm] = useState({ owner_id: "", horse_id: "", issue_date: todayIso(), due_date: "", notes: "" });
  const [lines, setLines] = useState([emptyLine(true)]);
  const [showLineErrors, setShowLineErrors] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  const loadQuick = () => api.get("/invoices/quick-items").then((r) => setQuickItems(Array.isArray(r.data) ? r.data : [])).catch(() => setQuickItems([]));
  useEffect(() => {
    if (!open) return;
    api.get("/invoices/payers").then((r) => setPayers(Array.isArray(r.data) ? r.data : [])).catch(() => setPayers([]));
    api.get("/horses").then((r) => setHorses(Array.isArray(r.data) ? r.data : [])).catch(() => setHorses([]));
    loadQuick();
  }, [open, catalogVersion]);

  const ownerHorses = horses.filter((h) => !form.owner_id || h.owner_id === form.owner_id || h.primary_owner_id === form.owner_id || (h.owner_user_ids || []).includes(form.owner_id));
  const lineResults = lines.map(validateInvoiceDraftLine);
  const subtotal = invoiceDraftSubtotal(lineResults);
  const payerName = payers.find((p) => p.id === form.owner_id)?.full_name;

  const addQuick = (items) => {
    const fresh = items.map((i) => ({ ...emptyLine(), description: i.description, unit_amount: String(i.unit_amount), catalog_item_id: i.id }));
    // Replace only the untouched starter row. Incomplete rows the person
    // actually added or edited remain visible and must be fixed or removed.
    setLines((prev) => [...prev.filter((l) => !l.placeholder), ...fresh]);
  };
  const editLine = (id, field, value) => setLines((prev) => prev.map((line) => line.id === id ? { ...line, [field]: value, placeholder: false } : line));
  const createQuick = async (body) => { await api.post("/invoices/quick-items", body); await loadQuick(); };
  const deleteQuick = async (id) => { await api.delete(`/invoices/quick-items/${id}`); await loadQuick(); };

  const reset = () => { setForm({ owner_id: "", horse_id: "", issue_date: todayIso(), due_date: "", notes: "" }); setLines([emptyLine(true)]); setShowLineErrors(false); setOpen(false); };

  const submit = async (mode) => {
    setShowLineErrors(true);
    if (lineResults.some((r) => !r.item) || !lines.length || subtotal === null) {
      setError("Correct the invoice lines below or remove an unwanted line before saving. No lines have been discarded.");
      return;
    }
    // Quantity and price are the inputs. The server computes each amount and
    // the saved invoice total; never send a stale client line-total override.
    const items = lineResults.map((r) => r.item);
    if (!form.owner_id || (mode === "send" && !form.due_date) || items.length === 0) { setError("Choose who to bill and at least one line with an amount. A due date is required before sending."); return; }
    setSaving(true);
    setError(null);
    try {
      const { data: created } = await api.post("/invoices", {
        owner_id: form.owner_id, horse_id: form.horse_id || null, items,
        issue_date: form.issue_date || todayIso(), due_date: form.due_date,
        notes: form.notes.trim() || null, status: "draft",
      });
      // Once creation succeeds, retries belong to this saved invoice. Do not
      // leave a new-invoice form that could duplicate it after a send timeout.
      reset();
      onCreated();
      if (mode === "send") {
        await onSendInvoice({ ...created, owner_name: payerName }, null);
      } else {
        toast.success(`Draft ${created.invoice_number || ""} saved. It is not sent yet.`.replace(/\s+/g, " "));
      }
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : Array.isArray(detail) ? detail.map((e) => e.msg).join(" ") : "Could not save the invoice.");
    } finally { setSaving(false); }
  };

  const input = "w-full bg-equine-soft border border-equine-hairline rounded-lg px-3 py-2.5 text-equine-ink outline-none text-[14px] min-h-[44px]";
  const label = "text-[10.5px] uppercase tracking-[0.22em] text-equine-inkSoft mb-1 block";
  return (
    <div className="mb-8" data-testid="new-invoice">
      <button type="button" onClick={() => setOpen((v) => !v)} className="btn-secondary text-[12.5px]" data-testid="new-invoice-toggle">{open ? "Close" : "New invoice"}</button>
      {open && (
        <form noValidate onSubmit={(e) => { e.preventDefault(); submit("send"); }} className="mt-4 grid grid-cols-1 md:grid-cols-4 gap-3 rounded-xl border border-equine-hairline p-4" data-testid="new-invoice-form">
          <div className="md:col-span-2">
            <span className={label}>Bill to</span>
            <select value={form.owner_id} onChange={(e) => setForm({ ...form, owner_id: e.target.value, horse_id: "" })} className={input} data-testid="new-invoice-owner">
              <option value="">Bill to…</option>
              {payers.map((p) => <option key={p.id} value={p.id}>{p.full_name}{p.email ? ` · ${p.email}` : ""}</option>)}
            </select>
          </div>
          <div className="md:col-span-2">
            <span className={label}>Horse (optional)</span>
            <select value={form.horse_id} onChange={(e) => setForm({ ...form, horse_id: e.target.value })} className={input} data-testid="new-invoice-horse">
              <option value="">Horse (optional)</option>
              {ownerHorses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
            </select>
          </div>
          <div>
            <span className={label}>Invoice date</span>
            <input type="date" value={form.issue_date} onChange={(e) => setForm({ ...form, issue_date: e.target.value })} className={input} aria-label="Invoice date" data-testid="new-invoice-issue" />
          </div>
          <div>
            <span className={label}>Due date</span>
            <input type="date" value={form.due_date} onChange={(e) => setForm({ ...form, due_date: e.target.value })} className={input} aria-label="Due date" data-testid="new-invoice-due" />
          </div>
          <div className="md:col-span-2 flex items-end">
            <QuickAdd items={quickItems} onAdd={addQuick} onCreate={createQuick} onDelete={deleteQuick} />
          </div>
          {lines.map((l, i) => {
            const result = lineResults[i];
            const errors = showLineErrors ? result.errors : {};
            return (
              <fieldset key={l.id} className="md:col-span-4 grid grid-cols-2 md:grid-cols-6 gap-3 border border-equine-hairline rounded-lg p-3" data-testid={`new-invoice-line-${i}`}>
                <legend className="text-[12px] px-1">Line {i + 1}</legend>
                <label className="col-span-2 md:col-span-3"><span className={label}>Description</span>
                  <input aria-label={`Line ${i + 1} description`} aria-invalid={Boolean(errors.description)} aria-describedby={errors.description ? `line-${l.id}-description-error` : undefined} value={l.description} onChange={(e) => editLine(l.id, "description", e.target.value)} placeholder="Board, October" className={input} data-testid={`new-invoice-line-desc-${i}`} />
                  {errors.description && <span id={`line-${l.id}-description-error`} className="text-equine-clay text-[12px]">{errors.description}</span>}
                </label>
                <label><span className={label}>Quantity</span>
                  <input aria-label={`Line ${i + 1} quantity`} aria-invalid={Boolean(errors.quantity)} aria-describedby={errors.quantity ? `line-${l.id}-quantity-error` : undefined} type="number" min="0" step="any" value={l.quantity} onChange={(e) => editLine(l.id, "quantity", e.target.value)} className={input} data-testid={`new-invoice-line-quantity-${i}`} />
                  {errors.quantity && <span id={`line-${l.id}-quantity-error`} className="text-equine-clay text-[12px]">{errors.quantity}</span>}
                </label>
                <label><span className={label}>Unit price (USD)</span>
                  <input aria-label={`Line ${i + 1} unit price in USD`} aria-invalid={Boolean(errors.unit_amount)} aria-describedby={errors.unit_amount ? `line-${l.id}-price-error` : undefined} type="number" min="0" step="0.01" value={l.unit_amount} onChange={(e) => editLine(l.id, "unit_amount", e.target.value)} className={input} data-testid={`new-invoice-line-amount-${i}`} />
                  {errors.unit_amount && <span id={`line-${l.id}-price-error`} className="text-equine-clay text-[12px]">{errors.unit_amount}</span>}
                </label>
                <div className="col-span-2 md:col-span-1"><span className={label}>Line total</span>
                  <output aria-label={`Line ${i + 1} total`} className="block py-2.5" data-testid={`new-invoice-line-total-${i}`}>{result.cents === null ? "—" : money(result.cents / 100)}</output>
                  <button type="button" onClick={() => setLines((prev) => prev.filter((line) => line.id !== l.id))} className="text-[12px] underline min-h-[44px]" aria-label={`Remove line ${i + 1}`} data-testid={`new-invoice-remove-line-${i}`}>Remove line</button>
                </div>
                {errors.amount && <p className="col-span-2 md:col-span-6 text-equine-clay text-[12px]">{errors.amount}</p>}
              </fieldset>
            );
          })}
          <div className="md:col-span-4 flex items-center justify-between gap-3 flex-wrap">
            <button type="button" onClick={() => setLines([...lines, emptyLine()])} className="text-[12.5px] text-equine-inkMuted underline" data-testid="new-invoice-add-line">Add a line</button>
            <div className="text-[13px] text-equine-inkMuted" data-testid="new-invoice-subtotal">Subtotal {subtotal === null ? "—" : money(subtotal)} · the owner pays this plus the platform service fee</div>
          </div>
          <textarea value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} placeholder="Notes to the owner (optional)" rows={2} className={`${input} md:col-span-4`} data-testid="new-invoice-notes" />
          {error && <div className="md:col-span-4 text-[12.5px] text-equine-clay" role="alert" data-testid="new-invoice-error">{error}</div>}
          <div className="md:col-span-4 flex items-center gap-3">
            <button type="submit" disabled={saving} className="btn-primary text-[12.5px] disabled:opacity-50" data-testid="new-invoice-send">{saving ? "Working…" : "Send to owner"}</button>
            <button type="button" disabled={saving} onClick={() => submit("draft")} className="btn-secondary text-[12.5px] disabled:opacity-50" data-testid="new-invoice-submit">Save draft</button>
            <span className="text-[12px] text-equine-inkSoft">A draft is not visible to the owner until you send it.</span>
          </div>
        </form>
      )}
    </div>
  );
}

const groupKey = (inv, by) => (by === "horse" ? (inv.horse_id || "none") : (inv.owner_id || "none"));
const groupName = (inv, by) => (by === "horse" ? (inv.horse_name || (inv.horse_id ? inv.horse_id : "No horse")) : (inv.owner_name || inv.owner_id || "Unknown owner"));

export default function Billing() {
  const [invoices, setInvoices] = useState([]);
  const [groupBy, setGroupBy] = useState("owner");
  const [expanded, setExpanded] = useState({});
  const [pendingSend, setPendingSend] = useState(null);
  const [catalogVersion, setCatalogVersion] = useState(0);
  const sendAttempts = useRef({});
  const activeSends = useRef(new Set());
  const [sending, setSending] = useState({});
  const load = () => api.get("/invoices").then((r) => setInvoices(Array.isArray(r.data) ? r.data : []));
  useEffect(() => { load(); }, []);

  const pay = async (id) => { await api.post(`/invoices/${id}/pay`); load(); };

  const doSend = async (inv, issueDate, dueDate) => {
    if (activeSends.current.has(inv.id)) return;
    activeSends.current.add(inv.id);
    setSending((prev) => ({ ...prev, [inv.id]: true }));
    // Retain the same command after a lost response; a later deliberate
    // Send again starts a new command only once a receipt was obtained.
    const body = sendAttempts.current[inv.id] || { request_id: sendRequestId(), ...(issueDate ? { issue_date: issueDate } : {}), ...(dueDate ? { due_date: dueDate } : {}) };
    sendAttempts.current[inv.id] = body;
    try {
      const { data } = await api.post(`/invoices/${inv.id}/send`, body);
      delete sendAttempts.current[inv.id];
      showInvoiceSendOutcome(data, inv.owner_name);
    } catch (err) {
      if ([400, 403, 404, 422].includes(err?.response?.status)) delete sendAttempts.current[inv.id];
      toast.error(typeof err?.response?.data?.detail === "string" ? err.response.data.detail : "The invoice is saved, but its notification outcome is unknown. Retry Send on this invoice to check the same request.");
    } finally {
      activeSends.current.delete(inv.id);
      setSending((prev) => ({ ...prev, [inv.id]: false }));
      setPendingSend(null);
      load();
    }
  };
  const send = (inv) => {
    if (!sendAttempts.current[inv.id] && (!isInvoiceDate(inv.due_date) || (inv.status === "draft" && inv.issue_date && inv.issue_date < todayIso()))) { setPendingSend(inv); return; }
    doSend(inv, null);
  };

  const sum = (s) => invoices.filter((i) => i.status === s).reduce((a, i) => a + (Number(i.total) || 0), 0);
  const totals = { open: sum("open"), overdue: sum("overdue"), paid: sum("paid"), draft: sum("draft") };

  const groups = useMemo(() => {
    const map = new Map();
    for (const inv of invoices) {
      const k = groupKey(inv, groupBy);
      if (!map.has(k)) map.set(k, { key: k, name: groupName(inv, groupBy), rows: [], outstanding: 0 });
      const g = map.get(k);
      g.rows.push(inv);
      if (["open", "overdue"].includes(inv.status)) g.outstanding += Number(inv.total) || 0;
    }
    return [...map.values()].sort((a, b) => a.name.localeCompare(b.name));
  }, [invoices, groupBy]);

  return (
    <div data-testid="billing-page">
      <div className="mb-4"><Logo size={68} /></div>
      <PageHeader eyebrow="Finance" title="Billing & Revenue" subtitle="Invoice status, overdue alerts and revenue per owner and horse." />

      {/* Barn Connect status (routes/billing.py): hidden for roles the backend refuses. */}
      <ConnectStatusPanel surface="barn" testid="barn-connect-status" className="!mb-8" />

      <NewInvoiceForm onCreated={load} onSendInvoice={doSend} catalogVersion={catalogVersion} />

      <BarnCatalogCard onChange={() => setCatalogVersion((v) => v + 1)} />
      <BarnRecurringChargesCard catalogVersion={catalogVersion} onGenerated={load} />

      <div className="grid grid-cols-1 md:grid-cols-4 gap-5 mb-8">
        <Card><div className="label-eyebrow">Open</div><div className="font-display text-4xl mt-2 text-equine-lilac">{money(totals.open)}</div></Card>
        <Card><div className="label-eyebrow">Overdue</div><div className="font-display text-4xl mt-2 text-equine-clay">{money(totals.overdue)}</div></Card>
        <Card><div className="label-eyebrow">Paid (lifetime)</div><div className="font-display text-4xl mt-2 text-equine-sage">{money(totals.paid)}</div></Card>
        <Card><div className="label-eyebrow">Drafts</div><div className="font-display text-4xl mt-2 text-equine-inkMuted">{money(totals.draft)}</div></Card>
      </div>

      <Card>
        <div className="flex items-center justify-between gap-3 flex-wrap mb-4">
          <h2 className="font-display text-2xl">All Invoices</h2>
          <div className="flex items-center gap-2 text-[12.5px]" role="radiogroup" aria-label="Group invoices">
            <span className="text-equine-inkSoft">Group by</span>
            {["owner", "horse"].map((by) => (
              <button key={by} type="button" role="radio" aria-checked={groupBy === by} onClick={() => setGroupBy(by)} className={groupBy === by ? "btn-primary !py-1 !px-3 text-[12px]" : "btn-secondary !py-1 !px-3 text-[12px]"} data-testid={`group-by-${by}`}>{by === "owner" ? "Owner" : "Horse"}</button>
            ))}
          </div>
        </div>
        {pendingSend && <SendDatePrompt key={pendingSend.id} inv={pendingSend} onChoose={(d, due) => doSend(pendingSend, d, due)} onCancel={() => setPendingSend(null)} />}
        {invoices.length === 0 && (
          <div className="py-8 text-center text-equine-inkSoft text-[13px]">No invoices yet.</div>
        )}
        {groups.map((g) => {
          const isOpen = expanded[g.key] ?? false;
          return (
            <div key={g.key} className="hairline" data-testid={`invoice-group-${g.key}`}>
              <button type="button" onClick={() => setExpanded({ ...expanded, [g.key]: !isOpen })} aria-expanded={isOpen} className="w-full py-3 flex items-center gap-3 text-left" data-testid={`invoice-group-toggle-${g.key}`}>
                <ChevronDown strokeWidth={1.5} className={`w-4 h-4 shrink-0 text-equine-inkSoft transition-transform duration-200 ${isOpen ? "rotate-180" : ""}`} />
                <div className="flex-1 text-equine-ink">{g.name} <span className="text-[12px] text-equine-inkSoft">· {g.rows.length} invoice{g.rows.length === 1 ? "" : "s"}</span></div>
                <div className="text-[12.5px] text-equine-inkMuted">Outstanding</div>
                <div className="font-display text-xl text-equine-ink w-24 text-right">{money(g.outstanding)}</div>
              </button>
              {isOpen && <div className="pl-4">{g.rows.map((inv) => <InvoiceRow key={inv.id} inv={inv} onPay={pay} onSend={send} sending={sending[inv.id]} />)}</div>}
            </div>
          );
        })}
      </Card>
    </div>
  );
}
