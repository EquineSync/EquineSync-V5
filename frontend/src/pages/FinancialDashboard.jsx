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
const OPTIONAL_MONEY_KEYS = ["recorded_discount_cents"];
export const reportMoney = (cents, currency) => {
  if (!Number.isSafeInteger(cents) || !/^[A-Z]{3}$/.test(currency || "")) return "Unavailable";
  try { return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(cents / 100); }
  catch { return "Unavailable"; }
};
const CURRENCY = /^[A-Z]{3}$/;
const validGroup = group => CURRENCY.test(group?.currency || "") && MONEY_KEYS.every(key => Number.isSafeInteger(group[key]) && (key === "expense_amount_cents" || group[key] >= 0)) && OPTIONAL_MONEY_KEYS.every(key => group[key] == null || (Number.isSafeInteger(group[key]) && group[key] >= 0)) && (Number.isSafeInteger(group.overdue_service_amount_cents) && group.overdue_service_amount_cents >= 0 || group.overdue_service_amount_cents === null && group.aging_status === "unavailable");
// FF-37-R009 PR 2 (AC009): a held invoice withholds only its own currency, which the report names with its reason in
// words. Each withheld currency is named once, with a reason, and never beside its own figures; a report that shows
// figures while it holds something must say which currency it withheld. Otherwise nothing is trusted.
const validWithheld = (report) => {
  const withheld = report.withheld_groups;
  const everything = report.all_withheld_reason;
  if (everything != null && (typeof everything !== "string" || !everything.trim() || report.groups.length || withheld?.length)) return false;
  if (withheld == null) return report.status !== "review_required" || report.groups.length === 0;
  if (!Array.isArray(withheld)) return false;
  const named = new Set(report.groups.map(group => group.currency));
  for (const item of withheld) {
    if (!item || !CURRENCY.test(item.currency || "") || typeof item.reason !== "string" || !item.reason.trim() || named.has(item.currency)) return false;
    named.add(item.currency);
  }
  return report.status === "review_required" ? withheld.length > 0 || report.groups.length === 0 : withheld.length === 0;
};
const validReport = (report) => report && ["ready", "review_required", "not_authorized"].includes(report.status)
  && Array.isArray(report.groups) && (report.status !== "ready" || report.groups.length > 0) && report.groups.every(validGroup)
  && validWithheld(report)
  && (report.status === "not_authorized" || (Array.isArray(report.invoice_rows) && Array.isArray(report.expense_rows)));
