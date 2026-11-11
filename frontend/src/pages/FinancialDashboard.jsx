import { agingBasisText, invoiceAgingText } from "../lib/invoiceAging";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, RefreshCw } from "lucide-react";
import { activeBarn, api, fmtDate } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { useAuth } from "../context/AuthContext";
import { isMinorAccount } from "../lib/billingAccess";
import { ROLE_GROUPS } from "../lib/permissions";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

const MONEY_KEYS = ["issued_service_amount_cents", "remaining_service_amount_cents", "recorded_payment_cents", "recorded_credit_cents", "recorded_refund_cents", "recorded_return_cents", "returned_payment_fee_due_cents", "expense_amount_cents"];
// FF-34-R001 slice B: absent from reports made before discounts existed; validated when present.
const OPTIONAL_MONEY_KEYS = ["recorded_discount_cents", "disputed_in_time_service_amount_cents"];
export const reportMoney = (cents, currency) => {
  if (!Number.isSafeInteger(cents) || !/^[A-Z]{3}$/.test(currency || "")) return "Unavailable";
  try { return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(cents / 100); }
  catch { return "Unavailable"; }
};
const validReport = (report) => report && ["ready", "review_required", "not_authorized"].includes(report.status)
  && Array.isArray(report.groups) && (report.status !== "ready" || (report.groups.length > 0
    && report.groups.every(group => /^[A-Z]{3}$/.test(group.currency || "") && MONEY_KEYS.every(key => Number.isSafeInteger(group[key]) && (key === "expense_amount_cents" || group[key] >= 0)) && OPTIONAL_MONEY_KEYS.every(key => group[key] == null || (Number.isSafeInteger(group[key]) && group[key] >= 0)) && (Number.isSafeInteger(group.overdue_service_amount_cents) && group.overdue_service_amount_cents >= 0 || group.overdue_service_amount_cents === null && group.aging_status === "unavailable"))))
  && (report.status === "not_authorized" || (Array.isArray(report.invoice_rows) && Array.isArray(report.expense_rows)));

export default function FinancialDashboard() {
  const { user } = useAuth() || {};
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id || null;
  return <ScopedFinancialDashboard key={JSON.stringify([user?.id, barn, user?.role, user?.platform_role, user?.minor_status])} />;
}

