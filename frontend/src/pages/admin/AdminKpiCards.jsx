/**
 * AdminKpiCards — Admin-2 KPI grid (read-only).
 *
 * Renders the five primary cards (Users / Facilities / Horses / each
 * card carries a 7-day trend) + three subscription/MRR cards. Loading
 * state shows skeleton boxes; error state shows a single calm message.
 */
import React from "react";
import { Users, Building2, Heart, TrendingUp, CreditCard, DollarSign } from "lucide-react";

// ADM-009 / P01-G: a metric the server could not read arrives as null and is
// shown as "unavailable", never as 0 or a bare dash that reads like "none".
const UNAVAILABLE = "unavailable";

const formatNumber = (n) => {
  if (n === null || n === undefined) return UNAVAILABLE;
  return Number(n).toLocaleString("en-US");
};

const formatMrr = (cents) => {
  if (cents === null || cents === undefined) return UNAVAILABLE;
  // Cents shown as cents (founder, 25 Sep 2026): one $14.99 subscription is not $14 of MRR.
  return (Number(cents) / 100).toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 });
};

// Freshness comes from the response, never from the client's clock. A null
// data-through means no read succeeded, so there is no valid observation.
const formatTs = (iso) => {
  if (!iso) return "unknown (no valid observation)";
  try {
    return new Date(iso).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });
  } catch { return String(iso); }
};

// P01-F (D-06 / D-01c): what the headline leaves out, stated beside it. The
// headline is the USD active subtotal supported by actual amounts; estimates,
// unknown rows, other currencies, past-due and population coverage are
// disclosed here, and every number carries the provisional label. A null
// summary means the read failed (the card already shows "unavailable").
const formatCurrencyCents = (cents, currency) => {
  if (cents === null || cents === undefined) return UNAVAILABLE;
  try {
    return (Number(cents) / 100).toLocaleString("en-US", { style: "currency", currency: String(currency || "USD").toUpperCase(), minimumFractionDigits: 2, maximumFractionDigits: 2 });
  } catch { return `${(Number(cents) / 100).toFixed(2)} ${String(currency || "").toUpperCase()}`; }
};

const sumValues = (obj) => Object.values(obj || {}).reduce((a, b) => a + b, 0);
const reasonList = (obj) => Object.entries(obj || {}).map(([k, n]) => `${k} ${n}`).join(", ");

// One currency's two buckets, each with actual and estimated amounts and counts
// (R-461-06: every reported currency / bucket / basis is rendered; nothing is
// aggregated across currencies).
const currencyLine = (code, blocks) => {
  const b = (bucket) => {
    const x = (blocks || {})[bucket] || {};
    return `${bucket === "active" ? "active" : "past-due"} ${formatCurrencyCents(x.actual_cents ?? 0, code)} actual (${x.actual_count ?? 0}), est. ${formatCurrencyCents(x.estimated_cents ?? 0, code)} (${x.estimated_count ?? 0})`;
  };
  return `${code.toUpperCase()}: ${b("active")}; ${b("past_due")}`;
};

