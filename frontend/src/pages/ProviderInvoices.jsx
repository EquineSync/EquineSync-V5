import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowLeft, Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate, money } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { statusTone } from "../lib/invoices";

// Provider invoicing (routes/service_provider_payments.py) with the KYC-3
// payee choice (FD-2026-09-09-10): a practice member bills either
// individually or through an eligible practice, chosen per invoice. The
// backend resolves and stores the payee; this page offers the options
// GET /service-provider/payee-options reports and shows the stored choice
// on every invoice.

const fieldClass = "w-full bg-white border border-equine-cloud rounded-lg px-3 py-2.5 text-equine-ink outline-none focus:border-equine-lilac";
const emptyLine = () => ({ description: "", amount: "" });
const labelFor = (value) => String(value || "").replace(/_/g, " ");

const CHOICE_COPY = {
  requested: "chosen on this invoice",
  only_eligible_practice: "your only eligible practice",
  default_individual: "billed by you",
};

export default function ProviderInvoices() {
  const [horses, setHorses] = useState([]);
  const [invoices, setInvoices] = useState([]);
  const [payeeOptions, setPayeeOptions] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({ horse_id: "", due_date: "", notes: "", discount: "", tax_rate: "" });
  const [lines, setLines] = useState([emptyLine()]);
  const [payee, setPayee] = useState("");
  const [choiceRequired, setChoiceRequired] = useState(false);
  const [actionFor, setActionFor] = useState(null);
  const [actionReason, setActionReason] = useState("");
  const [refundCents, setRefundCents] = useState("");
  // FD-2026-09-28-38 item 5: recurring invoices, a Provider plan capability.
  const [recurringState, setRecurringState] = useState("locked");
  // FD-2026-09-28-38 item 6: branded invoices, a Provider plan capability.
  const [brandingState, setBrandingState] = useState("locked");
  const [brandingForm, setBrandingForm] = useState({ business_name: "", tagline: "", footer: "" });
  const [logoUrl, setLogoUrl] = useState(null);
  const [logoBusy, setLogoBusy] = useState(false);
  const [recurring, setRecurring] = useState([]);
  const [recForm, setRecForm] = useState({ horse_id: "", description: "", amount: "", cadence: "monthly", day_of_month: "1", weekday: "monday", start_date: "", due_days: "14" });

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [center, list, options] = await Promise.all([
        api.get("/service-provider/operating-center"),
        api.get("/service-provider/invoices"),
        api.get("/service-provider/payee-options"),
      ]);
      const shared = center.data?.shared_horses || [];
      setHorses(shared);
      const recState = center.data?.entitlements?.capabilities?.recurring_invoices || "locked";
      const brState = center.data?.entitlements?.capabilities?.branded_invoices || "locked";
      setBrandingState(brState);
      if (brState === "granted") {
        api.get("/service-provider/branding").then((r) => {
          const b = r.data || {};
          setBrandingForm({ business_name: b.business_name || "", tagline: b.tagline || "", footer: b.footer || "" });
          setLogoUrl(b.logo_url || null);
        }).catch(() => {});
      }
      setRecurringState(recState);
      if (recState === "granted") {
        api.get("/service-provider/recurring-invoices").then((r) => setRecurring(Array.isArray(r.data) ? r.data : [])).catch(() => setRecurring([]));
      }
      setRecForm((f) => (f.horse_id || !shared.length ? f : { ...f, horse_id: shared[0].id }));
      setInvoices(Array.isArray(list.data) ? list.data : []);
      setPayeeOptions(options.data);
      setForm((f) => (f.horse_id || !shared.length ? f : { ...f, horse_id: shared[0].id }));
      const preset = options.data?.default;
      if (preset?.kind === "practice") setPayee(`practice:${preset.practice_id}`);
      else if (preset?.kind === "individual") setPayee("individual");
      else setPayee("");
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load provider invoicing.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const eligiblePractices = useMemo(
    () => (payeeOptions?.practices || []).filter((p) => p.eligible),
    [payeeOptions],
  );
  const otherPractices = useMemo(
    () => (payeeOptions?.practices || []).filter((p) => !p.eligible),
    [payeeOptions],
  );
  const showPayeeChoice = Boolean(payeeOptions?.practice_accounts_enabled) && (payeeOptions?.practices || []).length > 0;

  const subtotal = lines.reduce((sum, l) => sum + (Number(l.amount) || 0), 0);

  const setLine = (index, patch) => setLines((current) => current.map((l, i) => (i === index ? { ...l, ...patch } : l)));

  const payeeBody = () => {
    if (!showPayeeChoice) return undefined;
    if (payee === "individual") return { kind: "individual" };
    if (payee.startsWith("practice:")) return { kind: "practice", practice_id: payee.slice("practice:".length) };
    return undefined; // let the backend apply the §3.5 default
  };

  const submit = async (e) => {
    e.preventDefault();
    if (!form.horse_id) { toast.error("Choose a horse you hold a grant for."); return; }
    const items = lines
      .filter((l) => l.description.trim() || l.amount !== "")
      .map((l) => ({ description: l.description.trim() || "Service", amount: Number(l.amount) || 0 }));
    if (!items.length) { toast.error("Add at least one line item."); return; }
    setSaving(true);
    setChoiceRequired(false);
    try {
      const body = {
        horse_id: form.horse_id,
        items,
        due_date: form.due_date || null,
        notes: form.notes || null,
        discount: Number(form.discount) || 0,
        tax_rate: Number(form.tax_rate) || 0,
      };
      const chosen = payeeBody();
      if (chosen) body.payee = chosen;
      const r = await api.post("/service-provider/invoices", body);
      toast.success(`Invoice created, billed by ${r.data?.billed_by || "you"}.`);
      setLines([emptyLine()]);
      setForm((f) => ({ ...f, due_date: "", notes: "", discount: "", tax_rate: "" }));
      await load();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (detail?.code === "payee_choice_required") {
        setChoiceRequired(true);
        toast.error(detail.message);
      } else {
        toast.error(typeof detail === "string" ? detail : detail?.message || "Could not create the invoice.");
      }
    } finally {
      setSaving(false);
    }
  };

  const runAction = async (inv, kind) => {
    if (actionReason.trim().length < 1) { toast.error("Give a reason."); return; }
    setSaving(true);
    try {
      if (kind === "void") {
        await api.post(`/service-provider/invoices/${inv.id}/void`, { reason: actionReason.trim() });
        toast.success("Invoice voided.");
      } else {
        const body = { reason: actionReason.trim() };
        if (refundCents) body.amount_cents = Number(refundCents);
        const r = await api.post(`/service-provider/invoices/${inv.id}/refund`, body);
        toast.success(`Refund ${r.data?.stripe_refund_id || "recorded"} for ${money((r.data?.amount_cents || 0) / 100)}.`);
      }
      setActionFor(null);
      setActionReason("");
      setRefundCents("");
      await load();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : detail?.message || "Could not complete that action.");
    } finally {
      setSaving(false);
    }
  };

  const saveBranding = async (event) => {
    event.preventDefault();
    setSaving(true);
    try {
      const { data } = await api.put("/service-provider/branding", brandingForm);
      setLogoUrl(data?.logo_url || null);
      toast.success("Branding saved. New invoices carry it.");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not save branding.");
    } finally { setSaving(false); }
  };
  const uploadLogo = async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    setLogoBusy(true);
    try {
      const { data } = await api.post("/service-provider/branding/logo/upload-intent", { filename: file.name, mime_type: file.type, byte_size: file.size });
      const put = await fetch(data.upload.upload_url, { method: data.upload.upload_method || "PUT", headers: { "Content-Type": file.type }, body: file });
      if (!put.ok) throw new Error(`Upload failed (${put.status})`);
      const confirmed = await api.post("/service-provider/branding/logo/confirm", { byte_size: file.size });
      setLogoUrl(confirmed.data?.logo_url || null);
      toast.success("Logo uploaded.");
    } catch (err) {
      toast.error(err?.response?.data?.detail || err?.message || "Could not upload the logo.");
    } finally { setLogoBusy(false); event.target.value = ""; }
  };
  const removeLogo = async () => {
    try { await api.delete("/service-provider/branding/logo"); setLogoUrl(null); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not remove the logo."); }
  };

  const saveRecurring = async (event) => {
    event.preventDefault();
    const amount = Number(recForm.amount);
    if (!recForm.horse_id || !(amount > 0) || !recForm.start_date) { toast.error("Choose a horse, an amount and a start date."); return; }
    setSaving(true);
    try {
      const body = {
        horse_id: recForm.horse_id, description: recForm.description.trim() || null,
        items: [{ description: recForm.description.trim() || "Recurring service", quantity: 1, unit_amount: amount, amount }],
        cadence: recForm.cadence, day_of_month: Number(recForm.day_of_month) || 1, weekday: recForm.weekday,
        start_date: recForm.start_date, due_days: Number(recForm.due_days) || 14,
      };
      if (payee) body.payee = payee.startsWith("practice:") ? { kind: "practice", practice_id: payee.slice(9) } : { kind: payee };
      await api.post("/service-provider/recurring-invoices", body);
      toast.success("Recurring invoice saved. Each invoice is created on the day and the owner is told.");
      setRecForm((f) => ({ ...f, description: "", amount: "", start_date: "" }));
      const r = await api.get("/service-provider/recurring-invoices");
      setRecurring(Array.isArray(r.data) ? r.data : []);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error((detail && (detail.message || detail)) || "Could not save the recurring invoice.");
    } finally { setSaving(false); }
  };
  const recurringAction = async (tpl, action) => {
    try {
      if (action === "end") await api.delete(`/service-provider/recurring-invoices/${tpl.id}`);
      else await api.post(`/service-provider/recurring-invoices/${tpl.id}/${action}`);
      const r = await api.get("/service-provider/recurring-invoices");
      setRecurring(Array.isArray(r.data) ? r.data : []);
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not update the recurring invoice.");
    }
  };

  return (
    <div className="max-w-6xl mx-auto pb-20 lg:pb-8" data-testid="provider-invoices-page">
      <Link to="/dashboard/service-provider" className="inline-flex items-center gap-2 text-equine-inkMuted hover:text-equine-ink mb-6 text-[13px]">
        <ArrowLeft className="w-4 h-4" /> Provider center
      </Link>
      <PageHeader
        eyebrow="Provider billing"
        title="Invoices"
        subtitle="Invoice a horse's owner for a visit. Payment collects through Stripe Checkout to the account that bills the invoice."
      />

      {error && (
        <Card hover={false} className="mb-6"><div className="text-[13px] text-equine-clay">{error}</div></Card>
      )}

      {loading ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkSoft text-[13px]">Loading invoicing...</div></Card>
      ) : (
        <div className="grid grid-cols-1 xl:grid-cols-5 gap-6">
          <Card hover={false} className="xl:col-span-2">
            <form onSubmit={submit} data-testid="provider-invoice-form">
              <div className="label-eyebrow mb-2">New invoice</div>
              <h2 className="font-display text-3xl text-equine-ink mb-5">Bill a visit</h2>

              <label className="block mb-4">
                <div className="label-eyebrow-muted mb-1.5">Horse</div>
                <select value={form.horse_id} onChange={(e) => setForm({ ...form, horse_id: e.target.value })} className={fieldClass} data-testid="provider-invoice-horse">
                  {horses.length === 0 && <option value="">No horses shared with you yet</option>}
                  {horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
                </select>
              </label>

              <div className="label-eyebrow-muted mb-1.5">Line items</div>
              <div className="space-y-2 mb-3" data-testid="provider-invoice-lines">
                {lines.map((line, index) => (
                  <div key={index} className="flex gap-2">
                    <input value={line.description} onChange={(e) => setLine(index, { description: e.target.value })} placeholder="Description" className={fieldClass} data-testid={`provider-invoice-line-desc-${index}`} />
                    <input value={line.amount} onChange={(e) => setLine(index, { amount: e.target.value })} placeholder="0.00" type="number" min="0" step="0.01" className={`${fieldClass} w-32`} data-testid={`provider-invoice-line-amount-${index}`} />
                    <button type="button" onClick={() => setLines((c) => (c.length > 1 ? c.filter((_, i) => i !== index) : c))} className="text-equine-inkSoft hover:text-equine-clay" aria-label="Remove line">
                      <Trash2 className="w-4 h-4" />
                    </button>
                  </div>
                ))}
              </div>
              <button type="button" onClick={() => setLines((c) => [...c, emptyLine()])} className="btn-secondary inline-flex items-center gap-2 text-[12px] mb-4" data-testid="provider-invoice-add-line">
                <Plus className="w-3.5 h-3.5" /> Add line
              </button>

              <div className="grid grid-cols-2 gap-3 mb-4">
                <label className="block">
                  <div className="label-eyebrow-muted mb-1.5">Discount ($)</div>
                  <input value={form.discount} onChange={(e) => setForm({ ...form, discount: e.target.value })} type="number" min="0" step="0.01" className={fieldClass} />
                </label>
                <label className="block">
                  <div className="label-eyebrow-muted mb-1.5">Tax rate (%)</div>
                  <input value={form.tax_rate} onChange={(e) => setForm({ ...form, tax_rate: e.target.value })} type="number" min="0" step="0.01" className={fieldClass} />
                </label>
                <label className="block">
                  <div className="label-eyebrow-muted mb-1.5">Due date</div>
                  <input value={form.due_date} onChange={(e) => setForm({ ...form, due_date: e.target.value })} type="date" className={fieldClass} />
                </label>
                <div className="block">
                  <div className="label-eyebrow-muted mb-1.5">Subtotal</div>
                  <div className="font-display text-2xl text-equine-ink">{money(subtotal)}</div>
                </div>
              </div>
              <label className="block mb-4">
                <div className="label-eyebrow-muted mb-1.5">Notes to the owner</div>
                <textarea value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} rows={2} className={fieldClass} />
              </label>

              {showPayeeChoice && (
                <fieldset className={`rounded-lg border px-4 py-3 mb-4 ${choiceRequired ? "border-equine-clay" : "border-equine-cloud"}`} data-testid="provider-invoice-payee">
                  <legend className="label-eyebrow-muted px-1">Billed by</legend>
                  <label className="flex items-center gap-3 py-1.5 text-[13px] text-equine-ink">
                    <input type="radio" name="payee" value="individual" checked={payee === "individual"} onChange={() => setPayee("individual")} className="accent-equine-lilac" data-testid="provider-invoice-payee-individual" />
                    <span>Me, individually ({payeeOptions?.individual?.name}) <span className="text-equine-inkSoft">· {labelFor(payeeOptions?.individual?.status)}</span></span>
                  </label>
                  {eligiblePractices.map((p) => (
                    <label key={p.practice_id} className="flex items-center gap-3 py-1.5 text-[13px] text-equine-ink">
                      <input type="radio" name="payee" value={`practice:${p.practice_id}`} checked={payee === `practice:${p.practice_id}`} onChange={() => setPayee(`practice:${p.practice_id}`)} className="accent-equine-lilac" data-testid={`provider-invoice-payee-${p.practice_id}`} />
                      <span>{p.name} <span className="text-equine-inkSoft">· {labelFor(p.membership_role)} · eligible</span></span>
                    </label>
                  ))}
                  {otherPractices.map((p) => (
                    <div key={p.practice_id} className="flex items-center gap-3 py-1.5 text-[13px] text-equine-inkSoft">
                      <input type="radio" disabled className="accent-equine-lilac" />
                      <span>{p.name} · {labelFor(p.status)}: cannot receive payments yet</span>
                    </div>
                  ))}
                  <div className="text-[12px] text-equine-inkSoft mt-1">
                    {choiceRequired
                      ? "You belong to more than one practice that can receive payments. Choose who bills this invoice."
                      : "The choice is stored on the invoice and shown to the owner as who billed it."}
                  </div>
                </fieldset>
              )}

              <button type="submit" disabled={saving || !horses.length} className="btn-primary inline-flex items-center gap-2 disabled:opacity-50" data-testid="provider-invoice-submit">
                {saving ? "Saving..." : "Create invoice"}
              </button>
            </form>
          </Card>

          <Card hover={false} className="xl:col-span-3" data-testid="provider-branding" data-branded-invoices-state={brandingState}>
            <div className="flex items-center justify-between gap-3 flex-wrap mb-2">
              <div className="label-eyebrow">Branding</div>
              <StatusPill tone={brandingState === "granted" ? "success" : "neutral"}>{brandingState === "granted" ? "Included in the Provider plan" : labelFor(brandingState)}</StatusPill>
            </div>
            {brandingState !== "granted" ? (
              <div className="rounded-lg border border-dashed border-equine-cloud bg-equine-soft/45 px-5 py-4 text-[13px] text-equine-inkMuted" data-testid="provider-branding-locked">
                Your business name, tagline, footer and logo on every invoice and receipt are part of the Provider plan.
              </div>
            ) : (
              <form onSubmit={saveBranding} className="grid grid-cols-1 md:grid-cols-3 gap-3" data-testid="provider-branding-form">
                <input value={brandingForm.business_name} onChange={(e) => setBrandingForm({ ...brandingForm, business_name: e.target.value })} placeholder="Business name on invoices" className={fieldClass} data-testid="provider-branding-name" />
                <input value={brandingForm.tagline} onChange={(e) => setBrandingForm({ ...brandingForm, tagline: e.target.value })} placeholder="Tagline (optional)" className={fieldClass} data-testid="provider-branding-tagline" />
                <input value={brandingForm.footer} onChange={(e) => setBrandingForm({ ...brandingForm, footer: e.target.value })} placeholder="Footer: licence, address, contact (optional)" className={fieldClass} data-testid="provider-branding-footer" />
                <div className="md:col-span-3 flex items-center gap-3 flex-wrap">
                  {logoUrl ? <img src={logoUrl} alt="Your logo" className="h-10 w-auto rounded" data-testid="provider-branding-logo" /> : <span className="text-[12.5px] text-equine-inkMuted">No logo yet.</span>}
                  <label className="btn-secondary text-[12px] cursor-pointer">
                    {logoBusy ? "Uploading…" : "Upload logo"}
                    <input type="file" accept="image/png,image/jpeg,image/webp" onChange={uploadLogo} className="hidden" data-testid="provider-branding-logo-input" />
                  </label>
                  {logoUrl && <button type="button" onClick={removeLogo} className="text-[12px] text-equine-inkMuted underline" data-testid="provider-branding-logo-remove">Remove logo</button>}
                  <button type="submit" disabled={saving} className="btn-primary text-[12px] disabled:opacity-50" data-testid="provider-branding-save">{saving ? "Saving" : "Save branding"}</button>
                </div>
              </form>
            )}
          </Card>

          <Card hover={false} className="xl:col-span-3" data-testid="provider-recurring-invoices" data-recurring-invoices-state={recurringState}>
            <div className="flex items-center justify-between gap-3 flex-wrap mb-2">
              <div className="label-eyebrow">Recurring invoices</div>
              <StatusPill tone={recurringState === "granted" ? "success" : "neutral"}>{recurringState === "granted" ? "Included in the Provider plan" : labelFor(recurringState)}</StatusPill>
            </div>
            {recurringState !== "granted" ? (
              <div className="rounded-lg border border-dashed border-equine-cloud bg-equine-soft/45 px-5 py-4 text-[13px] text-equine-inkMuted" data-testid="provider-recurring-locked">
                Recurring invoices and automatic payment reminders are part of the Provider plan. Upgrade from Billing to bill a client on a schedule and have unpaid invoices reminded under your name.
              </div>
            ) : (
              <>
                <p className="text-[12.5px] text-equine-inkMuted mb-3">Bill a client monthly or weekly. Each invoice is created on the day, the owner is told, and unpaid invoices are reminded three days before, on, and seven days after the due date.</p>
                <form onSubmit={saveRecurring} className="grid grid-cols-1 md:grid-cols-4 gap-3 mb-4" data-testid="provider-recurring-form">
                  <select value={recForm.horse_id} onChange={(e) => setRecForm({ ...recForm, horse_id: e.target.value })} className={fieldClass} data-testid="provider-recurring-horse">
                    <option value="">Horse</option>
                    {horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
                  </select>
                  <input value={recForm.description} onChange={(e) => setRecForm({ ...recForm, description: e.target.value })} placeholder="What for (e.g. Monthly wellness check)" className={`${fieldClass} md:col-span-2`} data-testid="provider-recurring-description" />
                  <input type="number" min="0.01" step="0.01" value={recForm.amount} onChange={(e) => setRecForm({ ...recForm, amount: e.target.value })} placeholder="Amount you receive (USD)" className={fieldClass} data-testid="provider-recurring-amount" />
                  <select value={recForm.cadence} onChange={(e) => setRecForm({ ...recForm, cadence: e.target.value })} className={fieldClass} data-testid="provider-recurring-cadence">
                    <option value="monthly">Monthly</option>
                    <option value="weekly">Weekly</option>
                  </select>
                  {recForm.cadence === "monthly" ? (
                    <input type="number" min="1" max="28" value={recForm.day_of_month} onChange={(e) => setRecForm({ ...recForm, day_of_month: e.target.value })} placeholder="Day of month (1 to 28)" className={fieldClass} data-testid="provider-recurring-day" />
                  ) : (
                    <select value={recForm.weekday} onChange={(e) => setRecForm({ ...recForm, weekday: e.target.value })} className={fieldClass} data-testid="provider-recurring-weekday">
                      {["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"].map((d) => <option key={d} value={d}>{d[0].toUpperCase() + d.slice(1)}</option>)}
                    </select>
                  )}
                  <input type="date" value={recForm.start_date} onChange={(e) => setRecForm({ ...recForm, start_date: e.target.value })} className={fieldClass} aria-label="Start date" data-testid="provider-recurring-start" />
                  <input type="number" min="0" max="90" value={recForm.due_days} onChange={(e) => setRecForm({ ...recForm, due_days: e.target.value })} placeholder="Days until due" className={fieldClass} data-testid="provider-recurring-due-days" />
                  <div className="md:col-span-4"><button type="submit" disabled={saving} className="btn-primary text-[12px] disabled:opacity-50" data-testid="provider-recurring-save">{saving ? "Saving" : "Save recurring invoice"}</button></div>
                </form>
                {recurring.length === 0 ? (
                  <div className="text-[12.5px] text-equine-inkMuted italic" data-testid="provider-recurring-empty">No recurring invoices yet.</div>
                ) : (
                  <div className="space-y-2" data-testid="provider-recurring-list">
                    {recurring.map((t) => (
                      <div key={t.id} className="flex items-center justify-between gap-3 flex-wrap rounded-lg border border-equine-hairline bg-equine-soft/55 px-4 py-2.5 text-[13px]" data-testid={`provider-recurring-${t.id}`}>
                        <div>
                          <div className="text-equine-ink">{t.horse_name} · {money(t.total_preview)} · {t.cadence === "weekly" ? `every ${t.weekday}` : `day ${t.day_of_month} monthly`}</div>
                          <div className="text-[12px] text-equine-inkMuted">{t.description || "Recurring service"}{t.next_run_date ? ` · next ${t.next_run_date}` : ""}{t.active ? "" : " · paused"}</div>
                        </div>
                        <div className="flex items-center gap-2">
                          {t.active ? (
                            <button type="button" onClick={() => recurringAction(t, "pause")} className="btn-secondary text-[12px] !py-1 !px-2.5" data-testid={`provider-recurring-pause-${t.id}`}>Pause</button>
                          ) : !t.ended_at ? (
                            <button type="button" onClick={() => recurringAction(t, "resume")} className="btn-secondary text-[12px] !py-1 !px-2.5" data-testid={`provider-recurring-resume-${t.id}`}>Resume</button>
                          ) : null}
                          {!t.ended_at && <button type="button" onClick={() => recurringAction(t, "end")} className="text-[12px] text-equine-inkMuted underline" data-testid={`provider-recurring-end-${t.id}`}>End</button>}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </>
            )}
          </Card>

          <Card hover={false} className="xl:col-span-3">
            <div className="label-eyebrow mb-2">Your invoices</div>
            <h2 className="font-display text-3xl text-equine-ink mb-5">Issued by you</h2>
            {invoices.length === 0 ? (
              <div className="rounded-lg border border-dashed border-equine-cloud bg-equine-soft/45 py-8 px-5 text-center text-[13px] text-equine-inkMuted">
                Invoices you issue will appear here with who billed them and their payment state.
              </div>
            ) : (
              <div className="space-y-3">
                {invoices.map((inv) => (
                  <div key={inv.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-4" data-testid={`provider-invoice-${inv.id}`}>
                    <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
                      <div className="min-w-0">
                        <div className="text-equine-ink font-display text-xl leading-tight">{inv.horse_name || inv.horse_id} · {money(inv.total)}</div>
                        <div className="text-[12.5px] text-equine-inkMuted mt-1">
                          Billed by {inv.billed_by || inv.provider_name || "you"}
                          {inv.payee_choice ? ` (${CHOICE_COPY[inv.payee_choice] || labelFor(inv.payee_choice)})` : ""}
                          {inv.due_date ? ` · due ${fmtDate(inv.due_date)}` : ""} · {fmtDate(inv.created_at)}
                        </div>
                      </div>
                      <div className="flex items-center gap-2 self-start sm:self-auto">
                        <StatusPill tone={statusTone(inv.status)}>{labelFor(inv.status)}</StatusPill>
                        {inv.status === "open" && (
                          <button type="button" className="text-[11px] text-equine-inkMuted underline" onClick={() => { setActionFor({ id: inv.id, kind: "void" }); setActionReason(""); }} data-testid={`provider-invoice-void-${inv.id}`}>void</button>
                        )}
                        {(inv.status === "paid" || inv.status === "refunded") && inv.stripe_payment_intent_id && (
                          <button type="button" className="text-[11px] text-equine-inkMuted underline" onClick={() => { setActionFor({ id: inv.id, kind: "refund" }); setActionReason(""); setRefundCents(""); }} data-testid={`provider-invoice-refund-${inv.id}`}>refund</button>
                        )}
                      </div>
                    </div>
                    {actionFor?.id === inv.id && (
                      <div className="mt-3 flex flex-col sm:flex-row gap-2">
                        {actionFor.kind === "refund" && (
                          <input value={refundCents} onChange={(e) => setRefundCents(e.target.value)} type="number" min="1" placeholder="Cents (blank = remaining)" className={`${fieldClass} sm:w-52`} data-testid="provider-invoice-refund-cents" />
                        )}
                        <input value={actionReason} onChange={(e) => setActionReason(e.target.value)} placeholder="Reason" className={fieldClass} data-testid="provider-invoice-action-reason" />
                        <button type="button" disabled={saving} onClick={() => runAction(inv, actionFor.kind)} className="btn-primary text-[12px] disabled:opacity-50" data-testid="provider-invoice-action-confirm">Confirm {actionFor.kind}</button>
                        <button type="button" onClick={() => setActionFor(null)} className="btn-secondary text-[12px]">Cancel</button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </Card>
        </div>
      )}
    </div>
  );
}