function ScopedFinancialDashboard() {
  const [snapshot, setSnapshot] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const scope = useOperationalContext(() => { setSnapshot(null); setError(""); setLoading(false); });
  const { user, barnId, requestConfig, capture, locked } = scope;
  const permitted = Boolean(user?.id && barnId && !isMinorAccount(user) && ROLE_GROUPS.financial.includes(user?.role));
  const request = useRef(0);
  const load = useCallback(async () => {
    if (!permitted || locked) return;
    const current = capture(); const sequence = ++request.current;
    const accepts = () => current() && sequence === request.current;
    setLoading(true); setError(""); setSnapshot(null);
    try {
      const [dashboard, payments, recurring] = await Promise.all([
        api.get("/reports/backlog-dashboard", requestConfig),
        api.get("/feature-modules/payments", requestConfig),
        api.get("/feature-modules/recurring-billing", requestConfig),
      ]);
      if (!accepts()) return;
      if (!validReport(dashboard.data?.financial) || !Array.isArray(payments.data?.records) || !Array.isArray(recurring.data?.records)) throw new Error("The financial report could not be verified.");
      setSnapshot({ report: dashboard.data.financial, payments: payments.data.records, recurring: recurring.data.records });
    } catch {
      if (accepts()) setError("Could not load a complete current financial report. Refresh to try again.");
    } finally { if (accepts()) setLoading(false); }
  }, [permitted, locked, capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  const report = snapshot?.report;
  const withheld = !permitted || locked || report?.status === "not_authorized";
  return <div data-testid="financial-dashboard-page">
    <PageHeader eyebrow="Financial" title="Financial Dashboard" subtitle="Issued service amounts, remaining balances, recorded adjustments and expenses."
      action={<button onClick={load} disabled={withheld || loading} className="btn-secondary inline-flex items-center gap-2" data-testid="financial-dashboard-refresh"><RefreshCw className="w-4 h-4" /> Refresh</button>} />
    {withheld ? <Card hover={false}>Financial reports are unavailable in this account or facility context.</Card>
      : loading ? <Card hover={false}>Loading financial dashboard...</Card>
      : error ? <Card hover={false}><div role="alert"><AlertTriangle className="w-5 h-5" />Financial dashboard unavailable. {error}</div></Card>
      : report && <>
        {report.status === "review_required" ? <Card hover={false}><div role="alert">Totals need review. {report.review_required_count} unresolved or incomplete report source(s); no combined balance is shown.</div></Card>
          : report.groups.map(group => <Card key={group.currency} hover={false} className="mb-4" data-testid={`finance-currency-${group.currency}`}>
            <h2 className="font-display text-2xl">{group.currency} · {report.clock_basis === "explicit_report_calendar_date" ? `report date ${report.as_of_date}` : "Current report"}</h2>
            <div className="grid grid-cols-2 xl:grid-cols-4 gap-4 mt-3">
              {[["Originally issued service", "issued_service_amount_cents"], ["Remaining service balance", "remaining_service_amount_cents"], ["Overdue service balance", "overdue_service_amount_cents"], ["Disputed before the due date", "disputed_in_time_service_amount_cents"], ["Recorded payments", "recorded_payment_cents"], ["Recorded credits", "recorded_credit_cents"], ["Recorded discounts", "recorded_discount_cents"], ["Recorded refunds", "recorded_refund_cents"], ["Recorded returns", "recorded_return_cents"], ["Returned-payment fees due", "returned_payment_fee_due_cents"], ["Recorded expenses", "expense_amount_cents"]].filter(([, key]) => !OPTIONAL_MONEY_KEYS.includes(key) || group[key] != null).map(([label, key]) =>
                <div key={key} data-testid={`finance-${group.currency}-${key}`}><div className="label-eyebrow-muted">{label}</div><div className="font-display text-2xl">{key === "overdue_service_amount_cents" && group.aging_status !== "ready" ? "Overdue status unavailable" : reportMoney(group[key], group.currency)}{key === "disputed_in_time_service_amount_cents" && Number.isSafeInteger(group.disputed_in_time_invoice_count) ? <div className="text-[12px] text-equine-inkMuted font-sans">Disputed part of {group.disputed_in_time_invoice_count} {group.disputed_in_time_invoice_count === 1 ? "invoice" : "invoices"}, counted apart from overdue</div> : null}</div></div>)}
            </div>
            <p className="text-xs mt-3">{agingBasisText(group.aging_bases)}</p>
          </Card>)}
        <p className="text-sm mb-5">Service balances exclude checkout fees. Recorded payments are not a processor settlement report. Profit or loss is unavailable from these records alone.</p>
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-5">
          <Card hover={false}><h2 className="font-display text-2xl">Recent invoices</h2>
            {report.invoice_rows.slice(0, 6).map(invoice => <div key={invoice.id} className="border-b py-3" data-testid={`finance-invoice-${invoice.id}`}>
              <div>{invoice.invoice_number || "Invoice"} · {invoice.owner_name || "Assigned payer"}{invoice.horse_name ? ` · ${invoice.horse_name}` : ""}</div>
              <div>Due {fmtDate(invoice.due_date)} · <StatusPill>{invoice.status === "overdue" ? "open" : invoice.status}</StatusPill></div>
              <div>{invoiceAgingText(invoice)}</div>
              <div>Originally issued service: {reportMoney(invoice.issued_service_amount_cents, invoice.currency)}</div>
              <div>Remaining service balance: {invoice.collection_hold ? "Needs review" : reportMoney(invoice.remaining_service_amount_cents, invoice.currency)}</div>
            </div>)}
            {!report.invoice_rows.length && <p>No invoices in this report.</p>}
          </Card>
          <Card hover={false}><h2 className="font-display text-2xl">Recent expenses</h2>
            {report.expense_rows.slice(0, 6).map(expense => <div key={expense.id} className="border-b py-3" data-testid={`finance-expense-${expense.id}`}><div>{expense.vendor || "Expense"} · {fmtDate(expense.spent_at)}</div><div>{expense.collection_hold ? "Needs review" : reportMoney(expense.amount_cents, expense.currency)}</div></div>)}
            {!report.expense_rows.length && <p>No expenses in this report.</p>}
          </Card>
          <Card hover={false}><h2 className="font-display text-2xl">Recorded payment profiles</h2>
            <p>{snapshot.payments.filter(row => row.data?.autopay_status === "enrolled").length} loaded profile(s) marked enrolled. This does not verify a live payment provider.</p>
            {snapshot.payments.slice(0, 6).map(row => <div key={row.id}>{row.data?.owner_name || "Assigned payer"} · {(row.data?.autopay_status || "not_enrolled").replace(/_/g, " ")}</div>)}
          </Card>
          <Card hover={false}><h2 className="font-display text-2xl">Recurring rules</h2><p>{snapshot.recurring.filter(row => (row.data?.status || "active") === "active").length} loaded active rule(s). Different billing intervals are not combined into monthly revenue.</p></Card>
        </div>
      </>}
  </div>;
}
