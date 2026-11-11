import { agingBasisText } from "../lib/invoiceAging";
import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, fmtDate } from "../lib/api";
import { isBillingPayer } from "../lib/billingAccess";
import { useAuth } from "../context/AuthContext";

const money = (cents) => new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(cents / 100);
const valid = (data, barnId) => data && data.barn_id === barnId
  && ["ready", "review_required"].includes(data.status)
  && typeof data.has_invoices === "boolean" && Array.isArray(data.groups)
  && (data.has_invoices || data.groups.length === 0)
  && data.groups.every((g) => g.currency === "USD" && [g.amount_due_cents, g.service_amount_cents, g.platform_fee_cents]
    .every((n) => Number.isSafeInteger(n) && n >= 0)
    && g.amount_due_cents === g.service_amount_cents + g.platform_fee_cents
    && ((Number.isSafeInteger(g.overdue_cents) && g.overdue_cents >= 0 && g.overdue_cents <= g.amount_due_cents) || (g.overdue_cents === null && g.aging_status === "unavailable")) && typeof g.issuer_name === "string"
    && Number.isSafeInteger(g.invoice_count) && g.invoice_count > 0
    && /^\d{4}-\d{2}-\d{2}$/.test(g.next_due_date || ""));

export default function CompactBillingCard() {
  const { user } = useAuth();
  const allowed = isBillingPayer(user);
  const barnId = user?.barn_id || "primary";
  const context = `${user?.id}:${barnId}:${user?.role}:${user?.minor_status || ""}`;
  const [result, setResult] = useState(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let current = true;
    setResult(null);
    if (!allowed) return () => { current = false; };
    api.get("/billing/my-summary")
      .then(({ data }) => {
        if (!valid(data, barnId)) throw new Error("Invalid billing summary");
        if (current) setResult({ context, data });
      })
      .catch(() => { if (current) setResult({ context, error: true }); });
    return () => { current = false; };
  }, [allowed, barnId, context, attempt]);
  if (!allowed) return null;
  const current = result?.context === context ? result : null;
  const data = current?.data;
  return (
    <section className="rounded-2xl border border-equine-hairline bg-white p-6" aria-labelledby="compact-billing-heading" data-testid="compact-billing-card">
      <h2 id="compact-billing-heading" className="font-display text-2xl text-equine-ink">Billing</h2>
      {!current && <p className="mt-3 text-sm" role="status">Loading your balance…</p>}
      {current?.error && <div className="mt-3" role="alert"><p>Your balance is unavailable.</p><button className="btn-secondary mt-2" onClick={() => setAttempt((n) => n + 1)}>Try again</button></div>}
      {data?.status === "review_required" && <div className="mt-3 text-sm"><p>Some bills need review before a balance can be shown. Open Billing for details.</p>{data.reconciliation?.map((r, index) => <p key={`${r.invoice_id}:${index}`} className="mt-2">{r.reason} {r.next_action}</p>)}</div>}
      {data?.status === "ready" && <>
        <p className="mt-2 text-sm text-equine-inkMuted">{data.facility_name}</p>
        {data.groups.length === 0 ? <p className="mt-3">{data.has_invoices ? "No amount due" : "No invoices on file"}</p> : data.groups.map((group) => (
          <div key={`${group.issuer_kind}:${group.issuer_id || "facility"}`} className="mt-4 border-t border-equine-hairline pt-3">
            <h3 className="text-sm font-medium">{group.issuer_name}</h3>
            <p className="mt-1 text-sm">Amount due <strong className="text-xl">{money(group.amount_due_cents)}</strong></p>
            <p className="text-xs mt-1 text-equine-inkMuted">Service charges {money(group.service_amount_cents)} plus {money(group.platform_fee_cents)} in platform service fees across {group.invoice_count} {group.invoice_count === 1 ? "bill" : "bills"}. Review available payment options in Billing.</p>
            {group.aging_status === "ready" ? group.overdue_cents > 0 && <p className="text-sm mt-2">Overdue: {money(group.overdue_cents)}</p> : <p className="text-sm mt-2">Overdue status unavailable{group.aging_review_count > 0 ? ` for ${group.aging_review_count} bill(s)` : ""}.</p>}
            {/* Founder, 11 Nov: the disputed part of an invoice disputed before its due date is counted on its own, never with overdue. */}
            {group.disputed_in_time_invoice_count > 0 && <p className="text-sm mt-2" data-testid="compact-billing-disputed">Disputed before the due date: {money(group.disputed_in_time_cents)} across {group.disputed_in_time_invoice_count} {group.disputed_in_time_invoice_count === 1 ? "bill" : "bills"}</p>}
            <p className="text-xs mt-2">{agingBasisText(group.aging_bases)}</p>
            <p className="text-sm mt-2">Next due: {fmtDate(group.next_due_date)}</p>
          </div>
        ))}
      </>}
      <Link to="/my-bills" className="btn-secondary inline-flex mt-4">View bills</Link>
    </section>
  );
}