const RecurringDetail = ({ summary }) => {
  if (!summary) return null;
  const currencies = summary.currencies || {};
  const usd = currencies.usd || { active: {}, past_due: {} };
  const unknown = summary.unknown || { active: 0, past_due: 0, reasons: {} };
  const excluded = summary.excluded || {};
  const population = summary.population || {};
  const live = summary.live || {};
  const conditional = summary.conditional_value || {};
  const others = Object.keys(currencies).filter((c) => c !== "usd").sort();
  const conditionalCodes = Object.keys(conditional).sort();
  return (
    <div data-testid="admin-kpi-mrr-detail" className="mt-3 text-[14px] text-equinesync-graphite/70 space-y-0.5">
      <div data-testid="admin-kpi-mrr-label" className="font-medium text-equinesync-graphite/70">{summary.label}</div>
      <div>
        USD active (counted): {usd.active?.actual_count ?? 0} actual; estimated {formatCurrencyCents(usd.active?.estimated_cents ?? 0, "usd")} ({usd.active?.estimated_count ?? 0}, catalog list price, not in the headline).
      </div>
      <div>
        USD past-due (separate): {formatCurrencyCents(usd.past_due?.actual_cents ?? 0, "usd")} actual ({usd.past_due?.actual_count ?? 0}); estimated {formatCurrencyCents(usd.past_due?.estimated_cents ?? 0, "usd")} ({usd.past_due?.estimated_count ?? 0}).
      </div>
      <div data-testid="admin-kpi-mrr-all-currencies">
        All currencies and rows without a currency (subscription rows): active {summary.zero?.active ?? 0} at zero, <span data-testid="admin-kpi-mrr-unknown">{unknown.active ?? 0} unknown</span>; past-due {summary.zero?.past_due ?? 0} at zero, {unknown.past_due ?? 0} unknown.
      </div>
      {others.length > 0 && (
        <div data-testid="admin-kpi-mrr-currencies">
          Other currencies, counted separately and never added to USD: {others.map((c) => currencyLine(c, currencies[c])).join(". ")}.
        </div>
      )}
      <div data-testid="admin-kpi-mrr-unknown-reasons">
        Unknown facts ({sumValues(unknown.reasons)} across {(unknown.active ?? 0) + (unknown.past_due ?? 0)} subscriptions): {reasonList(unknown.reasons) || "none"}. Live mode: {live.live ?? 0} live, {live.excluded ?? 0} excluded, {live.unknown ?? 0} unknown.
      </div>
      {conditionalCodes.length > 0 && (
        <div data-testid="admin-kpi-mrr-conditional">
          Not counted (population or live mode unknown), {summary.conditional_label}: {conditionalCodes.map((c) => currencyLine(c, conditional[c])).join(". ")}.
        </div>
      )}
      <div>
        Excluded: trialing {excluded.trialing ?? 0}, cancelled {excluded.cancelled ?? 0}, other status {sumValues(excluded.other_status)}, sandbox {excluded.sandbox ?? 0}, test mode {excluded.test_mode ?? 0}, population {sumValues(excluded.population)}{reasonList(excluded.population) ? ` (${reasonList(excluded.population)})` : ""}.
      </div>
      <div data-testid="admin-kpi-mrr-population">
        Population coverage (subscription rows, classified through each row's billing workspace; not a count of workspaces or customers): {population.included ?? 0} billed to a classified customer, {population.excluded ?? 0} excluded, {population.unknown ?? 0} unknown{reasonList(population.unknown_reasons) ? ` (${reasonList(population.unknown_reasons)})` : ""}.
      </div>
    </div>
  );
};

const Card = ({ icon: Icon, label, value, trend, accent = false, testid }) => (
  <div
    data-testid={testid}
    className={`rounded-xl border p-5 ${
      accent
        ? "border-equinesync-darkLift/30 bg-equinesync-darkLift text-equinesync-onDark"
        : "border-equinesync-graphite/10 bg-equine-surface text-equinesync-graphite"
    }`}
  >
    <div className="flex items-start justify-between gap-3">
      <div
        className={`text-[14px] tracking-[0.22em] uppercase ${
          accent ? "text-equinesync-lilac" : "text-equinesync-graphite/70"
        }`}
      >
        {label}
      </div>
      <Icon
        className={`w-4 h-4 ${accent ? "text-equinesync-lilac" : "text-equinesync-graphite/70"}`}
        strokeWidth={1.5}
      />
    </div>
    <div
      data-testid={testid ? `${testid}-value` : undefined}
      data-unavailable={value === UNAVAILABLE ? "true" : undefined}
      className={`mt-3 font-display ${value === UNAVAILABLE ? "text-lg italic" : "text-3xl"} font-medium ${
        accent ? "text-equinesync-onDark" : "text-equinesync-graphite"
      } ${value === UNAVAILABLE ? "opacity-70" : ""}`}
    >
      {value}
    </div>
    {trend !== undefined && trend !== null && (
      <div
        className={`mt-2 inline-flex items-center gap-1 text-[14px] tracking-wide ${
          accent ? "text-equinesync-lilac" : "text-equinesync-graphite/70"
        }`}
      >
        <TrendingUp className="w-3 h-3" strokeWidth={1.6} />
        +{formatNumber(trend)} last 7 days
      </div>
    )}
  </div>
);

const SkeletonCard = () => (
  <div className="rounded-xl border border-equinesync-graphite/10 bg-equine-surface p-5 animate-pulse min-h-[120px]">
    <div className="h-3 w-24 bg-equinesync-graphite/10 rounded mb-4" />
    <div className="h-8 w-20 bg-equinesync-graphite/10 rounded" />
  </div>
);

export default function AdminKpiCards({ kpis, loading, error }) {
  if (loading && !kpis) {
    return (
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4" data-testid="admin-kpi-grid">
        {[0, 1, 2, 3, 4, 5, 6, 7].map((i) => <SkeletonCard key={i} />)}
      </div>
    );
  }
  if (error) {
    return (
      <div
        data-testid="admin-kpi-error"
        className="rounded-xl border border-equinesync-graphite/10 bg-equine-surface p-5 text-[14px] text-equinesync-graphite/70"
      >
        Could not load KPIs. The dashboard is read-only; try refreshing in a moment.
      </div>
    );
  }
  if (!kpis) return null;
  const unavailable = Array.isArray(kpis._unavailable) ? kpis._unavailable : [];
  const coverage = kpis._coverage;
  return (
    <div data-testid="admin-kpi-section">
      {kpis._partial && (
        <div
          data-testid="admin-kpi-partial"
          role="status"
          className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-equinesync-frost px-4 py-3 text-[14px] text-equinesync-graphite/80"
        >
          Partial data: {unavailable.length} of {coverage?.expected ?? "?"} metrics unavailable
          {unavailable.length > 0 && <> ({unavailable.join(", ")})</>}. Coverage {coverage?.observed ?? "?"}/
          {coverage?.expected ?? "?"}; data through {formatTs(kpis._data_through)}. Unavailable is not zero.
        </div>
      )}
    <div className="grid grid-cols-2 md:grid-cols-4 gap-4" data-testid="admin-kpi-grid">
      <Card
        testid="admin-kpi-users"
        icon={Users}
        label="Total users"
        value={formatNumber(kpis.users_total)}
        trend={kpis.users_new_7d}
      />
      <Card
        testid="admin-kpi-facilities"
        icon={Building2}
        label="Facilities"
        value={formatNumber(kpis.facilities_total)}
        trend={kpis.facilities_new_7d}
      />
      <Card
        testid="admin-kpi-horses"
        icon={Heart}
        label="Horses on record"
        value={formatNumber(kpis.horses_total)}
        trend={kpis.horses_new_7d}
      />
      <Card
        testid="admin-kpi-active_subs"
        icon={CreditCard}
        label="Active subscriptions"
        value={formatNumber(kpis.subs_active)}
      />
      <Card
        testid="admin-kpi-trialing"
        icon={CreditCard}
        label="Trialing"
        value={formatNumber(kpis.subs_trialing)}
      />
      <Card
        testid="admin-kpi-past_due"
        icon={CreditCard}
        label="Past-due"
        value={formatNumber(kpis.subs_past_due)}
      />
      <Card
        testid="admin-kpi-approvals"
        icon={Users}
        label="Pending approvals"
        value={formatNumber(kpis.approvals_pending)}
      />
      <Card
        testid="admin-kpi-mrr"
        icon={DollarSign}
        label="Recurring revenue (active, actual, USD)"
        value={formatMrr(kpis.mrr_cents)}
        accent
      />
    </div>
      <RecurringDetail summary={kpis.recurring_revenue} />
      <div data-testid="admin-kpi-freshness" className="mt-3 text-[14px] text-equinesync-graphite/70">
        Coverage {coverage?.observed ?? "?"}/{coverage?.expected ?? "?"} · data through {formatTs(kpis._data_through)}
      </div>
    </div>
  );
}