// A held row with a payment attempt pending: what remains after confirmed payments only, never a made-up amount.
const attemptPending = invoice => Boolean(invoice.collection_hold) && invoice.payment_attempt === "pending" && Number.isSafeInteger(invoice.confirmed_remaining_service_amount_cents)
  && invoice.confirmed_remaining_service_amount_cents >= 0 && reportMoney(invoice.confirmed_remaining_service_amount_cents, invoice.currency) !== "Unavailable";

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
    <PageHeader eyebrow="Financial" title="Money Summary" subtitle="Issued service amounts, remaining balances, recorded adjustments and expenses."
      action={<button onClick={load} disabled={withheld || loading} className="btn-secondary inline-flex items-center gap-2" data-testid="financial-dashboard-refresh"><RefreshCw className="w-4 h-4" /> Refresh</button>} />
    {withheld ? <Card hover={false}>Financial reports are unavailable in this account or facility context.</Card>
      : loading ? <Card hover={false}>Loading Money Summary...</Card>
      : error ? <Card hover={false}><div role="alert"><AlertTriangle className="w-5 h-5" />Money Summary unavailable. {error}</div></Card>
      : report && <>
        {report.status === "review_required" && !report.withheld_groups?.length ? <Card hover={false}><div role="alert">Totals need review. {report.review_required_count} unresolved or incomplete report source(s); no combined balance is shown.{report.all_withheld_reason ? ` ${report.all_withheld_reason}` : ""}</div></Card>
          : <>{(report.withheld_groups || []).map(item => <Card key={`withheld-${item.currency}`} hover={false} className="mb-4" data-testid={`finance-withheld-${item.currency}`}>
            <div className="flex flex-wrap items-center gap-3"><h2 className="font-display text-2xl">{item.currency}</h2><StatusPill tone="warning">Totals withheld</StatusPill></div>
            <p className="mt-2">{item.reason}</p>
          </Card>)}
          {report.groups.map(group => <Card key={group.currency} hover={false} className="mb-4" data-testid={`finance-currency-${group.currency}`}>
            <h2 className="font-display text-2xl">{group.currency} · {report.clock_basis === "explicit_report_calendar_date" ? `Report Date ${report.as_of_date}` : "Current Report"}</h2>
            <div className="grid grid-cols-2 xl:grid-cols-4 gap-4 mt-3">
              {[["Originally issued service", "issued_service_amount_cents"], ["Remaining service balance", "remaining_service_amount_cents"], ["Overdue service balance", "overdue_service_amount_cents"], ["Recorded payments", "recorded_payment_cents"], ["Recorded credits", "recorded_credit_cents"], ["Recorded discounts", "recorded_discount_cents"], ["Recorded refunds", "recorded_refund_cents"], ["Recorded returns", "recorded_return_cents"], ["Returned-payment fees due", "returned_payment_fee_due_cents"], ["Recorded expenses", "expense_amount_cents"]].filter(([, key]) => !OPTIONAL_MONEY_KEYS.includes(key) || group[key] != null).map(([label, key]) =>
                <div key={key} data-testid={`finance-${group.currency}-${key}`}><div className="label-eyebrow-muted">{label}</div><div className="font-display text-2xl">{key === "overdue_service_amount_cents" && group.aging_status !== "ready" ? "Overdue status unavailable" : reportMoney(group[key], group.currency)}</div></div>)}
            </div>
            <p className="text-sm mt-3">{agingBasisText(group.aging_bases)}</p>
          </Card>)}</>}
        <p className="text-sm mb-5">Service balances exclude checkout fees. Recorded payments are not a processor settlement report. Profit or loss is unavailable from these records alone.</p>
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-5">
          <Card hover={false}><h2 className="font-display text-2xl">Recent Invoices</h2>
            {report.invoice_rows.slice(0, 6).map(invoice => <div key={invoice.id} className="border-b py-3" data-testid={`finance-invoice-${invoice.id}`}>
              <div>{invoice.invoice_number || "Invoice"} · {invoice.owner_name || "Assigned payer"}{invoice.horse_name ? ` · ${invoice.horse_name}` : ""}</div>
              <div>Due {fmtDate(invoice.due_date)} · <StatusPill>{invoice.status === "overdue" ? "open" : invoice.status}</StatusPill></div>
              <div>{invoiceAgingText(invoice)}</div>
              <div>Originally issued service: {reportMoney(invoice.issued_service_amount_cents, invoice.currency)}</div>
              {attemptPending(invoice)
                ? <div data-testid={`finance-invoice-attempt-${invoice.id}`}>{reportMoney(invoice.confirmed_remaining_service_amount_cents, invoice.currency)} remaining, payment attempt pending, not received</div>
                : <div>Remaining service balance: {invoice.collection_hold ? "Needs review" : reportMoney(invoice.remaining_service_amount_cents, invoice.currency)}</div>}
            </div>)}
            {!report.invoice_rows.length && <p>No invoices in this report.</p>}
          </Card>
          <Card hover={false}><h2 className="font-display text-2xl">Recent Expenses</h2>
            {report.expense_rows.slice(0, 6).map(expense => <div key={expense.id} className="border-b py-3" data-testid={`finance-expense-${expense.id}`}><div>{expense.vendor || "Expense"} · {fmtDate(expense.spent_at)}</div><div>{expense.collection_hold ? "Needs review" : reportMoney(expense.amount_cents, expense.currency)}</div>{Number.isSafeInteger(expense.correction_count) && <div className="text-sm text-equine-inkMuted" data-testid={`finance-expense-original-${expense.id}`}>Corrected; {expense.original_basis === "before_first_logged_correction" ? "before the first logged correction" : "first recorded as"} {reportMoney(expense.original_amount_cents, expense.original_currency)}</div>}</div>)}
            {!report.expense_rows.length && <p>No expenses in this report.</p>}
          </Card>
          <Card hover={false}><h2 className="font-display text-2xl">Recorded Payment Profiles</h2>
            <p>{snapshot.payments.filter(row => row.data?.autopay_status === "enrolled").length} loaded profile(s) marked enrolled. This does not verify a live payment provider.</p>
            {snapshot.payments.slice(0, 6).map(row => <div key={row.id}>{row.data?.owner_name || "Assigned payer"} · {(row.data?.autopay_status || "not_enrolled").replace(/_/g, " ")}</div>)}
          </Card>
          <Card hover={false}><h2 className="font-display text-2xl">Recurring Rules</h2><p>{snapshot.recurring.filter(row => (row.data?.status || "active") === "active").length} loaded active rule(s). Different billing intervals are not combined into monthly revenue.</p></Card>
        </div>
      </>}
  </div>;
}
